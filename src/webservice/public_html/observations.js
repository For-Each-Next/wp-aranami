/** Keep native reader pages current with conditional requests for saved data. */

const mediaType = "application/vnd.aranami.observations+json";
const generationPattern = /^[a-f0-9]{64}$/;
const localePattern = /^(?:en|zh|zh-hans|zh-hant|zh-hk|zh-tw)$/;
const updateDelay = 30_000;
const stableDelay = 60_000;
const maxRetryDelay = 120_000;
const requestTimeout = 10_000;
const scrollIdle = 200;
const maxBodyBytes = 8 * 1024 * 1024;
const readingTargets = "[data-observation-key], h2[id], h3[data-heading-link]";
const etag = (generation) => 'W/"' + generation + '"';

async function readEnvelope(response) {
    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8", { fatal: true });
    const chunks = [];
    let size = 0;
    try {
        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            size += value.byteLength;
            if (size > maxBodyBytes) throw new Error("Oversized observation update");
            chunks.push(decoder.decode(value, { stream: true }));
        }
        chunks.push(decoder.decode());
        return JSON.parse(chunks.join(""));
    } finally {
        void reader.cancel().catch(() => {});
        reader.releaseLock();
    }
}

function parseRegions(html) {
    const template = document.createElement("template");
    template.innerHTML = html;
    const [contents, content] = template.content.children;
    if (template.content.children.length !== 2 ||
        !contents.matches("ul[data-observation-contents]") ||
        !content.matches("div[data-observation-content]") ||
        !content.firstElementChild ||
        !contents.firstElementChild?.querySelector('a[href="#page-top"]') ||
        template.content.querySelector("base, script, iframe, object, embed")) {
        throw new Error("Incomplete observation regions");
    }
    const ids = new Set([...content.querySelectorAll("[id]")].map(node => node.id));
    for (const link of contents.querySelectorAll("a[href]")) {
        const href = link.getAttribute("href");
        if (href !== "#page-top" && (!href.startsWith("#") || !ids.has(href.slice(1)))) {
            throw new Error("Missing observation section");
        }
    }
    return { contents, content };
}

async function loadUpdate(url, locale, languageTag, generation, signal) {
    const response = await fetch(url, {
        signal,
        credentials: "same-origin",
        cache: "no-store",
        redirect: "error",
        priority: "low",
        headers: { Accept: mediaType, "If-None-Match": etag(generation) },
    });
    signal.throwIfAborted();
    if ((response.url && response.url !== url.href) ||
        response.headers.get("Content-Language") !== languageTag) {
        throw new Error("Mismatched observation response");
    }
    const tag = response.headers.get("ETag");
    if (response.status === 304 && tag === etag(generation)) return null;
    if (response.status !== 200 ||
        response.headers.get("Content-Type") !== mediaType) {
        throw new Error("Unavailable observation update");
    }

    const result = await readEnvelope(response);
    if (result?.schema !== 1 || result.path !== url.pathname ||
        result.locale !== locale || typeof result.generation !== "string" ||
        !generationPattern.test(result.generation) || result.generation === generation ||
        tag !== etag(result.generation) || typeof result.html !== "string") {
        throw new Error("Invalid observation generation");
    }
    signal.throwIfAborted();
    return { generation: result.generation, ...parseRegions(result.html) };
}

function nodeKey(node) {
    if (node?.nodeType !== Node.ELEMENT_NODE) return null;
    const card = node.getAttribute("data-observation-key");
    if (card) return "card:" + card;
    // Card labels have position-dependent IDs. The card key already
    // establishes their identity when the card moves to a new position.
    if (node.id && !/^(?:article-|discussion-topic-)/.test(node.id)) {
        return "id:" + node.id;
    }
    if (node.tagName === "SECTION" && node.hasAttribute("aria-labelledby")) {
        return "section:" + node.getAttribute("aria-labelledby");
    }
    const link = node.tagName === "LI" ? node.firstElementChild : node;
    return link?.matches("a[href]") ? node.tagName + ":" + link.getAttribute("href") : null;
}

function reconcile(current, next) {
    if (current.isEqualNode(next)) return;
    if (current.nodeType === Node.TEXT_NODE) {
        current.data = next.data;
        return;
    }
    if (current.nodeType !== Node.ELEMENT_NODE) return;

    // Heading copy controls have their own state and listeners.
    const copy = current.matches("h2.has-heading-link, h3.has-heading-link")
        ? current.querySelector(":scope > .heading-copy")
        : null;
    if (copy) {
        next.classList.add("has-heading-link");
        next.setAttribute("aria-label", next.textContent.trim());
        next.append(copy.cloneNode(true));
    }
    for (const attribute of [...current.attributes]) {
        if (!next.hasAttribute(attribute.name)) current.removeAttribute(attribute.name);
    }
    for (const attribute of next.attributes) {
        if (current.getAttribute(attribute.name) !== attribute.value) {
            current.setAttribute(attribute.name, attribute.value);
        }
    }
    reconcileChildren(current, next);
}

function reconcileChildren(current, next) {
    const keyed = new Map();
    for (const child of current.childNodes) {
        const key = nodeKey(child);
        if (key) keyed.set(key, keyed.has(key) ? null : child);
    }
    let cursor = current.firstChild;
    for (const child of next.childNodes) {
        const key = nodeKey(child);
        let match = cursor?.nodeName === child.nodeName && nodeKey(cursor) === key
            ? cursor
            : keyed.get(key);
        if (match?.nodeName !== child.nodeName) {
            match = current.insertBefore(child.cloneNode(true), cursor);
        } else {
            if (match !== cursor) {
                if (current.moveBefore) current.moveBefore(match, cursor);
                else current.insertBefore(match, cursor);
            }
            reconcile(match, child);
        }
        keyed.delete(key);
        cursor = match.nextSibling;
    }
    while (cursor) {
        const obsolete = cursor;
        cursor = cursor.nextSibling;
        obsolete.remove();
    }
}

function readingAnchor(content) {
    if (!window.scrollY) return null;
    const box = content.getBoundingClientRect();
    const header = document.querySelector(".masthead")?.getBoundingClientRect();
    const top = Math.max(0, box.top, header?.bottom ?? 0);
    for (const distance of [4, 32, 96, 160]) {
        if (top + distance >= window.innerHeight) break;
        for (const fraction of [0.25, 0.5, 0.75]) {
            const node = document.elementFromPoint(box.left + box.width * fraction, top + distance)
                ?.closest(readingTargets);
            if (node && content.contains(node)) {
                return { node, top: node.getBoundingClientRect().top };
            }
        }
    }
    return null;
}

function findCard(content, key) {
    return key ? content.querySelector(
        '[data-observation-key="' + CSS.escape(key) + '"]',
    ) : null;
}

function applyUpdate(content, contents, update) {
    const anchor = readingAnchor(content);
    const focused = document.activeElement;
    const owner = [content, ...contents].find(region => region.contains(focused));
    const card = owner && focused.closest("[data-observation-key]");
    const section = owner && focused.closest("section[id], section[aria-labelledby]");
    const href = owner && focused.getAttribute("href");
    const label = section?.getAttribute("aria-labelledby");

    reconcileChildren(content, update.content);
    for (const list of contents) reconcileChildren(list, update.contents);
    content.dataset.observationGeneration = update.generation;

    if (owner && document.activeElement !== focused) {
        const retainedCard = card?.isConnected ? card : findCard(content, card?.dataset.observationKey);
        const link = href && (retainedCard || owner).querySelector('a[href="' + CSS.escape(href) + '"]');
        const fallback = retainedCard?.querySelector("h3 a, h4 a")
            || document.getElementById(label) || document.getElementById("main");
        const target = focused.isConnected ? focused : link || fallback;
        if (target?.matches("h2, h3, h4")) target.tabIndex = -1;
        target?.focus({ preventScroll: true });
    }
    if (anchor) {
        const retained = anchor.node.isConnected ? anchor.node
            : findCard(content, anchor.node.dataset.observationKey);
        if (retained) {
            const delta = retained.getBoundingClientRect().top - anchor.top;
            if (Math.abs(delta) >= 1) window.scrollBy({ top: delta, behavior: "instant" });
        }
    }
}

function observe() {
    const content = document.querySelector("#main [data-observation-generation]");
    const contents = [...document.querySelectorAll(".page-toc [data-observation-contents]")];
    const path = location.pathname;
    if (!content || contents.length !== 2 || !["/", "/discussions/"].includes(path) ||
        !generationPattern.test(content.dataset.observationGeneration) ||
        !localePattern.test(content.dataset.observationLocale) ||
        typeof fetch !== "function" || typeof AbortController !== "function") return;

    const url = new URL(path, location.href);
    const locale = content.dataset.observationLocale;
    const languageTag = document.documentElement.lang;
    url.searchParams.set("locale", locale);
    const region = node => [content, ...contents].some(root => root.contains(node));
    const pointers = new Set();
    let retry = updateDelay;
    let due = performance.now() + updateDelay;
    let timer;
    let active;
    let suspended = false;
    let lastScroll = -Infinity;

    const available = () => !suspended && !document.hidden && content.isConnected &&
        location.pathname === path && navigator.onLine !== false;
    const interacting = () => {
        if (pointers.size || performance.now() - lastScroll < scrollIdle ||
            document.querySelector("dialog[open], [data-reader-disclosure][open]")) return true;
        const focused = document.activeElement;
        if (region(focused) && focused.matches('[aria-busy="true"], input, select, textarea, [contenteditable]')) {
            return true;
        }
        const selection = document.getSelection();
        return Boolean(selection && !selection.isCollapsed &&
            Array.from({ length: selection.rangeCount }, (_, index) => selection.getRangeAt(index))
                .some(range => [content, ...contents].some(root => range.intersectsNode(root))));
    };

    function schedule() {
        clearTimeout(timer);
        if (!active && available()) timer = setTimeout(check, Math.max(0, due - performance.now()));
    }

    function pause() {
        clearTimeout(timer);
        pointers.clear();
        active?.abort();
    }

    async function check() {
        if (active || !available()) return;
        const generation = content.dataset.observationGeneration;
        due = performance.now() + updateDelay;
        if (interacting()) {
            schedule();
            return;
        }

        const controller = new AbortController();
        active = controller;
        let timedOut = false;
        const timeout = setTimeout(() => {
            timedOut = true;
            controller.abort();
        }, requestTimeout);
        try {
            const changed = await loadUpdate(url, locale, languageTag, generation, controller.signal);
            if (controller.signal.aborted || !available() ||
                generation !== content.dataset.observationGeneration) return;
            if (changed && !interacting()) applyUpdate(content, contents, changed);
            retry = updateDelay;
            due = performance.now() + (changed ? updateDelay : stableDelay);
        } catch {
            if (!controller.signal.aborted || timedOut) {
                due = performance.now() + retry;
                retry = Math.min(retry * 2, maxRetryDelay);
            }
        } finally {
            clearTimeout(timeout);
            active = undefined;
            schedule();
        }
    }

    document.addEventListener("visibilitychange", () => available() ? schedule() : pause());
    window.addEventListener("pagehide", () => {
        suspended = true;
        pause();
    });
    window.addEventListener("pageshow", () => {
        suspended = false;
        schedule();
    });
    window.addEventListener("online", schedule);
    window.addEventListener("offline", pause);
    document.addEventListener("pointerdown", (event) => {
        if (region(event.target)) pointers.add(event.pointerId);
    }, true);
    for (const event of ["pointerup", "pointercancel"]) {
        window.addEventListener(event, (pointer) => pointers.delete(pointer.pointerId), true);
    }
    window.addEventListener("blur", () => pointers.clear());
    window.addEventListener("scroll", () => { lastScroll = performance.now(); }, { passive: true });
    schedule();
}

observe();

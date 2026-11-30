/** Read native pages for in-place browser updates. */

const prefetchDelay = 100;
let foregroundReads = 0;
let activePrefetch;
let directoryTurn;
const pageScrollSpace = new WeakMap();

/** Keep a visible pager in place when a short page would clamp the current scroll offset. */
export function applyPageAtCurrentScroll(pager, apply) {
    const documentScroll = document.scrollingElement;
    if (!pager || !documentScroll) return apply();
    const dialog = pager.closest("dialog");
    const dialogBody = dialog?.querySelector(":scope > .ui-dialog__body");
    const scroll = dialogBody || documentScroll;
    const start = dialogBody?.getBoundingClientRect().top ?? 0;
    const bounds = pager.getBoundingClientRect();
    if (!bounds.width || bounds.bottom <= start || bounds.top >= start + scroll.clientHeight) return apply();

    const top = scroll.scrollTop;
    const height = scroll.clientHeight;
    pageScrollSpace.get(scroll)?.();
    apply();
    const end = scroll.scrollHeight - scroll.clientHeight;
    if (top <= end) {
        if (scroll.scrollTop !== top) scroll.scrollTop = top;
        return;
    }

    const spacer = document.createElement("div");
    spacer.className = "table-pager-spacer";
    spacer.setAttribute("aria-hidden", "true");
    const growth = Math.max(0, height - scroll.clientHeight);
    spacer.style.blockSize = `${top - end + growth}px`;
    (dialogBody || document.body).append(spacer);
    scroll.scrollTop = top;
    const controller = new AbortController();
    const release = () => {
        controller.abort();
        spacer.remove();
        pageScrollSpace.delete(scroll);
    };
    pageScrollSpace.set(scroll, release);
    (dialogBody || document).addEventListener("scroll", () => {
        if (scroll.scrollTop <= end) release();
    }, {passive: true, signal: controller.signal});
    dialog?.addEventListener("close", release, {once: true, signal: controller.signal});
}

/** Share the directory's single read slot with interactive requests. */
export function runQualityDirectoryRequest(read, signal) {
    const begin = async () => {
        signal?.throwIfAborted();
        return read();
    };
    const request = directoryTurn ? directoryTurn.then(begin) : begin();
    const settled = request.then(() => {}, () => {});
    directoryTurn = settled;
    void settled.then(() => {
        if (directoryTurn === settled) directoryTurn = undefined;
    });
    return request;
}

/**
 * Retain a displayed result and nearby pages in browser memory.
 * The loader returns validated, reusable data. Callers copy any DOM they mount.
 */
export function createAdjacentPageCache(load, {
    key = target => target,
    identity = () => undefined,
    lifetime = Infinity,
    available = () => true,
} = {}) {
    const saved = new Map();
    let adjacent = [];
    let retained = new Set();
    let generation;
    let timer;
    let prefetch;

    function get(id) {
        const entry = saved.get(id);
        if (entry && Date.now() < entry.expires) return entry.value;
        saved.delete(id);
    }

    function store(id, value) {
        saved.set(id, {value, expires: Date.now() + lifetime});
    }

    function schedule() {
        if (adjacent.length) timer = setTimeout(warm, prefetchDelay);
    }

    function warm() {
        timer = undefined;
        if (globalThis.document?.hidden || !available()) return;
        if (foregroundReads || activePrefetch || directoryTurn) {
            schedule();
            return;
        }
        const target = adjacent.shift();
        const id = key(target);
        if (get(id) !== undefined) {
            schedule();
            return;
        }
        const controller = new AbortController();
        const pending = {id, controller};
        prefetch = activePrefetch = pending;
        pending.result = (async () => {
            try {
                const value = await load(target, controller.signal, true);
                if (!controller.signal.aborted && available() && retained.has(id) &&
                        value !== undefined && identity(value) === generation) {
                    store(id, value);
                    return value;
                }
            } catch {
                // A foreground navigation can retry a failed speculative request.
            } finally {
                prefetch = activePrefetch = undefined;
                if (!timer) schedule();
            }
        })();
    }

    function pause() {
        clearTimeout(timer);
        timer = undefined;
        adjacent = [];
    }

    return {
        pause,
        clear() {
            pause();
            prefetch?.controller.abort();
            retained.clear();
            saved.clear();
        },
        /** Use a wider cached response if it covers the requested page. */
        async read(target, signal, alternative) {
            pause();
            signal.throwIfAborted();
            const id = key(target);
            const existing = get(id);
            if (existing !== undefined) return existing;
            const alternateId = alternative ? key(alternative.target) : id;
            const expanded = alternateId === id ? undefined : get(alternateId);
            if (expanded !== undefined) return alternative.select(expanded);
            foregroundReads++;
            try {
                const pending = prefetch;
                if (pending && (pending.id === id || pending.id === alternateId)) {
                    const value = await pending.result;
                    signal.throwIfAborted();
                    if (value !== undefined) return pending.id === id ? value : alternative.select(value);
                }
                if (alternative) pending?.controller.abort();
                return await load(target, signal, false);
            } finally {
                foregroundReads--;
            }
        },
        show(target, value, neighbors, keep = []) {
            pause();
            const id = key(target);
            const revision = identity(value);
            if (generation !== revision) saved.clear();
            generation = revision;
            retained = new Set([id, ...neighbors.map(key), ...keep.map(key)]);
            for (const known of saved.keys()) if (!retained.has(known)) saved.delete(known);
            if (get(id) !== value) store(id, value);
            adjacent = neighbors;
            schedule();
        },
    };
}

/** Match native table navigation with explicit or default paging fields. */
export function fragmentPageKey(url) {
    const normalized = new URL(url);
    normalized.hash = "";
    const language = normalized.searchParams.get("lang") || document.documentElement.lang;
    if (language) normalized.searchParams.set("lang", language.toLowerCase().replace(/^zh-hant-(tw|hk)$/, "zh-$1"));
    if (!normalized.searchParams.has("page")) normalized.searchParams.set("page", "1");
    if (normalized.searchParams.get("size") === "10") normalized.searchParams.delete("size");
    normalized.searchParams.sort();
    return normalized.href;
}

/** Use the server's previous and next links to retain the full page selection. */
export function fragmentPageWindow(pager, url, number) {
    const neighbors = [...(pager?.querySelectorAll('a[rel="next"], a[rel="prev"]') || [])]
        .map(link => fragmentURL(link.getAttribute("href"), url.pathname)).filter(Boolean);
    const current = new URL(neighbors[0] || url);
    current.searchParams.set("page", number);
    return {current, neighbors};
}

/** Copy rendered controls so the component enhancer can bind their listeners. */
export function copyPageFragment(element) {
    const copy = document.importNode(element, true);
    for (const form of copy.querySelectorAll(".page-size[data-auto-submit]"))
        form.removeAttribute("data-auto-submit");
    return copy;
}

/** Check whether the browser can enhance ordinary GET navigation. */
export function canLoadPageFragments() {
    return typeof fetch === "function"
        && typeof DOMParser === "function"
        && typeof AbortController === "function";
}

/** Resolve a URL for the specified same-origin route, or return null. */
export function fragmentURL(value, pathname) {
    try {
        const url = new URL(value, location.href);
        return url.origin === location.origin && url.pathname === pathname ? url : null;
    } catch {
        return null;
    }
}

/**
 * Fetch successful HTML from a route accepted by fragmentURL.
 * @param {URL} url Requested page, with any form fields in its query.
 * @param {AbortSignal} signal Cancellation for this navigation.
 * @param {boolean} speculative Whether the read is a background page warmup.
 * @returns {Promise<Document>} Parsed page for the caller's content selection.
 * @throws {Error} The request failed or returned an unexpected representation.
 */
export async function loadFragmentPage(url, signal, speculative = false) {
    const response = await fetch(url, {
        signal: speculative ? AbortSignal.any([signal, AbortSignal.timeout(4000)]) : signal,
        credentials: "same-origin",
        redirect: "error",
        priority: speculative ? "low" : "auto",
        headers: { Accept: "text/html" },
    });
    const type = response.headers.get("Content-Type")?.split(";", 1)[0].trim().toLowerCase();
    if (
        !response.ok || type !== "text/html"
        || (response.url && !fragmentURL(response.url, url.pathname))
    ) {
        throw new Error("Invalid page fragment response");
    }
    return new DOMParser().parseFromString(await response.text(), "text/html");
}

/** Update each language link with the returned page's selection. */
export function updateLanguageLinks(page) {
    const selector = ".language-switcher a[lang]";
    const destinations = new Map(
        Array.from(page.querySelectorAll(selector), link => [
            link.lang, link.getAttribute("href"),
        ]),
    );
    for (const link of document.querySelectorAll(selector)) {
        const href = destinations.get(link.lang);
        if (href !== undefined) link.setAttribute("href", href);
    }
}

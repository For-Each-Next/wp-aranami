/** Read native pages for in-place browser updates. */

const prefetchDelay = 100;
const siblingItems = 200;
let foregroundReads = 0;
let activePrefetch;
let directoryTurn;
const pendingTables = new Set();
const pageScrollSpace = new WeakMap();

/** Give every table its first turn before one table fills its entire window. */
function warmNextTable() {
    for (const warm of pendingTables) {
        if (foregroundReads || activePrefetch || directoryTurn) return;
        pendingTables.delete(warm);
        warm();
    }
}

/** List the server pages covering the visible range and 200 items on either side, nearest first. */
export function siblingPageNumbers(page, size, total, batchSize = size) {
    const start = (page - 1) * size;
    const end = Math.min(total, start + size);
    const first = Math.floor(Math.max(0, start - siblingItems) / batchSize) + 1;
    const last = Math.ceil(Math.min(total, end + siblingItems) / batchSize);
    const current = Math.floor(start / batchSize) + 1;
    const numbers = size !== batchSize && total > size ? [current] : [];
    for (let distance = 1; current + distance <= last || current - distance >= first; distance++) {
        if (current + distance <= last) numbers.push(current + distance);
        if (current - distance >= first) numbers.push(current - distance);
    }
    return numbers;
}

/** Avoid making the first click wait for a 100-row response on a long list. */
export function tablePageWindow(page, size, total, batchSize, initial) {
    const nearby = siblingPageNumbers(page, size, total).slice(0, 2)
        .map(number => ({page: number, size}));
    if (initial && page === 1 && total > 2 * size) return {neighbors: nearby, keep: []};
    const neighbors = siblingPageNumbers(page, size, total, batchSize)
        .map(number => ({page: number, size: batchSize}));
    return {neighbors, keep: nearby};
}

/** Keep a visible pager in place as the table changes height. */
export function applyPageAtCurrentScroll(pager, apply, replacement = pager) {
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
    const footer = pager.closest(".ui-table__footer");
    pageScrollSpace.get(scroll)?.();
    apply();
    const next = footer && replacement?.isConnected && replacement.getBoundingClientRect();
    const target = next?.width ? Math.max(0, scroll.scrollTop + next.top - bounds.top) : top;
    const end = scroll.scrollHeight - scroll.clientHeight;
    if (target <= end) {
        if (scroll.scrollTop !== target) scroll.scrollTop = target;
        return;
    }

    const spacer = document.createElement("div");
    spacer.className = "table-pager-spacer";
    spacer.setAttribute("aria-hidden", "true");
    const growth = Math.max(0, height - scroll.clientHeight);
    spacer.style.blockSize = `${target - end + growth}px`;
    (dialogBody || document.body).append(spacer);
    scroll.scrollTop = target;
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
        if (directoryTurn === settled) {
            directoryTurn = undefined;
            warmNextTable();
        }
    });
    return request;
}

function fetchPage(url, signal, speculative, {accept = "text/html", waitForReader = false, cache = "default"} = {}) {
    const headers = {Accept: accept};
    if (waitForReader && !speculative) headers.Prefer = "wait=3";
    return fetch(url, {
        credentials: "same-origin", redirect: "error", signal, cache,
        priority: speculative ? "low" : "auto",
        headers,
    });
}

function waitForDirectory(milliseconds, signal) {
    return new Promise((resolve, reject) => {
        signal.throwIfAborted();
        const timer = setTimeout(() => {
            signal.removeEventListener("abort", cancel);
            resolve();
        }, milliseconds);
        function cancel() {
            clearTimeout(timer);
            reject(signal.reason);
        }
        signal.addEventListener("abort", cancel, {once: true});
    });
}

/** Let a foreground read retry a busy directory within its request deadline. */
export function fetchQualityDirectory(url, signal, speculative, accept, waitForReader = false, cache = "default") {
    return runQualityDirectoryRequest(async () => {
        const request = pageReadSignal(signal);
        let delay = 125;
        while (true) {
            const response = await fetchPage(url, request, speculative, {accept, waitForReader, cache});
            if (speculative || response.status !== 429) return response;
            await response.body?.cancel();
            await waitForDirectory(delay, request);
            delay = Math.min(delay * 2, 1000);
        }
    }, signal);
}

/**
 * Retain a displayed result and nearby pages in browser memory.
 * The loader returns validated, reusable data. Callers copy any DOM they mount.
 * Use finishPrefetch when canceling the browser cannot release the server slot.
 */
export function createAdjacentPageCache(load, {
    key = target => target,
    identity = () => undefined,
    lifetime = Infinity,
    available = () => true,
    finishPrefetch = false,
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

    function schedule(delay = prefetchDelay) {
        if (adjacent.length) timer = setTimeout(enqueue, delay);
    }

    function enqueue() {
        timer = undefined;
        pendingTables.add(warm);
        warmNextTable();
    }

    function warm() {
        if (globalThis.document?.hidden) {
            document.addEventListener("visibilitychange", enqueue, {once: true});
            return;
        }
        if (!available()) return;
        const target = adjacent.shift();
        const id = key(target);
        if (get(id) !== undefined) {
            schedule();
            return;
        }
        const controller = new AbortController();
        const pending = {id, controller, finishPrefetch};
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
                if (controller.signal.aborted && retained.has(id) && available() && !adjacent.some(item => key(item) === id))
                    adjacent.unshift(target);
                if (timer === undefined && !pendingTables.has(warm)) schedule();
                warmNextTable();
            }
        })();
    }

    function pause() {
        pendingTables.delete(warm);
        globalThis.document?.removeEventListener?.("visibilitychange", enqueue);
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
                if (activePrefetch && !activePrefetch.finishPrefetch) activePrefetch.controller.abort();
                return await load(target, signal, false);
            } finally {
                foregroundReads--;
                warmNextTable();
            }
        },
        show(target, value, neighbors, keep = []) {
            pause();
            const initial = !retained.size;
            const id = key(target);
            const revision = identity(value);
            if (generation !== revision) saved.clear();
            generation = revision;
            retained = new Set([id, ...neighbors.map(key), ...keep.map(key)]);
            for (const known of saved.keys()) if (!retained.has(known)) saved.delete(known);
            if (get(id) !== value) store(id, value);
            adjacent = neighbors.filter(target => get(key(target)) === undefined);
            schedule(initial ? 0 : prefetchDelay);
        },
    };
}

/** Match native table navigation with explicit or default paging fields. */
export function fragmentPageKey(url) {
    const normalized = new URL(url);
    normalized.hash = "";
    normalized.searchParams.delete("render");
    const language = normalized.searchParams.get("lang") || document.documentElement.lang;
    if (language) normalized.searchParams.set("lang", language.toLowerCase().replace(/^zh-hant-(tw|hk)$/, "zh-$1"));
    if (!normalized.searchParams.has("page")) normalized.searchParams.set("page", "1");
    if (normalized.searchParams.get("size") === "10") normalized.searchParams.delete("size");
    normalized.searchParams.sort();
    return normalized.href;
}

/** Encode one selection and its controls on the same-origin directory route. */
export function qualityPageURL(path, options) {
    const url = new URL(path, location.href);
    if (url.origin !== location.origin) throw new Error("Invalid article directory URL");
    const encoded = btoa(String.fromCharCode(...new TextEncoder().encode(JSON.stringify(options))))
        .replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
    url.searchParams.set("q", encoded);
    return url;
}

/** Decode the server's own directory link while preserving the order of its selection fields. */
function directoryControls(url) {
    const bytes = atob(url.searchParams.get("q").replaceAll("-", "+").replaceAll("_", "/"));
    return JSON.parse(new TextDecoder().decode(Uint8Array.from(bytes, c => c.charCodeAt(0))));
}

/** Accept the requested fragment or a foreground read clamped to its last page. */
export function matchesFragmentPage(pager, url, page, speculative) {
    const directory = pager.closest("[data-standalone-authors]");
    const requested = Number((directory ? directoryControls(url).page : url.searchParams.get("page")) || 1);
    const actual = Number(page);
    if (actual === requested) return true;
    const pages = directory
        ? Math.max(1, Math.ceil(Number(directory.dataset.total) / Number(directory.dataset.size)))
        : Number(pager.querySelector("input[type=number]")?.max || pager.dataset.pages);
    return !speculative && actual === pages && actual < requested;
}

/** Build sibling URLs from the native controls, including encoded directory selections. */
export function fragmentPageWindow(pager, url, number) {
    function nearby(size, total) {
        const pages = siblingPageNumbers(Number(number), size, total);
        return Number(number) === 1 ? pages.slice(0, 2) : pages;
    }
    const directory = pager?.closest("[data-standalone-authors]");
    if (directory) {
        const link = pager.querySelector("a[href]");
        if (!link) return {current: url, neighbors: []};
        const base = fragmentURL(link.getAttribute("href"), url.pathname);
        const controls = directoryControls(base);
        const target = page => qualityPageURL(base, {...controls, page});
        return {
            current: target(Number(number)),
            neighbors: nearby(Number(directory.dataset.size), Number(directory.dataset.total)).map(target),
        };
    }
    const link = pager?.querySelector('a[rel="next"], a[rel="prev"]');
    const current = new URL(link ? fragmentURL(link.getAttribute("href"), url.pathname) || url : url);
    current.searchParams.set("page", number);
    if (!current.searchParams.has("lang") && url.searchParams.has("lang"))
        current.searchParams.set("lang", url.searchParams.get("lang"));
    const size = Number(pager?.querySelector("select")?.value);
    const pages = Number(pager?.querySelector("input[type=number]")?.max || pager?.dataset.pages);
    const neighbors = link && size > 0 && pages > 0
        ? nearby(size, pages * size).map(page => {
            const target = new URL(current);
            target.searchParams.set("page", page);
            return target;
        }) : [];
    return {current, neighbors};
}

/** Announce a failed jump in the current pager and restore its committed controls. */
export function showPageFailure(pager) {
    if (!pager) return;
    const input = pager.querySelector("input[type=number]");
    if (input) input.value = input.defaultValue;
    const size = pager.querySelector("select");
    if (size) size.value = pager.dataset.size || size.querySelector("[selected]")?.value || size.options[0].value;
    const status = pager.querySelector(".ui-table-pager__range") || pager.querySelector(".ui-table-pager__center");
    if (status) {
        status.setAttribute("role", "status");
        status.textContent = pager.dataset.failed;
    }
}

/** Mark the pending result and draw the same progress indicator as the article pager. */
export function showPageProgress(region, control) {
    region.setAttribute("aria-busy", "true");
    control?.setAttribute("data-quality-page-loading", "");
    return () => {
        control?.removeAttribute("data-quality-page-loading");
        region.removeAttribute("aria-busy");
    };
}

/** Copy rendered controls so the component enhancer can bind their listeners. */
export function copyPageFragment(element) {
    const copy = document.importNode(element, true);
    for (const form of copy.querySelectorAll(".page-size[data-auto-submit]"))
        form.removeAttribute("data-auto-submit");
    // A cloned open dialog loses its modal state. Restore it from the URL.
    for (const dialog of copy.querySelectorAll("dialog.consistency-detail[open]"))
        dialog.removeAttribute("open");
    return copy;
}

/** Check whether the browser can enhance ordinary GET navigation. */
export function canLoadPageFragments() {
    return typeof fetch === "function"
        && typeof DOMParser === "function"
        && typeof AbortController === "function";
}

/** Bound a page request while allowing navigation to cancel it sooner. */
export function pageReadSignal(signal) {
    const deadline = AbortSignal.timeout(15000);
    return signal ? AbortSignal.any([signal, deadline]) : deadline;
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
 * @param {boolean} directory Whether the page shares the server directory slot.
 * @returns {Promise<Document>} Parsed page for the caller's content selection.
 * @throws {Error} The request failed or returned an unexpected representation.
 */
export async function loadFragmentPage(url, signal, speculative = false, directory = false) {
    const native = new URL(url);
    if (native.searchParams.get("render") === "vue") native.searchParams.delete("render");
    const response = directory ? await fetchQualityDirectory(native, signal, speculative)
        : await fetchPage(native, speculative ? pageReadSignal(signal) : signal, speculative);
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

/** Page report history, maintenance worklists and standalone contributor lists in place. */
import {
    applyPageAtCurrentScroll, canLoadPageFragments, copyPageFragment, createAdjacentPageCache, fragmentPageKey,
    fragmentPageWindow, fragmentURL, loadFragmentPage, showPageFailure, updateLanguageLinks,
} from "./page_fragments.js";

/** Capture the requested region and its matched language controls. */
function historyFragment(source, replacement) {
    const languageLinks = document.createDocumentFragment();
    const switcher = source.querySelector(".language-switcher");
    if (switcher) languageLinks.append(copyPageFragment(switcher));
    return {replacement: copyPageFragment(replacement), languageLinks};
}

function initializeRegion(selector, path, stateSelector) {
    const root = document.querySelector(selector);
    const state = region => stateSelector ? region?.querySelector(stateSelector) : region;
    const host = state(root);
    if (!root || !host || root.hasAttribute("data-history-enhanced")) return;
    root.setAttribute("data-history-enhanced", "");
    const returnTarget = document.getElementById(location.hash.slice(1));
    if (returnTarget?.matches("a.status-link")) returnTarget.focus({preventScroll: true});
    let requestNumber = 0;
    let controller;
    let displayedURL = new URL(location.href);
    const pages = createAdjacentPageCache(async (url, signal, speculative) => {
        const page = await loadFragmentPage(url, signal, speculative);
        const replacement = page.querySelector(selector);
        const next = state(replacement);
        if (page.documentElement.lang !== document.documentElement.lang ||
                !next?.querySelector(".ui-table-pager") ||
                !next.querySelector(selector === "[data-worklist-page]" ? ".consistency-section" : "table") ||
                !Number.isSafeInteger(Number(next.dataset.page)) || Number(next.dataset.page) < 1 ||
                !Number.isSafeInteger(Number(next.dataset.total)) || Number(next.dataset.total) < 0 ||
                replacement.querySelector("script, iframe, object, embed")) {
            throw new Error("Invalid report history response");
        }
        const saved = historyFragment(page, replacement);
        if (!speculative || fragmentPageKey(pageWindow(saved, url).current) === fragmentPageKey(url)) return saved;
    }, {
        key: fragmentPageKey,
        identity: page => state(page.replacement).dataset.total,
        lifetime: 30000,
        available: () => root.isConnected,
    });

    function pageWindow(saved, url) {
        const nav = saved.replacement.querySelector(".ui-table-pager");
        return fragmentPageWindow(nav, url, state(saved.replacement).dataset.page);
    }
    function remember(url, saved) {
        const {current, neighbors} = pageWindow(saved, url);
        pages.show(current, saved, neighbors);
    }

    remember(fragmentURL(displayedURL, path) || new URL(path, displayedURL), historyFragment(document, root));

    async function navigate(url, push) {
        const request = ++requestNumber;
        controller?.abort();
        controller = new AbortController();
        const signal = controller.signal;
        const initialFocus = document.activeElement;
        const label = initialFocus?.getAttribute("aria-label");
        root.setAttribute("aria-busy", "true");
        try {
            const page = await pages.read(url, signal);
            if (request !== requestNumber) return;
            const replacement = page.replacement.cloneNode(true);
            const focus =
                document.activeElement === initialFocus &&
                (root.contains(initialFocus) ||
                    (!push && initialFocus === document.body));
            const scrollLeft =
                root.querySelector(".ui-table__table-wrapper")?.scrollLeft ??
                0;
            applyPageAtCurrentScroll(root.querySelector(".ui-table-pager"), () => {
                Object.assign(root.dataset, replacement.dataset);
                root.replaceChildren(...replacement.childNodes);
            });
            window.aranamiComponents?.enhance(root);
            if (root.querySelector("pre[data-wikitext]"))
                void import("./wikitext.js").then(({initializeWikitext}) => initializeWikitext(root)).catch(() => {});
            const scroll = root.querySelector(".ui-table__table-wrapper");
            if (scroll) scroll.scrollLeft = scrollLeft;
            if (push && url.href !== location.href) history.pushState(null, "", url);
            displayedURL = url;
            updateLanguageLinks(page.languageLinks);
            if (focus) {
                const button = label
                    ? [...root.querySelectorAll("a[href], button, input[name=page]")].find(
                          (candidate) =>
                              candidate.getAttribute("aria-label") === label &&
                              !candidate.disabled,
                      )
                    : initialFocus?.matches("select") ? root.querySelector(".page-size select") : null;
                (button ?? root).focus({ preventScroll: true });
            }
            remember(url, page);
        } catch {
            if (request === requestNumber && !signal.aborted) {
                showPageFailure(root.querySelector(".ui-table-pager"));
                if (!push) history.replaceState(null, "", displayedURL);
            }
        } finally {
            if (request === requestNumber) root.removeAttribute("aria-busy");
        }
    }
    root.addEventListener("click", (event) => {
        if (
            event.defaultPrevented ||
            event.button !== 0 ||
            event.metaKey ||
            event.ctrlKey ||
            event.shiftKey ||
            event.altKey ||
            !(event.target instanceof Element)
        )
            return;
        const link = event.target.closest(".ui-table-pager a[href]");
        if (
            !link ||
            link.hasAttribute("download") ||
            (link.target && link.target !== "_self")
        )
            return;
        const url = fragmentURL(link.href, path);
        if (!url) return;
        if (root.hasAttribute("data-worklist-page") && !url.searchParams.has("lang"))
            url.searchParams.set("lang", document.documentElement.lang.toLowerCase());
        event.preventDefault();
        void navigate(url, true);
    });
    root.addEventListener("submit", event => {
        const form = event.target;
        if (!form.matches(".ui-table-pager form")) return;
        const url = fragmentURL(form.action, path);
        if (!url) return;
        event.preventDefault();
        url.search = new URLSearchParams(new FormData(form)).toString();
        if (root.hasAttribute("data-worklist-page") && !url.searchParams.has("lang"))
            url.searchParams.set("lang", document.documentElement.lang.toLowerCase());
        void navigate(url, true);
    });
    window.addEventListener("popstate", () => {
        if (
            location.pathname === displayedURL.pathname &&
            location.search === displayedURL.search
        ) {
            ++requestNumber;
            controller?.abort();
            root.removeAttribute("aria-busy");
            return;
        }
        const url = fragmentURL(location.href, path);
        if (url) void navigate(url, false);
    });
    window.addEventListener("pagehide", () => {
        controller?.abort();
        pages.clear();
    });
}
function initializeHistory() {
    if (!canLoadPageFragments()) return;
    initializeRegion("#report-history", "/monitor/", "[data-execution-history]");
    initializeRegion("[data-worklist-page]", "/checks/");
    initializeRegion("[data-standalone-authors]", location.pathname);
}
export { initializeHistory };

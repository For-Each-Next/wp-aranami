/** Update report history, log filters, worklists and standalone contributor lists in place. */
import {
    applyPageAtCurrentScroll, canLoadPageFragments, copyPageFragment, createAdjacentPageCache, fragmentPageKey,
    fragmentPageWindow, fragmentURL, loadFragmentPage, matchesFragmentPage, showPageFailure, showPageProgress, updateLanguageLinks,
} from "./page_fragments.js";

/** Capture the requested region and its matched language controls. */
function historyFragment(source, replacement) {
    const languageLinks = document.createDocumentFragment();
    const switcher = source.querySelector(".language-switcher");
    if (switcher) languageLinks.append(copyPageFragment(switcher));
    return {replacement: copyPageFragment(replacement), languageLinks};
}

const pagerSelector = ".ui-table-pager";
const filterLink = "a[data-table-filter-link][href]";

function initializeRegion(selector, path, {stateSelector, filterSelector} = {}) {
    const root = document.querySelector(selector);
    const state = region => stateSelector ? region?.querySelector(stateSelector) : region;
    const host = state(root);
    if (!root || !host || root.hasAttribute("data-history-enhanced")) return;
    root.setAttribute("data-history-enhanced", "");
    const returnTarget = document.getElementById(location.hash.slice(1));
    if (returnTarget?.matches("a.status-link")) returnTarget.focus({preventScroll: true});
    const worklist = host.hasAttribute("data-worklist-page");
    const directory = host.hasAttribute("data-standalone-authors");
    const paginated = Boolean(host.querySelector(pagerSelector));
    let requestNumber = 0;
    let controller;
    let finishLoading;
    let displayedURL = new URL(location.href);
    const pages = createAdjacentPageCache(async (url, signal, speculative) => {
        const page = await loadFragmentPage(url, signal, speculative, directory);
        const replacement = page.querySelector(selector);
        const next = state(replacement);
        if (page.documentElement.lang !== document.documentElement.lang || !next ||
                (paginated && (!next.querySelector(pagerSelector) ||
                    !next.querySelector(worklist ? ".consistency-section" : "table") ||
                    !Number.isSafeInteger(Number(next.dataset.page)) || Number(next.dataset.page) < 1 ||
                    !Number.isSafeInteger(Number(next.dataset.total)) || Number(next.dataset.total) < 0)) ||
                (filterSelector && !replacement.querySelector(filterSelector)) ||
                replacement.querySelector("script, iframe, object, embed")) {
            throw new Error("Invalid report history response");
        }
        if (paginated && !matchesFragmentPage(next.querySelector(pagerSelector), url, next.dataset.page, speculative)) {
            if (speculative) return;
            throw new Error("Report history returned the wrong page");
        }
        return historyFragment(page, replacement);
    }, {
        key: fragmentPageKey,
        identity: page => state(page.replacement).dataset.total,
        lifetime: 30000,
        available: () => root.isConnected,
        finishPrefetch: directory,
    });

    function pageWindow(saved, url) {
        if (!paginated) return {current: url, neighbors: []};
        return fragmentPageWindow(saved.replacement.querySelector(pagerSelector), url, state(saved.replacement).dataset.page);
    }
    function remember(url, saved) {
        const {current, neighbors} = pageWindow(saved, url);
        pages.show(current, saved, neighbors);
    }

    remember(fragmentURL(displayedURL, path) || new URL(path, displayedURL), historyFragment(document, root));

    function filterQuery(url) {
        const query = new URLSearchParams(url.search);
        for (const field of ["page", "limit", "lang", "render"]) query.delete(field);
        query.sort();
        return query.toString();
    }

    async function navigate(url, push, control, filterAction = false) {
        if (displayedURL.searchParams.get("render") === "vue") url.searchParams.set("render", "vue");
        const request = ++requestNumber;
        controller?.abort();
        controller = new AbortController();
        const signal = controller.signal;
        const initialFocus = document.activeElement;
        const label = initialFocus?.getAttribute("aria-label");
        const filtering = filterSelector && (filterAction || filterQuery(url) !== filterQuery(displayedURL));
        const form = filterSelector && root.querySelector(filterSelector);
        const submit = form && form.querySelector("button[type=submit]");
        const pager = root.querySelector(pagerSelector);
        const error = form && form.querySelector("[data-table-filter-error]");
        if (error) error.textContent = "";
        finishLoading?.();
        finishLoading = showPageProgress(root, filtering ? submit : control || pager?.querySelector(".ui-table-pager__center"));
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
            applyPageAtCurrentScroll(filtering ? submit : pager, () => {
                Object.assign(root.dataset, replacement.dataset);
                if (worklist && !filtering) {
                    for (const input of form.querySelectorAll("input[type=hidden]")) input.remove();
                    form.append(...replacement.querySelector(filterSelector).querySelectorAll("input[type=hidden]"));
                    state(root).replaceWith(state(replacement));
                } else root.replaceChildren(...replacement.childNodes);
            }, replacement.querySelector(pagerSelector));
            window.aranamiComponents?.enhance(root);
            if (root.querySelector("pre[data-wikitext]"))
                void import("./wikitext.js").then(({initializeWikitext}) => initializeWikitext(root)).catch(() => {});
            const scroll = root.querySelector(".ui-table__table-wrapper");
            if (scroll) scroll.scrollLeft = scrollLeft;
            if (push && url.href !== location.href) history.pushState(null, "", url);
            displayedURL = url;
            updateLanguageLinks(page.languageLinks);
            if (focus) {
                const searchControl = filtering ? root.querySelector(filterSelector) : null;
                const button = (initialFocus.id && root.querySelector(`#${CSS.escape(initialFocus.id)}`)) || (label
                    ? [...root.querySelectorAll("a[href], button, input[name=page]")].find(
                          (candidate) =>
                              candidate.getAttribute("aria-label") === label &&
                              !candidate.disabled,
                      )
                    : initialFocus?.matches("select") ? root.querySelector(".page-size select") : null);
                (button || searchControl?.querySelector("button[type=submit]") || root).focus({ preventScroll: true });
            }
            remember(url, page);
        } catch {
            if (request === requestNumber && !signal.aborted) {
                if (filtering && error) error.textContent = error.dataset.failed;
                else showPageFailure(pager);
                if (!push) history.replaceState(null, "", displayedURL);
            }
        } finally {
            if (request === requestNumber) {
                finishLoading();
                finishLoading = undefined;
            }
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
        const link = event.target.closest(`${pagerSelector} a[href], ${filterLink}`);
        if (
            !link ||
            link.hasAttribute("download") ||
            (link.target && link.target !== "_self")
        )
            return;
        const url = fragmentURL(link.href, path);
        if (!url) return;
        if (worklist && !url.searchParams.has("lang"))
            url.searchParams.set("lang", document.documentElement.lang.toLowerCase());
        event.preventDefault();
        void navigate(url, true, link, link.matches(filterLink));
    });
    root.addEventListener("submit", event => {
        const form = event.target;
        const filtering = filterSelector && form.matches(filterSelector);
        if (event.defaultPrevented || (!filtering && !form.matches(`${pagerSelector} form`))) return;
        const url = fragmentURL(form.action, path);
        if (!url) return;
        event.preventDefault();
        url.search = new URLSearchParams(new FormData(form)).toString();
        if (worklist && !url.searchParams.has("lang"))
            url.searchParams.set("lang", document.documentElement.lang.toLowerCase());
        void navigate(url, true, null, filtering);
    });
    window.addEventListener("popstate", () => {
        if (
            location.pathname === displayedURL.pathname &&
            location.search === displayedURL.search
        ) {
            ++requestNumber;
            controller?.abort();
            finishLoading?.();
            finishLoading = undefined;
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
    initializeRegion("#report-history", "/monitor/", {stateSelector: "[data-execution-history]"});
    initializeRegion("#maintenance-browser", "/checks/", {stateSelector: "[data-worklist-page]", filterSelector: ".maintenance-search"});
    initializeRegion("#log-browser", "/logs/", {filterSelector: ".log-filters"});
    initializeRegion("[data-standalone-authors]", location.pathname);
}
export { initializeHistory };

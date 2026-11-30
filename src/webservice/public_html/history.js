/** Update report history while preserving native navigation and focus. */
import {
    applyPageAtCurrentScroll, canLoadPageFragments, copyPageFragment, createAdjacentPageCache, fragmentPageKey,
    fragmentPageWindow, fragmentURL, loadFragmentPage, updateLanguageLinks,
} from "./page_fragments.js";

const historyPath = "/monitor/";

/** Capture only the execution history and language controls from a page. */
function historyFragment(source, replacement) {
    const languageLinks = document.createDocumentFragment();
    const switcher = source.querySelector(".language-switcher");
    if (switcher) languageLinks.append(copyPageFragment(switcher));
    return {replacement: copyPageFragment(replacement), languageLinks};
}

function initializeHistory() {
    if (!canLoadPageFragments()) return;
    const root = document.querySelector("#report-history");
    const host = root?.querySelector("[data-execution-history]");
    if (!root || !host || root.hasAttribute("data-history-enhanced")) return;
    root.setAttribute("data-history-enhanced", "");
    const returnTarget = document.getElementById(location.hash.slice(1));
    if (returnTarget?.matches("a.status-link")) returnTarget.focus({preventScroll: true});
    let requestNumber = 0;
    let controller;
    let displayedURL = new URL(location.href);
    const pages = createAdjacentPageCache(async (url, signal, speculative) => {
        const page = await loadFragmentPage(url, signal, speculative);
        const replacement = page.querySelector("#report-history");
        const next = replacement?.querySelector("[data-execution-history]");
        if (!next?.querySelector("table") ||
                !Number.isSafeInteger(Number(next.dataset.page)) || Number(next.dataset.page) < 1 ||
                !Number.isSafeInteger(Number(next.dataset.total)) || Number(next.dataset.total) < 0 ||
                replacement.querySelector("script, iframe, object, embed")) {
            throw new Error("Invalid report history response");
        }
        if (!speculative || next.dataset.page === url.searchParams.get("page"))
            return historyFragment(page, replacement);
    }, {
        key: fragmentPageKey,
        identity: page => page.replacement.querySelector("[data-execution-history]").dataset.total,
        lifetime: 30000,
        available: () => root.isConnected,
    });

    function remember(url, saved) {
        const nav = saved.replacement.querySelector(".history-pagination");
        const number = saved.replacement.querySelector("[data-execution-history]").dataset.page;
        const {current, neighbors} = fragmentPageWindow(nav, url, number);
        pages.show(current, saved, neighbors);
    }

    remember(fragmentURL(displayedURL, historyPath) || new URL(historyPath, displayedURL), historyFragment(document, root));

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
            applyPageAtCurrentScroll(root.querySelector(".history-pagination"), () =>
                root.replaceChildren(...replacement.childNodes));
            window.aranamiComponents?.enhance(root);
            const scroll = root.querySelector(".ui-table__table-wrapper");
            if (scroll) scroll.scrollLeft = scrollLeft;
            if (push) history.pushState(null, "", url);
            displayedURL = url;
            updateLanguageLinks(page.languageLinks);
            if (focus) {
                const button = label
                    ? [...root.querySelectorAll("a[href], button, input[name=page]")].find(
                          (candidate) =>
                              candidate.getAttribute("aria-label") === label &&
                              !candidate.disabled,
                      )
                    : void 0;
                (button ?? root).focus({ preventScroll: true });
            }
            remember(url, page);
        } catch {
            if (request === requestNumber && !signal.aborted)
                location.assign(url.href);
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
        const link = event.target.closest(".history-pagination a[href]");
        if (
            !link ||
            link.hasAttribute("download") ||
            (link.target && link.target !== "_self")
        )
            return;
        const url = fragmentURL(link.href, historyPath);
        if (!url) return;
        event.preventDefault();
        void navigate(url, true);
    });
    root.addEventListener("submit", event => {
        const form = event.target;
        if (!form.matches(".history-pagination form")) return;
        const url = fragmentURL(form.action, historyPath);
        if (!url) return;
        event.preventDefault();
        url.search = new URLSearchParams(new FormData(form)).toString();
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
        const url = fragmentURL(location.href, historyPath);
        if (url) void navigate(url, false);
        else location.assign(location.href);
    });
}
export { initializeHistory };

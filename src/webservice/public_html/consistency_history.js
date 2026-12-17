/** Page saved homepage-history findings without downloading other worklists. */
import {
    canLoadPageFragments,
    copyPageFragment,
    createAdjacentPageCache,
    fragmentPageKey,
    fragmentPageWindow,
    fragmentURL,
    matchesFragmentPage,
    pageReadSignal,
    showPageFailure,
    showPageProgress,
    updateLanguageLinks,
} from "./page_fragments.js";

const checksPath = "/checks/";
const mediaType = "application/vnd.aranami.checks-history+html";
const sectionSelector = "[data-consistency-history]";
const pagerSelector = ".consistency-history-pagination";
const digest = /^[a-f0-9]{64}$/;
const retainedPages = 4;
const retainedMarkupLimit = 512 * 1024;

/** Match the same issue selection regardless of checkbox query ordering. */
function pageKey(url) {
    const selected = new URL(url);
    selected.searchParams.delete("render");
    const issues = selected.searchParams.getAll("issue");
    if (issues.length) {
        selected.searchParams.delete("issue");
        const checked = issues.filter(Boolean).sort();
        for (const issue of checked.length ? checked : [""]) {
            selected.searchParams.append("issue", issue);
        }
    }
    return fragmentPageKey(selected);
}

/** Keep the saved section and its matched language links off the live DOM. */
function savedSection(source, section, retain = true) {
    const languageLinks = document.createDocumentFragment();
    const switcher = source.querySelector(".language-switcher");
    if (switcher) languageLinks.append(copyPageFragment(switcher));
    return {
        section: copyPageFragment(section),
        languageLinks,
        tag: `W/"${section.dataset.validator}"`,
        retain,
    };
}

/** Validate one same-route response before it can replace the active page. */
async function loadSection(url, previous, signal, speculative) {
    const headers = {Accept: mediaType};
    if (previous) headers["If-None-Match"] = previous.tag;
    const response = await fetch(url, {
        signal: speculative ? pageReadSignal(signal) : signal,
        priority: speculative ? "low" : "auto",
        credentials: "same-origin",
        redirect: "error",
        headers,
    });
    const tag = response.headers.get("ETag");
    const language = response.headers.get("Content-Language");
    if (
        language !== document.documentElement.lang
        || (response.url && !fragmentURL(response.url, checksPath))
    ) {
        throw new Error("Unexpected checks response");
    }
    if (response.status === 304 && previous?.tag === tag) return previous;
    if (!response.ok || response.headers.get("Content-Type")?.split(";", 1)[0] !== mediaType) {
        throw new Error("Unavailable checks fragment");
    }
    const markup = await response.text();
    const html = new DOMParser().parseFromString(markup, "text/html");
    const container = html.querySelector("[data-consistency-fragment]");
    const section = container?.querySelector(sectionSelector);
    if (!section?.querySelector(pagerSelector) ||
            !section.querySelector("#consistency_history") ||
            !/^[1-9][0-9]*$/.test(section.dataset.page) ||
            !digest.test(section.dataset.generation) ||
            !digest.test(section.dataset.validator) ||
            tag !== `W/"${section.dataset.validator}"` ||
            container.querySelector("script, iframe, object, embed")) {
        throw new Error("Invalid checks fragment");
    }
    return savedSection(container, section, markup.length <= retainedMarkupLimit);
}

function initializeConsistencyHistory() {
    if (!canLoadPageFragments()) return;
    const root = document.querySelector(sectionSelector);
    if (!root || root.dataset.historyEnhanced !== undefined ||
            !digest.test(root.dataset.validator)) return;
    root.dataset.historyEnhanced = "";
    let displayed = new URL(location.href);
    let pending;
    let finishLoading;
    const visited = new Map();
    const pages = createAdjacentPageCache(async (url, signal, speculative) => {
        const saved = await loadSection(url, visited.get(pageKey(url)), signal, speculative);
        if (!matchesFragmentPage(saved.section.querySelector(pagerSelector), url, saved.section.dataset.page, speculative)) {
            if (speculative) return;
            throw new Error("Checks history returned the wrong page");
        }
        if (!speculative || saved.retain) return saved;
    }, {
        key: pageKey, identity: saved => saved.section.dataset.generation, lifetime: 30000,
        available: () => root.isConnected,
    });

    function remember(url, saved) {
        const {current, neighbors} = fragmentPageWindow(saved.section.querySelector(pagerSelector), url, saved.section.dataset.page);
        const key = pageKey(current);
        visited.delete(key);
        if (saved.retain) {
            visited.set(key, saved);
            if (visited.size > retainedPages) visited.delete(visited.keys().next().value);
        }
        pages.show(current, saved, neighbors);
    }
    remember(fragmentURL(displayed, checksPath) || new URL(checksPath, displayed),
        savedSection(document, root, root.outerHTML.length <= retainedMarkupLimit));

    async function navigate(url, push, control) {
        const key = pageKey(url);
        if (pending?.key === key) return;
        pending?.controller.abort();
        const controller = new AbortController();
        pending = {key, controller};
        const {signal} = controller;
        const focused = document.activeElement;
        const focusLabel = focused?.getAttribute("aria-label");
        const focusName = focused?.getAttribute("name");
        const pager = focused?.closest(pagerSelector);
        const previousTop = pager?.getBoundingClientRect().top;
        finishLoading?.();
        finishLoading = showPageProgress(root, control || root.querySelector(`${pagerSelector} .ui-table-pager__center`));
        try {
            const saved = await pages.read(url, signal);
            if (signal.aborted) return;
            const replacement = saved.section.cloneNode(true);
            const restoreFocus = document.activeElement === focused && root.contains(focused);
            if (root.dataset.generation !== replacement.dataset.generation) visited.clear();
            root.replaceChildren(...replacement.childNodes);
            root.dataset.page = replacement.dataset.page;
            root.dataset.generation = replacement.dataset.generation;
            root.dataset.validator = replacement.dataset.validator;
            window.aranamiComponents?.enhance(root);
            if (root.querySelector("pre[data-wikitext]")) {
                void import("./wikitext.js").then(({initializeWikitext}) => initializeWikitext(root)).catch(() => {});
            }
            updateLanguageLinks(saved.languageLinks);
            if (push && url.href !== location.href) history.pushState(null, "", url);
            displayed = url;
            if (restoreFocus) {
                const selector = pager ? pagerSelector : "[data-consistency-filters]";
                const control = [...root.querySelectorAll(`${selector} :is(a, button, select, input[type=number])`)]
                    .find(item => !item.disabled && (focusLabel
                        ? item.getAttribute("aria-label") === focusLabel
                        : focusName ? item.name === focusName : item.type === "submit"));
                (control || root).focus({preventScroll: true});
                if (push && pager) {
                    const top = root.querySelector(pagerSelector).getBoundingClientRect().top;
                    window.scrollBy(0, top - previousTop);
                }
            }
            remember(url, saved);
        } catch {
            if (!signal.aborted) {
                showPageFailure(root.querySelector(pagerSelector));
                if (!push) history.replaceState(null, "", displayed);
            }
        } finally {
            if (pending?.controller === controller) {
                pending = undefined;
                finishLoading();
                finishLoading = undefined;
            }
        }
    }

    root.addEventListener("click", event => {
        if (event.defaultPrevented || event.button !== 0 || event.metaKey ||
                event.ctrlKey || event.shiftKey || event.altKey) return;
        const link = event.target.closest(`${pagerSelector} a[href]`);
        const url = link && fragmentURL(link.href, checksPath);
        if (!url) return;
        event.preventDefault();
        void navigate(url, true, link);
    });
    root.addEventListener("submit", event => {
        const form = event.target;
        if (!form.matches(`[data-consistency-filters], ${pagerSelector} form`)) return;
        const url = fragmentURL(form.action, checksPath);
        if (!url) return;
        event.preventDefault();
        url.search = new URLSearchParams(new FormData(form)).toString();
        void navigate(url, true, event.submitter?.closest("[data-consistency-filters] button"));
    });
    window.addEventListener("popstate", () => {
        const url = fragmentURL(location.href, checksPath);
        if (!url) return;
        if (pageKey(displayed) === pageKey(url)) pending?.controller.abort();
        else void navigate(url, false);
    });
    window.addEventListener("pagehide", () => {
        pending?.controller.abort();
        pages.clear();
    });
}

initializeConsistencyHistory();

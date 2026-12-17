/** Open and paginate saved-file previews. */
import {
    applyPageAtCurrentScroll, canLoadPageFragments, copyPageFragment, createAdjacentPageCache, fragmentPageKey,
    fragmentPageWindow, fragmentURL, loadFragmentPage, matchesFragmentPage, showPageFailure, showPageProgress, updateLanguageLinks,
} from "./page_fragments.js";

const datasetPath = "/data/";

function datasetFragment(viewer, template) {
    const languageLinks = document.createDocumentFragment();
    const switcher = viewer.ownerDocument.querySelector(".language-switcher");
    if (switcher) languageLinks.append(copyPageFragment(switcher));
    return {viewer: copyPageFragment(viewer), template: template && copyPageFragment(template), languageLinks};
}

/** Validate the preview requested by the visible controls before retaining it. */
async function readDatasetFragment(url, signal, speculative) {
    const page = await loadFragmentPage(url, signal, speculative);
    const viewer = page.querySelector("#dataset-viewer");
    const template = page.querySelector("#dataset-dialog-template");
    const pager = viewer?.querySelector(".dataset-pagination");
    if (!pager || !viewer.querySelector(".dataset-preview-table .table-scroll") ||
            template?.content?.firstElementChild?.nodeName !== "DIALOG" ||
            viewer.dataset.file !== url.searchParams.get("file") ||
            !Number.isSafeInteger(Number(viewer.dataset.page)) || Number(viewer.dataset.page) < 1 ||
            viewer.querySelector("script, iframe, object, embed")) {
        throw new Error("Invalid saved-data response");
    }
    if (!matchesFragmentPage(pager, url, viewer.dataset.page, speculative)) {
        if (speculative) return;
        throw new Error("Saved data returned the wrong page");
    }
    return datasetFragment(viewer, template);
}

function rememberDataset(pages, url, fragment) {
    const {viewer} = fragment;
    const {current, neighbors} = fragmentPageWindow(
        viewer.querySelector(".dataset-pagination"), url, viewer.dataset.page,
    );
    pages.show(current, fragment, neighbors);
}

/** Replace the page while preserving both the viewport and table scroll. */
function replaceDatasetViewer(previous, viewer, scroll, control) {
    const table = ".dataset-preview-table .table-scroll";
    const top = scroll.scrollTop;
    const left = previous.querySelector(table).scrollLeft;
    const label = control.getAttribute("aria-label");
    const pager = ".dataset-pagination";
    applyPageAtCurrentScroll(previous.querySelector(pager), () => {
        previous.replaceWith(viewer);
        scroll.scrollTop = top;
    }, viewer.querySelector(pager));
    window.aranamiComponents?.enhance(viewer);
    const next = [...viewer.querySelectorAll("a[data-dataset-page]")].find(
        link => link.getAttribute("aria-label") === label,
    );
    const focus = next || viewer.querySelector(control.matches(".page-size")
        ? ".page-size select" : "input[name=page]");
    focus?.focus({preventScroll: true});
    viewer.querySelector(table).scrollLeft = left;
}
/** Load a selected preview and release its saved pages on dialog close. */
function initializeDatasets() {
    if (!canLoadPageFragments()) return;
    let dialog;
    let opener;
    let controller;
    let finishLoading;
    let requestNumber = 0;
    const cacheOptions = {
        key: fragmentPageKey,
        identity: page => page.viewer.querySelector('[aria-labelledby="dataset-metadata"] tbody')?.textContent,
        lifetime: 30000,
    };
    const standalonePages = createAdjacentPageCache(readDatasetFragment, cacheOptions);
    const dialogPages = createAdjacentPageCache(readDatasetFragment, {
        ...cacheOptions, available: () => Boolean(dialog?.open),
    });
    const initial = document.getElementById("dataset-viewer");
    let displayed = location.href;
    const template = document.getElementById("dataset-dialog-template");
    if (initial) {
        const url = fragmentURL(location.href, datasetPath) || new URL(datasetPath, location.href);
        rememberDataset(standalonePages, url, datasetFragment(initial, template));
    }

    /** Replace the selected page and warm its available neighbors. */
    async function load(url, control, opening, updateHistory = true) {
        const request = ++requestNumber;
        controller?.abort();
        controller = new AbortController();
        const signal = controller.signal;
        const standalone = !opening && control.closest("#dataset-viewer");
        const pages = standalone ? standalonePages : dialogPages;
        if (opening) dialogPages.clear();
        const pager = (standalone || dialog)?.querySelector(".dataset-pagination");
        finishLoading?.();
        finishLoading = showPageProgress(control, control.matches("a") ? control : pager?.querySelector(".ui-table-pager__center"));
        dialog?.setAttribute("aria-busy", "true");
        try {
            const page = await pages.read(url, signal);
            if (request !== requestNumber || (!opening && !standalone && !dialog?.open)) return;
            const viewer = page.viewer.cloneNode(true);
            if (standalone) {
                replaceDatasetViewer(standalone, viewer, document.scrollingElement, control);
                if (updateHistory && url.href !== location.href) history.pushState(null, "", url);
                displayed = url.href;
                updateLanguageLinks(page.languageLinks);
                rememberDataset(pages, url, page);
                return;
            }
            if (opening) {
                const previous = dialog;
                dialog = void 0;
                previous?.close();
                previous?.remove();
                dialog = page.template.content.firstElementChild.cloneNode(true);
                if (dialog?.nodeName !== "DIALOG")
                    throw new Error("Missing saved-data dialog");
                opener = control;
                const opened = dialog;
                dialog.addEventListener("close", () => {
                    if (dialog !== opened) return;
                    ++requestNumber;
                    controller?.abort();
                    finishLoading?.();
                    finishLoading = undefined;
                    dialogPages.clear();
                    controller = void 0;
                    const returnFocus = opener;
                    opener = void 0;
                    dialog = void 0;
                    opened.remove();
                    if (returnFocus?.isConnected) returnFocus.focus();
                });
                document.body.append(dialog);
            }
            if (!dialog) throw new Error("Missing saved-data dialog");
            const body = dialog.querySelector("[data-dataset-content]");
            if (!body) throw new Error("Missing saved-data content");
            const identities = /* @__PURE__ */ new Map();
            for (const element of [
                viewer,
                ...viewer.querySelectorAll("[id]"),
            ]) {
                identities.set(element.id, `dataset-dialog-${element.id}`);
                element.id = identities.get(element.id);
            }
            for (const element of viewer.querySelectorAll(
                "[aria-labelledby]",
            )) {
                const label = element.getAttribute("aria-labelledby");
                element.setAttribute(
                    "aria-labelledby",
                    identities.get(label) || label,
                );
            }
            if (opening) {
                body.replaceChildren(viewer);
                window.aranamiComponents?.enhance(body);
                dialog.showModal();
            } else {
                replaceDatasetViewer(body.firstElementChild, viewer,
                    dialog.querySelector(".ui-dialog__body"), control);
            }
            rememberDataset(pages, url, page);
        } catch {
            if (request === requestNumber && !signal.aborted) {
                if (opening) location.assign(url.href);
                else {
                    showPageFailure((standalone || dialog)?.querySelector(".dataset-pagination"));
                    if (standalone && !updateHistory) history.replaceState(null, "", displayed);
                }
            }
        } finally {
            if (request === requestNumber) {
                finishLoading?.();
                finishLoading = undefined;
                dialog?.removeAttribute("aria-busy");
                controller = void 0;
            }
        }
    }
    document.addEventListener("click", (event) => {
        const control = event.target.closest(
            "a[data-dataset-link],#dataset-dialog a[data-dataset-page],#dataset-viewer a[data-dataset-page]",
        );
        if (
            !control ||
            event.defaultPrevented ||
            event.ctrlKey ||
            event.metaKey ||
            event.shiftKey ||
            event.altKey ||
            event.button > 0 ||
            control.hasAttribute("download") ||
            (control.target && control.target !== "_self") ||
            typeof HTMLDialogElement === "undefined" ||
            typeof HTMLDialogElement.prototype.showModal !== "function"
        )
            return;
        const url = fragmentURL(control.href, datasetPath);
        if (!url) return;
        event.preventDefault();
        void load(url, control, control.hasAttribute("data-dataset-link"));
    });
    document.addEventListener("submit", event => {
        const form = event.target;
        if (!form.matches("#dataset-dialog .dataset-pagination form,#dataset-viewer .dataset-pagination form")) return;
        const url = fragmentURL(form.action, datasetPath);
        if (!url) return;
        event.preventDefault();
        const fields = new URLSearchParams(new FormData(form));
        const entry = form.querySelector("input[name=page]");
        if (entry) fields.set("page", String(entry.valueAsNumber));
        url.search = fields.toString();
        void load(url, form, false);
    });
    window.addEventListener("popstate", () => {
        const viewer = document.getElementById("dataset-viewer");
        const url = fragmentURL(location.href, datasetPath);
        if (viewer && url?.searchParams.get("file") === viewer.dataset.file)
            void load(url, viewer, false, false);
    });
}
export { initializeDatasets };

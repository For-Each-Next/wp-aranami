/** Initialize native controls on server-rendered pages and refreshed fragments. */
import { initializeCopyControls } from "./copy.js";
import { initializeDatasets } from "./datasets.js";
import { initializeHistory } from "./history.js";

/** Keep each Checks menu and the language choices on the displayed finding. */
function syncChecksLocation() {
    const target = document.getElementById(location.hash.slice(1));
    const group = target?.closest(".consistency-group, section.consistency-section");
    const section = group?.getAttribute("aria-labelledby") || target?.id;
    const worklist = document.querySelector("h2#maintenance-consistency");
    for (const link of document.querySelectorAll(".page-toc a[href^='#']")) {
        if (worklist && link.hash === "#maintenance-consistency")
            link.textContent = worklist.getAttribute("aria-label") || worklist.textContent;
        if (link.hash === "#" + section) link.setAttribute("aria-current", "location");
        else link.removeAttribute("aria-current");
    }
    for (const link of document.querySelectorAll(".language-switcher a[lang]"))
        link.hash = group ? location.hash : "";
    for (const dialog of document.querySelectorAll("dialog.consistency-detail[open]"))
        if (dialog !== target) dialog.close();
    // A paged fragment may arrive after the browser's initial hash change.
    if (target?.matches("dialog.consistency-detail:not([open])")) target.showModal?.();
}

/** Enable native page-size forms once in each new fragment. */
function enhance(root) {
    // The pager commits its URL and language links after replacing the rows.
    if (root.matches?.("#maintenance-browser, [data-consistency-history]"))
        queueMicrotask(syncChecksLocation);
    const authors = document.querySelector("[data-standalone-authors] table");
    if (authors) {
        void import("./table_columns.js").then(({initializeTableColumns}) =>
            initializeTableColumns(document.querySelector('[data-column-settings="contributors"]'), authors));
    }
    const fragmentTables = root.querySelectorAll("[data-fragment-table-columns]");
    if (fragmentTables.length) {
        void import("./table_columns.js").then(({initializeTableColumns}) => {
            for (const region of fragmentTables) {
                if (region.isConnected) initializeTableColumns(
                    region.querySelector("[data-column-settings]"), region.querySelector("table"),
                );
            }
        });
    }
    for (const form of root.querySelectorAll(
        ".page-size:not([data-auto-submit])",
    )) {
        form.querySelector("select")?.addEventListener("change", () =>
            form.requestSubmit(),
        );
        form.dataset.autoSubmit = "";
    }
}

window.aranamiComponents = { enhance };
enhance(document);
initializeCopyControls();
initializeDatasets();
initializeHistory();

if (document.querySelector(".consistency-section")) {
    window.addEventListener("hashchange", syncChecksLocation);
    document.addEventListener("close", event => {
        const dialog = event.target;
        if (!dialog.matches?.("dialog.consistency-detail") || location.hash !== "#" + dialog.id) return;
        const opener = document.querySelector(`a[data-consistency-detail][aria-controls="${CSS.escape(dialog.id)}"]`);
        if (!opener) return;
        history.replaceState(history.state, "", "#" + opener.closest("tr").id);
        if (document.activeElement?.getAttribute("aria-controls") !== dialog.id) opener.focus();
        syncChecksLocation();
    }, true);
    syncChecksLocation();
}

document.addEventListener("click", event => {
    if (!(event.target instanceof Element) || event.defaultPrevented || event.button !== 0 || event.metaKey ||
            event.ctrlKey || event.shiftKey || event.altKey) return;
    const repair = event.target.closest("button[data-consistency-open], button[data-consistency-open-page]");
    if (repair) {
        const install = document.querySelector("#consistency-userscript a");
        if (install) repair.nextElementSibling.replaceChildren(install.cloneNode(true));
        return;
    }
    const link = event.target.closest("a[data-consistency-detail]");
    const dialog = link && document.getElementById(link.getAttribute("aria-controls"));
    if (typeof dialog?.showModal === "function" && !dialog.open) {
        event.preventDefault();
        link.focus({preventScroll: true});
        dialog.showModal();
    }
    const close = event.target.closest(".consistency-detail button[command=close]");
    if (close) close.closest("dialog").close();
});

if (document.querySelector("[data-quality-authorship-table], [data-quality-edit-activity], [data-quality-detail], .analysis-article-dialog, .analysis-authorship-dialog")) {
    await import("./quality_authorship.js").then(({ initializeQualityAuthorship }) => initializeQualityAuthorship()).catch(() => {});
}

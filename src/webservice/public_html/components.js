/** Initialize native controls on server-rendered pages and refreshed fragments. */
import { initializeCopyControls } from "./copy.js";
import { initializeDatasets } from "./datasets.js";
import { initializeHistory } from "./history.js";

/** Enable native page-size forms once in each new fragment. */
function enhance(root) {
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

if (document.querySelector("[data-quality-authorship-table], [data-quality-edit-activity], [data-quality-detail], .analysis-article-dialog")) {
    await import("./quality_authorship.js").then(({ initializeQualityAuthorship }) => initializeQualityAuthorship()).catch(() => {});
}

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
if (document.querySelector("[data-paged-table] .ui-table-pager")) {
    await import("./paged_tables.js").then(({initializePagedTables}) => initializePagedTables());
}
if (document.querySelector("[data-quality-authorship-table], [data-quality-edit-activity], [data-quality-detail], .analysis-article-dialog")) {
    await import("./quality_authorship.js").then(({ initializeQualityAuthorship }) => initializeQualityAuthorship()).catch(() => {});
}

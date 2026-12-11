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
const composedSearches = new WeakSet();
document.addEventListener("compositionstart", event => {
    const field = event.target;
    if (field.matches?.('.results-filters input[type="search"]')) composedSearches.add(field.form);
});
document.addEventListener("compositionend", event => {
    if (event.target.form) composedSearches.delete(event.target.form);
});
document.addEventListener("submit", event => {
    if (composedSearches.has(event.target)) event.preventDefault();
}, { capture: true });
if (document.querySelector("[data-quality-authorship-table], [data-quality-edit-activity], [data-quality-detail], .analysis-article-dialog")) {
    await import("./quality_authorship.js").then(({ initializeQualityAuthorship }) => initializeQualityAuthorship()).catch(() => {});
}

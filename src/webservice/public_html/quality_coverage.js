/** Show evidence coverage and bounded lists for the selected article cohort. */
import { groupedNumber } from "./number_format.js";
import { applyPageAtCurrentScroll } from "./page_fragments.js";
import { initializeLocalPager, pageWindow } from "./table_pager.js";
import { initializeDetailColumns, originalCells } from "./table_columns.js";
import { articleDetailLink, catalogArticle, createQualityPager, qualityMetadata } from "./quality_matrix.js";

let cohortListenerInstalled = false;

/** Preserve measured zeroes and acquired attribution without named editors. */
export function articleCoverage(record) {
    const article = record.article;
    return {
        authorship: article ? article.authorship?.available === true : record.dataset.coverageAuthorship === "1",
        dates: Boolean(record.dataset.assessmentYear ?? record.dataset.year),
        length: article ? article.prose_characters !== null && article.prose_characters !== undefined : record.dataset.measured === "1",
    };
}

/** Count evidence for the confirmed article cohort. */
export function coverageSummary(records) {
    const counts = {total: 0, authorship: 0, dates: 0, length: 0};
    for (const record of records) {
        if (record.dataset.cohort === "0") continue;
        counts.total++;
        for (const [key, acquired] of Object.entries(articleCoverage(record))) counts[key] += Number(acquired);
    }
    return counts;
}

/** Include either source's selected grade, retaining category-only articles. */
export function comparisonSelection(comparison, grades) {
    if (!comparison?.available) return [];
    return (comparison.rows || []).filter(row =>
        grades.has(row.pageassessments_grade) || row.category_grades.some(grade => grades.has(grade)));
}

/** Reuse lightweight catalog records and keep only one dialog page in the DOM. */
export function initializeQualityCoverage() {
    const host = document.querySelector("[data-quality-coverage]");
    const dialog = document.getElementById("analysis-coverage-dialog");
    if (!host || !dialog || host.coverageRefresh) return;
    const labels = JSON.parse(host.dataset.coverageLabels);
    const body = dialog.querySelector("[data-coverage-rows]");
    const empty = dialog.querySelector("[data-coverage-empty]");
    const loading = dialog.querySelector("[data-coverage-loading]");
    const table = body.closest("table");
    const tableRegion = table.closest(".table-scroll") || table;
    const tableHeader = dialog.querySelector(".ui-table__header");
    const tableTitle = tableHeader.querySelector(".ui-table__header__caption");
    const lookupColumn = table.querySelector("[data-coverage-status-column], [data-coverage-date-column]");
    const headings = Array.from(table.tHead?.rows[0].cells ?? []);
    let columnSettings;
    const nav = dialog.querySelector('[data-table-pager="coverage"]');
    const form = document.querySelector("[data-quality-matrix]");
    const remote = Boolean(form?.dataset.directoryUrl);
    const remotePages = remote ? createQualityPager(form, {available: () => dialog.open}) : null;
    let selected = [], page = 1, total = 0, kind, opener, pending, committed;
    const pager = initializeLocalPager(nav, () => page, (target, _byButton, button) => {
        page = target;
        void render(button);
    }, remote ? form.dataset.loadingPage : undefined);
    const records = () => document.querySelector("[data-quality-analysis]")?.analysisRows || [];
    const metadata = () => qualityMetadata();
    const comparison = () => metadata()?.assessment_comparison ||
        (host.dataset.coverageComparison ? JSON.parse(host.dataset.coverageComparison) : null);
    const grades = () => form?.qualitySelection?.grades ?? new Set(records().map(row => row.dataset.grade));
    const node = (tag, text) => {
        const element = document.createElement(tag);
        if (text !== undefined) element.textContent = String(text);
        return element;
    };
    const gradeLabel = grade => metadata()?.grades.find(item => item.value === grade)?.article_label || grade || "—";

    function showComparisonDetails(title, article, fields, source) {
        for (const [name, stamp] of [
            [labels.categories_updated, source?.category_observed_at],
            [labels.pa_updated, source?.pageassessments_observed_at],
        ]) {
            if (!stamp) continue;
            const time = node("time", stamp.slice(0, 16).replace("T", " ") + " UTC");
            time.dateTime = stamp;
            fields.push([name, time]);
        }
        title.append(" ", articleDetailLink(article, metadata(), {comparison: fields}));
    }

    /** Retain references only to the currently requested missing-page list. */
    function chooseRows() {
        if (remote) return;
        if (kind === "total") {
            selected = comparisonSelection(comparison(), grades());
            const filters = form?.qualitySelection?.filters;
            if (filters?.search.trim() || filters?.author.trim()) {
                selected = selected.filter(row => form.qualitySelectedIds.has(String(row.page_id)));
            }
        } else selected = records().filter(record => record.dataset.cohort !== "0" && !articleCoverage(record)[kind]);
        if (kind === "authorship") selected.sort((left, right) =>
            (originalCells(right)[4].dataset.sort || "").localeCompare(originalCells(left)[4].dataset.sort || ""));
        total = selected.length;
    }

    /** Replace the requested page and retain its navigation controls. */
    function showPage(visible, source, range) {
        page = range.page;
        const catalog = metadata();
        const statusKind = kind === "dates" ? "date" : kind;
        const stateKey = `${statusKind}_status`;
        const datasetKey = kind === "dates" ? "assessmentDateStatus" : `${kind}Status`;
        body.replaceChildren(...visible.map((record, index) => {
            if (source?.html) {
                if (record.dataset.coverageArticle && catalog) {
                    const [category, assessments, difference] = [...record.cells].slice(2);
                    showComparisonDetails(record.cells[1], catalogArticle(JSON.parse(record.dataset.coverageArticle)),
                        [[labels.category, category.textContent], [labels.pageassessments, assessments.textContent],
                            [labels.difference, difference.textContent]], source);
                }
                return record;
            }
            const row = node("tr"), titleCell = node("td");
            const article = kind === "total" && record.article ? catalogArticle(record.article) : record.article;
            const title = article?.title ?? record.title ?? record.dataset.title;
            const label = article?.title_label ?? title.replaceAll("_", " ");
            const link = node("a", label);
            link.href = `https://zh.wikipedia.org/wiki/${encodeURIComponent(title.replaceAll(" ", "_"))}`;
            titleCell.append(link);
            const ordinal = node("th", groupedNumber(range.start + index + 1));
            ordinal.scope = "row";
            ordinal.className = "analysis-number";
            row.append(ordinal, titleCell);
            if (kind === "total") {
                const category = record.category_grades.map(gradeLabel).join(" / ") || "—";
                const pageAssessments = gradeLabel(record.pageassessments_grade);
                const difference = labels[record.kind] || record.kind;
                row.append(node("td", category), node("td", pageAssessments), node("td", difference));
                if (article && catalog) {
                    showComparisonDetails(titleCell, article,
                        [[labels.category, category], [labels.pageassessments, pageAssessments],
                            [labels.difference, difference]], source);
                }
            } else {
                const state = record[stateKey] ?? article?.details?.[stateKey] ?? record.dataset?.[datasetKey] ?? "pending";
                const status = node("td", labels[`${statusKind}_${state}`] || labels[`lookup_${state}`] || labels.lookup_unrecorded || "—");
                const url = record.diagnostic_url ?? article?.details?.[`${statusKind}_diagnostic_url`] ??
                    record.dataset?.[`${statusKind}DiagnosticUrl`];
                if (url) {
                    const diagnostic = node("a", labels[`${statusKind}_diagnostic`]);
                    diagnostic.href = url;
                    status.append(" · ", diagnostic);
                }
                row.append(status);
            }
            return row;
        }));
        if (headings.length && columnSettings?.dataset.columnSettings !== "coverage-" + kind) {
            for (const heading of dialog.querySelectorAll("[data-coverage-comparison-column]")) heading.hidden = kind !== "total";
            if (lookupColumn) lookupColumn.hidden = kind === "total";
            columnSettings = initializeDetailColumns(table, "coverage-" + kind, tableHeader,
                headings.filter((heading, index) => index < 2 || !heading.hidden));
        }
        tableHeader.hidden = total === 0;
        empty.hidden = total > 0;
        empty.textContent = labels.no_missing;
        if (kind === "total") {
            empty.textContent = source?.available
                ? labels.no_differences || labels.no_missing
                : labels.comparison_unavailable;
        }
        tableRegion.hidden = total === 0;
        nav.hidden = false;
        pager.show(range, visible.length, total);
    }

    async function render(button) {
        const limit = Number(pager.size.value);
        if (!remote) {
            const range = pageWindow(page, limit, total);
            applyPageAtCurrentScroll(nav, () => showPage(selected.slice(range.start, range.end), comparison(), range));
            return;
        }
        pending?.abort();
        const request = new AbortController();
        pending = request;
        const keepPage = Boolean(committed);
        if (keepPage) {
            table.setAttribute("aria-busy", "true");
            pager.setLoading(true, button);
        } else {
            tableRegion.hidden = true;
            tableHeader.hidden = true;
            nav.hidden = true;
            empty.hidden = true;
            loading.hidden = false;
            pager.status.textContent = form.dataset.loadingPage;
        }
        try {
            const {response, shown} = await remotePages.load(
                {view: "coverage", value: kind, page, size: limit}, request.signal);
            if (request.signal.aborted || !dialog.open) return;
            total = response.total;
            applyPageAtCurrentScroll(nav, () => showPage(response.rows, response, pageWindow(response.page, limit, total)));
            committed = {page, size: pager.size.value};
            shown();
        } catch {
            if (!request.signal.aborted && dialog.open) {
                if (keepPage) {
                    page = committed.page;
                    pager.size.value = committed.size;
                    pager.setPage(page);
                }
                empty.hidden = false;
                empty.textContent = form.dataset.pageFailed;
            }
        } finally {
            if (pending === request) {
                pending = undefined;
                loading.hidden = true;
                if (keepPage) {
                    table.removeAttribute("aria-busy");
                    pager.setLoading();
                }
            }
        }
    }

    host.coverageRefresh = () => {
        const counts = remote ? form.qualityCoverage : coverageSummary(records());
        if (counts) {
            for (const element of host.querySelectorAll("[data-coverage-count]")) element.textContent = groupedNumber(counts[element.dataset.coverageCount]);
        }
        if (dialog.open) {chooseRows(); page = 1; render();}
    };
    if (typeof dialog.showModal === "function") {
        for (const control of host.querySelectorAll("button[data-coverage-open]")) {
            const key = control.dataset.coverageOpen;
            const title = labels[key === "total" ? "comparison" : `missing_${key}`];
            control.title = title;
            control.addEventListener("click", () => {
                kind = key;
                opener = control;
                committed = undefined;
                dialog.querySelector(".ui-dialog__header__title").textContent = title;
                tableTitle.textContent = table.caption.textContent = title;
                nav.setAttribute("aria-label", title);
                chooseRows();
                page = 1;
                dialog.showModal();
                void render();
            });
            control.hidden = false;
        }
    }
    dialog.addEventListener("close", () => {
        if (dialog.open) return;
        pending?.abort();
        remotePages?.clear();
        pending = undefined;
        loading.hidden = true;
        if (committed) {
            table.removeAttribute("aria-busy");
            pager.setLoading();
            committed = undefined;
        }
        selected = []; body.replaceChildren();
        const returnFocus = opener;
        opener = kind = undefined;
        if (returnFocus?.isConnected) returnFocus.focus();
    });
    if (!cohortListenerInstalled) {
        document.addEventListener("quality-cohort-change", () => document.querySelector("[data-quality-coverage]")?.coverageRefresh?.());
        cohortListenerInstalled = true;
    }
    host.coverageRefresh();
}

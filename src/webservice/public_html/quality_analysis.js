/** Filter and sort the complete saved article list without source requests. */
import { initializeArticleQuery } from "./article_query.js";
import { groupedNumber } from "./number_format.js";
import { applyPageAtCurrentScroll } from "./page_fragments.js";
import { compareValues, initializeQualityAuthorship, initializeQualitySort, updateQualitySort } from "./quality_authorship.js";
import { initializeLocalPager, pageWindow } from "./table_pager.js";
import { initializeDetailColumns, initializeTableColumns, originalCells, refreshTableColumns } from "./table_columns.js";
import { initializeQualityCoverage } from "./quality_coverage.js";
import { initializeQualityChartControls } from "./quality_chart_controls.js";
import { traditional } from "./quality_search_characters.js";
import { initializeQualityFigures, initializeQualityMatrix, initializeQualitySelection, prepareCatalogRows, articleElement, qualityMetadata, loadQualityMetadata, directoryRows, createQualityPager, watchQualityCohort } from "./quality_matrix.js";

/** Bind the visible filters before mounting the saved results after paint. */
export function initializeQualityPage() {
    const form = document.querySelector("[data-quality-matrix]");
    if (form) initializeQualitySelection(form);
    const template = document.querySelector("template[data-quality-results-template]");
    if (!template) {
        initializeQualityResults(form);
        return;
    }
    const loading = document.querySelector("[data-quality-results-loading]");
    requestAnimationFrame(() => requestAnimationFrame(() => {
        if (!template.isConnected || !loading?.isConnected) return;
        const results = template.content.firstElementChild;
        loading.replaceWith(template.content);
        template.remove();
        initializeQualityResults(form);
        let target;
        try {target = document.getElementById(decodeURIComponent(location.hash.slice(1)));}
        catch {return;}
        if (target && results.contains(target)) target.scrollIntoView();
    }));
}

/** Enhance the rendered charts and tables as saved filter data becomes ready. */
function initializeQualityResults(form) {
    const remote = Boolean(form?.dataset.directoryUrl);
    const overview = document.querySelector("[data-quality-figures]");
    if (overview?.dataset?.qualityFigures) {
        const figures = JSON.parse(overview.dataset.qualityFigures);
        overview.removeAttribute("data-quality-figures");
        initializeQualityFigures(overview, figures, figures.labels);
    }
    initializeQualityChartControls();
    if (document.querySelector("[data-quality-results]")) {
        for (const figure of document.querySelectorAll(".analysis-pie-panel")) {
            const table = figure.querySelector(".analysis-pie-key");
            const chart = figure.querySelector("[data-quality-chart]");
            initializeDetailColumns(table, chart.dataset.qualityChart, table.closest(".table-scroll"));
        }
        initializeQualityAuthorship();
    }
    const complete = rows => {
        // Server-paged tables need the initial selection; inline selection needs the full catalog.
        if (remote) initializeQualityMatrix();
        const authorsFirst = remote && location.hash === "#quality-authors";
        if (authorsFirst) initializeQualityAuthorship();
        initializeQualityAnalysis(rows);
        if (remote && !authorsFirst) initializeQualityAuthorship();
        if (form && !remote) initializeQualityMatrix();
        if (document.querySelector("[data-quality-coverage]")) initializeQualityCoverage();
        if (form) form.dataset.qualityReady = "1";
    };
    if (!form) {complete(); return;}
    if ((!qualityMetadata(form) && !form.dataset.metadataUrl) || form.hasAttribute("data-quality-loading")) return;
    form.setAttribute("data-quality-loading", "");
    const status = form.querySelector("[data-quality-load-status]");
    const retry = form.querySelector("[data-quality-retry]");
    const loading = form.dataset.loading || "Loading article statistics…";
    const failure = form.dataset.loadFailed || "Article filters could not load. Try again.";
    if (status) {status.textContent = loading; status.hidden = false;}
    if (retry) retry.hidden = true;
    let pending = false;
    async function load() {
        if (pending || !form.isConnected || form.dataset.qualityReady === "1") return;
        pending = true;
        form.dataset.qualityLoadState = "loading";
        if (status) status.textContent = loading;
        if (retry) retry.hidden = true;
        try {
            await loadQualityMetadata(form);
            const rows = remote ? [] : await prepareCatalogRows(form);
            if (!form.isConnected) return;
            complete(rows);
            form.dataset.qualityLoadState = "ready";
            if (status) status.hidden = true;
        } catch {
            if (!form.isConnected) return;
            form.dataset.qualityLoadState = "error";
            if (status) {status.textContent = failure; status.hidden = false;}
            if (retry) retry.hidden = false;
        } finally {pending = false;}
    }
    retry?.addEventListener("click", () => void load());
    // Two frames let the initial HTML and charts paint before catalog processing.
    if (qualityMetadata(form)) void load();
    else requestAnimationFrame(() => requestAnimationFrame(() => void load()));
}

const articleSortTypes = {2: "number", 3: "number", 4: "date", 6: "number", 7: "number", 8: "number", 9: "date", 10: "date"};

/** Compare article and chart rows using their full source values. */
export function compareAnalysisRows(left, right, column, descending, locale) {
    if (column === 0) return compareValues(left.dataset.pageId, right.dataset.pageId, descending, locale, "number");
    return compareValues(
        originalCells(left)[column].dataset.sort,
        originalCells(right)[column].dataset.sort,
        descending,
        locale,
        articleSortTypes[column],
    );
}

/** Read only explicit main-contributor and proven significant-contributor names. */
export function articleContributorRoles(row) {
    return {
        main: JSON.parse(row.dataset.mainAuthors || "[]"),
        mainLabels: JSON.parse(row.dataset.mainAuthorLabels || row.dataset.mainAuthors || "[]"),
        significant: JSON.parse(row.dataset.significantAuthors || "[]"),
    };
}

function foldedScript(value) {
    return value.replace(/\p{Script=Han}/gu, character => traditional[character] || character);
}

/** Compile a regex once per input change, or match literal text. */
export function searchMatcher(value, regex, locale, whole = false, {caseSensitive = false, scriptSensitive = false} = {}) {
    const query = value.trim();
    if (!query) return () => true;
    const script = scriptSensitive ? text => text : foldedScript;
    if (regex) {
        try {
            const pattern = new RegExp(script(query), caseSensitive ? "u" : "iu");
            return candidate => pattern.test(script(candidate));
        } catch (error) {
            if (error instanceof SyntaxError) return null;
            throw error;
        }
    }
    const normalize = value => {
        const text = script(value.normalize("NFKC"));
        return caseSensitive ? text : text.toLocaleLowerCase(locale);
    };
    const normalizeName = text => normalize(text).replaceAll("_", " ").trim().replace(/\s+/gu, " ");
    const fold = whole ? normalizeName : normalize;
    const needles = query.split("|").map(term => fold(term.trim())).filter(Boolean);
    return candidate => {
        const text = fold(candidate);
        return !needles.length || needles.some(needle => whole ? text === needle : text.includes(needle));
    };
}

function contributorsForRole(roles, role, creatorOnly = false, locale) {
    if (creatorOnly && !roles.creator) return [];
    if (role === "all") {
        if (creatorOnly) return [roles.creator];
        return roles.all ?? (roles.creator ? [...roles.significant, roles.creator] : roles.significant);
    }
    const names = [...(roles[role] || []), ...(role === "main" ? roles.mainLabels || [] : [])];
    if (!creatorOnly) return names;
    const isCreator = searchMatcher(roles.creator, false, locale, true);
    return names.some(isCreator) ? [roles.creator] : [];
}

/** Enhance the native table while preserving its escaped cells and links. */
export function initializeQualityAnalysis(extraRows = []) {
    const host = document.querySelector("[data-quality-analysis]");
    if (!host || host.hasAttribute("data-analysis-enhanced")) return;
    host.setAttribute("data-analysis-enhanced", "");
    const form = document.querySelector("[data-quality-matrix]");
    const remote = Boolean(form?.dataset.directoryUrl);
    const rows = [...host.querySelectorAll("[data-analysis-row]"), ...extraRows];
    if (!remote) host.analysisRows = rows;
    const table = host.querySelector("table");
    const body = table.tBodies[0];
    const dialogs = document.querySelector("[data-article-page-dialogs]");
    const headings = [...table.querySelectorAll("thead th")];
    const search = form?.querySelector("[data-analysis-search]");
    const regex = form?.querySelector("[data-analysis-regex]");
    const caseSensitive = form?.querySelector("[data-analysis-case-sensitive]");
    const scriptSensitive = form?.querySelector("[data-analysis-script-sensitive]");
    const regexError = form?.querySelector("[data-analysis-regex-error]");
    const author = form?.querySelector("[data-analysis-author]");
    const creatorOnlyInput = form?.querySelector("[data-analysis-creator-only]");
    const metadata = remote ? null : qualityMetadata(form);
    const contributors = new Map(remote ? [] : rows.map(row => [row, {
        ...articleContributorRoles(row),
        all: metadata?.public_editors?.[row.dataset.pageId],
        creator: metadata?.creators?.[row.dataset.pageId],
    }]));
    const suggestions = form?.querySelector("#analysis-author-names");
    function showSuggestions(names) {
        if (!suggestions) return;
        suggestions.replaceChildren(...names.map(name => {const option = document.createElement("option"); option.value = name; return option;}));
    }
    function suggestContributors({role = "main", creator_only: creatorOnly = false} = {}) {
        if (!remote) showSuggestions([...new Set([...contributors.values()].flatMap(items =>
            contributorsForRole(items, role, creatorOnly, locale)))].sort());
    }
    const nav = host.querySelector('[data-table-pager="articles"]');
    const status = host.querySelector("[data-analysis-page-status]");
    const empty = host.querySelector("[data-analysis-no-matches]");
    const locale = document.documentElement.lang;
    const remotePages = remote ? createQualityPager(form, {available: () => host.isConnected}) : null;
    suggestContributors();
    const initialPage = form?.qualityInitialPage;
    let column = initialPage?.column ?? 0;
    let descending = initialPage?.descending ?? true;
    let page = initialPage?.page ?? 1;
    const pager = initializeLocalPager(nav, () => page, (target, _byButton, button) => {
        page = target;
        render({button});
    }, remote ? form.dataset.loadingPage : undefined);
    const size = pager.size;
    if (initialPage?.size) size.value = String(initialPage.size);
    let visible = {column, descending, page, size: size.value}, pending;
    const advanced = remote ? initializeArticleQuery(host, form, () => {
        form.dispatchEvent(new Event("quality-filters-edited"));
    }, form.qualitySelection?.filters) : null;
    const draft = () => ({
        search: search?.value || "", regex: !!regex?.checked, author: author?.value || "",
        role: form?.querySelector("[data-analysis-author-role]:checked")?.value || "main",
        creator_only: !!creatorOnlyInput?.checked,
        case_sensitive: !!caseSensitive?.checked, script_sensitive: !!scriptSensitive?.checked,
        ...advanced?.options(),
    });
    const requestOptions = () => ({
        view: "articles", page, size: Number(size.value), column, descending,
    });

    function showSearchError(invalid) {
        if (!search || !regexError) return;
        regexError.hidden = !invalid;
        search.parentElement.classList.toggle("cdx-text-input--status-error", invalid);
        if (invalid) {
            search.setAttribute("aria-invalid", "true");
            search.setAttribute("aria-describedby", regexError.id);
        } else {
            search.removeAttribute("aria-invalid");
            search.removeAttribute("aria-describedby");
        }
    }

    function titleMatcher(options) {
        return searchMatcher(options.search, options.regex, locale, false, {
            caseSensitive: options.case_sensitive, scriptSensitive: options.script_sensitive,
        });
    }

    function failed(response, options) {
        if (response.regex_error && search?.value === options?.search && regex?.checked) {
            showSearchError(true);
            search.focus();
        }
        if (response.query_error) advanced?.failed();
    }

    if (form) {
        form.qualityArticleFilters = {
            capture() {
                const options = draft();
                const invalid = !titleMatcher(options);
                showSearchError(invalid);
                if (invalid) {
                    search?.focus();
                    return null;
                }
                return options;
            },
            matcher(options) {
                if (!options || (!options.search.trim() && !options.author.trim())) return null;
                const titleMatches = titleMatcher(options);
                const authorMatches = searchMatcher(options.author, false, locale, true);
                const matchAuthor = options.author.split("|").some(term => term.replaceAll("_", " ").trim());
                const checksHistory = options.role === "all" && !options.creator_only;
                return row => {
                    const title = row.dataset.title || "";
                    const displayTitle = options.script_sensitive ? title.replaceAll("_", " ") : originalCells(row)[1].dataset.sort || "";
                    if (!titleMatches(title) && !titleMatches(displayTitle)) return false;
                    const roles = contributors.get(row);
                    if (!matchAuthor || contributorsForRole(roles, options.role, options.creator_only, locale).some(authorMatches)) return true;
                    return checksHistory && roles.all == null ? null : false;
                };
            },
            async prepare(selection, signal) {
                const options = {...requestOptions(), page: 1};
                const {response, shown} = await remotePages.load(options, signal, selection);
                if (response.regex_error || response.query_error) {
                    failed(response, selection.filters);
                    throw new Error("Invalid article filter");
                }
                return () => {
                    pending?.abort();
                    ({column, descending} = options);
                    size.value = String(options.size);
                    showResponse(response, options, selection.filters);
                    shown();
                };
            },
            failed,
            reset() {
                showSearchError(false);
                for (const input of [search, author]) if (input) input.value = "";
                for (const input of [regex, caseSensitive, scriptSensitive, creatorOnlyInput]) {
                    if (input) input.checked = false;
                }
                const defaultRole = form.querySelector('[data-analysis-author-role][value="main"]');
                if (defaultRole) defaultRole.checked = true;
                advanced?.reset();
                search?.focus();
            },
        };
    }
    function showPage(records, count, range, html) {
        page = range.page;
        visible = {column, descending, page, size: size.value};
        applyPageAtCurrentScroll(nav, () => {
            body.replaceChildren(...records.map((record, index) => {
                const row = html ? record : articleElement(record);
                row.hidden = false;
                row.cells[0].textContent = String(range.start + index + 1);
                return row;
            }));
            refreshTableColumns(table);
            if (status) status.textContent = "";
            empty.hidden = count !== 0;
            nav.hidden = false;
            pager.show(range, records.length, count);
            updateQualitySort(headings, column, descending);
        });
    }

    function showResponse(response, options, filters) {
        showSuggestions(response.suggestions);
        const records = response.html ? response.rows :
            directoryRows(qualityMetadata(form), response.rows, response.counterparts);
        if (response.html) dialogs?.replaceChildren(...response.dialogs);
        showPage(records, response.total, pageWindow(response.page, options.size, response.total), response.html);
        advanced?.updated(response.advanced, filters);
    }

    async function readPage(options, button) {
        const request = new AbortController();
        pending = request;
        table.setAttribute("aria-busy", "true");
        pager.setLoading(true, button);
        const filters = form.qualitySelection?.filters;
        try {
            const {response, shown} = await remotePages.load(options, request.signal);
            if (request.signal.aborted || !host.isConnected) return;
            if (response.regex_error || response.query_error) {
                failed(response, filters);
                throw new Error("Invalid article filter");
            }
            showResponse(response, options, filters);
            shown();
        } catch {
            if (!request.signal.aborted && host.isConnected) {
                ({column, descending, page} = visible);
                size.value = visible.size;
                pager.setPage(page);
                if (status) status.textContent = form.dataset.pageFailed;
                advanced?.failed();
            }
        } finally {
            if (pending === request) {
                pending = undefined;
                table.removeAttribute("aria-busy");
                pager.setLoading();
            }
        }
    }

    /** Order and paginate the confirmed article cohort. */
    function render({button} = {}) {
        pending?.abort();
        remotePages?.pause();
        if (remote) {
            void readPage(requestOptions(), button);
            return;
        }
        const selected = rows.filter(row => row.dataset.cohort !== "0");
        selected.sort((left, right) =>
            compareAnalysisRows(left, right, column, descending, locale));
        const limit = size.value === "all" ? Math.max(1, selected.length) : Number(size.value);
        const range = pageWindow(page, limit, selected.length);
        showPage(selected.slice(range.start, range.end), selected.length, range);
    }
    search?.addEventListener("input", () => showSearchError(false));
    regex?.addEventListener("change", () => showSearchError(false));
    initializeQualitySort(headings, host.dataset.sortCaption, (index, button) => {
        descending = column === index ? !descending : Boolean(headings[index].dataset.sortType);
        column = index;
        page = 1;
        render({button});
    });
    if (!remote) watchQualityCohort(host, () => {
        page = 1;
        suggestContributors(form?.qualitySelection?.filters);
        render();
    });
    initializeChartArticles(rows, form);
    if (remote) {
        const {total} = qualityMetadata(form);
        const limit = Number(size.value);
        showPage(rows.slice(0, limit), total, pageWindow(page, limit, total));
        remotePages.seed(requestOptions(), {
            rows: [...body.rows], dialogs: [...(dialogs?.children || [])], suggestions: [],
            page, total, html: true,
        });
    } else render();
    initializeTableColumns(document.querySelector('[data-column-settings="articles"]'), table);
}

/** Select a chart mark within the applied article cohort. */
export function chartArticleMatches(row, selection) {
    return row.dataset.cohort !== "0" && row.dataset[selection.chartGroup] === selection.chartValue &&
        (!selection.chartYear || row.dataset.year === selection.chartYear) &&
        (!selection.chartMeasured || row.dataset.measured === "1");
}

const chartArticleColumns = [0, 1, 2, 3, 4, 6, 7];

/** Sort chart-dialog columns against their original article observations. */
export function orderChartArticles(rows, column, descending, locale) {
    const sourceColumn = chartArticleColumns[column];
    return [...rows].sort((left, right) => compareAnalysisRows(left, right, sourceColumn, descending, locale));
}

/** Fill one accessible dialog from already rendered, escaped article cells. */
function initializeChartArticles(rows, form) {
    const dialog = document.getElementById("analysis-chart-articles");
    if (!dialog || typeof dialog.showModal !== "function") return;
    const loading = dialog.querySelector("[data-chart-loading]");
    const error = dialog.querySelector("[data-chart-error]");
    const results = dialog.querySelector("[data-chart-results]");
    const body = dialog.querySelector("[data-chart-article-rows]");
    const table = body.closest("table");
    const dialogs = dialog.querySelector("[data-chart-page-dialogs]");
    const count = dialog.querySelector("[data-chart-article-count]");
    const heading = document.getElementById("analysis-chart-articles-heading");
    const nav = dialog.querySelector('[data-table-pager="chart"]');
    const headings = [...dialog.querySelectorAll("thead th")];
    const sortCaption = document.querySelector("[data-quality-analysis]")?.dataset.sortCaption;
    const remote = Boolean(form?.dataset.directoryUrl);
    const remotePages = remote ? createQualityPager(form, {available: () => dialog.open}) : null;
    let selected = [], page = 1, total = 0, chart, pending;
    let column = 4, descending = true;
    let visible;
    const pager = initializeLocalPager(nav, () => page, (target, _byButton, button) => {
        page = target;
        void render(button);
    }, remote ? form.dataset.loadingPage : undefined);
    function showCount() {
        count.textContent = count.dataset.label.replace("{count}", groupedNumber(total));
    }
    function showPage(ordered, range, html) {
        page = range.page;
        visible = {column, descending, page, total, size: pager.size.value};
        applyPageAtCurrentScroll(nav, () => {
            body.replaceChildren(...ordered.map((source, index) => {
                if (html) return source;
                const row = document.createElement("tr");
                row.dataset.chartArticle = source.dataset.title;
                const cells = [...originalCells(articleElement(source, true))];
                for (const column of chartArticleColumns) {
                    const cell = cells[column];
                    delete cell.dataset.columnIndex;
                    cell.hidden = false;
                    if (!column) cell.textContent = String(range.start + index + 1);
                    row.append(cell);
                }
                return row;
            }));
            refreshTableColumns(table);
            pager.show(range, ordered.length, total);
            updateQualitySort(headings, column, descending);
            showCount();
            results.hidden = false;
        });
    }
    async function render(button) {
        const size = Number(pager.size.value);
        if (!remote) {
            const range = pageWindow(page, size, total);
            const ordered = orderChartArticles(selected, column, descending, document.documentElement.lang);
            showPage(ordered.slice(range.start, range.end), range);
            return;
        }
        pending?.abort();
        const request = new AbortController();
        pending = request;
        const focused = document.activeElement;
        const keepResults = !results.hidden;
        error.hidden = true;
        loading.hidden = keepResults;
        if (keepResults) {
            table.setAttribute("aria-busy", "true");
            pager.setLoading(true, button);
        } else table.removeAttribute("aria-busy");
        try {
            const {response, shown} = await remotePages.load({
                view: "chart", page, size, column: chartArticleColumns[column], descending,
                group: chart.chartGroup, value: chart.chartValue,
                ...(chart.chartYear ? {year: Number(chart.chartYear)} : {}),
                measured: !!chart.chartMeasured,
            }, request.signal);
            if (request.signal.aborted || !dialog.open) return;
            total = response.total;
            const records = response.html ? response.rows : directoryRows(qualityMetadata(form), response.rows);
            if (response.html) dialogs?.replaceChildren(...response.dialogs);
            showPage(records, pageWindow(response.page, size, total), response.html);
            shown();
            if (results.contains(focused) && !focused.disabled && document.activeElement === document.body) {
                focused.focus({preventScroll: true});
            }
        } catch {
            if (!request.signal.aborted && dialog.open) {
                if (keepResults) {
                    ({column, descending, page, total} = visible);
                    pager.size.value = visible.size;
                    pager.setPage(page);
                    showCount();
                }
                error.textContent = form.dataset.pageFailed;
                error.hidden = false;
            }
        } finally {
            if (pending === request) {
                pending = undefined;
                loading.hidden = true;
                table.removeAttribute("aria-busy");
                pager.setLoading();
            }
        }
    }
    initializeQualitySort(headings, sortCaption, (index, button) => {
        descending = column === index ? !descending : false;
        column = index;
        page = 1;
        void render(button);
    });
    initializeDetailColumns(table, "chart-articles", nav);
    const openChart = event => {
        if (!dialog.isConnected) {
            document.removeEventListener("click", openChart);
            return;
        }
        const link = event.target.closest?.("[data-chart-group]");
        if (!link || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        event.stopPropagation();
        chart = link.dataset;
        if (remote) results.hidden = true;
        else {
            selected = rows.filter(row => chartArticleMatches(row, chart));
            total = selected.length;
        }
        page = 1;
        column = 4;
        descending = true;
        heading.textContent = link.dataset.chartLabel;
        link.focus();
        if (!dialog.open) dialog.showModal();
        void render();
    };
    if (remote) dialog.addEventListener("close", () => {
        if (dialog.open) return;
        pending?.abort();
        remotePages.clear();
        body.replaceChildren();
        dialogs?.replaceChildren();
        results.hidden = true;
    });
    document.addEventListener("click", openChart);
    watchQualityCohort(dialog, () => {
        if (!dialog.open) return;
        if (!remote) {
            selected = rows.filter(row => chartArticleMatches(row, chart));
            total = selected.length;
        }
        page = 1;
        void render();
    });
    const activateChart = event => {
        if (!dialog.isConnected) {
            document.removeEventListener("keydown", activateChart);
            return;
        }
        const link = event.target.closest?.("[data-chart-group]");
        if (!link || event.key !== " ") return;
        event.preventDefault();
        link.dispatchEvent(new MouseEvent("click", {bubbles: true}));
    };
    document.addEventListener("keydown", activateChart);
}

const tooltipIcons = ":is(.analysis-date-source, .analysis-contribution-help)";

/** Dismiss a visible tooltip without moving focus or the pointer. */
function dismissDateTooltips(event) {
    if (event.key !== "Escape") return;
    const notes = document.querySelectorAll(`${tooltipIcons}:not([data-tooltip-dismissed]):is(:hover, :focus)`);
    if (!notes.length) return;
    for (const note of notes) note.setAttribute("data-tooltip-dismissed", "");
    event.preventDefault();
}

/** Allow the tooltip to appear again when its icon is entered anew. */
function resetDateTooltip(event) {
    const note = event.target.closest?.(tooltipIcons);
    if (note && !note.contains(event.relatedTarget)) note.removeAttribute("data-tooltip-dismissed");
}

document.addEventListener?.("keydown", dismissDateTooltips);
document.addEventListener?.("pointerover", resetDateTooltip);
document.addEventListener?.("focusin", resetDateTooltip);
document.addEventListener?.("quality-charts-replaced", () => initializeQualityChartControls());
initializeQualityPage();

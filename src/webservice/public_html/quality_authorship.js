/** Sort and paginate saved editor tables without replacing their native cells. */
import { applyPageAtCurrentScroll, fetchQualityDirectory, pageReadSignal } from "./page_fragments.js";
import { initializeQualityActivities, prepareQualityActivities } from "./quality_activity.js";
import { initializeDateRange } from "./quality_dates.js";
import { createLocalPager, initializeLocalPager, pageWindow } from "./table_pager.js";
import { initializeDetailColumns, initializeTableColumns, originalCells, refreshTableColumns } from "./table_columns.js";
import { createQualityPager, matchesQualitySelection, preparedArticleDialog, watchQualityCohort } from "./quality_matrix.js";

let detailHandlersInstalled = false;
const detailRequests = new Map();
const closedDetails = new Map();
const detailLimit = 6;
const articleDetails = new Map();
const articleDetailLimit = 200; // Two details per article on the largest table page.

function isArticleDetail(dialog) {
    return dialog.classList?.contains("analysis-article-dialog") ||
        dialog.classList?.contains("analysis-authorship-dialog");
}

/** Retain recent fetched details without growing the hidden dialog tree. */
function retainQualityDetail(dialog) {
    if (!dialog.dataset.qualityDetailUrl || dialog.open || dialog.isConnected === false) return;
    closedDetails.delete(dialog.id);
    closedDetails.set(dialog.id, dialog);
    if (closedDetails.size <= detailLimit) return;
    const [id, oldest] = closedDetails.entries().next().value;
    closedDetails.delete(id);
    oldest.remove();
}

/** Apply the active cohort to locally filtered details. */
export function applyQualityDetailCohort(dialog, opener) {
    if (dialog.querySelector('[data-quality-page="author"], [data-quality-unfiltered]')) return;
    const author = opener?.closest("[data-matrix-author]");
    if (author && dialog.querySelector(".quality-author-info")) {
        for (const [name, source] of [
            ["main", originalCells(author)[2].querySelector("a")],
            ["prose", author.querySelector("[data-contributed-prose]")],
            ["size", author.querySelector("[data-contributed-bytes]")],
        ]) {
            dialog.querySelector(`[data-author-${name}]`).replaceChildren(
                ...[...source.childNodes].map(node => node.cloneNode(true)),
            );
        }
    }
    const form = document.querySelector("[data-quality-matrix]");
    if (form?.dataset?.directoryUrl && form.qualitySelection) {
        for (const row of dialog.querySelectorAll("[data-matrix-page][data-matrix-importance]")) {
            const {matrixGrade, matrixImportance} = row.dataset;
            row.dataset.cohort = matchesQualitySelection(form.qualitySelection, matrixGrade, matrixImportance) ? "1" : "0";
        }
        return;
    }
    if (form && !form.qualitySelectedIds && form.dataset.selectedPageIds)
        form.qualitySelectedIds = new Set(JSON.parse(form.dataset.selectedPageIds).map(String));
    const ids = form?.qualitySelectedIds;
    if (!ids) return;
    for (const row of dialog.querySelectorAll("[data-matrix-page]"))
        row.dataset.cohort = ids.has(row.dataset.matrixPage) ? "1" : "0";
}

/** Accept only the requested inert dialog and ordinary navigation links. */
function readQualityDetail(html, id, url) {
    const page = new DOMParser().parseFromString(html, "text/html");
    const dialog = page.getElementById(id);
    const blockedElements = "script, iframe, frame, object, embed, base, link, style, meta, template, foreignObject";
    if (dialog?.nodeName !== "DIALOG" || dialog.querySelector(blockedElements))
        throw new Error("Invalid quality detail");
    for (const node of [dialog, ...dialog.querySelectorAll("*")]) {
        for (const {name, value} of node.attributes ?? []) {
            const attribute = name.toLowerCase();
            if (/^on|^(srcdoc|srcset|style)$/.test(attribute) ||
                    (["href", "xlink:href", "src", "action", "formaction"].includes(attribute) &&
                    !["http:", "https:"].includes(new URL(value, url).protocol)))
                throw new Error("Invalid quality detail");
        }
    }
    dialog.removeAttribute("open");
    dialog.dataset.qualityDetailUrl = url.href;
    return dialog;
}

/** Fetch only the requested same-origin dialog and share concurrent attempts. */
export function loadQualityDetail(value, id) {
    const url = new URL(value, location.href);
    if (url.origin !== location.origin) return Promise.reject(new Error("Invalid quality detail URL"));
    url.hash = "";
    const key = `${url.href}#${id}`;
    const existing = document.getElementById(id);
    if (existing?.nodeName === "DIALOG" && existing.dataset.qualityDetailUrl === url.href)
        return Promise.resolve(existing);
    const saved = articleDetails.get(key);
    if (saved) {
        articleDetails.delete(key);
        articleDetails.set(key, saved);
        return Promise.resolve(saved);
    }
    if (detailRequests.has(key)) return detailRequests.get(key).request;
    if (detailRequests.size >= detailLimit) {
        const [oldest, pending] = detailRequests.entries().next().value;
        detailRequests.delete(oldest);
        pending.controller.abort();
    }
    const controller = new AbortController();
    async function load() {
        const response = url.searchParams.has("q")
            ? await fetchQualityDirectory(url, controller.signal, false, "text/html")
            : await fetch(url, {
                credentials: "same-origin", redirect: "error", signal: pageReadSignal(controller.signal),
                headers: {Accept: "text/html"},
            });
        if (response.status === 404) return null;
        if (!response.ok || (response.url && new URL(response.url).origin !== location.origin) ||
                !response.headers.get("content-type")?.startsWith("text/html"))
            throw new Error("Quality detail unavailable");
        const dialog = readQualityDetail(await response.text(), id, url);
        if (isArticleDetail(dialog)) {
            await prepareQualityActivities(dialog);
            articleDetails.set(key, dialog);
            if (articleDetails.size > articleDetailLimit)
                articleDetails.delete(articleDetails.keys().next().value);
        }
        return dialog;
    }
    const request = load();
    detailRequests.set(key, {request, controller});
    function release() {
        if (detailRequests.get(key)?.request === request) detailRequests.delete(key);
    }
    request.then(release, release);
    return request;
}

/** Resolve an expired detail in the latest generation of the same report. */
async function refreshQualityDetail(link, expiredUrl) {
    const author = link.closest("[data-matrix-author]")?.dataset.matrixAuthor;
    const article = /^quality-article-\d+-(details|authorship)$/.test(link.dataset.qualityDetail);
    if ((!author && !article) || !["/article-list/", "/article-list-enwiki/"].includes(location.pathname)) return null;
    const reportUrl = new URL(location.href);
    reportUrl.hash = "";
    reportUrl.searchParams.set("render", "html");
    const response = await fetch(reportUrl, {
        credentials: "same-origin", redirect: "error", cache: "no-store",
        signal: AbortSignal.timeout(15000), headers: {Accept: "text/html"},
    });
    if (!response.ok || !response.headers.get("content-type")?.startsWith("text/html")) return null;
    if (!link.isConnected) return null;
    const page = new DOMParser().parseFromString(await response.text(), "text/html");
    const previous = new URL(expiredUrl);
    if (article || previous.searchParams.has("q")) {
        const directory = page.querySelector("[data-quality-matrix]")?.dataset.directoryUrl;
        if (!directory) return null;
        const latest = new URL(directory, reportUrl);
        if (latest.origin !== reportUrl.origin) return null;
        latest.search = previous.search;
        latest.hash = previous.hash;
        if (latest.href === expiredUrl) return null;
        const detail = await loadQualityDetail(latest.href, link.dataset.qualityDetail);
        if (detail && link.isConnected) link.href = latest.href;
        return detail;
    }
    const row = [...page.querySelectorAll("[data-matrix-author]")]
        .find(candidate => candidate.dataset.matrixAuthor === author);
    const fresh = row?.querySelector(link.hasAttribute("data-significant-detail")
        ? "a[data-significant-detail]" : "a[data-quality-detail]:not([data-significant-detail])");
    if (!fresh) return null;
    const href = new URL(fresh.getAttribute("href"), reportUrl);
    if (href.href === expiredUrl) return null;
    const id = fresh.dataset.qualityDetail;
    const dialog = await loadQualityDetail(href.href, id);
    if (dialog && link.isConnected) {
        link.href = href.href;
        link.dataset.qualityDetail = id;
        link.setAttribute("aria-controls", id);
    }
    return dialog;
}

/** Enhance native detail links while retaining modified-click navigation. */
export function initializeQualityDetails() {
    if (detailHandlersInstalled) return;
    detailHandlersInstalled = true;
    let intent = 0;
    let pendingIndicator = null;
    const openers = new WeakMap();
    function clearPendingIndicator() {
        if (!pendingIndicator) return;
        pendingIndicator.link.removeAttribute("aria-busy");
        pendingIndicator.status.textContent = "";
        pendingIndicator = null;
    }
    document.addEventListener("keydown", event => {
        if (event.key === "Escape") {intent++; clearPendingIndicator();}
    });
    document.addEventListener("close", event => {
        const dialog = event.target;
        const opener = openers.get(dialog);
        openers.delete(dialog);
        if (dialog.nodeName === "DIALOG" && !dialog.open) {
            if (dialog.dataset.qualityDetailUrl && isArticleDetail(dialog)) dialog.remove();
            else retainQualityDetail(dialog);
        }
        if (opener?.isConnected) opener.focus();
        if (opener && event.target.querySelector('[data-quality-page="author"]')) event.target.remove();
    }, true);
    document.addEventListener("click", async event => {
        const link = event.target.closest?.("a[data-quality-detail]");
        if (!link || event.defaultPrevented || event.button || event.ctrlKey || event.metaKey ||
                event.shiftKey || event.altKey || link.hasAttribute("download") ||
                (link.target && link.target !== "_self") || typeof fetch !== "function" ||
                typeof DOMParser !== "function" || typeof HTMLDialogElement === "undefined" ||
                typeof HTMLDialogElement.prototype.showModal !== "function") return;
        const url = new URL(link.href, location.href);
        if (url.origin !== location.origin) return;
        event.preventDefault();
        event.stopPropagation();
        clearPendingIndicator();
        const request = ++intent;
        const id = link.dataset.qualityDetail;
        link.setAttribute("aria-busy", "true");
        let status = link.qualityDetailStatus;
        if (!status) {
            status = document.createElement("span");
            status.className = "context";
            status.setAttribute("role", "status");
            link.after(status);
            link.qualityDetailStatus = status;
        }
        const indicator = document.createElement("span");
        indicator.className = "quality-detail-loading";
        indicator.setAttribute("aria-hidden", "true");
        const announcement = document.createElement("span");
        announcement.className = "visually-hidden";
        announcement.textContent = link.dataset.loading || "Loading details…";
        status.replaceChildren(indicator, announcement);
        pendingIndicator = {link, status, request};
        let opened = false;
        try {
            const incoming = preparedArticleDialog(link) ??
                await loadQualityDetail(url.href, id) ?? await refreshQualityDetail(link, url.href);
            if (!incoming) throw new Error("Quality detail unavailable");
            if (request !== intent || !link.isConnected) return;
            let dialog = document.getElementById(incoming.id);
            if (dialog !== incoming) {
                dialog?.close();
                dialog?.remove();
                (document.querySelector("[data-quality-results]") || document.body).append(incoming);
                dialog = incoming;
            }
            applyQualityDetailCohort(dialog, link);
            closedDetails.delete(dialog.id);
            initializeQualityAuthorship(dialog);
            dialog.dispatchEvent(new Event("quality-detail-open"));
            openers.set(dialog, link);
            link.focus();
            if (!dialog.open) dialog.showModal();
            opened = true;
        } catch {
            if (request === intent && link.isConnected)
                status.textContent = ` ${link.dataset.loadFailed || "Details could not load. Try again or open the link in a new tab."}`;
        } finally {
            if (request === intent) {
                link.removeAttribute("aria-busy");
                if (opened || !link.isConnected) status.textContent = "";
                if (pendingIndicator?.request === request) pendingIndicator = null;
            }
        }
    }, true);
    // Legacy pages retain inline dialogs; enhance each only when it is opened.
    document.addEventListener("click", async event => {
        const link = event.target.closest?.('a[aria-haspopup="dialog"]');
        if (!link || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey ||
                link.hasAttribute("data-quality-detail")) return;
        const dialog = document.getElementById(link.getAttribute("aria-controls"));
        if (dialog?.nodeName === "DIALOG") {
            applyQualityDetailCohort(dialog, link);
            initializeQualityAuthorship(dialog);
            dialog.dispatchEvent(new Event("quality-detail-open"));
            if (!dialog.open && dialog.classList?.contains("analysis-article-dialog")) {
                event.preventDefault();
                const request = ++intent;
                const preparation = prepareQualityActivities(dialog);
                if (preparation) await preparation;
                if (request !== intent || !link.isConnected || !dialog.isConnected || dialog.open) return;
                openers.set(dialog, link);
                dialog.showModal();
            }
        }
    }, true);
}

/** Read a raw sort key, preserving integer counts and unknown observations. */
function qualitySortValue(value, type) {
    if (value == null || value === "") return null;
    if (type === "number") return /^-?\d+$/.test(value) ? BigInt(value) : null;
    return value;
}

/** Compare raw integers, ISO dates, UTC timestamps, or localized text. */
export function compareValues(left, right, descending, locale, type) {
    const first = qualitySortValue(left, type);
    const second = qualitySortValue(right, type);
    if (first === second) return 0;
    if (first === null) return 1;
    if (second === null) return -1;
    const ordered = type === "number" || type === "date" ||
        (typeof first === "number" && typeof second === "number");
    const comparison = ordered
        ? (first < second ? -1 : 1)
        : String(first).localeCompare(String(second), locale);
    return descending ? -comparison : comparison;
}

/** Add sort buttons to data columns, leaving the row-number column alone. */
export function initializeQualitySort(headings, caption, sortBy) {
    for (const [index, heading] of headings.entries()) {
        if (index === 0) continue;
        const button = document.createElement("button");
        button.type = "button";
        button.className = "ui-table__table__sort-button";
        button.textContent = heading.textContent;
        button.title = caption?.replace("{caption}", heading.textContent) || heading.textContent;
        if (heading.title) {
            button.setAttribute("aria-description", heading.title);
            button.title += "\n" + heading.title;
        }
        button.addEventListener("click", () => sortBy(index, button));
        heading.replaceChildren(button);
    }
}

/** Reflect the active sort on the corresponding table header. */
export function updateQualitySort(headings, column, descending) {
    for (const [index, heading] of headings.entries()) {
        if (index === 0) continue;
        const direction = index === column
            ? (descending ? "descending" : "ascending") : "none";
        heading.setAttribute("aria-sort", direction);
    }
}

/** The selected preset and the custom field represent a single UTC day limit. */
function initializeRecentActivity(group) {
    if (!group) return;
    const input = group.querySelector('[name="active_days"]');
    const custom = group.querySelector('[value="custom"]');
    const selected = () => group.querySelector('[name="activity"]:checked').value;
    function update() {
        input.required = custom.checked;
        if (!custom.checked && !input.validity.valid) input.value = "";
    }
    input.addEventListener("input", () => {
        custom.checked = true;
        update();
    });
    group.addEventListener("change", update);
    update();
    return {
        draft: () => [selected(), input.value].join("/"),
        days() {
            const value = selected();
            if (value === "any") return;
            return value === "custom" ? input.valueAsNumber : Number(value);
        },
        label(days) {
            return days === 1 ? group.dataset.one : group.dataset.days.replace("{days}", days);
        },
        reset() {
            group.querySelector('[value="any"]').checked = true;
            input.value = "";
            update();
        },
    };
}

/** Keep draft inputs, submitted filters and the visible table's filters separate. */
function initializeContributionPeriod(period, change) {
    const wrapper = period.closest(".contribution-filters");
    const applied = wrapper.querySelector("[data-contribution-applied]");
    const separator = period.querySelector(".quality-history-date-fields > span").textContent;
    const {start, end} = initializeDateRange(period);
    const activity = initializeRecentActivity(period.querySelector("[data-recent-activity]"));
    const submit = period.querySelector("button[type=submit]");
    const clear = period.querySelector("[data-contribution-clear]");
    let submitted;
    let range = "", notice = "", incomplete = false;

    function announce() {
        const showing = notice && period.dataset.showing
            ? period.dataset.showing.replace("{period}", range || period.dataset.allDates)
            : range;
        applied.textContent = [notice, showing, incomplete && period.dataset.incomplete].filter(Boolean).join(" ");
        applied.hidden = !applied.textContent;
    }

    function request(button, bounds) {
        if (button.disabled) return;
        submitted = {bounds, reset: button === clear, from: start.value, to: end.value, activity: activity?.draft()};
        notice = period.dataset.loading;
        announce();
        return change(button);
    }

    function failed() {
        if (!submitted) return false;
        submitted = undefined;
        notice = period.dataset.failed;
        announce();
        return true;
    }

    period.addEventListener("submit", event => {
        if (event.defaultPrevented) return;
        event.preventDefault();
        const bounds = {};
        if (start.value) bounds.contribution_from = start.value;
        if (end.value) bounds.contribution_to = end.value;
        const days = activity?.days();
        if (days !== undefined) bounds.active_days = days;
        void request(submit, bounds);
    });
    clear.addEventListener("click", () => request(clear, {}));
    wrapper.hidden = false;
    return {
        get requested() { return submitted?.bounds; },
        failed,
        setLoading(loading) {
            submit.disabled = clear.disabled = loading;
            // A replacement article search can fail before it reaches the contributor table.
            if (!loading) failed();
        },
        show(bounds, partial) {
            if (submitted?.bounds === bounds) {
                if (submitted.reset && submitted.from === start.value && submitted.to === end.value &&
                        submitted.activity === activity?.draft()) {
                    period.reset();
                    activity?.reset();
                }
                submitted = undefined;
                notice = "";
            }
            const {contribution_from: from, contribution_to: to} = bounds;
            range = from || to ? `${from || "…"} ${separator} ${to || "…"} (UTC)` : "";
            if (bounds.active_days !== undefined) range = [range, activity.label(bounds.active_days)].filter(Boolean).join(" · ");
            incomplete = partial;
            announce();
        },
    };
}

/** Replace one contributor page at a time and retain its navigation controls. */
function initializePagedAuthorship(host, table, detail, form) {
    const body = table.tBodies[0];
    const headings = [...table.querySelectorAll("thead th")];
    // Article detail tables omit the main contributors field (query column 5).
    const columns = headings.map((_, index) => detail && index >= 5 ? index + 1 : index);
    const controls = detail ? JSON.parse(detail.dataset.controls) : {};
    const dialog = detail && host.closest("dialog");
    const period = detail ? null : host.closest("section")?.querySelector("[data-contribution-period]");
    let applied = {};
    const remotePages = createQualityPager(form, {
        detail, controls, available: () => host.isConnected && (!dialog || dialog.open),
    });
    let column = controls.column == null ? defaultAuthorSort(host, detail ? 4 : 3) : columns.indexOf(controls.column);
    let descending = controls.descending ?? true;
    let page = Number(detail?.dataset.page ?? 1);
    let total = Number(detail?.dataset.total ?? host.dataset.authorTotal);
    let pending;
    const status = document.createElement("p");
    status.className = "quality-page-status";
    status.setAttribute("role", "status");
    const title = table.caption?.textContent || host.dataset.pageSize;
    const nav = createLocalPager(title, [10, 20, 50, 100], host.dataset);
    const pager = initializeLocalPager(nav, () => page, (target, _byButton, button) => {
        page = target;
        void render(button);
    }, detail?.dataset.loadingPage || form?.dataset.loadingPage);
    const requestOptions = (bounds = applied) => ({
        view: detail ? "author" : "authors", page, size: Number(pager.size.value),
        column: columns[column], descending, ...bounds,
    });
    pager.size.value = detail?.dataset.size || "10";
    let visible = {column, descending, page, size: pager.size.value};
    if (detail) {
        detail.querySelector("[data-quality-native-pager]").replaceWith(nav);
        host.prepend(status);
    } else host.prepend(nav, status);
    const filters = period && initializeContributionPeriod(period, button => {
        page = 1;
        return render(button);
    });
    const requestedPeriod = () => filters?.requested ?? applied;
    showPage();
    remotePages.seed(requestOptions(), {
        rows: [...body.rows], dialogs: [...(detail?.querySelector("[data-quality-dialogs]")?.children || [])],
        page, total, html: true,
    });

    function showPage(incomplete = false) {
        const range = pageWindow(page, Number(pager.size.value), total);
        page = range.page;
        filters?.show(applied, incomplete);
        const empty = Object.keys(applied).length ? period.dataset.empty : host.dataset.authorEmpty;
        status.textContent = total || incomplete ? "" : empty || "";
        visible = {column, descending, page, size: pager.size.value, status: status.textContent};
        pager.show(range, body.rows.length, total);
        updateQualitySort(headings, column, descending);
    }

    function showResponse(response, bounds) {
        applyPageAtCurrentScroll(nav, () => {
            body.replaceChildren(...response.rows);
            refreshTableColumns(table);
            detail?.querySelector("[data-quality-dialogs]").replaceChildren(...response.dialogs);
            ({page, total} = response);
            applied = bounds;
            showPage(response.period_incomplete);
        });
    }

    function restore() {
        ({column, descending, page} = visible);
        pager.size.value = visible.size;
        pager.setPage(page);
        status.textContent = visible.status;
    }

    async function render(button) {
        if (filters && form.dataset.qualityChartsLoading) return restore();
        const bounds = requestedPeriod();
        pending?.abort();
        const request = new AbortController();
        pending = request;
        table.setAttribute("aria-busy", "true");
        status.textContent = "";
        pager.setLoading(true, button);
        try {
            const {response, shown} = await remotePages.load(requestOptions(bounds), request.signal);
            if (request.signal.aborted || !host.isConnected || (dialog && !dialog.open)) return;
            if (response.regex_error || response.query_error) throw new Error("Invalid contributor filter");
            showResponse(response, bounds);
            shown();
            return true;
        } catch {
            if (!request.signal.aborted && host.isConnected) {
                restore();
                if (!filters?.failed()) status.textContent = detail?.dataset.failed || form.dataset.pageFailed;
            }
        } finally {
            if (pending === request) {
                table.removeAttribute("aria-busy");
                pager.setLoading();
                pending = undefined;
            }
        }
    }
    initializeQualitySort(headings, host.dataset.sortCaption, (position, button) => {
        descending = column === position ? !descending : headings[position].dataset.firstSort === "descending";
        column = position;
        page = 1;
        void render(button);
    });
    if (filters) form.qualitySetAuthorsLoading = loading => {
        if (loading && pending) {
            pending.abort();
            restore();
        }
        filters.setLoading(loading);
    };
    if (!detail) form.qualityPrepareAuthors = async (selection, signal) => {
        const bounds = requestedPeriod();
        const options = {...requestOptions(bounds), page: 1};
        const {response, shown} = await remotePages.load(options, signal, selection);
        if (response.regex_error || response.query_error) throw new Error("Invalid contributor filter");
        return () => {
            if (signal.aborted || bounds !== requestedPeriod()) return;
            pending?.abort();
            column = columns.indexOf(options.column);
            descending = options.descending;
            pager.size.value = String(options.size);
            showResponse(response, bounds);
            shown();
        };
    };
    else dialog?.addEventListener("close", () => {
        if (dialog.open) return;
        pending?.abort();
        remotePages.clear();
    });
}

function defaultAuthorSort(host, fallback = 3) {
    return host.dataset.defaultSort ? Number(host.dataset.defaultSort.replace("column", "")) : fallback;
}

/** Add accessible sorting and pagination to each server-rendered directory. */
export function initializeQualityAuthorship(root = document) {
    initializeQualityDetails();
    if (typeof MutationObserver === "function" &&
            document.querySelector("[data-quality-results], [data-quality-edit-activity]")) initializeQualityActivities();
    for (const table of root.querySelectorAll(".analysis-editor-table[data-no-pagination]")) {
        if (root !== document || table.closest("dialog[open]"))
            initializeDetailColumns(table, "editors", table.closest(".table-scroll") || table);
    }
    for (const host of root.querySelectorAll("[data-quality-authorship-table]")) {
        const dialog = host.closest("dialog");
        if (root === document && dialog && !dialog.open) continue;
        const table = host.querySelector("table");
        if (!table || host.hasAttribute("data-table-enhanced")) continue;
        const detail = host.closest('[data-quality-page="author"]');
        const paged = host.dataset.authorTotal !== undefined;
        const form = document.querySelector("[data-quality-matrix]");
        if (paged && !form?.qualitySelection) continue;
        host.setAttribute("data-table-enhanced", "");
        function columns() {
            if (dialog) {
                const key = host.hasAttribute("data-quality-unfiltered") ? "author-profile" : "author-articles";
                initializeDetailColumns(table, key, detail || host);
            } else initializeTableColumns(document.querySelector('[data-column-settings="contributors"]'), table);
        }
        if (detail || paged) {
            initializePagedAuthorship(host, table, detail, form);
            columns();
            continue;
        }
        const tbody = table.querySelector("tbody");
        const headings = [...table.querySelectorAll("thead th")];
        const originalRows = [...tbody.rows];
        const locale = document.documentElement.lang;
        const defaultColumn = defaultAuthorSort(host);
        let column = defaultColumn;
        let descending = true;
        let page = 1;
        const title = table.caption?.textContent || host.dataset.pageSize;
        const nav = createLocalPager(title, [10, 20, 50], host.dataset);
        const pager = initializeLocalPager(nav, () => page, target => {
            page = target;
            applyPageAtCurrentScroll(nav, render);
        });
        host.prepend(nav);

        /** Reorder existing escaped cells and show only the selected page. */
        function render() {
            originalRows.forEach(row => {row.hidden = true;});
            const type = headings[column].dataset.sortType;
            const rows = originalRows.filter(row => row.dataset.cohort !== "0").sort((left, right) =>
                compareValues(
                    originalCells(left)[column].dataset.sort,
                    originalCells(right)[column].dataset.sort,
                    descending,
                    locale,
                    type,
                ));
            const range = pageWindow(page, Number(pager.size.value), rows.length);
            page = range.page;
            for (const [position, row] of rows.entries()) {
                row.hidden = position < range.start || position >= range.end;
                row.cells[0].textContent = String(position + 1);
                tbody.append(row);
            }
            updateQualitySort(headings, column, descending);
            pager.show(range, range.end - range.start, rows.length);
        }
        initializeQualitySort(headings, host.dataset.sortCaption, position => {
            descending = column === position ? !descending : headings[position].dataset.firstSort === "descending";
            column = position;
            page = 1;
            render();
        });
        if (!host.hasAttribute("data-quality-unfiltered")) {
            watchQualityCohort(host, () => {
                page = 1;
                render();
            });
        }
        if (dialog) {
            dialog.addEventListener("quality-detail-open", () => {
                column = defaultColumn;
                descending = true;
                page = 1;
                render();
            });
        }
        render();
        columns();
    }
}

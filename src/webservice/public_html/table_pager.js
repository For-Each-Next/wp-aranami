/** Provide browser table controls and enhance tables lacking their own pager. */
import { groupedNumber } from "./number_format.js";
import { applyPageAtCurrentScroll } from "./page_fragments.js";

const pageActions = ["first", "previous", "next", "last"];
const managed = [
    "[data-no-pagination]",
    "[data-quality-analysis]",
    "[data-quality-authorship-table]",
    "[data-execution-history]",
    ".dataset-preview-table",
    "#analysis-coverage-dialog",
    "#analysis-chart-articles",
    ".consistency-worklist",
].join(", ");
const pagers = new WeakMap();
const pagerGroup = ":is(.ui-table-pager__start, .ui-table-pager__center, .ui-table-pager__end)";
const responsivePager = ".ui-table-pager:has(> .ui-table-pager__start):has(> .ui-table-pager__center):has(> .ui-table-pager__end)";

function clampPage(page, pages) {
    return Math.max(1, Math.min(page, pages));
}

/** Find the one-based page and half-open row range for a positive page size. */
export function pageWindow(requestedPage, size, total) {
    const pages = Math.max(1, Math.ceil(total / size));
    const page = clampPage(requestedPage, pages);
    const start = (page - 1) * size;
    return {page, pages, start, end: Math.min(start + size, total)};
}

/** Build a localized page jump field for a browser-rendered pager. */
function createPageNumber(template, label) {
    const [prefix, tail] = template.split("{page}");
    const [separator, suffix] = tail.split("{total}");
    const current = document.createElement("label");
    current.className = "quality-page-number";
    const input = document.createElement("input");
    input.className = "cdx-text-input__input";
    input.type = "number";
    input.inputMode = "numeric";
    input.min = "1";
    input.setAttribute("aria-label", label);
    const total = document.createElement("span");
    total.setAttribute("data-quality-page-total", "");
    current.append(prefix, input, separator, total, suffix);
    return current;
}

/** Format the first and last items and the total for the current selection. */
export function formatPageRange(template, start, end, total) {
    return template
        .replace("{start}", groupedNumber(start))
        .replace("{end}", groupedNumber(end))
        .replace("{total}", groupedNumber(total));
}

function pageIcon(action) {
    const sheet = document.body?.dataset.tablePageIcons || "/assets/icons/report-icons.svg";
    const namespace = "http://www.w3.org/2000/svg";
    const wrapper = document.createElement("span");
    wrapper.className = "ui-icon";
    wrapper.setAttribute("aria-hidden", "true");
    const icon = document.createElementNS(namespace, "svg");
    icon.setAttribute("viewBox", "0 0 20 20");
    icon.setAttribute("focusable", "false");
    const use = document.createElementNS(namespace, "use");
    use.setAttribute("href", sheet + "#page-" + action);
    icon.append(use);
    wrapper.append(icon);
    return wrapper;
}

/** Create the standard browser pager with localized labels and size options. */
export function createLocalPager(title, sizes, labels) {
    const nav = document.createElement("nav");
    nav.className = "ui-table-pager";
    nav.setAttribute("aria-label", title);
    nav.dataset.pageStatus = labels.pageStatus;
    const size = document.createElement("select");
    for (const count of sizes) {
        const option = document.createElement("option");
        option.value = String(count);
        option.textContent = String(count);
        size.append(option);
    }
    const label = document.createElement("label");
    label.className = "ui-table-pager__start";
    label.append(labels.pageSize + " ", size);
    const status = document.createElement("span");
    status.className = "ui-table-pager__center";
    status.setAttribute("role", "status");
    const range = document.createElement("span");
    range.className = "ui-table-pager__range";
    status.append(range);
    const actions = document.createElement("div");
    actions.className = "ui-table-pager__end";
    for (const action of pageActions) {
        const button = document.createElement("button");
        button.className = "ui-button ui-button--icon-only";
        button.type = "button";
        button.dataset.pageAction = action;
        button.setAttribute("aria-label", labels[action]);
        button.title = labels[action];
        button.append(pageIcon(action));
        actions.append(button);
        if (action === "previous") actions.append(createPageNumber(labels.pageNumber, labels.goToPage));
    }
    nav.append(label, status, actions);
    return nav;
}

/** Bind navigation to the requested page and show only committed page ranges.
 *
 * `goToPage` receives a one-based page, whether a button initiated it, and the button if present.
 * The caller owns table data, request cancellation and when to publish a result.
 */
export function initializeLocalPager(nav, requestedPage, goToPage, loadingMessage) {
    const size = nav.querySelector("select");
    const rangeGroup = nav.querySelector(".ui-table-pager__center");
    let status = rangeGroup.querySelector(".ui-table-pager__range");
    if (!status) {
        status = document.createElement("span");
        status.className = "ui-table-pager__range";
        status.textContent = rangeGroup.textContent;
        rangeGroup.replaceChildren(status);
    }
    const input = nav.querySelector(".quality-page-number input");
    const totalPages = nav.querySelector("[data-quality-page-total]");
    const buttons = pageActions.map(action => nav.querySelector(`[data-page-action="${action}"]`));
    let pages = 1;
    let inputPage = 1;
    let loadingControl;
    let announcement;
    if (loadingMessage) {
        announcement = document.createElement("span");
        announcement.className = "visually-hidden";
        announcement.setAttribute("role", "status");
        nav.append(announcement);
    }

    function setPage(page) {
        inputPage = page;
        input.value = String(page);
    }

    function jump() {
        const requested = input.valueAsNumber;
        const destination = Number.isFinite(requested) ? clampPage(Math.trunc(requested), pages) : inputPage;
        const changed = destination !== inputPage;
        setPage(destination);
        if (changed) goToPage(destination, false);
    }

    input.addEventListener("change", jump);
    input.addEventListener("keydown", event => {
        if (event.key === "Enter") {
            event.preventDefault();
            jump();
        }
    });
    size.addEventListener("change", () => goToPage(1, false));
    buttons.forEach((button, index) => button.addEventListener("click", () => {
        const current = requestedPage();
        goToPage(clampPage([1, current - 1, current + 1, pages][index], pages), true, button);
    }));

    return {
        size, status, setPage,
        /** Show request progress on a button or the committed range. */
        setLoading(active, button) {
            loadingControl?.removeAttribute("data-quality-page-loading");
            loadingControl = active ? button || rangeGroup : null;
            loadingControl?.setAttribute("data-quality-page-loading", "");
            if (announcement) announcement.textContent = active ? loadingMessage : "";
        },
        show(range, count, total) {
            pages = range.pages;
            setPage(range.page);
            input.max = String(pages);
            const pageCount = groupedNumber(pages);
            if (totalPages.textContent !== pageCount) totalPages.textContent = pageCount;
            const template = nav.dataset.pageStatus;
            const label = formatPageRange(template, total ? range.start + 1 : 0, range.start + count, total);
            if (status.textContent !== label) status.textContent = label;
            const widest = formatPageRange(template, total, total, total);
            if (rangeGroup.dataset.pageRangeWidth !== widest) rangeGroup.dataset.pageRangeWidth = widest;
            const focused = document.activeElement;
            buttons[0].disabled = buttons[1].disabled = range.page === 1;
            buttons[2].disabled = buttons[3].disabled = range.page === pages;
            if (buttons.includes(focused) && focused.disabled) input.focus({preventScroll: true});
        },
    };
}

/** Create one pager and keep its controls available for empty results. */
function attachPager(table, labels) {
    if (table.closest(managed)) return;
    const existing = pagers.get(table);
    if (existing) { existing(); return; }
    const caption = table.caption?.textContent.trim() || table.parentElement.getAttribute("aria-label");
    const nav = createLocalPager(caption || labels.pageSize, [10, 20, 50, 100], labels);
    let page = 1;
    const pager = initializeLocalPager(nav, () => page, target => {
        page = target;
        applyPageAtCurrentScroll(nav, render);
    });

    function render() {
        if (!nav.isConnected) {
            const wrapper = table.closest(".table-scroll, .ui-table__table-wrapper") || table;
            if (table.matches(".operations-table, .publication-table")) wrapper.before(nav);
            else {
                const footer = document.createElement("div");
                footer.className = "ui-table__footer";
                footer.append(nav);
                wrapper.after(footer);
            }
        }
        const rows = [...table.tBodies].flatMap(body => [...body.rows]);
        const range = pageWindow(page, Number(pager.size.value), rows.length);
        page = range.page;
        rows.forEach((row, index) => {
            const hidden = index < range.start || index >= range.end;
            if (row.hidden !== hidden) row.hidden = hidden;
        });
        pager.show(range, range.end - range.start, rows.length);
    }
    pagers.set(table, render);
    render();
}

/** Measure the intrinsic control groups at the pager's own width. */
function fitPager(nav) {
    const width = nav.getBoundingClientRect().width;
    if (width === 0) return;
    const gap = parseFloat(getComputedStyle(nav).columnGap);
    const [start, range, actions] = [...nav.querySelectorAll(`:scope > ${pagerGroup}`)]
        .map(group => group.getBoundingClientRect().width);
    const firstRow = start + gap + range;
    const rows = firstRow + gap + actions <= width ? "1" : firstRow <= width ? "2" : "3";
    if (nav.dataset.pagerRows !== rows) nav.dataset.pagerRows = rows;
}

/** Enhance native and subsequently opened dialog tables in one place. */
export function initializeTablePagers() {
    const authored = document.body?.dataset.tablePageLabels;
    if (!authored || document.body.dataset.tablePagersReady || typeof MutationObserver !== "function") return;
    document.body.dataset.tablePagersReady = "true";
    const [pageSize, pageStatus, first, previous, next, last, pageNumber, goToPage] = JSON.parse(authored);
    const labels = {pageSize, pageStatus, first, previous, next, last, pageNumber, goToPage};
    const sizes = typeof ResizeObserver === "function" ? new ResizeObserver(entries => {
        const changed = new Set(entries.map(({target}) => target.closest(responsivePager)));
        for (const nav of changed) if (nav?.isConnected) fitPager(nav);
    }) : null;
    function watchPagers(root, method) {
        if (!sizes) return;
        const footers = root.matches(responsivePager) ? [root] : root.querySelectorAll(responsivePager);
        for (const nav of footers) {
            sizes[method](nav);
            for (const group of nav.querySelectorAll(`:scope > ${pagerGroup}`)) sizes[method](group);
        }
    }
    function enhance(root) {
        if (root.matches?.("table")) attachPager(root, labels);
        for (const table of root.querySelectorAll?.("table") || []) attachPager(table, labels);
        watchPagers(root, "observe");
    }
    enhance(document.body);
    const observer = new MutationObserver(records => {
        const dirty = new Set();
        for (const record of records) {
            const table = record.target.closest?.("table");
            if (table) dirty.add(table);
            for (const node of record.addedNodes) if (node.nodeType === 1) enhance(node);
            for (const node of record.removedNodes) {
                if (node.nodeType !== 1) continue;
                if (!node.isConnected) watchPagers(node, "unobserve");
                if (node.matches(".ui-table-pager, .ui-table__footer")) {
                    const table = record.target.querySelector("table");
                    if (table) dirty.add(table);
                }
            }
        }
        for (const table of dirty) if (table.isConnected) attachPager(table, labels);
    });
    observer.observe(document.body, {childList: true, subtree: true, attributes: true, attributeFilter: ["hidden"]});
}

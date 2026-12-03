/** Page native article and event tables using their canonical GET routes. */
import {
    applyPageAtCurrentScroll, canLoadPageFragments, createAdjacentPageCache, fragmentURL,
    loadFragmentPage, showPageFailure, siblingPageNumbers,
} from "./page_fragments.js";
import {groupedNumber} from "./number_format.js";
import {formatPageRange, pageWindow} from "./table_pager.js";

const sortFields = ["sort", "order"];
const sortLink = "thead a.ui-table__table__sort-button";

function formURL(form) {
    const url = new URL(form.action);
    url.search = new URLSearchParams(new FormData(form));
    return url;
}

function copyParameters(from, to, names) {
    for (const name of names) {
        if (from.searchParams.has(name)) to.searchParams.set(name, from.searchParams.get(name));
        else to.searchParams.delete(name);
    }
}

/** Keep draft filters intact and carry the current selection to related links. */
function updateSelection(url, path, fields) {
    for (const form of document.querySelectorAll("main form[method=get]")) {
        if (form.closest(".ui-table-pager") || !fragmentURL(form.action, path)) continue;
        for (const name of ["size", ...sortFields]) hiddenField(form, name, url.searchParams.get(name));
    }
    for (const link of document.querySelectorAll(".language-switcher a[lang], main a[href]")) {
        const href = link.getAttribute("href");
        if (!href || href.startsWith("#") || link.closest(".ui-table-pager")) continue;
        const dest = fragmentURL(href, path);
        if (!dest?.search) continue;
        const names = ["size"];
        if (!link.matches(sortLink) && !link.closest("form")) names.push(...sortFields);
        if (link.closest(".language-switcher")) names.push(...fields);
        copyParameters(url, dest, names);
        link.setAttribute("href", dest.pathname + dest.search + dest.hash);
    }
}

/** Synchronize one native form field without disturbing unfinished filter edits. */
function hiddenField(form, name, value) {
    let input = form.elements.namedItem(name);
    if (!value) {
        input?.remove();
        return;
    }
    if (!input) {
        input = document.createElement("input");
        input.type = "hidden";
        input.name = name;
        form.append(input);
    }
    input.value = value;
}

/** Keep link destinations available to keyboard users, modified clicks and copying. */
function updateAction(control, url) {
    const action = control.dataset.nativeAction;
    if (Boolean(url) !== control.matches("a")) {
        const next = document.createElement(url ? "a" : "button");
        next.textContent = control.textContent;
        next.dataset.nativeAction = action;
        next.className = "ui-button";
        if (url) {
            next.classList.add("ui-button--fake-button", "ui-button--fake-button--enabled");
            next.setAttribute("aria-label", next.textContent);
            if (action === "previous") next.rel = "prev";
            if (action === "next") next.rel = "next";
        } else {
            next.type = "button";
            next.disabled = true;
        }
        control.replaceWith(next);
        control = next;
    }
    if (url) control.href = url.href;
}

/** Retain a row with the local dialogs its links open, sharing repeated contributor details. */
function captureRows(rows, source) {
    const host = source.querySelector("[data-paged-dialogs]");
    const copies = new Map();
    return Array.from(rows, row => {
        const dialogs = [];
        if (host) {
            for (const link of row.querySelectorAll("a[aria-haspopup=dialog][aria-controls]")) {
                const id = link.getAttribute("aria-controls");
                if (!copies.has(id)) {
                    const dialog = source.getElementById(id);
                    if (dialog?.localName !== "dialog" || dialog.parentElement !== host ||
                            dialog.querySelector("script, iframe, object, embed")) throw new Error("Invalid table dialog");
                    copies.set(id, document.importNode(dialog, true));
                }
                dialogs.push(copies.get(id));
            }
        }
        return {row: document.importNode(row, true), dialogs};
    });
}

/** Keep only the rows for this table. Each workspace table has its own page field. */
function pagedTable(root, fields) {
    const nav = root.querySelector(".ui-table-pager");
    const input = nav.querySelector("input[type=number]");
    const select = nav.querySelector("select");
    const body = root.querySelector("tbody");
    const headings = [...root.querySelectorAll(sortLink)];
    const field = root.dataset.pagedTable;
    const canonical = formURL(input.form);
    const batchSize = Math.max(...Array.from(select.options, option => Number(option.value)));
    const [, rangeMessage] = JSON.parse(document.body.dataset.tablePageLabels);
    let page = Number(input.defaultValue);
    let size = Number(select.value);
    let total = Number(root.dataset.total);
    function urlFor(number, count) {
        const url = new URL(canonical);
        url.searchParams.set(field, number);
        url.searchParams.set("size", count);
        return url;
    }
    function readPage(doc, target, speculative = false) {
        const region = doc.querySelector(`[data-paged-table="${field}"]`);
        const pager = region?.querySelector(".ui-table-pager");
        const rows = region?.querySelector("tbody")?.rows;
        const count = Number(region?.dataset.total);
        const range = pageWindow(target.page, target.size, count);
        if (doc.documentElement.lang !== document.documentElement.lang || !Number.isSafeInteger(count) ||
                count < 0 || !rows || rows.length !== range.end - range.start ||
                Number(pager?.querySelector("input[type=number]")?.value) !== range.page ||
                Number(pager?.querySelector("select")?.value) !== target.size ||
                region.querySelector("script, iframe, object, embed")) throw new Error("Invalid table page");
        if (!speculative || range.page === target.page)
            return {rows: captureRows(rows, doc), total: count, generation: region.dataset.generation};
    }
    const cache = createAdjacentPageCache(async (target, signal, speculative) => {
        const doc = await loadFragmentPage(urlFor(target.page, target.size), signal, speculative);
        return readPage(doc, target, speculative);
    }, {
        key: target => `${target.size}/${target.page}`,
        identity: result => `${result.generation || ""}/${result.total}`,
        lifetime: 60000,
        available: () => root.isConnected,
    });
    function remember(result) {
        const neighbors = siblingPageNumbers(page, size, total, batchSize)
            .map(number => ({page: number, size: batchSize}));
        cache.show({page, size}, result, neighbors);
    }
    let visible = captureRows(body.rows, document);
    remember({rows: visible, total, generation: root.dataset.generation});

    return {
        root, field, nav, clear: cache.clear,
        get dialogs() { return visible.flatMap(entry => entry.dialogs); },
        async read(url, signal, sortedDocument) {
            const count = Number(url.searchParams.get("size") || 10);
            const number = Number(url.searchParams.get(field) || 1);
            if (sortedDocument) {
                const next = [...sortedDocument.querySelectorAll(`[data-paged-table="${field}"] ${sortLink}`)];
                if (next.length !== headings.length) throw new Error("Invalid sort columns");
                const columns = next.map(link => {
                    const destination = fragmentURL(link.getAttribute("href"), canonical.pathname);
                    if (!destination) throw new Error("Invalid sort link");
                    return {href: destination.href, order: link.closest("th").getAttribute("aria-sort")};
                });
                return {...readPage(sortedDocument, {page: number, size: count}), columns};
            }
            if (count === size && number === page) return;
            if (![...select.options].some(option => Number(option.value) === count) ||
                    !Number.isSafeInteger(number) || number < 1) throw new Error("Invalid table destination");
            const start = (number - 1) * count;
            return cache.read({page: number, size: count}, signal, {
                target: {page: Math.floor(start / batchSize) + 1, size: batchSize},
                select(batch) {
                    const offset = pageWindow(number, count, batch.total).start % batchSize;
                    return {...batch, rows: batch.rows.slice(offset, offset + count)};
                },
            });
        },
        show(url, result, reordered) {
            if (reordered) {
                cache.clear();
                copyParameters(url, canonical, sortFields);
                headings.forEach((link, index) => {
                    const {href, order} = result.columns[index];
                    link.href = href;
                    const cell = link.closest("th");
                    if (order) cell.setAttribute("aria-sort", order);
                    else cell.removeAttribute("aria-sort");
                });
            }
            size = Number(url.searchParams.get("size") || 10);
            if (result) total = result.total;
            const range = pageWindow(Number(url.searchParams.get(field) || 1), size, total);
            page = range.page;
            if (result) {
                visible = result.rows;
                body.replaceChildren(...visible.map(entry => document.importNode(entry.row, true)));
                root.dataset.total = String(total);
                remember(result);
            }
            nav.dataset.size = select.value = String(size);
            hiddenField(input.form, "size", String(size));
            for (const peer of [...sortFields, ...fields.filter(name => name !== field)]) {
                for (const form of nav.querySelectorAll("form")) hiddenField(form, peer, url.searchParams.get(peer));
            }
            input.defaultValue = input.value = String(page);
            input.max = String(range.pages);
            const pages = groupedNumber(range.pages);
            input.setAttribute("aria-description", nav.dataset.pageDescription.replace("{page}", page).replace("{total}", pages));
            nav.querySelector("[data-quality-page-total]").textContent = pages;
            const status = nav.querySelector(".ui-table-pager__center");
            status.dataset.pageRangeWidth = formatPageRange(rangeMessage, total, total, total);
            status.querySelector(".ui-table-pager__range").textContent = formatPageRange(rangeMessage, total ? range.start + 1 : 0, range.end, total);
            const destinations = {first: 1, previous: page - 1, next: page + 1, last: range.pages};
            for (const control of nav.querySelectorAll("[data-native-action]")) {
                const target = destinations[control.dataset.nativeAction];
                const dest = formURL(input.form);
                dest.searchParams.set(field, target);
                updateAction(control, target !== page && target > 0 && target <= range.pages ? dest : null);
            }
        },
    };
}

/** Commit all tables sharing a page size together, keeping unrelated content and focus. */
export function initializePagedTables() {
    if (!canLoadPageFragments()) return;
    const roots = [...document.querySelectorAll("[data-paged-table]")].filter(root => root.querySelector(".ui-table-pager"));
    if (!roots.length) return;
    const fields = roots.map(root => root.dataset.pagedTable);
    const tables = roots.map(root => pagedTable(root, fields));
    const dialogs = document.querySelector("[data-paged-dialogs]");
    const path = new URL(tables[0].nav.querySelector("form").action).pathname;
    let displayed = new URL(location.href);
    let pending;
    let loading;
    async function navigate(url, push, nav, control) {
        pending?.abort();
        const request = new AbortController();
        pending = request;
        const focused = document.activeElement;
        nav.setAttribute("aria-busy", "true");
        loading?.removeAttribute("data-quality-page-loading");
        loading = control || nav.querySelector(".ui-table-pager__center");
        loading.setAttribute("data-quality-page-loading", "");
        try {
            const reordered = sortFields.some(name => url.searchParams.get(name) !== displayed.searchParams.get(name));
            const sortedDocument = reordered ? await loadFragmentPage(url, request.signal) : null;
            request.signal.throwIfAborted();
            const results = await Promise.all(tables.map(table => table.read(url, request.signal, sortedDocument)));
            if (request.signal.aborted) return;
            applyPageAtCurrentScroll(nav, () => {
                tables.forEach((table, i) => table.show(url, results[i], reordered));
                if (dialogs && results.some(Boolean)) {
                    const needed = new Map(tables.flatMap(table => table.dialogs).map(dialog => [dialog.id, dialog]));
                    for (const current of [...dialogs.children]) {
                        if (reordered && !current.open) current.remove();
                        else if (!needed.delete(current.id)) current.remove();
                    }
                    for (const dialog of needed.values()) dialogs.append(document.importNode(dialog, true));
                }
            });
            updateSelection(url, path, fields);
            if (push && url.href !== location.href) history.pushState(null, "", url);
            displayed = url;
            if (!focused.isConnected && document.activeElement === document.body)
                nav.querySelector("input[type=number]").focus({preventScroll: true});
        } catch {
            if (!request.signal.aborted) {
                showPageFailure(nav);
                if (!push) history.replaceState(null, "", displayed);
            }
        } finally {
            if (pending === request) {
                pending = undefined;
                loading.removeAttribute("data-quality-page-loading");
                for (const table of tables) table.nav.removeAttribute("aria-busy");
            }
        }
    }
    for (const {root, nav} of tables) {
        root.addEventListener("click", event => {
            const link = event.target.closest(`.ui-table-pager a[href], ${sortLink}`);
            if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey ||
                    event.altKey || event.shiftKey || (link.target && link.target !== "_self") || link.hasAttribute("download")) return;
            const url = fragmentURL(link.href, path);
            if (!url) return;
            event.preventDefault();
            void navigate(url, true, nav, link);
        });
        nav.addEventListener("submit", event => {
            event.preventDefault();
            void navigate(formURL(event.target), true, nav);
        });
    }
    window.addEventListener("popstate", () => {
        const url = fragmentURL(location.href, path);
        if (url && url.search !== displayed.search) {
            const table = tables.find(table => new URL(table.nav.querySelector("form").action).hash === url.hash);
            void navigate(url, false, table?.nav || tables[0].nav);
        } else pending?.abort();
    });
    window.addEventListener("pagehide", () => {
        pending?.abort();
        for (const table of tables) table.clear();
    });
}

initializePagedTables();

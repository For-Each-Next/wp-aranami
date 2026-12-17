/** Update native results tables using their canonical GET routes. */
import {
    applyPageAtCurrentScroll, canLoadPageFragments, createAdjacentPageCache, fragmentURL,
    loadFragmentPage, pageReadSignal, showPageFailure, tablePageWindow,
} from "./page_fragments.js";
import {groupedNumber} from "./number_format.js";
import {initializeTableColumns} from "./table_columns.js";
import {formatPageRange, pageWindow} from "./table_pager.js";

const sortFields = ["sort", "order"];
const sortLink = "thead a.ui-table__table__sort-button";
const titleFields = ["title", "regex", "case_sensitive", "script_sensitive"];

function formURL(form) {
    const url = new URL(form.action, location.href);
    url.search = new URLSearchParams(new FormData(form));
    return url;
}

function copyParameters(from, to, names) {
    for (const name of names) {
        to.searchParams.delete(name);
        for (const value of from.searchParams.getAll(name)) to.searchParams.append(name, value);
    }
}

function linkDestination(event, link, path) {
    if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey ||
            event.altKey || event.shiftKey || (link.target && link.target !== "_self") || link.hasAttribute("download")) return null;
    return fragmentURL(link.href, path);
}

function carrySelection(link, url, fields) {
    const destination = fragmentURL(link.getAttribute("href"), url.pathname);
    if (!destination) return;
    copyParameters(url, destination, fields);
    link.setAttribute("href", destination.pathname + destination.search + destination.hash);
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

/** Keep repeated selected values in native GET forms. */
function updateHiddenFilters(form, parameters, fields) {
    for (const input of form.querySelectorAll("input[type=hidden]")) {
        if (fields.includes(input.name)) input.remove();
    }
    for (const [name, value] of parameters) {
        if (!fields.includes(name)) continue;
        const input = document.createElement("input");
        input.type = "hidden";
        input.name = name;
        input.value = value;
        form.append(input);
    }
}

function updateTitleError(form, message) {
    const feedback = form.querySelector("[data-paged-title-error]");
    if (!feedback) return;
    const input = form.elements.namedItem("title");
    feedback.textContent = message;
    input.parentElement.classList.toggle("cdx-text-input--status-error", Boolean(message));
    if (message) {
        input.setAttribute("aria-invalid", "true");
        input.setAttribute("aria-describedby", feedback.id);
    } else {
        input.removeAttribute("aria-invalid");
        input.removeAttribute("aria-describedby");
    }
}

/** Restore the applied selection for history navigation and clear filters. */
function updateSearchControls(form, nextForm, reset, fields, restore) {
    if (reset) {
        const nextReset = nextForm.querySelector("[data-paged-search-reset]");
        reset.hidden = nextReset.hidden;
        reset.href = nextReset.getAttribute("href");
    }
    if (!restore) return;

    const selection = new FormData(nextForm);
    for (const input of form.querySelectorAll("input:not([type=hidden])")) {
        if (input.type === "checkbox") input.checked = selection.getAll(input.name).includes(input.value);
        else input.value = selection.get(input.name) || "";
    }
    const hidden = new URLSearchParams(Array.from(nextForm.querySelectorAll("input[type=hidden]"),
        input => [input.name, input.value]));
    updateHiddenFilters(form, hidden, fields);
    if (reset && !reset.hidden) form.closest("details").open = true;
    form.dispatchEvent(new Event("paged-search-restored"));
}

/** Keep link destinations available to keyboard users, modified clicks and copying. */
function updateAction(control, url) {
    const action = control.dataset.nativeAction;
    if (Boolean(url) !== control.matches("a")) {
        const next = document.createElement(url ? "a" : "button");
        next.append(...control.childNodes);
        next.setAttribute("aria-label", control.getAttribute("aria-label"));
        next.title = control.title;
        next.dataset.nativeAction = action;
        next.className = "ui-button ui-button--icon-only";
        if (url) {
            next.classList.add("ui-button--fake-button", "ui-button--fake-button--enabled");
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
function pagedTable(root) {
    const nav = root.querySelector(".ui-table-pager");
    const input = nav.querySelector("input[type=number]");
    const select = nav.querySelector("select");
    const body = root.querySelector("tbody");
    const results = root.querySelector("[data-paged-results]");
    const empty = root.querySelector("[data-paged-empty]");
    const headings = [...root.querySelectorAll(sortLink)];
    const field = root.dataset.pagedTable;
    const sizeField = select.name;
    const defaultSize = Number(select.options[0].value);
    const canonical = formURL(input.form);
    const batchSize = Math.max(...Array.from(select.options, option => Number(option.value)));
    const [, rangeMessage] = JSON.parse(document.body.dataset.tablePageLabels);
    let page = Number(input.defaultValue);
    let size = Number(select.value);
    let total = Number(root.dataset.total);
    function urlFor(number, count) {
        const url = new URL(canonical);
        url.searchParams.set(field, number);
        url.searchParams.set(sizeField, count);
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
    function remember(result, initial = false) {
        const {neighbors, keep} = tablePageWindow(page, size, total, batchSize, initial);
        cache.show({page, size}, result, neighbors, keep);
    }
    let visible = captureRows(body.rows, document);
    remember({rows: visible, total, generation: root.dataset.generation}, true);

    return {
        root, field, sizeField, nav, clear: cache.clear,
        get dialogs() { return visible.flatMap(entry => entry.dialogs); },
        async read(url, signal, pageDocument) {
            const count = Number(url.searchParams.get(sizeField) || defaultSize);
            const number = Number(url.searchParams.get(field) || 1);
            if (pageDocument) {
                const result = readPage(pageDocument, {page: number, size: count});
                const region = pageDocument.querySelector(`[data-paged-table="${field}"]`);
                const next = [...region.querySelectorAll(sortLink)];
                if (next.length !== headings.length) throw new Error("Invalid sort columns");
                const columns = next.map(link => {
                    const destination = fragmentURL(link.getAttribute("href"), canonical.pathname);
                    if (!destination) throw new Error("Invalid sort link");
                    return {href: destination.href, order: link.closest("th").getAttribute("aria-sort")};
                });
                return {...result, columns};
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
        show(url, result, fields) {
            const peers = fields.filter(name => name !== field && name !== sizeField);
            copyParameters(url, canonical, peers);
            if (result?.columns) {
                cache.clear();
                headings.forEach((link, index) => {
                    const {href, order} = result.columns[index];
                    link.href = href;
                    const cell = link.closest("th");
                    if (order) cell.setAttribute("aria-sort", order);
                    else cell.removeAttribute("aria-sort");
                });
            }
            size = Number(url.searchParams.get(sizeField) || defaultSize);
            if (result) total = result.total;
            const range = pageWindow(Number(url.searchParams.get(field) || 1), size, total);
            page = range.page;
            if (result) {
                visible = result.rows;
                body.replaceChildren(...visible.map(entry => document.importNode(entry.row, true)));
                root.dataset.total = String(total);
                remember(result);
                if (results) {
                    results.hidden = total === 0;
                    empty.hidden = total !== 0;
                }
            }
            nav.dataset.size = select.value = String(size);
            hiddenField(input.form, sizeField, String(size));
            for (const form of nav.querySelectorAll("form")) updateHiddenFilters(form, url.searchParams, peers);
            for (const link of headings) carrySelection(link, url, peers.filter(name => !sortFields.includes(name)));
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

/** Change one checkbox group without submitting the user's draft. */
function initializeChoiceActions() {
    for (const actions of document.querySelectorAll("[data-choice-actions]")) {
        const group = actions.closest("fieldset");
        const boxes = [...group.querySelectorAll("input[type=checkbox]")];
        if (!boxes.length) continue;
        const name = boxes[0].name;
        actions.addEventListener("click", event => {
            const button = event.target.closest("button");
            if (!button) return;
            for (const box of boxes) {
                box.checked = button.value === "invert" ? !box.checked : button.value === "all";
            }
        });
        // Omit fully checked groups and send the native empty marker only when needed.
        group.form.addEventListener("formdata", ({formData}) => {
            const selected = boxes.filter(box => box.checked);
            formData.delete(name);
            if (!selected.length) formData.set(name, "none");
            else if (selected.length < boxes.length) {
                for (const box of selected) formData.append(name, box.value);
            }
        });
    }
}

/** Apply the requested result and carry its selection to the other controls on the route. */
export function initializePagedTables() {
    initializeChoiceActions();
    const roots = [...document.querySelectorAll("[data-paged-table]")].filter(root => root.querySelector(".ui-table-pager"));
    // Capture canonical rows and sort links before applying the reader's column order.
    const tables = canLoadPageFragments() ? roots.map(pagedTable) : [];
    for (const root of roots) {
        const settings = root.querySelector("[data-column-settings]");
        if (settings) initializeTableColumns(settings, root.querySelector("table"));
    }
    if (!tables.length) return;
    const searches = tables.flatMap(table => {
        const attribute = table.field === "article_page" ? "data-paged-article-search" : "data-paged-search";
        const selector = `form[${attribute}]`;
        const form = document.querySelector(selector);
        if (!form) return [];
        const progress = table.field === "article_page" ? "[data-paged-article-progress]" : "[data-paged-search-progress]";
        return [{table, selector, form, fields: form.getAttribute(attribute).split(" "),
            progress: document.querySelector(progress),
            error: form.querySelector("[data-paged-search-error]"),
            reset: form.querySelector("[data-paged-search-reset]")}];
    });
    const fields = [...new Set([
        ...sortFields, ...tables.flatMap(table => [table.field, table.sizeField]),
        ...searches.flatMap(search => search.fields),
    ])];
    const dialogs = document.querySelector("[data-paged-dialogs]");
    const path = new URL(tables[0].nav.querySelector("form").action).pathname;
    let displayed = new URL(location.href);
    let pending;
    let finishLoading;

    async function navigate(url, push, table, control, requestedSearch) {
        pending?.abort();
        const request = new AbortController();
        pending = request;
        const focused = document.activeElement;
        const changed = name => JSON.stringify(url.searchParams.getAll(name)) !== JSON.stringify(displayed.searchParams.getAll(name));
        const changedSearches = searches.filter(search => search === requestedSearch || search.fields.some(changed));
        const search = requestedSearch || changedSearches[0];
        const nav = table.nav;
        const busy = search?.table.root || nav;
        const loading = control || nav.querySelector(".ui-table-pager__center");
        finishLoading?.();
        busy.setAttribute("aria-busy", "true");
        if (search) {
            search.progress.hidden = false;
            search.error.textContent = "";
            updateTitleError(search.form, "");
        } else loading.setAttribute("data-quality-page-loading", "");
        finishLoading = () => {
            busy.removeAttribute("aria-busy");
            if (search) search.progress.hidden = true;
            else loading.removeAttribute("data-quality-page-loading");
        };
        try {
            const reordered = sortFields.some(changed);
            const pageDocument = reordered || search
                ? await loadFragmentPage(url, pageReadSignal(request.signal)) : null;
            request.signal.throwIfAborted();
            const nextForms = changedSearches.map(entry => {
                const nextForm = pageDocument.querySelector(entry.selector);
                const nextReset = nextForm?.querySelector("[data-paged-search-reset]");
                if (pageDocument.documentElement.lang !== document.documentElement.lang ||
                        !fragmentURL(nextForm?.getAttribute("action"), path) ||
                        (entry.reset && !fragmentURL(nextReset?.getAttribute("href"), path))) {
                    throw new Error("Invalid search form");
                }
                return nextForm;
            });
            const titleError = nextForms.map(form => form.querySelector("[data-paged-title-error]")?.textContent.trim()).find(Boolean);
            if (titleError && push && search) {
                // Never flag a newer draft with an earlier response.
                const draft = new FormData(search.form);
                if (titleFields.some(name => draft.get(name) !== url.searchParams.get(name))) return;
                updateTitleError(search.form, titleError);
                if (document.activeElement === focused) search.form.elements.namedItem("title")?.focus();
                return;
            }
            const results = await Promise.all(tables.map(entry => entry.read(url, request.signal,
                changedSearches.some(filter => filter.table === entry) || (reordered && entry.field === "page") ? pageDocument : null)));
            if (request.signal.aborted) return;
            applyPageAtCurrentScroll(search ? search.form.closest("details") : nav, () => {
                tables.forEach((entry, i) => entry.show(url, results[i], fields));
                if (dialogs && results.some(Boolean)) {
                    const needed = new Map(tables.flatMap(table => table.dialogs).map(dialog => [dialog.id, dialog]));
                    for (const current of [...dialogs.children]) {
                        if (reordered && !current.open) current.remove();
                        else if (!needed.delete(current.id)) current.remove();
                    }
                    for (const dialog of needed.values()) dialogs.append(document.importNode(dialog, true));
                }
                changedSearches.forEach((entry, i) => {
                    const restore = !push || (entry.reset && control === entry.reset);
                    updateSearchControls(entry.form, nextForms[i], entry.reset, entry.fields, restore);
                    updateTitleError(entry.form, nextForms[i].querySelector("[data-paged-title-error]")?.textContent.trim() || "");
                });
            });
            for (const entry of searches) {
                const retained = fields.filter(name => name !== entry.table.field && !entry.fields.includes(name));
                updateHiddenFilters(entry.form, url.searchParams, retained);
                if (entry.reset) carrySelection(entry.reset, url, retained);
            }
            for (const link of document.querySelectorAll(".language-switcher a[lang]")) carrySelection(link, url, fields);
            if (push && url.href !== location.href) history.pushState(null, "", url);
            displayed = url;
            if (document.activeElement === document.body || document.activeElement === focused) {
                if (search && (!focused.isConnected || focused.closest("[hidden]"))) {
                    const accordion = search.form.closest("details");
                    const target = accordion.open ? search.form.querySelector("button[type=submit]") : accordion.querySelector("summary");
                    target.focus({preventScroll: true});
                } else if (!focused.isConnected) {
                    nav.querySelector("input[type=number]").focus({preventScroll: true});
                }
            }
        } catch {
            if (!request.signal.aborted) {
                if (search) search.error.textContent = search.error.dataset.failed;
                else showPageFailure(nav);
                if (!push) history.replaceState(null, "", displayed);
            }
        } finally {
            if (pending === request) {
                pending = undefined;
                finishLoading();
                finishLoading = undefined;
            }
        }
    }
    for (const table of tables) {
        const {root, nav} = table;
        root.addEventListener("click", event => {
            const link = event.target.closest(`.ui-table-pager a[href], ${sortLink}`);
            const url = linkDestination(event, link, path);
            if (!url) return;
            event.preventDefault();
            void navigate(url, true, table, link);
        });
        nav.addEventListener("submit", event => {
            if (event.defaultPrevented) return;
            event.preventDefault();
            void navigate(formURL(event.target), true, table);
        });
    }
    for (const search of searches) {
        if (search.form.querySelector("[data-paged-title-error]")) {
            search.form.addEventListener("input", event => {
                if (titleFields.includes(event.target.name)) updateTitleError(search.form, "");
            });
        }
        search.form.addEventListener("submit", event => {
            if (event.defaultPrevented) return;
            event.preventDefault();
            const url = formURL(search.form);
            for (const field of search.fields) {
                if (url.searchParams.get(field) === "") url.searchParams.delete(field);
            }
            void navigate(url, true, search.table, event.submitter, search);
        });
        search.reset?.addEventListener("click", event => {
            const url = linkDestination(event, search.reset, path);
            if (!url) return;
            event.preventDefault();
            void navigate(url, true, search.table, search.reset, search);
        });
    }
    window.addEventListener("popstate", () => {
        const url = fragmentURL(location.href, path);
        if (url && url.search !== displayed.search) {
            const table = tables.find(table => new URL(table.nav.querySelector("form").action).hash === url.hash);
            void navigate(url, false, table || tables[0]);
        } else pending?.abort();
    });
    window.addEventListener("pagehide", () => {
        pending?.abort();
        for (const table of tables) table.clear();
    });
}

initializePagedTables();

/** Customize only the displayed fields. Sorts and filters use their original positions. */
const tableColumns = new WeakMap();
const sourceCells = new WeakMap();
const tabColumns = new Map();
let columnDialogNumber = 0;

/** Recover canonical field positions even when a cached row was cloned after a move. */
export function originalCells(row) {
    if (sourceCells.has(row)) return sourceCells.get(row);
    if (row.cells[0]?.dataset?.columnIndex === undefined) return row.cells;
    const cells = Array.from(row.cells).sort((a, b) => a.dataset.columnIndex - b.dataset.columnIndex);
    sourceCells.set(row, cells);
    return cells;
}

function validColumns(selection, fields) {
    return Array.isArray(selection) && selection.length > 0 && selection.length <= fields.length &&
        new Set(selection).size === selection.length && selection.every(index => fields.includes(index));
}

function readColumns(key, fields, defaults, legacy) {
    try {
        const preference = name => tabColumns.get(name) ?? JSON.parse(sessionStorage.getItem(name));
        const saved = preference(key);
        if (validColumns(saved, fields)) return saved;
        if (saved === null && legacy) {
            const previous = preference(legacy.key);
            if (validColumns(previous, legacy.fields) && previous.join(" ") !== legacy.defaults)
                return previous;
        }
    } catch { /* Keep the panel usable without session storage. */ }
    return defaults;
}

/** Keep hidden cells in their slots and reorder the actual visible cells for assistive technology. */
function displayColumns(table, headings, visible, numbered) {
    const active = new Set(visible);
    if (numbered) active.add(0);
    let next = 0;
    const order = headings.map((_, index) => active.has(index) && (!numbered || index) ? visible[next++] : index);
    function arrange(parent, cells) {
        if (cells.length !== order.length) {
            if (cells.length === 1 && cells[0].hasAttribute("colspan")) cells[0].colSpan = active.size;
            return;
        }
        for (const [place, index] of order.entries()) {
            const cell = cells[index];
            cell.dataset.columnIndex = index;
            cell.hidden = !active.has(index);
            if (parent.children[place] !== cell) parent.insertBefore(cell, parent.children[place]);
        }
    }
    arrange(table.tHead.rows[0], headings);
    const group = table.querySelector("colgroup");
    if (group) {
        const columns = Array.from(group.children).sort((a, b) => a.dataset.columnIndex - b.dataset.columnIndex);
        arrange(group, columns);
    }
    for (const body of table.tBodies) {
        for (const row of body.rows) {
            const cells = Array.from(originalCells(row));
            sourceCells.set(row, cells);
            arrange(row, cells);
        }
    }
}

function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
}

function fieldList(parent, title) {
    const group = element("fieldset", "form-fieldset");
    const list = element("ul", "column-options");
    group.append(element("legend", "", title), list);
    parent.append(group);
    return list;
}

function tableHeader(panel, table) {
    const wrapper = table.closest(".ui-table__table-wrapper, .table-scroll");
    const before = wrapper || table;
    let header = panel.closest(".ui-table__header");
    if (!header && before.previousElementSibling?.matches(".ui-table__header"))
        header = before.previousElementSibling;
    if (!header) {
        header = element("div", "ui-table__header");
        before.before(header);
    }
    let caption = header.querySelector(".ui-table__header__caption");
    const name = table.caption?.textContent.trim() || caption?.textContent.trim() ||
        table.getAttribute("aria-label") || wrapper?.getAttribute("aria-label");
    if (name && !table.caption) {
        const tableCaption = table.createCaption();
        tableCaption.className = "visually-hidden";
        tableCaption.textContent = name;
    }
    if (name && !caption) {
        caption = element("span", "ui-table__header__caption", name);
        caption.setAttribute("aria-hidden", "true");
        header.prepend(caption);
    }
    if (!header.contains(panel)) header.append(panel);
    return caption;
}

const columnIcons = {
    up: "arrow-up", down: "arrow-down", remove: "page-next", add: "page-previous",
};

function columnIcon(sheet, symbol) {
    const ns = "http://www.w3.org/2000/svg";
    const icon = document.createElementNS(ns, "svg");
    icon.setAttribute("class", "ui-icon");
    icon.setAttribute("viewBox", "0 0 20 20");
    icon.setAttribute("aria-hidden", "true");
    icon.setAttribute("focusable", "false");
    const use = document.createElementNS(ns, "use");
    use.setAttribute("href", sheet + "#" + symbol);
    icon.append(use);
    return icon;
}

/** Keep the ordinal out of the movable list and preserve every other field's relative order. */
function moveColumn(visible, index, action, target) {
    const position = visible.indexOf(index);
    if (action === "add") return [...visible, index];
    if (action === "remove" || (action === "drag" && target === null))
        return visible.filter(field => field !== index);
    if (action === "up") target = position - 1;
    if (action === "down") target = position + 1;
    const next = visible.filter(field => field !== index);
    if (!Number.isInteger(target) || target < 0 || target > next.length || target === position)
        return visible;
    next.splice(target, 0, index);
    return next;
}

/** Drop into either group and mark the insertion point for visible columns. */
function initializeColumnDrag(groups, selected, hidden, change) {
    const body = groups.parentElement;
    let active, marker, scrollFrame;

    function clearMarker() {
        marker?.removeAttribute("data-column-drop");
        marker = undefined;
    }

    function cancel() {
        if (!active) return;
        const {handle, pointerId} = active;
        active = undefined;
        handle.removeAttribute("data-column-dragging");
        clearMarker();
        cancelAnimationFrame(scrollFrame);
        scrollFrame = undefined;
        if (handle.hasPointerCapture(pointerId)) handle.releasePointerCapture(pointerId);
    }

    function destination({clientX, clientY}) {
        const fieldset = document.elementFromPoint(clientX, clientY)?.closest("fieldset");
        if (fieldset === hidden.parentElement && active.row.parentElement === selected)
            return {position: null, element: hidden, side: "inside"};
        if (fieldset !== selected.parentElement) return;
        const rows = [...selected.children].filter(row => row !== active.row);
        const before = rows.findIndex(row => {
            const box = row.getBoundingClientRect();
            return clientY < box.top + box.height / 2;
        });
        const position = before < 0 ? rows.length : before;
        if (selected.children[position] === active.row) return;
        return {position, element: rows[before] ?? rows.at(-1), side: before < 0 ? "after" : "before"};
    }

    function markDrop() {
        const drop = destination(active.point);
        if (marker === drop?.element && marker?.dataset.columnDrop === drop?.side) return;
        clearMarker();
        if (drop) {
            marker = drop.element;
            marker.setAttribute("data-column-drop", drop.side);
        }
    }

    function scrollNearEdge() {
        scrollFrame = undefined;
        const {clientX, clientY} = active.point;
        const {left, right, top, bottom} = body.getBoundingClientRect();
        if (clientX < left || clientX > right || clientY < top || clientY > bottom) return;
        const edge = 32;
        const delta = Math.max(0, clientY - bottom + edge) - Math.max(0, top + edge - clientY);
        const previous = body.scrollTop;
        body.scrollTop += delta / 2;
        if (body.scrollTop !== previous) scrollFrame = requestAnimationFrame(scrollNearEdge);
    }

    groups.addEventListener("pointerdown", event => {
        const handle = event.target.closest("[data-column-drag]");
        if (!handle || handle.hidden || !event.isPrimary || event.button !== 0 || active) return;
        event.preventDefault();
        handle.setPointerCapture(event.pointerId);
        handle.setAttribute("data-column-dragging", "");
        active = {handle, row: handle.closest("li"), pointerId: event.pointerId};
    });
    groups.addEventListener("pointermove", event => {
        if (event.pointerId !== active?.pointerId) return;
        active.point = event;
        markDrop();
        scrollFrame ??= requestAnimationFrame(scrollNearEdge);
    });
    body.addEventListener("scroll", () => {
        if (active?.point) markDrop();
    });
    groups.addEventListener("pointerup", event => {
        if (event.pointerId !== active?.pointerId) return;
        const index = Number(active.handle.dataset.columnDrag);
        const drop = destination(event);
        cancel();
        if (drop) change(index, "drag", drop.position);
    });
    for (const type of ["pointercancel", "lostpointercapture"]) {
        groups.addEventListener(type, event => {
            if (event.pointerId === active?.pointerId) cancel();
        });
    }
    return cancel;
}

function columnChoice(index, heading, labels, sheet, change) {
    const item = element("li");
    const name = heading.textContent.trim();
    const label = element("span", "column-name", name);
    const handle = element("span", "column-drag-handle");
    handle.dataset.columnDrag = index;
    handle.setAttribute("aria-hidden", "true");
    if (labels.drag) handle.title = labels.drag.replace("{column}", name);
    handle.append(columnIcon(sheet, "drag-vertical"));
    label.prepend(handle);
    if (heading.title) {
        const help = element("span", "analysis-contribution-help");
        help.dataset.columnHelp = index;
        help.tabIndex = 0;
        help.setAttribute("role", "img");
        help.setAttribute("aria-label", heading.title);
        help.append(columnIcon(sheet, "help-notice"));
        label.append(help);
    }
    const actions = element("span", "column-actions");
    item.append(label, actions);
    const buttons = {};
    for (const [action, symbol] of Object.entries(columnIcons)) {
        const button = element("button", "cdx-button cdx-button--weight-quiet cdx-button--icon-only");
        button.type = "button";
        button.setAttribute("data-column-" + action, index);
        button.title = labels[action].replace("{column}", name);
        button.setAttribute("aria-label", button.title);
        button.append(columnIcon(sheet, symbol));
        button.addEventListener("click", () => change(index, action));
        buttons[action] = button;
    }
    const {add, remove, up, down} = buttons;
    function update(position, total) {
        handle.hidden = position >= 0 && total === 1;
        if (position < 0) {
            actions.replaceChildren(add);
            return;
        }
        remove.disabled = total === 1;
        up.disabled = position === 0;
        down.disabled = position === total - 1;
        actions.replaceChildren(up, down, remove);
    }
    function focus(action) {
        if (action === "remove") add.focus();
        else if (action === "add") remove.focus();
        else if (!buttons[action].disabled) buttons[action].focus();
        else (up.disabled ? down : up).focus();
    }
    return {item, update, focus};
}

/** Bind the panel once and apply it to both initial and subsequently paged rows. */
export function initializeTableColumns(panel, table, headings) {
    if (!panel || !table?.tHead || !panel.dataset.columnLabels || !panel.dataset.columnIcons) return;
    const previous = tableColumns.get(table);
    const id = panel.dataset.columnSettings;
    if (previous?.id === id) return;
    previous?.observer.disconnect();
    headings ??= Array.from(originalCells(table.tHead.rows[0]));
    const names = headings.map(heading => heading.textContent.trim());
    const numbered = names[0] === "#";
    const fields = names.map((_, index) => index).slice(Number(numbered));
    if (fields.length < 2) return;
    initializeTableTooltips();
    const raw = panel.dataset.columnDefaults?.trim() ? panel.dataset.columnDefaults.split(/\s+/).map(Number) : undefined;
    const defaults = validColumns(raw, fields) ? raw : fields;
    const path = panel.dataset.columnPath || location.pathname.split(/\/(?:directory|resources)\//)[0];
    const prefix = ["aranami-columns", path, id].join(":");
    let key = `${prefix}:${fields.length}`;
    let legacy;
    if (/^\/article-list\/?$/.test(path)) {
        if (id === "articles") {
            legacy = {key, fields, defaults: "1 2 6 8 5"};
            key += ":importance";
        } else if (id === "contributors" && fields.length > 6) {
            legacy = {key: `${prefix}:6`, fields: fields.slice(0, 6), defaults: "1 2 3 5 6"};
        }
    }
    let visible = readColumns(key, fields, defaults, legacy);
    const labels = JSON.parse(panel.dataset.columnLabels);
    const dialog = element("dialog", "ui-dialog table-columns-dialog");
    if (typeof dialog.showModal !== "function") return;
    dialog.id = `table-columns-${++columnDialogNumber}`;
    dialog.dataset.columnDialog = "";
    const heading = element("h2", "ui-dialog__header__title", labels.title);
    heading.id = dialog.id + "-heading";
    dialog.setAttribute("aria-labelledby", heading.id);
    const header = element("header", "ui-dialog__header");
    const close = element("button", "ui-button ui-dialog__header__close-button", "×");
    close.type = "button";
    close.autofocus = true;
    close.setAttribute("aria-label", labels.close || "Close");
    header.append(heading, close);
    const content = element("div", "ui-dialog__body");
    const groups = element("div", "column-groups");
    const selected = fieldList(groups, labels.visible);
    const hidden = fieldList(groups, labels.hidden);
    const reset = element("button", "cdx-button", labels.reset);
    reset.type = "button";
    reset.dataset.columnReset = "";
    const status = element("span", "visually-hidden");
    status.setAttribute("role", "status");
    content.append(groups, reset, status);
    dialog.append(header, content);
    const adjust = element("button", "cdx-button", labels.adjust || labels.title);
    adjust.type = "button";
    adjust.dataset.columnAdjust = "";
    adjust.setAttribute("aria-haspopup", "dialog");
    adjust.setAttribute("aria-controls", dialog.id);
    const caption = tableHeader(panel, table);
    if (caption) {
        caption.id ||= dialog.id + "-caption";
        adjust.setAttribute("aria-describedby", caption.id);
    }
    const choices = new Map(fields.map(index =>
        [index, columnChoice(index, headings[index], labels, panel.dataset.columnIcons, change)]));
    const cancelDrag = initializeColumnDrag(groups, selected, hidden, change);
    adjust.addEventListener("click", () => {
        adjust.focus({preventScroll: true});
        dialog.showModal();
    });
    close.addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => {
        if (dialog.open) return;
        cancelDrag();
        const focused = document.activeElement;
        if (focused === document.body || dialog.contains(focused))
            adjust.focus({preventScroll: true});
    });
    const apply = () => displayColumns(table, headings, visible, numbered);

    function render() {
        for (const index of [...visible, ...fields.filter(field => !visible.includes(field))]) {
            const {item, update} = choices.get(index);
            const position = visible.indexOf(index);
            update(position, visible.length);
            (position < 0 ? hidden : selected).append(item);
        }
        apply();
    }

    function save() {
        cancelDrag();
        tabColumns.set(key, visible);
        try {sessionStorage.setItem(key, JSON.stringify(visible));}
        catch { /* Keep the current document usable with storage disabled. */ }
        render();
    }

    function change(index, action, target) {
        const updated = moveColumn(visible, index, action, target);
        if (updated === visible || !validColumns(updated, fields)) return;
        const focused = groups.contains(document.activeElement) ? document.activeElement : null;
        const focusedRow = focused?.closest("li");
        visible = updated;
        save();
        if (action === "drag") {
            const focusTarget = focused?.isConnected && !focused.disabled
                ? focused
                : focusedRow?.querySelector(".column-actions button:not(:disabled)");
            focusTarget?.focus({preventScroll: true});
        } else choices.get(index).focus(action);
        const place = visible.indexOf(index);
        status.textContent = (place < 0 ? labels.removed : labels.position)
            .replace("{column}", names[index]).replace("{position}", place + 1).replace("{total}", visible.length);
    }

    reset.addEventListener("click", () => {
        visible = defaults;
        save();
        status.textContent = labels.restored;
    });
    panel.replaceChildren(adjust, dialog);
    panel.hidden = false;
    render();
    const observer = new MutationObserver(apply);
    for (const body of table.tBodies) observer.observe(body, {childList: true});
    tableColumns.set(table, {id, panel, observer, apply});
}

/** Apply the current column order before a pager measures the updated table. */
export function refreshTableColumns(table) {
    const settings = tableColumns.get(table);
    if (settings?.observer.takeRecords().length) settings.apply();
}

/** Share labels between related detail views and avoid embedding them in every row. */
export function initializeDetailColumns(table, key, before, headings, defaults) {
    if (!table?.tHead || !before) return;
    const source = document.querySelector("[data-column-labels][data-column-icons]");
    if (!source) return;
    const panel = tableColumns.get(table)?.panel ?? element("div");
    panel.dataset.columnLabels = source.dataset.columnLabels;
    panel.dataset.columnIcons = source.dataset.columnIcons;
    panel.dataset.columnSettings = key;
    if (defaults) panel.dataset.columnDefaults = defaults;
    else delete panel.dataset.columnDefaults;
    if (!panel.parentNode) {
        if (before.matches?.(".ui-table__header")) before.append(panel);
        else before.before(panel);
    }
    initializeTableColumns(panel, table, headings);
    return panel;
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
    if (!note || note.contains(event.relatedTarget)) return;
    note.removeAttribute("data-tooltip-dismissed");
    if (note.hasAttribute("data-column-help")) {
        const bounds = note.getBoundingClientRect();
        const height = parseFloat(getComputedStyle(note, "::after").height);
        const body = note.closest(".ui-dialog__body")?.getBoundingClientRect();
        note.toggleAttribute("data-tooltip-below",
            bounds.top - (body?.top ?? 0) < height && (body?.bottom ?? innerHeight) - bounds.bottom > height);
    }
}

/** Standalone tables and article filters share the same dismissible descriptions. */
export function initializeTableTooltips() {
    document.addEventListener?.("keydown", dismissDateTooltips);
    document.addEventListener?.("pointerover", resetDateTooltip);
    document.addEventListener?.("focusin", resetDateTooltip);
}

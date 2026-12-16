/** Customize only the displayed fields. Sorts and filters use their original positions. */
const tableColumns = new WeakMap();
const sourceCells = new WeakMap();
const tabColumns = new Map();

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

function readColumns(key, fields, defaults) {
    let saved = tabColumns.get(key);
    if (!saved) {
        try {saved = JSON.parse(sessionStorage.getItem(key));}
        catch {return defaults;}
    }
    return validColumns(saved, fields) ? saved : defaults;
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

const columnIcons = {
    top: "page-first", up: "arrow-up", down: "arrow-down", bottom: "page-last",
    remove: "page-next", add: "page-previous",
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
function moveColumn(visible, index, action) {
    const position = visible.indexOf(index);
    if (action === "add") return [...visible, index];
    if (action === "remove") return visible.filter(field => field !== index);
    const targets = {top: 0, up: position - 1, down: position + 1, bottom: visible.length - 1};
    const target = targets[action];
    if (position < 0 || target < 0 || target >= visible.length || target === undefined) return visible;
    const next = visible.slice();
    next.splice(position, 1);
    next.splice(target, 0, index);
    return next;
}

function columnChoice(index, heading, labels, sheet, change) {
    const item = element("li");
    const name = heading.textContent.trim();
    const label = element("span", "column-name", name);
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
    const {add, remove, top, up, down, bottom} = buttons;
    function update(position, total) {
        if (position < 0) {
            actions.replaceChildren(add);
            return;
        }
        remove.disabled = total === 1;
        top.disabled = up.disabled = position === 0;
        down.disabled = bottom.disabled = position === total - 1;
        actions.replaceChildren(top, up, down, bottom, remove);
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
    headings ??= Array.from(table.tHead.rows[0].cells);
    const names = headings.map(heading => heading.textContent.trim());
    const numbered = names[0] === "#";
    const fields = names.map((_, index) => index).slice(Number(numbered));
    if (fields.length < 2) return;
    initializeTableTooltips();
    const raw = panel.dataset.columnDefaults?.trim() ? panel.dataset.columnDefaults.split(/\s+/).map(Number) : undefined;
    const defaults = validColumns(raw, fields) ? raw : fields;
    const key = ["aranami-columns", location.pathname.split(/\/(?:directory|resources)\//)[0], id, fields.length].join(":");
    let visible = readColumns(key, fields, defaults);
    const labels = JSON.parse(panel.dataset.columnLabels);
    const accordion = element("details", "cdx-accordion cdx-accordion--separation-outline");
    const summary = element("summary");
    const header = element("strong", "cdx-accordion__header");
    header.append(element("span", "cdx-accordion__header__title", labels.title));
    summary.append(header);
    const content = element("div", "cdx-accordion__content");
    const groups = element("div", "column-groups");
    const selected = fieldList(groups, labels.visible);
    const hidden = fieldList(groups, labels.hidden);
    const reset = element("button", "cdx-button", labels.reset);
    reset.type = "button";
    reset.dataset.columnReset = "";
    const status = element("span", "visually-hidden");
    status.setAttribute("role", "status");
    content.append(groups, reset, status);
    accordion.append(summary, content);
    const choices = new Map(fields.map(index =>
        [index, columnChoice(index, headings[index], labels, panel.dataset.columnIcons, change)]));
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
        tabColumns.set(key, visible);
        try {sessionStorage.setItem(key, JSON.stringify(visible));}
        catch { /* Keep the current document usable with storage disabled. */ }
        render();
    }

    function change(index, action) {
        const updated = moveColumn(visible, index, action);
        if (!validColumns(updated, fields)) return;
        visible = updated;
        save();
        choices.get(index).focus(action);
        const place = visible.indexOf(index);
        status.textContent = (place < 0 ? labels.removed : labels.position)
            .replace("{column}", names[index]).replace("{position}", place + 1).replace("{total}", visible.length);
    }

    reset.addEventListener("click", () => {
        visible = defaults;
        save();
        status.textContent = labels.restored;
    });
    panel.replaceChildren(accordion);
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
export function initializeDetailColumns(table, key, before, headings) {
    if (!table?.tHead || !before) return;
    const source = document.querySelector("[data-column-labels][data-column-icons]");
    if (!source) return;
    const panel = tableColumns.get(table)?.panel ?? element("div");
    panel.dataset.columnLabels = source.dataset.columnLabels;
    panel.dataset.columnIcons = source.dataset.columnIcons;
    panel.dataset.columnSettings = key;
    if (!panel.parentNode) before.before(panel);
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
        note.toggleAttribute("data-tooltip-below", bounds.top < height && innerHeight - bounds.bottom > bounds.top);
    }
}

/** Standalone tables and article filters share the same dismissible descriptions. */
export function initializeTableTooltips() {
    document.addEventListener?.("keydown", dismissDateTooltips);
    document.addEventListener?.("pointerover", resetDateTooltip);
    document.addEventListener?.("focusin", resetDateTooltip);
}

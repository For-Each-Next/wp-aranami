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

function columnChoice(index, name, labels, change) {
    const item = element("li");
    const label = element("label", "cdx-checkbox cdx-checkbox--inline analysis-checkbox");
    const wrapper = element("span", "cdx-checkbox__wrapper");
    const input = element("input", "cdx-checkbox__input");
    input.type = "checkbox";
    input.value = index;
    const icon = element("span", "cdx-checkbox__icon");
    icon.setAttribute("aria-hidden", "true");
    wrapper.append(input, icon, element("span", "cdx-checkbox__label", name));
    label.append(wrapper);
    item.append(label);
    input.addEventListener("change", () => change(index, 0, input));

    function move(direction, delta, symbol) {
        const button = element("button", "cdx-button cdx-button--weight-quiet cdx-button--icon-only", symbol);
        button.type = "button";
        button.setAttribute("data-column-" + direction, index);
        button.title = labels[direction].replace("{column}", name);
        button.setAttribute("aria-label", button.title);
        button.addEventListener("click", () => change(index, delta, button));
        item.append(button);
        return button;
    }
    const up = move("up", -1, "↑"), down = move("down", 1, "↓");
    return {item, input, up, down};
}

/** Bind the panel once and apply it to both initial and subsequently paged rows. */
export function initializeTableColumns(panel, table, headings) {
    if (!panel || !table?.tHead || !panel.dataset.columnLabels) return;
    const previous = tableColumns.get(table);
    const id = panel.dataset.columnSettings;
    if (previous?.id === id) return;
    previous?.observer.disconnect();
    headings ??= Array.from(table.tHead.rows[0].cells);
    const names = headings.map(heading => heading.textContent.trim());
    const numbered = names[0] === "#";
    const fields = names.map((_, index) => index).slice(Number(numbered));
    if (fields.length < 2) return;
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
    const other = fieldList(groups, labels.available);
    const reset = element("button", "cdx-button", labels.reset);
    reset.type = "button";
    reset.dataset.columnReset = "";
    const status = element("span", "visually-hidden");
    status.setAttribute("role", "status");
    content.append(groups, reset, status);
    accordion.append(summary, content);
    const choices = new Map(fields.map(index => [index, columnChoice(index, names[index], labels, change)]));
    const apply = () => displayColumns(table, headings, visible, numbered);

    function render() {
        for (const index of [...visible, ...fields.filter(field => !visible.includes(field))]) {
            const {item, input, up, down} = choices.get(index);
            const position = visible.indexOf(index);
            input.checked = position >= 0;
            input.disabled = input.checked && visible.length === 1;
            up.hidden = down.hidden = !input.checked;
            up.disabled = position === 0;
            down.disabled = position === visible.length - 1;
            (input.checked ? selected : other).append(item);
        }
        other.parentElement.hidden = visible.length === fields.length;
        apply();
    }

    function save() {
        tabColumns.set(key, visible);
        try {sessionStorage.setItem(key, JSON.stringify(visible));}
        catch { /* Keep the current document usable with storage disabled. */ }
        render();
    }

    function change(index, offset, trigger) {
        const position = visible.indexOf(index);
        const updated = visible.slice();
        if (offset) {
            const target = position + offset;
            [updated[position], updated[target]] = [updated[target], updated[position]];
        } else if (position < 0) updated.push(index);
        else updated.splice(position, 1);
        if (!validColumns(updated, fields)) return;
        visible = updated;
        save();
        const {up, down} = choices.get(index);
        (trigger.disabled ? (trigger === up ? down : up) : trigger).focus();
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
    const source = document.querySelector("[data-column-labels]");
    if (!source) return;
    const panel = tableColumns.get(table)?.panel ?? element("div");
    panel.dataset.columnLabels = source.dataset.columnLabels;
    panel.dataset.columnSettings = key;
    if (!panel.parentNode) before.before(panel);
    initializeTableColumns(panel, table, headings);
    return panel;
}

/* Check article sorting against saved numerical, zero and unknown facts. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const root = path.join(__dirname, "../../src/webservice/public_html");
const interfaceMessages = JSON.parse(fs.readFileSync(path.join(root, "../messages.json"), "utf8"));
const dates = fs.readFileSync(path.join(root, "quality_dates.js"), "utf8").replaceAll("export function", "function");
const tableColumnsSource = fs.readFileSync(path.join(root, "table_columns.js"), "utf8").replaceAll("export function", "function");
const shared = fs.readFileSync(path.join(root, "quality_authorship.js"), "utf8")
    .replace(/^import .*;$/gm, "")
    .replaceAll("export function", "function");
const analysis = fs.readFileSync(path.join(root, "quality_analysis.js"), "utf8")
    .replace(/^import .*;$/gm, "")
    .replaceAll("export function", "function");
const querySource = fs.readFileSync(path.join(root, "article_query.js"), "utf8")
    .replace(/^import .*;$/gm, "")
    .replaceAll("export function", "function");
const context = {document: {querySelector: () => null}, initializeQualityChartControls() {}};
const matrix = fs.readFileSync(path.join(root, "quality_matrix.js"), "utf8")
    .replace(/^(?:import |export \{[^}]+\} from ).*;$/gm, "")
    .replaceAll("export function", "function").replaceAll("export async function", "async function");
const characters = fs.readFileSync(path.join(root, "quality_search_characters.js"), "utf8").replace("export const", "const");
const numbers = fs.readFileSync(path.join(root, "number_format.js"), "utf8").replaceAll("export function", "function");
const activity = fs.readFileSync(path.join(root, "quality_activity.js"), "utf8")
    .replace(/^import .*;$/gm, "").replaceAll("export function", "function");
const pagination = fs.readFileSync(path.join(root, "table_pager.js"), "utf8")
    .replace(/^import .*;$/gm, "").replaceAll("export function", "function");
const fragments = fs.readFileSync(path.join(root, "page_fragments.js"), "utf8")
    .replaceAll("export function", "function").replaceAll("export async function", "async function");
const source = [numbers, activity, fragments, pagination, dates, tableColumnsSource, shared, matrix, characters, analysis].join("\n");
vm.runInNewContext(source, context);
const compare = context.compareAnalysisRows;
const row = (column, value) => ({
    cells: Array.from({ length: 13 }, (_, index) => ({ dataset: index === column ? { sort: value } : {} })),
});

test("tab column settings accept only a nonempty, distinct subset of the table's fields", () => {
    const fields = [1, 2, 3], defaults = [1, 3];
    try {
        for (const saved of ["", "null", "[]", "[1,1]", "[0,2]", "[4]", '["1"]', "{}"]) {
            context.sessionStorage = {getItem: () => saved};
            assert.equal(context.readColumns("articles", fields, defaults), defaults);
        }
        context.sessionStorage = {getItem: () => {throw new Error("Unavailable");}};
        assert.equal(context.readColumns("articles", fields, defaults), defaults);
        context.sessionStorage = {getItem: () => "[3,2]"};
        assert.deepEqual(Array.from(context.readColumns("articles", fields, defaults)), [3, 2]);
    } finally {
        delete context.sessionStorage;
    }
});

test("adding contributor fields retains customized columns", () => {
    const fields = [1, 2, 3, 4, 5, 6, 7, 8, 9], defaults = [1, 2, 3, 5];
    const legacy = {key: "legacy", fields: fields.slice(0, 6), defaults: "1 2 3 5 6"};
    const read = () => context.readColumns("contributors", fields, defaults, legacy);
    try {
        context.sessionStorage = {getItem: key => key === "legacy" ? "[2,1,6]" : null};
        assert.deepEqual(Array.from(read()), [2, 1, 6]);
        context.sessionStorage = {getItem: key => key === "legacy" ? "[1,2,3,5,6]" : null};
        assert.equal(read(), defaults);
        context.sessionStorage = {getItem: key => key === "legacy" ? "[7]" : null};
        assert.equal(read(), defaults);
        context.sessionStorage = {getItem: key => key === "legacy" ? "[2,1,6]" : "[1,7]"};
        assert.deepEqual(Array.from(read()), [1, 7]);
    } finally {
        delete context.sessionStorage;
    }
});

test("showing Importance by default carries forward customized article columns", () => {
    const fields = Array.from({length: 12}, (_, index) => index + 1);
    const defaults = [1, 2, 3, 6, 8, 5];
    const legacy = {key: "articles", fields, defaults: "1 2 6 8 5"};
    const read = () => context.readColumns("articles:importance", fields, defaults, legacy);
    try {
        context.sessionStorage = {getItem: key => key === "articles" ? "[1,2,6,8,5]" : null};
        assert.equal(read(), defaults);
        context.sessionStorage = {getItem: key => key === "articles" ? "[8,1,5]" : null};
        assert.deepEqual(Array.from(read()), [8, 1, 5]);
        context.sessionStorage = {getItem: key => key === "articles:importance" ? "[1,2,6,8,5]" : null};
        assert.deepEqual(Array.from(read()), [1, 2, 6, 8, 5]);
    } finally {
        delete context.sessionStorage;
    }
});

test("column commands keep unrelated fields in order and reject an empty selection", () => {
    const visible = [1, 2, 5, 8];
    const move = (index, action, target) => Array.from(context.moveColumn(visible, index, action, target));
    assert.deepEqual(move(4, "add"), [1, 2, 5, 8, 4]);
    assert.deepEqual(move(2, "remove"), [1, 5, 8]);
    assert.deepEqual(move(4, "drag", 1), [1, 4, 2, 5, 8]);
    assert.deepEqual(move(4, "drag", 4), [1, 2, 5, 8, 4]);
    assert.deepEqual(move(2, "drag", null), [1, 5, 8]);
    assert.deepEqual(move(5, "drag", 0), [5, 1, 2, 8]);
    assert.deepEqual(move(5, "up"), [1, 5, 2, 8]);
    assert.deepEqual(move(2, "down"), [1, 5, 2, 8]);
    assert.deepEqual(move(2, "drag", 3), [1, 5, 8, 2]);
    assert.deepEqual(move(2, "drag", 4), visible);
    assert.deepEqual(move(1, "up"), visible);
    assert.deepEqual(move(8, "down"), visible);
    assert.equal(context.validColumns(context.moveColumn([1], 1, "remove"), visible), false);
    assert.equal(context.validColumns(context.moveColumn([1], 1, "drag", null), visible), false);
    assert.deepEqual(visible, [1, 2, 5, 8]);
});

test("column controls use named Codex icons and retain drag handles and help for hidden fields", () => {
    const {context} = attributionFixture();
    const sheet = "/assets/icons/report-icons.svg?v=123";
    for (const locale of ["en", "zh-hans", "zh-hant"]) {
        const labels = Object.fromEntries(Object.entries(interfaceMessages)
            .filter(([key]) => key.startsWith("table_settings."))
            .map(([key, label]) => [key.split(".")[1], label[locale]]));
        const name = interfaceMessages["quality_analysis.daily_views"][locale];
        const title = interfaceMessages["quality_analysis.daily_views_help"][locale];
        const changes = [];
        const field = context.columnChoice(8, {textContent: name, title}, labels, sheet,
            (index, action) => changes.push([index, action]));
        const [label, actions] = field.item.childNodes;
        const [handle, help] = label.childNodes;
        assert.equal(help.getAttribute("aria-label"), title);
        assert.equal(help.tabIndex, 0);
        const icon = button => button.childNodes[0].childNodes[0].getAttribute("href");
        assert.equal(icon(help), sheet + "#help-notice");
        assert.equal(icon(handle), sheet + "#drag-vertical");
        assert.equal(handle.title, labels.drag.replace("{column}", name));
        field.update(-1, 1);
        const [add] = actions.childNodes;
        assert.equal(handle.hidden, false);
        assert.equal(actions.childNodes.length, 1);
        assert.equal(icon(add), sheet + "#page-previous");
        assert.equal(add.getAttribute("aria-label"), labels.add.replace("{column}", name));
        add.handlers.click[0]();
        field.update(3, 4);
        assert.equal(label.childNodes[0], handle);
        assert.equal(label.childNodes[1], help);
        assert.equal(handle.hidden, false);
        assert.deepEqual(actions.childNodes.map(icon), ["arrow-up", "arrow-down", "page-next"].map(id => sheet + "#" + id));
        assert.deepEqual(actions.childNodes.map(button => button.disabled), [false, true, false]);
        actions.childNodes[0].handlers.click[0]();
        assert.deepEqual(changes, [[8, "add"], [8, "up"]]);
        field.update(0, 1);
        assert.equal(handle.hidden, true);
        assert.ok(actions.childNodes.every(button => button.disabled));
    }
});

test("cloned rows retain original fields and an empty result spans the restored columns", () => {
    const cells = [2, 0, 1].map(index => ({dataset: {columnIndex: String(index)}}));
    assert.deepEqual(Array.from(context.originalCells({cells})), [cells[1], cells[2], cells[0]]);
    const message = {hasAttribute: name => name === "colspan", colSpan: 3};
    const table = {tHead: {rows: [{children: cells}]}, querySelector: () => null, tBodies: [{rows: [{cells: [message]}]}]};
    context.displayColumns(table, cells, [0], false);
    assert.equal(message.colSpan, 1);
    context.displayColumns(table, cells, [0, 1, 2], false);
    assert.equal(message.colSpan, 3);
});

test("sortable headings retain action labels and expose Codex indicators for each state", () => {
    const {context, Element} = attributionFixture();
    const sheet = "/assets/icons/report-icons.svg?v=123";
    context.document.querySelector = () => ({dataset: {columnIcons: sheet}});
    const headings = ["#", "Article", "Grade"].map(label => Object.assign(new Element("th"), {textContent: label}));
    const actions = [];
    context.initializeQualitySort(headings, "Sort by {caption}", (index, button) => actions.push([index, button]));
    assert.equal(headings[0].textContent, "#");
    assert.equal(headings[0].childNodes.length, 0);
    const [button] = headings[1].childNodes;
    assert.equal(button.textContent, "Article");
    assert.equal(button.title, "Sort by Article");
    const [icon] = button.childNodes;
    assert.equal(icon.getAttribute("aria-hidden"), "true");
    assert.equal(icon.getAttribute("focusable"), "false");
    assert.deepEqual(icon.childNodes.map(symbol => symbol.getAttribute("href")), ["none", "asc", "desc"].map(direction => sheet + "#sort-" + direction));
    button.handlers.click[0]();
    assert.deepEqual(actions, [[1, button]]);
    context.updateQualitySort(headings, 1, true);
    assert.deepEqual(headings.map(heading => heading.getAttribute("aria-sort")), [undefined, "descending", "none"]);
    context.updateQualitySort(headings, 2, false);
    assert.deepEqual(headings.map(heading => heading.getAttribute("aria-sort")), [undefined, "none", "ascending"]);
});

test("source sizes round up to whole kB while preserving zero and unknown", () => {
    for (const [bytes, expected] of [[null, "—"], [0, "0"], [1, "1"], [1000, "1"], [1001, "2"], [999001, "1\u2009000"]]) {
        assert.equal(context.kilobyteLabel(bytes), expected);
    }
});

test("the local contributor table weights only the selected measured prose", () => {
    const contributions = [[1, 500, 800], [2, 100, 300], [3, 0, 1], [4, null, 33]];
    const weights = new Map([["1", 6], ["2", 15], ["3", 28], ["4", 3]]);
    const totals = (...ids) => context.selectedAuthorTotals(contributions, new Set(ids), weights);
    assert.deepEqual({...totals("1", "2", "4")}, {prose: 600, bytes: 1133, weighted: 4500});
    assert.equal(totals("2").weighted, 1500);
    assert.equal(totals("3").weighted, 0);
    assert.equal(totals("4").weighted, null);
    assert.equal(totals().weighted, null);
});

test("local filters keep contributor units, raw ordering and kB in every language", () => {
    function cell() {
        return {dataset: {}, append(unit) { this.textContent += unit.textContent; }};
    }
    const prose = cell(), size = cell(), score = cell();
    const cells = {"[data-contributed-prose]": prose, "[data-contributed-bytes]": size, "[data-weighted-contribution]": score};
    const row = {querySelector: key => cells[key]};
    for (const [lang, length, total] of [
        ["zh-hant", "45.28萬字", "2\u2009400"],
        ["zh-hans", "45.28万字", "2\u2009400"],
        ["en", "452.8k chars", "2\u2009400"],
    ]) {
        const view = {document: {documentElement: {lang}, createElement: cell, querySelector: () => null}, initializeQualityChartControls() {}};
        vm.runInNewContext(source, view);
        const labels = {
            contribution_unit: interfaceMessages["quality_analysis.contribution_unit"][lang],
        };
        const render = (prose, bytes, weighted) => view.renderAuthorTotals(row, {prose, bytes, weighted}, labels);
        render(452750, 4100, 2400999);
        assert.deepEqual([prose.textContent, size.textContent, score.textContent], [length, "5 kB", total]);
        assert.deepEqual([prose.dataset.sort, size.dataset.sort, score.dataset.sort], [452750, 4100, 2400999]);
        render(0, 0, 0);
        assert.equal(prose.textContent, (lang === "en" ? "0.0" : "0.00") + labels.contribution_unit);
        assert.equal(score.textContent, "0");
        assert.equal(size.textContent, "0 kB");
        render(null, null, null);
        for (const item of [prose, size, score]) {
            assert.equal(item.textContent, "—");
            assert.equal(item.dataset.sort, "");
        }
    }
});

test("filter instructions name the matching control in each language", () => {
    for (const locale of ["en", "zh-hans", "zh-hant"]) {
        const message = name => interfaceMessages["quality_analysis." + name][locale];
        assert.ok(message("regex_error").includes(message("regex")), locale);
        assert.ok(message("filters_pending").includes(message("apply_filters")), locale);
        assert.ok(message("filters_failed").includes(message("apply_filters")), locale);
    }
});

test("query highlighting keeps literal input and colors syntax independently", () => {
    const queryEditor = {};
    vm.runInNewContext(querySource, queryEditor);
    const expression = 'cat("遊戲 \\"特輯\\"", depth=2) & ~has_wiki("en")\n';
    const tokens = queryEditor.queryTokens(expression);
    assert.equal(tokens.map(token => token.text).join(""), expression);
    assert.deepEqual(Array.from(tokens.filter(token => token.kind), token => [token.text, token.kind]), [
        ["cat", "function"], ['"遊戲 \\"特輯\\""', "string"], ["depth", "name"], ["=", "operator"], ["2", "number"],
        ["&", "operator"], ["~", "operator"], ["has_wiki", "function"], ['"en"', "string"],
    ]);
    const incomplete = queryEditor.queryTokens('cat("Unclosed');
    assert.equal(incomplete.at(-1).kind, "string");
    assert.equal(incomplete.map(token => token.text).join(""), 'cat("Unclosed');
});

test("numeric prose, source sizes and daily views sort as observations, including measured zero", () => {
    for (const column of [2, 3, 6, 7, 8]) {
        assert.ok(compare(row(column, "9"), row(column, "100"), column, false, "en") < 0);
        assert.ok(compare(row(column, "0"), row(column, "9"), column, false, "en") < 0);
        assert.ok(compare(row(column, "9"), row(column, "100"), column, true, "en") > 0);
    }
});

test("the inline catalog uses numeric page IDs and ranks with unknown grades last", () => {
    const metadata = {
        grades: ["FA", "FL", "A", "Unassessed"].map(value => ({value})),
        importance: ["Top", "High", "Low", "Unknown"].map(value => ({value})),
    };
    const rows = context.directoryRows(metadata, [
        [9, "A", "Unassessed", "Low"], [10, "B", "A", "Top"],
        [2, "C", "FL", "High"], [11, "D", "FA", "Unknown"],
    ]);
    const ids = (column, descending = true) => [...rows]
        .sort((a, b) => compare(a, b, column, descending, "en")).map(row => row.article.page_id);
    assert.deepEqual(ids(0), [11, 10, 9, 2]);
    assert.deepEqual(ids(2), [11, 2, 10, 9]);
    assert.deepEqual(ids(2, false), [10, 2, 11, 9]);
    assert.deepEqual(ids(3), [10, 2, 9, 11]);
    assert.deepEqual(ids(3, false), [9, 2, 10, 11]);
});

test("source byte keys keep their full integer precision", () => {
    for (const [small, large] of [["100001", "100002"], ["9007199254740992", "9007199254740993"]]) {
        assert.ok(compare(row(7, small), row(7, large), 7, false, "en") < 0);
        assert.ok(compare(row(7, small), row(7, large), 7, true, "en") > 0);
    }
});

test("editor activity uses full UTC time even when the displayed date is the same", () => {
    const compareValues = context.compareValues;
    const second = "2026-01-01T12:00:00+00:00";
    const microsecond = "2026-01-01T12:00:00.000001+00:00";
    for (const locale of ["en", "zh-Hans", "zh-Hant"]) {
        assert.ok(compareValues(second, microsecond, false, locale, "date") < 0);
        assert.ok(compareValues(second, microsecond, true, locale, "date") > 0);
        assert.ok(compareValues("", microsecond, true, locale, "date") > 0);
        assert.equal(compareValues(second, second, true, locale, "date"), 0);
    }
});

test("missing dates and measurements stay last in either direction", () => {
    for (const column of [4, 6, 7]) {
        for (const descending of [true, false]) {
            assert.ok(compare(row(column, ""), row(column, "1"), column, descending, "en") > 0);
            assert.equal(compare(row(column, ""), row(column, ""), column, descending, "en"), 0);
        }
    }
});

test("listing dates use ISO order and identical titles remain stable", () => {
    assert.ok(compare(row(4, "2026-01-01"), row(4, "2025-12-31"), 4, true, "zh-Hant") < 0);
    assert.equal(compare(row(1, "遊戲"), row(1, "遊戲"), 1, false, "zh-Hant"), 0);
});

test("literal and regex searches apply independent case and Han sensitivity", () => {
    const match = context.searchMatcher;
    assert.equal(match("马力欧", false, "zh-Hans")("超級馬力歐銀河2"), true);
    assert.equal(match("馬力歐", false, "zh-Hant")("超级马力欧银河2"), true);
    assert.equal(match("(游戏)", false, "zh-Hans")("蔚藍（遊戲）"), true);
    assert.equal(match("^超級.*[12]$", true, "zh-Hant")("超級馬力歐銀河2"), true);
    assert.equal(match("^超級.*[12]$", true, "zh-Hant")("超级马力欧银河2"), true);
    for (const regex of [true, false]) {
        assert.equal(match("Game遊戲", regex, "zh-Hans")("game游戏"), true);
        assert.equal(match("Game遊戲", regex, "zh-Hans", false, {caseSensitive: true})("game游戏"), false);
        assert.equal(match("Game遊戲", regex, "zh-Hans", false, {scriptSensitive: true})("Game游戏"), false);
    }
    assert.equal(match("[", true, "zh-Hans"), null);
});


test("contributor names sort as text while missing attribution remains last", () => {
    assert.ok(compare(row(5, "Author A"), row(5, "Author B"), 5, false, "en") < 0);
    assert.ok(compare(row(5, ""), row(5, "Author A"), 5, false, "en") > 0);
    assert.ok(compare(row(5, ""), row(5, "Author A"), 5, true, "en") > 0);
});


test("chart selections match the exact year and grade independently of table visibility", () => {
    const matches = context.chartArticleMatches;
    const selection = {chartGroup: "grade", chartValue: "B", chartYear: "2026"};
    assert.equal(matches({hidden: true, dataset: {grade: "B", year: "2026"}}, selection), true);
    assert.equal(matches({dataset: {grade: "B", year: "2025"}}, selection), false);
    assert.equal(matches({dataset: {grade: "BL", year: "2026"}}, selection), false);
    assert.ok(matches({dataset: {grade: "BL", year: "2026"}}, selection, {BL: "B"}));
    assert.ok(!matches({dataset: {cohort: "0", grade: "BL", year: "2026"}}, selection, {BL: "B"}));
    assert.equal(matches({dataset: {grade: "B", year: ""}}, selection), false);
    assert.equal(matches({dataset: {grade: "B", measured: "0"}}, {chartGroup: "grade", chartValue: "B"}), true);
});


test("the overview cohort uses exactly the selected grade and importance cells", () => {
    const selection = {chosen: new Set(["GA:High", "B:Unknown"])};
    assert.equal(context.matchesQualitySelection(selection, "GA", "High"), true);
    assert.equal(context.matchesQualitySelection(selection, "B", "Unknown"), true);
    assert.equal(context.matchesQualitySelection(selection, "B", "High"), false);
});

test("saved cells combine exact quantiles without treating unknown measurements as zero", () => {
    const combined = context.combineCells([
        {pages: 3, measured: 2, histogram: [{value: 0, count: 1}, {value: 10, count: 1}], density: [{position: 0, density: .2}, {position: 10, density: .1}]},
        {pages: 1, measured: 1, histogram: [{value: 20, count: 1}], density: [{position: 0, density: .1}, {position: 10, density: .5}]},
    ]);
    assert.equal(combined.pages, 4);
    assert.equal(combined.measured, 3);
    assert.equal(combined.quantiles[2], 10);
    assert.equal(combined.density.length, 100);
    assert.equal(combined.density[0][0], 0);
    assert.equal(combined.density.at(-1)[0], 20);
    // Matplotlib's normalized default KDE for [0, 10, 20].
    assert.ok(Math.abs(combined.density[0][1] - .7837268335149635) < 1e-12);
    assert.equal(context.combineCells([]).quantiles[2], null);
});

function loaderContext(overrides = {}) {
    const context = {
        document: {querySelector: () => null, getElementById: () => null},
        initializeQualityChartControls() {},
        location: {href: "https://aranami.example/article-list/", origin: "https://aranami.example"},
        URL, AbortController, AbortSignal, setTimeout, clearTimeout, Event,
        ...overrides,
    };
    vm.runInNewContext(source, context);
    return context;
}

function selectionFixture() {
    const control = (dataset = {}, checked = false) => ({
        dataset, checked, disabled: false, indeterminate: false, listeners: {}, attributes: {},
        addEventListener(name, listener) { (this.listeners[name] ||= []).push(listener); },
        removeAttribute(name) { delete this.attributes[name]; },
        change() { for (const listener of this.listeners.change || []) listener(new Event("change")); },
    });
    const cells = [control({grade: "FA", importance: "High"}, true), control({grade: "GA", importance: "High"}, false)];
    const grades = [control({matrixGrade: "FA"}), control({matrixGrade: "GA"})];
    const all = control({matrixMixed: ""}), importance = control({matrixImportance: "High", matrixMixed: ""});
    for (const input of [all, importance]) input.attributes["aria-describedby"] = "analysis-matrix-partly-selected";
    const attributes = new Set(), listeners = {};
    const form = {
        dataset: {metadataUrl: "/catalog.json"}, isConnected: true,
        hasAttribute(name) { return attributes.has(name); },
        setAttribute(name) { attributes.add(name); },
        addEventListener(name, listener) { (listeners[name] ||= []).push(listener); },
        dispatchEvent(event) { for (const listener of listeners[event.type] || []) listener(event); },
        querySelector(selector) { return selector === "[data-matrix-all]" ? all : null; },
        querySelectorAll(selector) { return {"[data-matrix-cell]": cells, "[data-matrix-grade]": grades, "[data-matrix-importance]": [importance]}[selector] || []; },
    };
    return {form, cells, grades, all, importance};
}

test("native matrix parent and child controls work before the catalog is available", () => {
    const context = loaderContext(), view = selectionFixture();
    context.initializeQualitySelection(view.form);
    assert.equal(view.all.indeterminate, true);
    assert.equal(view.importance.indeterminate, true);
    assert.equal(view.importance.dataset.matrixMixed, undefined);
    assert.equal(view.importance.attributes["aria-describedby"], undefined);
    view.grades[1].checked = true; view.grades[1].change();
    assert.ok(view.cells.every(cell => cell.checked));
    assert.equal(view.all.checked, true);
    assert.equal(view.importance.checked, true);
    assert.equal(view.importance.indeterminate, false);
    view.cells[0].checked = false; view.cells[0].change();
    assert.equal(view.grades[0].checked, false);
    assert.equal(view.importance.indeterminate, true);
    view.all.checked = false; view.all.change();
    assert.equal(view.importance.checked, false);
    assert.equal(view.importance.indeterminate, false);
    assert.equal(view.form.dataset.qualitySelectionChanged, "1");
    context.initializeQualitySelection(view.form);
    assert.equal(view.cells[0].listeners.change.length, 1);
    assert.ok([...view.cells, ...view.grades, view.all].every(control => !control.disabled));
});

test("a contributor search commits the overview and both tables together", async () => {
    const context = loaderContext({requestAnimationFrame: callback => callback()});
    const {form} = selectionFixture();
    form.dataset.directoryUrl = "/directory";
    form.qualityMetadata = {grades: [{value: "FA", checked: true}], importance: [], cells: []};
    const message = {}, spinner = {}, total = {textContent: "5"};
    const apply = {setAttribute() {}, removeAttribute() {}};
    const status = {
        dataset: {working: "Working", failed: "Failed", applied: "Applied"},
        querySelector: selector => selector === "[data-matrix-message]" ? message : spinner,
    };
    form.querySelector = selector => ({"[data-matrix-apply]": apply, "[data-matrix-status]": status})[selector] || null;
    context.document.querySelector = selector => ({
        "[data-quality-matrix]": form, "[data-matrix-total]": total, "[data-author-total]": {},
    })[selector] || null;
    context.document.querySelectorAll = () => [];
    context.document.dispatchEvent = () => {};
    context.requestQualityPage = async (_form, selection, options) => {
        assert.equal(options.view, "summary");
        assert.equal(selection.filters.author, "Past Editor");
        assert.equal(selection.filters.role, "all");
        return {cells: [{grade: "FA", importance: "High", year: 2025, pages: 1}],
            lengths: {grade: {}, importance: {}}, coverage: {total: 1}};
    };
    let articleCommits = 0, authorCommits = 0, finishAuthors, rejectAuthors;
    const locks = [];
    form.qualitySetAuthorsLoading = loading => locks.push(loading);
    form.qualityArticleFilters = {
        capture: () => ({search: "", author: "Past Editor", role: "all"}),
        prepare: async () => () => articleCommits++,
    };
    form.qualityPrepareAuthors = () => new Promise((resolve, reject) => {
        finishAuthors = () => resolve(() => authorCommits++);
        rejectAuthors = reject;
    });
    context.initializeQualityMatrix();
    const original = form.qualitySelection;
    const submit = async () => {
        form.dispatchEvent(new Event("submit", {cancelable: true}));
        await new Promise(setImmediate);
    };
    await submit();
    assert.equal(form.qualitySelection, original);
    assert.deepEqual(locks, [true]);
    assert.equal(total.textContent, "5");
    rejectAuthors(new Error("Unavailable"));
    await new Promise(setImmediate);
    assert.equal(form.qualitySelection, original);
    assert.equal(message.textContent, "Failed");
    assert.deepEqual(locks, [true, false]);
    assert.deepEqual([articleCommits, authorCommits], [0, 0]);

    await submit();
    finishAuthors();
    await new Promise(setImmediate);
    assert.equal(form.qualitySelection.filters.author, "Past Editor");
    assert.equal(total.textContent, "1");
    assert.equal(message.textContent, "Applied");
    assert.deepEqual(locks, [true, false, true, false]);
    assert.deepEqual([articleCommits, authorCommits], [1, 1]);
});

test("delayed catalog initialization preserves the latest native selection", async () => {
    const frames = [], context = loaderContext({requestAnimationFrame: callback => frames.push(callback)});
    const view = selectionFixture();
    context.document.querySelector = selector => selector === "[data-quality-matrix]" ? view.form : null;
    let finish, completed = 0;
    context.loadQualityMetadata = () => new Promise(resolve => { finish = () => {view.form.qualityMetadata = catalog(); resolve();}; });
    context.initializeQualityAnalysis = () => {};
    context.initializeQualityMatrix = () => { completed++; assert.ok(view.cells.every(cell => cell.checked)); };
    context.initializeQualityPage();
    view.all.checked = true; view.all.change();
    assert.ok(view.cells.every(cell => cell.checked && !cell.disabled));
    frames.shift()(); frames.shift()();
    assert.equal(completed, 0);
    finish();
    for (let index = 0; index < 8; index++) await Promise.resolve();
    assert.equal(completed, 1);
    assert.equal(view.form.dataset.qualityReady, "1");
});

test("staged results mount once after a frame and restore the requested section", () => {
    const frames = [], context = loaderContext({requestAnimationFrame: callback => frames.push(callback)});
    let mounts = 0, starts = 0, scrolls = 0;
    const target = {scrollIntoView() {scrolls++;}};
    const results = {contains: node => node === target};
    const fragment = {firstElementChild: results};
    const template = {isConnected: true, content: fragment, remove() {this.isConnected = false;}};
    const loading = {isConnected: true, replaceWith(content) {
        assert.equal(content, fragment);
        this.isConnected = false;
        mounts++;
    }};
    context.location.hash = "#quality-authors";
    context.document.getElementById = id => id === "quality-authors" ? target : null;
    context.document.querySelector = selector => ({
        "template[data-quality-results-template]": template,
        "[data-quality-results-loading]": loading,
    })[selector];
    context.initializeQualityAnalysis = () => {starts++;};
    context.initializeQualityPage();
    assert.equal(mounts, 0);
    frames.shift()();
    assert.equal(mounts, 0);
    frames.shift()();
    assert.deepEqual([mounts, starts, scrolls], [1, 1, 1]);
    assert.equal(template.isConnected, false);
    assert.equal(loading.isConnected, false);
});

test("catalog preparation yields between bounded batches and reuses completed light records", async () => {
    const queued = [], context = loaderContext({setTimeout: callback => queued.push(callback)});
    const data = catalog();
    data.extra = Array.from({length: 600}, (_, index) => [index, "Article " + index, "FA", "High", null, null, 100, 1000, [], "Article " + index, "—", null, null, []]);
    const form = {qualityMetadata: data, isConnected: true};
    context.document.querySelector = () => form;
    const first = context.prepareCatalogRows(form), second = context.prepareCatalogRows(form);
    assert.equal(first, second);
    let batches = 0;
    while (queued.length) {
        batches++; queued.shift()();
        await Promise.resolve();
    }
    const rows = await first;
    assert.equal(batches, 3);
    assert.equal(rows.length, 600);
    assert.equal(rows[599].dataset.pageId, "599");
    assert.equal(context.prepareCatalogRows(form), first);
    assert.equal(await context.prepareCatalogRows(form), rows);
});

function catalog() {
    return {cells: [], extra: [], grades: [], importance: [], labels: {}};
}

function response(body, type = "application/json") {
    return {ok: true, headers: {get: () => type}, json: async () => body, text: async () => body};
}

test("cohort summaries require contributor counts only when requested", async () => {
    const summary = {cells: [], lengths: {grade: {}, importance: {}}, coverage: {total: 0}};
    let body = summary;
    const context = loaderContext({AbortSignal, btoa, TextEncoder, fetch: async () => response(body)});
    const form = {dataset: {directoryUrl: "/article-list/resources/directory-test"}};
    const selection = {chosen: new Set(["FA:High", "GA:High"])};
    const request = authorTotals => context.requestQualityPage(form, selection, {view: "summary", author_totals: authorTotals});

    assert.equal(await request(false), summary);
    await assert.rejects(request(true), /Invalid article directory summary/);
    body = {...summary, author_counts: {Editor: 2}};
    assert.equal(await request(true), body);
});

test("catalog requests share one fetch and one parsed object across controls", async () => {
    let finish, calls = 0, parses = 0;
    const context = loaderContext({fetch: () => {
        calls++;
        return new Promise(resolve => {finish = resolve;});
    }});
    const form = {dataset: {metadataUrl: "/article-list/resources/catalog-version.json", authorshipIcon: "/icon.svg"}};
    const first = context.loadQualityMetadata(form);
    const second = context.loadQualityMetadata(form);
    assert.equal(first, second);
    const data = catalog();
    finish({...response(data), json: async () => {parses++; return data;}});
    assert.equal(await first, data);
    assert.equal(context.qualityMetadata(form), data);
    assert.equal(await context.loadQualityMetadata(form), data);
    assert.equal(calls, 1);
    assert.equal(parses, 1);
    assert.equal(data.authorshipIcon, "/icon.svg");
});

test("failed or malformed catalogs retain no data and permit a successful retry", async () => {
    for (const failure of [response({}, "text/html"), response({}), {ok: false}]) {
        let calls = 0;
        const context = loaderContext({fetch: async () => ++calls === 1 ? failure : response(catalog())});
        const form = {dataset: {metadataUrl: "/catalog.json"}};
        await assert.rejects(context.loadQualityMetadata(form));
        assert.equal(context.qualityMetadata(form), null);
        await context.loadQualityMetadata(form);
        assert.equal(calls, 2);
        assert.ok(context.qualityMetadata(form));
    }
});

test("external catalog origins are rejected before fetching and legacy inline data is reused", async () => {
    let calls = 0;
    const context = loaderContext({fetch: async () => {calls++; return response(catalog());}});
    await assert.rejects(context.loadQualityMetadata({dataset: {metadataUrl: "https://other.example/catalog.json"}}));
    assert.equal(calls, 0);
    const form = {dataset: {metadata: JSON.stringify(catalog())}};
    const first = context.qualityMetadata(form);
    assert.equal(context.qualityMetadata(form), first);
    assert.equal(await context.loadQualityMetadata(form), first);
    assert.equal(calls, 0);
});

function detailFixture() {
    const handlers = {}, dialogs = new Map(), attempts = [];
    class StatusElement {
        constructor() {this.childNodes = []; this.attributes = new Map(); this.text = "";}
        setAttribute(name, value) {this.attributes.set(name, value);}
        getAttribute(name) {return this.attributes.get(name);}
        replaceChildren(...nodes) {this.text = ""; this.childNodes = nodes;}
        set textContent(value) {this.text = value; this.childNodes = [];}
        get textContent() {return this.text + this.childNodes.map(node => node.textContent).join("");}
    }
    class Dialog {
        constructor(id, invalid = false, kind) {
            this.id = id;
            this.nodeName = "DIALOG";
            this.dataset = {};
            this.invalid = invalid;
            this.open = false;
            this.classList = {contains: value => value === kind};
            this.attributes = [];
        }
        querySelector() {return this.invalid ? {} : null;}
        querySelectorAll() {return [];}
        removeAttribute() {this.open = false;}
        showModal() {this.open = true;}
        close() {this.open = false;}
        remove() {dialogs.delete(this.id);}
        dispatchEvent() {}
    }
    const context = loaderContext({
        HTMLDialogElement: Dialog,
        runQualityDirectoryRequest: read => read(),
        document: {
            documentElement: {lang: "en"},
            querySelector: () => null,
            querySelectorAll: () => [],
            getElementById: id => dialogs.get(id),
            addEventListener(type, handler) {(handlers[type] ||= []).push(handler);},
            createElement: () => new StatusElement(),
            body: {append(dialog) {dialogs.set(dialog.id, dialog);}},
        },
        DOMParser: class {parseFromString(value) {return {getElementById: id => value.id === id ? value : null};}},
        fetch: (url, options) => new Promise((resolve, reject) => attempts.push({url, options, resolve, reject})),
    });
    function link(id) {
        return {
            href: `https://aranami.example/article-list/resources/${id}.html#${id}`,
            dataset: {qualityDetail: id}, textContent: "40 articles", isConnected: true, attributes: new Map(),
            hasAttribute(name) {return this.attributes.has(name);},
            closest() {return null;},
            setAttribute(name, value) {this.attributes.set(name, value);},
            removeAttribute(name) {this.attributes.delete(name);},
            after() {}, focus() {this.focused = true;},
        };
    }
    function click(link, extras = {}) {
        const event = {target: {closest: () => link}, preventDefault() {this.prevented = true;}, stopPropagation() {this.stopped = true;}, ...extras};
        return {event, complete: handlers.click[0](event)};
    }
    context.initializeQualityDetails();
    return {context, handlers, dialogs, attempts, Dialog, link, click};
}

test("detail links preserve modified clicks, target navigation and missing-dialog fallback", async () => {
    const view = detailFixture();
    for (const extras of [{ctrlKey: true}, {metaKey: true}, {shiftKey: true}, {altKey: true}, {button: 1}]) {
        const {event, complete} = view.click(view.link("author-1"), extras);
        await complete;
        assert.equal(event.prevented, undefined);
    }
    const target = view.link("author-1"); target.target = "_blank";
    assert.equal(view.click(target).event.prevented, undefined);
    view.context.HTMLDialogElement = undefined;
    assert.equal(view.click(view.link("author-1")).event.prevented, undefined);
    assert.equal(view.attempts.length, 0);
});

test("detail loading is deduplicated, opens only the latest intent and restores focus", async () => {
    const view = detailFixture();
    const first = view.link("author-1"), second = view.link("author-2");
    const click1 = view.click(first), repeated = view.click(first);
    assert.equal(view.attempts.length, 1);
    assert.equal(first.hasAttribute("aria-busy"), true);
    assert.equal(first.qualityDetailStatus.childNodes.length, 2);
    assert.equal(first.qualityDetailStatus.childNodes[0].className, "quality-detail-loading");
    const click2 = view.click(second);
    assert.equal(view.attempts.length, 2);
    assert.equal(click1.event.prevented, true);
    assert.equal(first.hasAttribute("aria-busy"), false);
    assert.equal(first.qualityDetailStatus.textContent, "");
    assert.equal(second.hasAttribute("aria-busy"), true);
    view.attempts[0].resolve(response(new view.Dialog("author-1"), "text/html"));
    await Promise.all([click1.complete, repeated.complete]);
    assert.equal(view.dialogs.size, 0);
    view.attempts[1].resolve(response(new view.Dialog("author-2"), "text/html"));
    await click2.complete;
    assert.equal(view.dialogs.get("author-2").open, true);
    assert.equal(view.dialogs.has("author-1"), false);
    assert.equal(second.hasAttribute("aria-busy"), false);
    assert.equal(second.qualityDetailStatus.childNodes.length, 0);
    second.focused = false;
    view.handlers.close[0]({target: view.dialogs.get("author-2")});
    assert.equal(second.focused, true);
    await view.click(second).complete;
    assert.equal(view.attempts.length, 2);
});

test("older article and attribution links share requests and survive replacing the row", async () => {
    const view = detailFixture();
    const link = (kind, generation = "directory-a") => {
        const control = view.link(`quality-article-7-${kind}`);
        const id = control.dataset.qualityDetail;
        control.href = `https://aranami.example/article-list/resources/${generation}.json?q=${kind}#${id}`;
        return control;
    };
    const close = dialog => {
        dialog.close();
        view.handlers.close[0]({target: dialog});
        assert.equal(view.dialogs.has(dialog.id), false);
    };
    const details = link("details"), authorship = link("authorship");
    await view.click(details, {ctrlKey: true}).complete;
    assert.equal(view.attempts.length, 0);

    const detailDialog = new view.Dialog(details.dataset.qualityDetail, false, "analysis-article-dialog");
    const first = view.click(details), duplicate = view.click(details);
    assert.equal(view.attempts.length, 1);
    view.attempts[0].resolve(response(detailDialog, "text/html"));
    await Promise.all([first.complete, duplicate.complete]);
    assert.equal(detailDialog.open, true);
    details.focused = false;
    close(detailDialog);
    assert.equal(details.focused, true);

    const authorshipDialog = new view.Dialog(authorship.dataset.qualityDetail, false, "analysis-authorship-dialog");
    const second = view.click(authorship);
    assert.equal(view.attempts.length, 2);
    view.attempts[1].resolve(response(authorshipDialog, "text/html"));
    await second.complete;
    assert.equal(authorshipDialog.open, true);
    close(authorshipDialog);

    details.isConnected = false;
    for (const [kind, dialog] of [["details", detailDialog], ["authorship", authorshipDialog]]) {
        await view.click(link(kind)).complete;
        assert.equal(dialog.open, true);
        close(dialog);
    }
    assert.equal(view.attempts.length, 2);

    const updated = view.click(link("details", "directory-b"));
    assert.equal(view.attempts.length, 3);
    view.attempts[2].reject(new Error("fixture offline"));
    await updated.complete;
    assert.equal(view.dialogs.size, 0);
});

test("one activation retries a busy directory and opens the requested detail", async () => {
    const view = detailFixture();
    const link = view.link("quality-article-7-details");
    link.href = "/article-list/resources/directory-a.json?q=details";
    view.context.setTimeout = callback => setImmediate(callback);
    const click = view.click(link);
    view.attempts[0].resolve({status: 429});
    await new Promise(setImmediate);
    await new Promise(setImmediate);
    assert.equal(view.attempts.length, 2);
    assert.equal(view.attempts[1].options.headers.Accept, "text/html");
    const dialog = new view.Dialog(link.dataset.qualityDetail, false, "analysis-article-dialog");
    view.attempts[1].resolve(response(dialog, "text/html"));
    await click.complete;
    assert.equal(dialog.open, true);
    assert.equal(link.qualityDetailStatus.textContent, "");
});

test("invalid detail HTML stays out of the document and the original link retries", async () => {
    const view = detailFixture(), link = view.link("author-1");
    const first = view.click(link);
    view.attempts[0].resolve(response(new view.Dialog("author-1", true), "text/html"));
    await first.complete;
    assert.equal(view.dialogs.size, 0);
    assert.match(link.qualityDetailStatus.textContent, /could not load/);
    assert.equal(link.qualityDetailStatus.childNodes.length, 0);
    const retry = view.click(link);
    assert.equal(link.qualityDetailStatus.childNodes[0].className, "quality-detail-loading");
    view.attempts[1].resolve(response(new view.Dialog("author-1"), "text/html"));
    await retry.complete;
    assert.equal(view.dialogs.get("author-1").open, true);
    assert.equal(link.qualityDetailStatus.textContent, "");
});

test("Escape cancels a pending detail opening without inserting its response", async () => {
    const view = detailFixture(), link = view.link("author-1");
    const pending = view.click(link);
    for (const handle of view.handlers.keydown) handle({key: "Escape"});
    assert.equal(link.hasAttribute("aria-busy"), false);
    assert.equal(link.qualityDetailStatus.childNodes.length, 0);
    view.attempts[0].resolve(response(new view.Dialog("author-1"), "text/html"));
    await pending.complete;
    assert.equal(view.dialogs.size, 0);
    assert.equal(link.qualityDetailStatus.textContent, "");
});

test("pending details keep the article count unchanged and show a spinner with a hidden localized announcement", async () => {
    const view = detailFixture(), link = view.link("author-1");
    link.textContent = interfaceMessages["quality_authorship.articles"]["zh-hans"].replace("{count}", "40");
    link.dataset.loading = interfaceMessages["quality_analysis.loading_details"]["zh-hans"];
    const pending = view.click(link);
    assert.equal(link.textContent, "40篇条目");
    assert.equal(link.hasAttribute("aria-busy"), true);
    const [spinner, announcement] = link.qualityDetailStatus.childNodes;
    assert.equal(link.qualityDetailStatus.getAttribute("role"), "status");
    assert.equal(spinner.className, "quality-detail-loading");
    assert.equal(spinner.getAttribute("aria-hidden"), "true");
    assert.equal(spinner.textContent, "");
    assert.equal(announcement.className, "visually-hidden");
    assert.equal(announcement.textContent, "正在加载详情…");
    view.attempts[0].resolve(response(new view.Dialog("author-1"), "text/html"));
    await pending.complete;
    assert.equal(link.textContent, "40篇条目");
    assert.equal(link.qualityDetailStatus.childNodes.length, 0);
});

test("newly loaded details inherit the current cohort before table enhancement", () => {
    const rows = [{dataset: {matrixPage: "12"}}, {dataset: {matrixPage: "13"}}];
    const context = loaderContext();
    context.document.querySelector = () => ({qualitySelectedIds: new Set(["13"])});
    context.applyQualityDetailCohort({querySelector: () => null, querySelectorAll: () => rows});
    assert.equal(rows[0].dataset.cohort, "0");
    assert.equal(rows[1].dataset.cohort, "1");
});

test("full contributor profiles retain their saved totals and rows when opened", () => {
    const context = loaderContext();
    const profile = {
        querySelector: selector => selector.includes("[data-quality-unfiltered]") ? {} : null,
        querySelectorAll() {throw new Error("The profile's rows must not be filtered");},
    };
    const opener = {closest() {throw new Error("The filtered row is not a profile total");}};
    context.applyQualityDetailCohort(profile, opener);
});

test("details opened before catalog loading use the server-rendered initial selection", () => {
    const rows = [{dataset: {matrixPage: "12"}}, {dataset: {matrixPage: "13"}}];
    const form = {dataset: {selectedPageIds: "[12]"}};
    const context = loaderContext();
    const detail = {querySelector: () => null, querySelectorAll: () => rows};
    context.document.querySelector = () => form;
    context.applyQualityDetailCohort(detail);
    assert.equal(rows[0].dataset.cohort, "1");
    assert.equal(rows[1].dataset.cohort, "0");
    form.qualitySelectedIds = new Set(["13"]);
    context.applyQualityDetailCohort(detail);
    assert.equal(rows[0].dataset.cohort, "0");
    assert.equal(rows[1].dataset.cohort, "1");
});

test("closed legacy author dialogs do not build or sort their tables at startup", () => {
    const view = detailFixture();
    const host = {closest: () => ({open: false}), querySelector() {throw new Error("Closed table was initialized");}};
    view.context.document.querySelectorAll = selector => selector === "[data-quality-authorship-table]" ? [host] : [];
    assert.doesNotThrow(() => view.context.initializeQualityAuthorship());
});

function attributionFixture() {
    class Element {
        constructor(tag) {
            this.tagName = tag; this.childNodes = []; this.text = "";
            this.dataset = {}; this.attributes = new Map(); this.handlers = {};
            this.classList = {add: name => {this.className = [this.className, name].filter(Boolean).join(" ");}};
        }
        append(...children) {this.childNodes.push(...children);}
        prepend(...children) {this.childNodes.unshift(...children);}
        replaceChildren(...children) {this.text = ""; this.childNodes = children;}
        set textContent(value) {this.text = value; this.childNodes = [];}
        get textContent() {return this.text + this.childNodes.map(child => child.textContent).join("");}
        get cells() {return this.childNodes.filter(child => ["td", "th"].includes(child.tagName));}
        get rows() {return this.childNodes.filter(child => child.tagName === "tr");}
        setAttribute(name, value) {this.attributes.set(name, value); if (name === "class") this.className = value;}
        getAttribute(name) {return this.attributes.get(name);}
        hasAttribute(name) {return this.attributes.has(name);}
        removeAttribute(name) {this.attributes.delete(name);}
        toggleAttribute(name, force) {if (force) this.setAttribute(name, ""); else this.removeAttribute(name);}
        addEventListener(name, callback) {(this.handlers[name] ||= []).push(callback);}
        cloneNode() {
            const clone = new Element(this.tagName);
            clone.text = this.text; clone.className = this.className;
            clone.dataset = {...this.dataset}; clone.attributes = new Map(this.attributes);
            clone.childNodes = this.childNodes.map(child => child.cloneNode(true));
            return clone;
        }
    }
    const context = loaderContext();
    context.document.createElement = tag => new Element(tag);
    context.document.createElementNS = (_, tag) => new Element(tag);
    context.document.createTextNode = text => {const node = new Element("#text"); node.textContent = text; return node;};
    context.document.documentElement = {lang: "en"};
    const body = new Element("div");
    const labels = {authorship_unavailable: "Data not acquired", no_top_editors: "Data acquired; no editor contributed at least 10%.", main_unavailable: "Not obtained", no_main_contributors: "None", contributors: "Editor", editor_share: "Share", editor_bytes: "Bytes", attributed_revision: "View the analyzed revision"};
    return {context, body, labels, Element};
}

function queryFixture(parse, locale = "en") {
    const {context, body: panel, Element} = attributionFixture();
    context.document.documentElement.lang = locale;
    const labels = Object.fromEntries(Object.entries(interfaceMessages)
        .filter(([key]) => key.startsWith("article_query."))
        .map(([key, label]) => [key.split(".")[1], label[locale]]));
    panel.dataset.articleQuery = JSON.stringify(labels);
    panel.isConnected = true;
    context.document.createElement = tag => Object.assign(new Element(tag), {
        querySelector: () => null, querySelectorAll: () => [], scrollIntoView() {},
    });
    context.document.createDocumentFragment = () => new Element("fragment");
    const reads = [];
    Object.assign(context, {AbortSignal, URLSearchParams, fetch: async url => {
        const parameters = new URL(url, context.location.href).searchParams;
        const expression = parameters.get("expression");
        const preview = parameters.get("preview");
        reads.push([expression, preview]);
        return {ok: true, json: async () => parse(expression, preview)};
    }});
    vm.runInNewContext(querySource, context);
    const host = {querySelector: selector => selector === "[data-article-query]" ? panel : null};
    const summaryCode = new Element("code"), summaryUnset = new Element("span");
    const summary = {querySelector: selector => selector === "code" ? summaryCode : summaryUnset};
    let changed;
    const form = {querySelector: selector => selector === "[data-article-query-summary]" ? summary : null};
    const editor = context.initializeArticleQuery(host, form, () => changed());
    const descendants = node => [node, ...(node.childNodes ?? []).flatMap(descendants)];
    const nodes = () => descendants(panel);
    const code = nodes().find(node => node.tagName === "textarea" && node.className.includes("article-query-code"));
    const checks = nodes().find(node => node.tagName === "ul");
    const click = label => nodes().find(node => node.tagName === "button" && node.textContent === label).handlers.click[0]();
    const run = () => new Promise(resolve => { changed = resolve; click(labels.run); });
    return {code, checks, labels, reads, editor, click, nodes, run, summaryCode, summaryUnset};
}

test("the condition editor preserves OR groups, excluded filters and arbitrary code on round trips", async () => {
    const cat = {op: "term", name: "cat", value: ["Sports", "Arcade"], options: {depth: 2}};
    const wiki = {op: "term", name: "has_wiki", value: "zh", options: {}};
    const excluded = {op: "not", children: [wiki]};
    const creator = {op: "term", name: "author", value: "Alice", options: {}};
    const groups = {op: "or", children: [{op: "and", children: [cat, excluded]}, creator]};
    const nested = {op: "and", children: [creator, {op: "or", children: [cat, wiki]}]};
    const expression = '((cat({"Sports", "Arcade"}, depth=2) & ~has_wiki("zh")) | author("Alice"))';
    for (const locale of ["en", "zh-hans", "zh-hant"]) {
        const {code, click, editor, labels, nodes, run} = queryFixture(source => ({
            tree: source === expression ? groups : nested,
        }), locale);
        const sections = () => nodes().filter(node => node.className?.split(" ").includes("article-query-group"));
        code.value = expression;
        code.handlers.input[0]();
        await click(labels.precheck);
        assert.equal(sections().length, 2);
        const titles = nodes().find(node => node.tagName === "textarea" && node !== code);
        assert.equal(titles.value, "Sports\nArcade");
        const exclude = nodes().filter(node => node.type === "checkbox").slice(0, 3);
        assert.deepEqual(exclude.map(node => node.checked), [false, true, false]);
        titles.value = " Sports \n\n Arcade ";
        titles.handlers.input[0]();
        assert.equal(code.value, expression);
        await run();
        assert.equal(editor.options().expression, expression);
        const original = 'author("Alice") & (cat({"Sports", "Arcade"}, depth=2) | has_wiki("zh"))';
        code.value = original;
        code.handlers.input[0]();
        await click(labels.precheck);
        assert.equal(sections().length, 0);
        assert.ok(nodes().some(node => node.textContent === labels.nested));
        assert.ok(nodes().some(node => node.tagName === "details" && node.open));
        await run();
        assert.equal(editor.options().expression, original);
        editor.reset();
        assert.equal(sections().length, 1);
        assert.equal(code.value, "");
    }
});

test("applying a checked condition reuses validation and shows the code in the filter form", async () => {
    const {code, checks, labels, reads, editor, click, run, summaryCode, summaryUnset} = queryFixture((expression, preview) => {
        const value = JSON.parse(expression.slice(5, -1));
        const start = 0, end = expression.length;
        const tree = {op: "term", name: "link", value, options: {}, start, end};
        return {tree, ...(preview === "1" ? {
            checks: [{site: "zh", entered: value, status: "missing", start, end}],
        } : {})};
    });

    code.value = 'link("First title")';
    await click(labels.precheck);
    assert.equal(checks.childNodes[0].dataset.queryStatus, "missing");
    await run();
    assert.deepEqual(reads, [[code.value, "1"]]);
    assert.equal(editor.options().expression, code.value);
    assert.equal(summaryCode.textContent, code.value);
    assert.equal(summaryCode.hidden, false);
    assert.equal(summaryUnset.hidden, true);
    assert.equal(checks.childNodes[0].dataset.queryStatus, "missing");

    code.value = 'link("Edited title")';
    code.handlers.input[0]();
    await run();
    assert.deepEqual(reads, [['link("First title")', "1"], [code.value, "0"]]);
    assert.equal(editor.options().expression, code.value);
    editor.reset();
    assert.equal(editor.options().expression, undefined);
    assert.equal(summaryCode.hidden, true);
    assert.equal(summaryUnset.hidden, false);
});

test("parsed metadata expressions restore UTC precision, open bounds, names, roles and localized coverage", async () => {
    const expression = '(created("..2025-03-01T09:30:00Z") & last_edit("2025-04-01T08:45Z..") & author({"甲", "乙"}, role="significant"))';
    for (const locale of ["en", "zh-hans", "zh-hant"]) {
        const {code, click, editor, labels, nodes, run} = queryFixture(() => ({
            tree: {op: "and", children: [
                {op: "term", name: "created", value: "..2025-03-01T09:30:00Z", options: {}},
                {op: "term", name: "last_edit", value: "2025-04-01T08:45Z..", options: {}},
                {op: "term", name: "author", value: ["甲", "乙"], options: {role: "significant"}},
            ]},
            checks: [],
        }), locale);
        code.value = expression;
        code.handlers.input[0]();
        await click(labels.precheck);
        const selects = label => nodes().filter(node => node.tagName === "select" && node.getAttribute("aria-label") === label);
        const inputs = nodes().filter(node => node.tagName === "input" && node.type !== "checkbox");
        assert.deepEqual(selects(labels.period).map(node => node.value), ["range", "range"]);
        assert.deepEqual(selects(labels.precision).map(node => node.value), ["day", "second", "minute", "day"]);
        assert.deepEqual(inputs.map(node => [node.type, node.value]), [
            ["date", ""], ["datetime-local", "2025-03-01T09:30:00"], ["datetime-local", "2025-04-01T08:45"],
            ["date", ""], ["text", "甲"], ["text", "乙"],
        ]);
        const [role] = selects(labels.role);
        assert.equal(role.value, "significant");
        assert.equal(selects(labels.site).length + selects(labels.on).length, 0);
        assert.equal(nodes().find(node => node.className?.includes("article-query-feedback")).textContent, labels.valid);
        await run();
        assert.equal(editor.options().expression, expression);
        editor.updated({source: "directory", observed_at: null, unknown: 1});
        const observed = nodes().find(node => node.className?.includes("article-query-observed"));
        assert.equal(observed.textContent, labels.directory + " " + labels.unknown_one.replace("{count}", "1"));
        editor.updated({source: "directory", observed_at: null, unknown: 0});
        assert.equal(observed.textContent, labels.directory);

        // Native datetime-local controls can omit the explicitly selected zero seconds.
        inputs[1].value = "2025-03-01T09:30";
        inputs[1].handlers.input[0]();
        assert.equal(code.value, expression);
        role.value = "main";
        role.handlers.change[0]();
        assert.equal(code.value, expression.replace(', role="significant"', ""));
    }
});

function pagerFixture(Element, template = "{start}–{end} of {total}", pageSize = "10") {
    const nav = new Element("nav"), status = new Element("span"), size = new Element("select");
    const rangeGroup = new Element("span");
    rangeGroup.querySelector = selector => selector === ".ui-table-pager__range" ? status : undefined;
    const input = new Element("input"), pages = new Element("span");
    const buttons = Object.fromEntries(["first", "previous", "next", "last"].map(action => [action, new Element("button")]));
    nav.dataset.pageStatus = template;
    size.value = pageSize;
    const elements = {
        "select": size,
        ".ui-table-pager__center": rangeGroup,
        ".quality-page-number input": input,
        "[data-quality-page-total]": pages,
    };
    for (const [action, button] of Object.entries(buttons)) elements[`[data-page-action="${action}"]`] = button;
    nav.querySelector = selector => elements[selector];
    return {nav, status, rangeGroup, size, input, pages, buttons};
}

test("the shared pager clamps typed jumps, shows committed ranges and resets on a size change", () => {
    const {context, Element} = attributionFixture();
    const {nav, status, rangeGroup, size, input, pages, buttons} = pagerFixture(Element, undefined, "1");
    const requests = [];
    let requested = 1;
    const pager = context.initializeLocalPager(nav, () => requested, (page, byButton, button) => {
        requested = page;
        requests.push({page, byButton, button});
        pager.setLoading(true, button);
    }, "Loading articles…");
    pager.show(context.pageWindow(1, 1, 12226), 1, 12226);
    assert.equal(input.value, "1");
    assert.equal(input.max, "12226");
    assert.equal(pages.textContent, "12\u2009226");
    assert.equal(status.textContent, "1–1 of 12\u2009226");
    assert.equal(rangeGroup.dataset.pageRangeWidth, "12\u2009226–12\u2009226 of 12\u2009226");
    assert.equal(buttons.previous.disabled, true);
    assert.equal(buttons.next.disabled, false);

    input.valueAsNumber = 12227;
    input.handlers.keydown[0]({key: "Enter", preventDefault() {}});
    input.valueAsNumber = NaN;
    input.handlers.change[0]();
    assert.equal(input.value, "12226");
    assert.equal(status.textContent, "1–1 of 12\u2009226");
    assert.deepEqual(requests, [{page: 12226, byButton: false, button: undefined}]);
    assert.ok(rangeGroup.hasAttribute("data-quality-page-loading"));

    pager.show(context.pageWindow(requested, 1, 12226), 1, 12226);
    assert.equal(rangeGroup.dataset.pageRangeWidth, "12\u2009226–12\u2009226 of 12\u2009226");
    assert.equal(buttons.last.disabled, true);
    buttons.previous.handlers.click[0]();
    assert.deepEqual(requests.at(-1), {page: 12225, byButton: true, button: buttons.previous});
    assert.ok(buttons.previous.hasAttribute("data-quality-page-loading"));
    assert.ok(!rangeGroup.hasAttribute("data-quality-page-loading"));
    assert.equal(nav.childNodes[0].className, "visually-hidden");
    assert.equal(nav.childNodes[0].textContent, "Loading articles…");
    size.handlers.change[0]();
    assert.deepEqual(requests.at(-1), {page: 1, byButton: false, button: undefined});
    assert.ok(!buttons.previous.hasAttribute("data-quality-page-loading"));
    pager.setLoading();

    pager.show(context.pageWindow(requested, 1, 0), 0, 0);
    assert.equal(status.textContent, "0–0 of 0");
    assert.equal(input.max, "1");
    assert.ok(Object.values(buttons).every(button => button.disabled));
});

test("retained pager markup without a range child still updates in place", () => {
    const {context, Element} = attributionFixture();
    const {nav, rangeGroup} = pagerFixture(Element);
    rangeGroup.querySelector = () => null;
    rangeGroup.textContent = "Saved range";
    const pager = context.initializeLocalPager(nav, () => 1, () => {});
    assert.equal(rangeGroup.textContent, "Saved range");
    pager.show(context.pageWindow(1, 10, 12), 10, 12);
    assert.equal(rangeGroup.textContent, "1–10 of 12");
    assert.equal(rangeGroup.childNodes[0].className, "ui-table-pager__range");
});

test("the remote article directory starts from its prepared page and tracks the newest sort", async () => {
    const {context, Element} = attributionFixture();
    const requests = [];
    const loadingPage = interfaceMessages["quality_analysis.loading_page"]["zh-hans"];
    const form = new Element("form");
    form.dataset = {directoryUrl: "/directory", loadingPage, pageFailed: "Failed"};
    form.qualityMetadata = {total: 1};
    const host = new Element("div"), body = new Element("tbody"), table = new Element("table");
    const headings = Array.from({length: 13}, () => new Element("th"));
    for (const column of [2, 3, 6, 7, 8]) headings[column].dataset.sortType = "number";
    for (const column of [4, 9, 10]) headings[column].dataset.sortType = "date";
    const row = new Element("tr");
    for (const label of ["1", "Prepared article"]) {
        const cell = new Element("td");
        cell.textContent = label;
        row.append(cell);
    }
    const controls = Object.fromEntries(
        ["search", "controls", "page-status", "no-matches", "reset"]
            .map(name => [`[data-analysis-${name}]`, new Element("div")]));
    const {nav, size} = pagerFixture(Element);
    controls['[data-table-pager="articles"]'] = nav;
    controls["[data-analysis-search]"].value = "Early draft";
    form.querySelector = selector => controls[selector] || null;
    host.isConnected = true;
    host.querySelector = selector => selector === "table" ? table : controls[selector] || null;
    host.querySelectorAll = () => [row];
    table.tBodies = [body];
    table.querySelectorAll = () => headings;
    context.document.querySelector = selector => selector === "[data-quality-matrix]" ? form : host;
    context.document.addEventListener = () => {};
    context.initializeArticleQuery = () => null;
    context.directoryRows = (_metadata, rows) => rows;
    context.requestQualityPage = (_form, _selection, options, signal) =>
        new Promise((resolve, reject) => requests.push({options, signal, resolve, reject}));

    context.initializeQualityAnalysis();
    const status = controls["[data-analysis-page-status]"];
    const click = column => headings[column].childNodes[0].handlers.click[0]();
    assert.equal(status.textContent, "");
    assert.match(body.textContent, /Prepared article/);
    assert.equal(requests.length, 0);
    click(1);
    assert.equal(requests[0].options.search, undefined);
    assert.equal(requests[0].options.descending, false);
    assert.equal(status.textContent, "");
    assert.ok(headings[1].childNodes[0].hasAttribute("data-quality-page-loading"));
    assert.equal(nav.childNodes[0].textContent, loadingPage);
    assert.equal(table.getAttribute("aria-busy"), "true");
    assert.ok(headings.every(heading => !heading.hasAttribute("data-quality-sort-loading")));
    assert.equal(headings[4].getAttribute("aria-sort"), "none");
    click(6);
    assert.ok(requests[0].signal.aborted);
    requests[0].resolve({rows: [], total: 0, page: 1});
    await new Promise(setImmediate);
    assert.equal(table.getAttribute("aria-busy"), "true");
    assert.equal(status.textContent, "");
    assert.ok(!headings[1].childNodes[0].hasAttribute("data-quality-page-loading"));
    assert.ok(headings[6].childNodes[0].hasAttribute("data-quality-page-loading"));
    assert.match(body.textContent, /Prepared article/);
    requests[1].reject(new Error("Unavailable"));
    await new Promise(setImmediate);
    assert.ok(!table.hasAttribute("aria-busy"));
    assert.equal(status.textContent, "Failed");
    assert.equal(headings[4].getAttribute("aria-sort"), "none");
    click(6);
    assert.equal(requests[2].options.descending, true);
    requests[2].resolve({rows: [row], total: 1, page: 1});
    await new Promise(setImmediate);
    assert.ok(!table.hasAttribute("aria-busy"));
    assert.ok(!headings[6].childNodes[0].hasAttribute("data-quality-page-loading"));
    assert.equal(headings[6].getAttribute("aria-sort"), "descending");
    assert.equal(status.textContent, "");

    size.value = "20";
    size.handlers.change[0]();
    requests[3].reject(new Error("Unavailable"));
    await new Promise(setImmediate);
    assert.equal(size.value, "10");
    assert.match(body.textContent, /Prepared article/);
    for (const [index, descending] of [[6, false], [2, true], [3, true], [4, true], [5, false], [7, true], [8, true],
        [9, true], [10, true], [11, false], [12, false]]) {
        click(index);
        const request = requests.at(-1);
        assert.equal(request.options.column, index);
        assert.equal(request.options.descending, descending);
        request.resolve({rows: [row], total: 1, page: 1});
        await new Promise(setImmediate);
    }
});

for (const view of ["contributor directory", "standalone contributor article list"]) {
    test(`the ${view} preserves its rows while sorting`, async () => {
        const {context, Element} = attributionFixture();
        const host = new Element("div"), table = new Element("table"), body = new Element("tbody");
        const loadingPage = interfaceMessages["quality_analysis.loading_page"]["zh-hans"];
        const standalone = view === "standalone contributor article list";
        const captions = standalone
            ? ["#", "标题", "品质", "重要度", "日期", "正文", "大小"]
            : ["#", "贡献者", "条目数", "正文", "大小", "最近活跃"];
        const headings = captions.map(label => {
            const heading = new Element("th");
            heading.textContent = label;
            return heading;
        });
        const first = new Element("tr"), sorted = new Element("tr");
        first.textContent = "Prepared row";
        sorted.textContent = "Sorted row";
        body.append(first);
        table.tBodies = [body];
        table.querySelectorAll = () => headings;
        host.append(table);
        host.querySelector = () => table;
        host.isConnected = true;
        const form = standalone ? null : {qualitySelection: {}, dataset: {loadingPage, pageFailed: "Failed"}};
        const dialogs = new Element("div");
        const detail = standalone ? {
            dataset: {loadingPage, failed: "Failed", total: "1", controls: "{}"},
            querySelector: selector => selector === "[data-quality-dialogs]" ? dialogs : {replaceWith() {}},
        } : null;
        host.closest = selector => selector === '[data-quality-page="author"]' ? detail : null;
        if (!standalone) host.dataset.authorTotal = "1";
        context.document.querySelectorAll = () => [host];
        context.document.querySelector = () => form;
        context.document.addEventListener = () => {};
        const {nav} = pagerFixture(Element);
        context.createLocalPager = () => nav;
        const requests = [];
        const request = (options, signal) => new Promise((resolve, reject) => requests.push({options, signal, resolve, reject}));
        context.requestQualityPage = (_form, _selection, options, signal) => request(options, signal);
        context.requestAuthorArticles = (_path, options, signal) => request(options, signal);

        context.initializeQualityAuthorship();
        const [status, renderedTable, footer] = host.childNodes;
        const click = column => headings[column].childNodes[0].handlers.click[0]();
        assert.equal(status.getAttribute("role"), "status");
        assert.equal(renderedTable, table);
        if (!standalone) {
            assert.equal(footer.className, "ui-table__footer");
            assert.deepEqual(footer.childNodes, [nav]);
        }
        assert.equal(status.textContent, "");
        const initialSort = headings[standalone ? 4 : 3];
        click(1);
        assert.equal(status.textContent, "");
        assert.ok(headings[1].childNodes[0].hasAttribute("data-quality-page-loading"));
        assert.equal(nav.childNodes[0].textContent, loadingPage);
        assert.equal(table.getAttribute("aria-busy"), "true");
        assert.equal(initialSort.getAttribute("aria-sort"), "descending");
        assert.equal(headings[1].textContent, captions[1]);
        assert.ok(!headings[1].hasAttribute("data-quality-sort-loading"));
        click(2);
        assert.equal(requests[0].signal.aborted, true);
        requests[0].resolve({rows: [], dialogs: [], total: 0, page: 1});
        await new Promise(setImmediate);
        assert.equal(status.textContent, "");
        assert.ok(!headings[1].childNodes[0].hasAttribute("data-quality-page-loading"));
        assert.ok(headings[2].childNodes[0].hasAttribute("data-quality-page-loading"));
        assert.equal(body.textContent, "Prepared row");
        requests[1].reject(new Error("Unavailable"));
        await new Promise(setImmediate);
        assert.equal(status.textContent, "Failed");
        assert.ok(!table.hasAttribute("aria-busy"));
        assert.equal(initialSort.getAttribute("aria-sort"), "descending");

        click(2);
        assert.equal(requests[2].options.descending, false);
        requests[2].resolve({rows: [sorted], dialogs: [], total: 1, page: 1});
        await new Promise(setImmediate);
        assert.equal(body.textContent, "Sorted row");
        assert.equal(status.textContent, "");
        assert.ok(!table.hasAttribute("aria-busy"));
        assert.ok(!headings[2].childNodes[0].hasAttribute("data-quality-page-loading"));
        assert.equal(headings[2].getAttribute("aria-sort"), "ascending");
    });
}

function contributionFixture(total = 1) {
    const {context, Element} = attributionFixture();
    const host = new Element("div"), table = new Element("table"), body = new Element("tbody");
    const period = new Element("form"), start = new Element("input"), end = new Element("input");
    const submit = new Element("button"), feedback = new Element("p"), failure = new Element("span");
    const wrapper = new Element("div");
    const recent = new Element("fieldset"), days = new Element("input");
    const any = {value: "any"}, custom = {value: "custom", checked: false};
    days.value = "";
    days.validity = {valid: true};
    recent.querySelector = selector => ({
        '[name="active_days"]': days, '[value="custom"]': custom,
        '[name="activity"]:checked': custom.checked ? custom : any,
    })[selector];
    const headings = Array.from({length: 6}, () => new Element("th"));
    const form = {qualitySelection: {chosen: new Set(["FA:High"]), filters: {search: "Saved"}}, dataset: {}};
    const {nav, size, buttons, input} = pagerFixture(Element);
    const requests = [], timers = [];
    start.value = end.value = "";
    end.focus = () => {context.document.activeElement = end;};
    end.parentElement = {classList: new Set()};
    end.parentElement.classList.remove = end.parentElement.classList.delete;
    wrapper.hidden = true;
    feedback.dataset.dateOrder = "Reversed";
    period.dataset = {
        incomplete: "Incomplete", empty: "No dated rows", failed: "Failed to filter",
        loading: "Loading contributors",
    };
    period.closest = selector => selector === "form" ? period : wrapper;
    period.querySelectorAll = () => [start, end];
    period.querySelector = selector => ({
        "[data-date-order]": feedback, "button[type=submit]": submit,
        "[data-contribution-failed]": failure, "[data-recent-activity]": recent,
    })[selector];
    const reset = () => {
        for (const handler of period.handlers.reset) handler(new Event("reset"));
        start.value = end.value = days.value = "";
        custom.checked = false;
    };
    host.closest = selector => selector === "section" ? {querySelector: () => period} : null;
    host.isConnected = true;
    host.dataset = {authorTotal: String(total), authorEmpty: "No rows"};
    table.tBodies = [body];
    table.querySelectorAll = () => headings;
    const row = text => Object.assign(new Element("tr"), {textContent: text});
    body.append(row("Initial"));
    context.createLocalPager = () => nav;
    context.setTimeout = callback => timers.push(callback);
    context.requestQualityPage = (_form, selection, options, signal, {speculative}) => new Promise((resolve, reject) => {
        requests.push({selection, options, signal, speculative, reject, finish(text, extra = {}) {
            resolve({page: options.page, total: text ? 1 : 0, rows: text ? [row(text)] : [], ...extra});
        }});
    });
    context.initializePagedAuthorship(host, table, null, form);
    const draft = (from, to) => {
        start.value = from;
        end.value = to;
        for (const handler of period.handlers.input) handler(new Event("input"));
    };
    const submitFilters = () => {
        const event = new Event("submit", {cancelable: true});
        for (const handler of period.handlers.submit) handler(event);
        assert.ok(event.defaultPrevented);
    };
    const filter = (from, to) => { draft(from, to); submitFilters(); };
    const setActivity = number => {
        days.value = String(number);
        days.valueAsNumber = number;
        days.handlers.input[0]();
    };
    return {form, start, end, wrapper, submit, reset, submitFilters, feedback, failure, draft, filter, requests, timers,
        size, buttons, days, custom, setActivity,
        input, body, status: host.childNodes.find(node => node.className === "quality-page-status"), document: context.document,
        sort: () => headings[1].childNodes[0].handlers.click[0]()};
}

test("contribution dates validate before reading and distinguish incomplete coverage from empty results", async () => {
    const {wrapper, filter, requests, end, feedback, failure, reset, status, submit, document, body} = contributionFixture();
    assert.equal(wrapper.hidden, false);
    filter("2026-01-02", "2026-01-01");
    assert.equal(document.activeElement, end);
    assert.equal(end.getAttribute("aria-invalid"), "true");
    assert.equal(feedback.textContent, "Reversed");
    assert.equal(requests.length, 0);
    assert.equal(body.textContent, "Initial");
    reset();
    assert.equal(end.value, "");
    assert.equal(feedback.textContent, "");
    assert.ok(!end.hasAttribute("aria-invalid"));
    assert.equal(requests.length, 0);
    filter("2026-01-02", "2026-01-02");
    assert.equal(feedback.textContent, "");
    assert.ok(!end.hasAttribute("aria-invalid"));
    assert.ok(submit.hasAttribute("data-quality-page-loading"));
    requests[0].finish("", {period_incomplete: true});
    await new Promise(setImmediate);
    assert.equal(failure.textContent, "");
    assert.equal(status.textContent, "Incomplete");
    assert.ok(!submit.hasAttribute("data-quality-page-loading"));
    filter("", "2026-01-02");
    assert.ok(!Object.hasOwn(requests[1].options, "contribution_from"));
    requests[1].finish("");
    await new Promise(setImmediate);
    assert.equal(status.textContent, "No dated rows");
});

test("only the contributor pager resets and its prefetched pages remain scoped to the saved article selection and dates", async () => {
    const {filter, requests, timers, form, size, sort, buttons, input, body, reset, submitFilters, start} = contributionFixture();
    const selection = form.qualitySelection;
    sort();
    requests[0].finish("Sorted");
    await new Promise(setImmediate);
    size.value = "20";
    size.handlers.change[0]();
    requests[1].finish("Unfiltered", {total: 40});
    await new Promise(setImmediate);
    timers.shift()();
    assert.equal(requests[2].speculative, true);
    assert.equal(requests[2].options.size, 100);
    requests[2].finish("Unfiltered batch", {total: 40});
    await new Promise(setImmediate);
    buttons.next.handlers.click[0]();
    await new Promise(setImmediate);
    assert.equal(input.value, "2");
    filter("2026-02-01", "");
    assert.equal(requests[3].selection, selection);
    assert.deepEqual({...requests[3].options}, {view: "authors", page: 1, size: 20, column: 1, descending: false,
        contribution_from: "2026-02-01"});
    requests[3].finish("Dated", {total: 40});
    await new Promise(setImmediate);
    assert.equal(input.value, "1");
    assert.equal(body.textContent, "Dated");
    timers.at(-1)();
    assert.equal(requests[4].speculative, true);
    assert.equal(requests[4].options.contribution_from, start.value);
    requests[4].finish("Dated batch", {total: 40});
    await new Promise(setImmediate);
    reset();
    assert.equal(requests.length, 5);
    assert.equal(start.value, "");
    assert.equal(body.textContent, "Dated");
    submitFilters();
    assert.deepEqual({...requests[5].options}, {view: "authors", page: 1, size: 20, column: 1, descending: false});
    requests[5].finish("Restored");
    await new Promise(setImmediate);
    assert.equal(start.value, "");
    assert.equal(body.textContent, "Restored");
    assert.equal(form.qualitySelection, selection);
    assert.deepEqual(selection.filters, {search: "Saved"});
});

for (const action of ["sort", "page size", "page"]) {
    test(`changing the contributor table's ${action} while filtering keeps the submitted dates`, async () => {
        const {filter, draft, sort, size, buttons, requests, body, start, end} = contributionFixture(40);
        filter("2026-01-01", "2026-12-26");
        draft("2025-01-01", "2025-12-31");
        if (action === "sort") sort();
        if (action === "page size") {
            size.value = "20";
            size.handlers.change[0]();
        }
        if (action === "page") buttons.next.handlers.click[0]();
        assert.ok(requests[0].signal.aborted);
        assert.deepEqual({...requests[1].options}, {
            view: "authors", page: action === "page" ? 2 : 1, size: action === "page size" ? 20 : 10,
            column: action === "sort" ? 1 : 3, descending: action !== "sort",
            contribution_from: "2026-01-01", contribution_to: "2026-12-26",
        });
        assert.equal(body.textContent, "Initial");
        requests[1].finish("Dated", {total: 30});
        await new Promise(setImmediate);
        requests[0].finish("Superseded");
        await new Promise(setImmediate);
        assert.equal(body.textContent, "Dated");
        assert.deepEqual([start.value, end.value], ["2025-01-01", "2025-12-31"]);
    });
}

test("resetting the form preserves an already submitted filter during its read or a replacement sort", async () => {
    for (const replace of [false, true]) {
        const {filter, draft, requests, reset, sort, start, end, days, custom, setActivity, submit, body} = contributionFixture();
        setActivity(7);
        filter("2026-01-01", "2026-12-26");
        reset();
        assert.equal(requests.length, 1);
        assert.ok(!requests[0].signal.aborted);
        assert.ok(submit.hasAttribute("data-quality-page-loading"));
        assert.deepEqual([start.value, end.value, days.value, days.required, custom.checked], ["", "", "", false, false]);
        assert.equal(body.textContent, "Initial");
        if (replace) {
            sort();
            assert.ok(requests[0].signal.aborted);
            assert.equal(requests[1].options.contribution_from, "2026-01-01");
            assert.equal(requests[1].options.contribution_to, "2026-12-26");
            assert.equal(requests[1].options.active_days, 7);
            requests[0].finish("Superseded");
        }
        draft("", "2026-05-01");
        requests.at(-1).finish("Dated");
        await new Promise(setImmediate);
        assert.equal(body.textContent, "Dated");
        assert.deepEqual([start.value, end.value], ["", "2026-05-01"]);
    }
});

test("a failed replacement identifies the displayed totals and permits a period retry", async () => {
    const {filter, sort, requests, failure, body, start, end} = contributionFixture();
    filter("2026-01-01", "2026-12-26");
    sort();
    requests[1].reject(new Error("Busy"));
    requests[0].finish("Superseded");
    await new Promise(setImmediate);
    assert.equal(body.textContent, "Initial");
    assert.equal(failure.textContent, "Failed to filter");
    assert.deepEqual([start.value, end.value], ["2026-01-01", "2026-12-26"]);
    filter(start.value, end.value);
    requests[2].finish("Dated");
    await new Promise(setImmediate);
    assert.equal(body.textContent, "Dated");
    assert.equal(failure.textContent, "");
});

test("new article searches take over submitted dates while retaining the last successful rows until commit", async () => {
    const {filter, requests, form, body, start, end, reset, submitFilters, submit, status, failure} = contributionFixture();
    filter("2026-01-01", "");
    filter("2026-02-01", "");
    assert.ok(requests[0].signal.aborted);
    requests[1].finish("Applied", {period_incomplete: true});
    requests[0].finish("Superseded");
    await new Promise(setImmediate);
    filter("", "2026-02-28");
    requests[2].reject(new Error("Unavailable"));
    await new Promise(setImmediate);
    assert.equal(failure.textContent, "Failed to filter");
    assert.equal(status.textContent, "Incomplete");
    reset();
    assert.equal(requests.length, 3);
    assert.equal(end.value, "");
    submitFilters();
    requests[3].finish("", {query_error: true});
    await new Promise(setImmediate);
    assert.equal(failure.textContent, "Failed to filter");
    assert.equal(body.textContent, "Applied");
    filter("2026-03-01", "");
    form.qualitySetAuthorsLoading(true);
    assert.ok(requests[4].signal.aborted && submit.disabled);
    reset();
    requests[4].finish("Superseded");
    await new Promise(setImmediate);
    const selection = {filters: {search: "Next"}};
    const preparing = form.qualityPrepareAuthors(selection, new AbortController().signal);
    assert.equal(requests[5].selection, selection);
    assert.equal(requests[5].options.contribution_from, "2026-03-01");
    assert.ok(!Object.hasOwn(requests[5].options, "contribution_to"));
    requests[5].finish("Next");
    const show = await preparing;
    assert.equal(body.textContent, "Applied");
    show();
    form.qualitySetAuthorsLoading(false);
    assert.equal(body.textContent, "Next");
    assert.equal(start.value, "");
    assert.equal(failure.textContent, "");
    assert.ok(!submit.disabled);
});

test("a cancelled article search leaves the displayed period intact and allows submitting again", async () => {
    const {filter, requests, form, reset, submitFilters, failure, start, body} = contributionFixture();
    filter("2026-01-01", "");
    requests[0].finish("Dated");
    await new Promise(setImmediate);
    reset();
    submitFilters();
    form.qualitySetAuthorsLoading(true);
    requests[1].finish("Superseded");
    const cancelled = new AbortController();
    const abandoned = form.qualityPrepareAuthors({filters: {search: "Abandoned"}}, cancelled.signal);
    requests[2].finish("Abandoned");
    const show = await abandoned;
    cancelled.abort();
    show();
    form.qualitySetAuthorsLoading(false);
    await new Promise(setImmediate);
    assert.equal(body.textContent, "Dated");
    assert.equal(start.value, "");
    assert.equal(failure.textContent, "Failed to filter");
    submitFilters();
    form.qualitySetAuthorsLoading(true);
    requests[3].finish("Superseded");
    const preparing = form.qualityPrepareAuthors({filters: {search: "Next"}}, new AbortController().signal);
    assert.ok(!Object.hasOwn(requests[4].options, "contribution_from"));
    requests[4].finish("All dates");
    (await preparing)();
    form.qualitySetAuthorsLoading(false);
    assert.equal(body.textContent, "All dates");
    assert.equal(start.value, "");
    assert.equal(failure.textContent, "");
});

test("unavailable attribution does not claim a saved empty contributor result", () => {
    for (const proof of [undefined, {available: false, editors: []}]) {
        const view = attributionFixture();
        view.context.renderAuthorshipDetails(view.body, proof, view.labels);
        assert.equal(view.body.textContent, "Data not acquired");
        assert.equal(view.body.childNodes.some(node => node.tagName === "table"), false);
    }
});

test("acquired attribution with no qualifying editor has an explicit empty row without needing an endpoint", () => {
    const view = attributionFixture();
    view.context.renderAuthorshipDetails(view.body, {available: true, editors: [], range_end: null}, view.labels);
    assert.match(view.body.textContent, /Data acquired; no editor contributed at least 10%/);
    assert.doesNotMatch(view.body.textContent, /Data not acquired/);
    assert.doesNotMatch(view.body.textContent, /View the analyzed revision/);
    const table = view.body.childNodes.find(node => node.tagName === "table");
    const row = table.childNodes.find(node => node.tagName === "tbody").childNodes[0];
    assert.equal(row.childNodes[0].colSpan, 5);
});

test("saved qualifying contributors retain their exact labels and optional evidence links", () => {
    const view = attributionFixture();
    view.context.renderAuthorshipDetails(view.body, {
        available: true, range_end: {url: "https://example.org/old", date: "2026-03-31"},
        editors: [{name: "Qualifying editor", url: "https://example.org/user", share_label: "10.1%", raw_bytes: 100001, bytes_title: "100\u2009001"}],
    }, view.labels);
    assert.match(view.body.textContent, /Qualifying editor—101 kB10.1%/);
    assert.equal(view.body.childNodes[1].getAttribute("data-no-pagination"), "");
    assert.equal(view.body.childNodes[1].childNodes.find(node => node.tagName === "tbody")
        .childNodes[0].cells[3].title, "100\u2009001");
    assert.doesNotMatch(view.body.textContent, /Data not acquired|no editor contributed/);
    const evidence = view.body.childNodes[0];
    assert.equal(evidence.textContent, "View the analyzed revision");
    const [link] = evidence.childNodes.filter(child => child.tagName === "a");
    assert.equal(link.textContent, "View the analyzed revision");
    assert.equal(link.href, "https://example.org/old");
});

test("every article render creates fresh rows while preserving initial escaped markup", () => {
    const view = attributionFixture(), original = new view.Element("tr"), cell = new view.Element("td");
    original.dataset.pageId = "12";
    cell.textContent = "<escaped title>";
    cell.className = "analysis-number";
    original.append(cell);
    const first = view.context.articleElement(original), second = view.context.articleElement(original);
    assert.notEqual(first, original);
    assert.notEqual(first, second);
    assert.notEqual(first.cells[0], second.cells[0]);
    assert.equal(first.textContent, "<escaped title>");
    assert.equal(first.cells[0].className, "analysis-number");
    first.cells[0].textContent = "changed visible row";
    assert.equal(view.context.articleElement(original).textContent, "<escaped title>");
});

test("catalog rows rebuild titles, assessment chips, plain dates and measurements", () => {
    const view = attributionFixture();
    const article = {page_id: 12, title: "Example Title", title_label: "Example Title", grade: "B", importance: "High", listed_date: "2026-01-02", listed_oldid: 123,
        date_label: "2026-01-02", authors: ["Editor"], prose_characters: 1234, source_bytes: 12500,
        review_url: "https://zh.wikipedia.org/wiki/Talk:Example_Title#Review", authorship: {available: true}, main_contributors: [{name: "Editor", label: "Editor", url: "https://zh.wikipedia.org/wiki/User:Editor"}]};
    const metadata = {grades: [{value: "B", article_label: "B-class article", color: "#abcdef"}], importance: [{value: "High", label: "High", article_color: "#fedcba"}], authorshipIcon: "/icons.svg#notice",
        labels: {...view.labels, authorship_details: "Attribution: {title}", words: "k chars"}};
    const record = {article, metadata, dataset: {pageId: "12"}, cells: Array.from({length: 8}, (_, i) => ({textContent: String(i), dataset: {sort: String(i)}}))};
    const row = view.context.articleElement(record), again = view.context.articleElement(record);
    assert.notEqual(row, again);
    assert.equal(Object.hasOwn(record, "element"), false);
    assert.equal(row.cells[0].tagName, "th");
    assert.equal(row.cells[0].scope, "row");
    assert.equal(row.cells[1].childNodes.length, 3);
    assert.equal(row.cells[1].textContent.trim(), "Example Title");
    assert.equal(row.cells[1].childNodes[0].href, "https://zh.wikipedia.org/wiki/Example_Title");
    assert.equal(row.cells[2].childNodes[0].className, "analysis-assessment-label");
    const gradeSwatch = row.cells[2].childNodes[0].childNodes[0].childNodes[0];
    assert.equal(gradeSwatch.getAttribute("class"), "analysis-swatch");
    assert.equal(gradeSwatch.childNodes[0].getAttribute("fill"), "#abcdef");
    assert.equal(row.cells[2].textContent, "B-class article");
    assert.equal(row.cells[3].childNodes[0].childNodes[0].childNodes[0].childNodes[0].getAttribute("fill"), "#fedcba");
    assert.equal(row.cells[4].childNodes[0].tagName, "time");
    assert.equal(row.cells[4].childNodes[0].dateTime, "2026-01-02");
    assert.equal(row.cells[4].childNodes.length, 1);
    const details = row.cells[1].childNodes.at(-1);
    assert.equal(details.className, "analysis-authorship-info");
    assert.equal(details.handlers.click.length, 1);
    assert.equal(details.childNodes[0].childNodes[0].getAttribute("href"), "/icons.svg#circle-ellipsis");
    assert.equal(again.cells[1].childNodes.at(-1).handlers.click.length, 1);
    const contributorsIcon = row.cells[5].childNodes.at(-1).childNodes[0];
    assert.equal(contributorsIcon.tagName, "svg");
    assert.equal(contributorsIcon.getAttribute("class"), "analysis-more-authors");
    assert.equal(contributorsIcon.childNodes[0].getAttribute("href"), "/icons.svg#circle-ellipsis");
    assert.equal(row.cells[6].className, "analysis-number");
    assert.equal(row.cells[6].textContent, "1.2 k chars");
    assert.equal(row.cells[7].textContent, "13 kB");
    article.listed_date = article.date_label = article.listed_oldid = null;
    record.cells[4].dataset.sort = "";
    metadata.labels.unknown_listing = "未取得日期";
    const missingDate = view.context.articleElement(record).cells[4];
    assert.equal(missingDate.textContent, "未取得日期");
    assert.equal(missingDate.dataset.sort, "");
    assert.equal(missingDate.childNodes[0].className, "context");
    assert.equal(missingDate.cloneNode(true).textContent, "未取得日期");
});

test("reviewed dates show banner evidence and disclose the official date separately", () => {
    const view = attributionFixture();
    const labels = {...view.labels, words: "k chars", unknown_listing: "Date not obtained",
        milestone_date_source: "The date recorded in the article milestone is {date}."};
    const date = "2025-08-12", milestone = "2026-09-08";
    const metadata = {
        grades: [{value: "GA", order: 4}],
        importance: [{value: "High", order: 1}],
        authorshipIcon: "/icons.svg?v=2#circle-ellipsis",
        labels,
    };
    const values = [
        12, "Example article", "GA", "High", milestone, null, 300, 650,
        [], "Example article", "12 August 2025", {available: false},
        "/review", [], null, date, "banner", milestone, "8 September 2026",
    ];
    const [record] = view.context.directoryRows(metadata, [values]);
    const row = view.context.articleElement(record);
    assert.equal(row.dataset.year, "2026");
    const cell = row.cells[4];
    assert.equal(cell.dataset.sort, date);
    const [time, source] = cell.childNodes;
    assert.equal(time.tagName, "time");
    assert.equal(time.dateTime, date);
    assert.equal(time.textContent, "12 August 2025");
    assert.equal(source.className, "analysis-date-source");
    assert.equal(source.getAttribute("role"), "img");
    assert.equal(source.getAttribute("tabindex"), "0");
    assert.equal(source.getAttribute("aria-label"), "The date recorded in the article milestone is 8 September 2026.");
    assert.equal(source.hasAttribute("aria-haspopup"), false);
    assert.equal(source.childNodes[0].childNodes[0].getAttribute("href"), "/icons.svg?v=2#message-notice");
    view.context.document.querySelectorAll = () => [source];
    const escape = {key: "Escape", preventDefault() {this.dismissed = true;}};
    view.context.dismissDateTooltips(escape);
    assert.equal(escape.dismissed, true);
    assert.equal(source.hasAttribute("data-tooltip-dismissed"), true);

    const legacy = values.slice(0, 17);
    legacy[15] = milestone;
    legacy[16] = null;
    const pending = [...values];
    pending[15] = pending[16] = null;
    const matching = [...values];
    matching[10] = "8 September 2026";
    matching[15] = milestone;
    const [old, missing, same] = view.context.directoryRows(metadata, [legacy, pending, matching]);
    assert.equal(old.cells[4].dataset.sort, "");
    assert.equal(missing.cells[4].dataset.sort, "");
    const oldCell = view.context.articleElement(old).cells[4];
    const missingCell = view.context.articleElement(missing).cells[4];
    assert.equal(oldCell.childNodes.length, 1);
    assert.equal(oldCell.textContent, labels.unknown_listing);
    assert.equal(missingCell.childNodes[0].textContent, labels.unknown_listing);
    assert.equal(missingCell.childNodes[1].className, "analysis-date-source");
    const sameCell = view.context.articleElement(same).cells[4];
    assert.equal(sameCell.dataset.sort, milestone);
    assert.equal(sameCell.childNodes.length, 1);
    assert.equal(sameCell.childNodes[0].dateTime, milestone);
});

test("directory daily views keep measured zero distinct from missing coverage", () => {
    const view = attributionFixture();
    const metadata = {
        grades: [{value: "B", order: 4}], importance: [{value: "High", order: 1}],
        labels: {...view.labels, words: "千字", daily_views_unit: "次", daily_views_unit_one: "次"},
    };
    const values = [12, "Game", "B", "High", null, null, null, null,
        [], "Game", null, null, null, []];
    const observed = [...values];
    observed[21] = 0;
    const [zero, missing] = view.context.directoryRows(metadata, [observed, values])
        .map(record => view.context.articleElement(record).cells[8]);
    assert.equal(zero.dataset.sort, "0");
    assert.equal(zero.textContent, "0 次");
    assert.equal(zero.childNodes[0].className, "analysis-unit");
    assert.equal(missing.dataset.sort, "");
    assert.equal(missing.textContent, "—");
});

test("article catalog rows show UTC edit times and public names with missing values last", () => {
    const view = attributionFixture();
    const metadata = {
        grades: [{value: "B"}], importance: [{value: "High"}],
        labels: {...view.labels, words: "千字", daily_views_unit: "次"},
    };
    const values = [12, "Game", "B", "High", null, null, null, null,
        [], "Game", null, null, null, []];
    const details = {
        created: {value: "2001-01-01T11:02:00+01:00", label: "2001-01-01 10:02", sort: "2001-01-01T10:02:00+00:00"},
        latest: {value: "2026-10-11T09:32:15Z", label: "2026-10-11 09:32"},
        creator: {label: "Editor", url: "https://zh.wikipedia.org/wiki/User%3AEditor"},
        last_editor: {label: "Anonymous", url: null},
    };
    const [known, missing] = view.context.directoryRows(metadata, [[...values, details], values]);
    const cells = view.context.articleElement(known).cells;
    assert.equal(cells[9].childNodes[0].dateTime, details.created.value);
    assert.equal(cells[9].dataset.sort, details.created.sort);
    assert.equal(cells[10].textContent, details.latest.label);
    assert.equal(cells[11].childNodes[0].href, details.creator.url);
    assert.equal(cells[12].textContent, "Anonymous");
    assert.equal(cells[12].childNodes.length, 0);
    for (const index of [9, 10, 11, 12]) {
        assert.equal(view.context.articleElement(missing).cells[index].textContent, "—");
        assert.ok(compare(known, missing, index, false, "en") < 0);
        assert.ok(compare(known, missing, index, true, "en") < 0);
    }
});

test("contribution types match only explicit main or proven significant names, never arbitrary editors", async () => {
    const context = loaderContext();
    const form = {dataset: {}, qualityMetadata: {
        grades: [{value: "GA", order: 4}], importance: [{value: "High", order: 1}],
        extra: [[12, "Article", "GA", "High", null, null, 50, 100, ["Main Contributor"], "Article", null,
            {available: true, editors: [{name: "Significant Contributor"}]}, null,
            [{name: "Main Contributor", label: "Main Contributor", url: "/wiki/User:Main_Contributor"}]]],
    }};
    const [row] = await context.prepareCatalogRows(form);
    const roles = context.articleContributorRoles(row);
    assert.deepEqual(Array.from(context.contributorsForRole(roles, "main")), ["Main Contributor", "Main Contributor"]);
    assert.deepEqual(Array.from(context.contributorsForRole(roles, "significant")), ["Significant Contributor"]);
    const observed = {...roles, creator: "main_contributor"};
    assert.deepEqual(Array.from(context.contributorsForRole(observed, "main", true, "en")), ["main_contributor"]);
    assert.deepEqual(Array.from(context.contributorsForRole(observed, "significant", true, "en")), []);
    assert.deepEqual(Array.from(context.contributorsForRole(observed, "all", true, "en")), ["main_contributor"]);
    assert.deepEqual(Array.from(context.contributorsForRole(roles, "all", true, "en")), []);
    const values = [...form.qualityMetadata.extra[0]];
    values[11] = {...values[11], available: false};
    const [unmeasured] = context.directoryRows(form.qualityMetadata, [values]);
    const unavailable = context.articleContributorRoles(unmeasured);
    assert.deepEqual(Array.from(context.contributorsForRole(unavailable, "significant")), []);
    assert.deepEqual(Array.from(context.contributorsForRole(unavailable, "main")), []);
});

test("main contributors render anonymous labels without IP links and distinguish none from unavailable", () => {
    const view = attributionFixture(), cell = new view.Element("td");
    view.context.renderMainContributors(cell, {
        authorship: {available: true},
        main_contributors: [
            {name: "192.0.2.1", label: "匿名用户", url: null},
            {name: "Registered", label: "Registered", url: "https://example.org/User:Registered"},
        ],
    }, view.labels);
    assert.equal(cell.textContent, "匿名用户、Registered");
    assert.equal(cell.childNodes[0].tagName, "span");
    assert.equal(cell.childNodes.filter(node => node.tagName === "a").length, 1);
    assert.doesNotMatch(cell.textContent, /192\.0\.2\.1/);
    view.context.renderMainContributors(cell, {authorship: {available: true}, main_contributors: []}, view.labels);
    assert.equal(cell.textContent, "None");
    view.context.renderMainContributors(cell, {authorship: {available: false}, main_contributors: []}, view.labels);
    assert.equal(cell.textContent, "Not obtained");
});

test("qualified anonymous main labels remain searchable while exact ten and thirty-three belong only to significant", async () => {
    const context = loaderContext();
    const form = {dataset: {}, qualityMetadata: {
        grades: [], importance: [], extra: [[1, "Article", "GA", "High", null, null, 1, 2,
            ["192.0.2.1"], "Article", null,
            {available: true, editors: [{name: "192.0.2.1", share_label: "40.0%"}, {name: "Exactly ten", share_label: "10.0%"}, {name: "Exactly thirty-three", share_label: "33.0%"}]},
            null, [{name: "192.0.2.1", label: "匿名用户", url: null}]]],
    }};
    const [row] = await context.prepareCatalogRows(form);
    const roles = context.articleContributorRoles(row);
    assert.deepEqual(Array.from(context.contributorsForRole(roles, "main")), ["192.0.2.1", "匿名用户"]);
    assert.deepEqual(Array.from(context.contributorsForRole(roles, "significant")), ["192.0.2.1", "Exactly ten", "Exactly thirty-three"]);
});

test("year charts retain selected empty columns but show only plotted grade colors in the legend", () => {
    const grades = [{value: "GA", label: "Good", color: "#111111"}, {value: "B", label: "B", color: "#222222"}];
    const cells = [{year: 2025, grade: "GA", pages: 3}, {year: null, grade: "B", pages: 2}, {year: 2024, grade: "B", pages: 4}];
    const summary = context.qualityYearSummary(cells, grades, 2025, 2026);
    assert.deepEqual(JSON.parse(JSON.stringify(summary.years)), [
        {year: 2025, pages: 3, grades: [3, 0]}, {year: 2026, pages: 0, grades: [0, 0]},
    ]);
    assert.equal(summary.legend.length, 1);
    assert.equal(summary.legend[0], grades[0]);
    assert.equal(summary.legend[0].color, "#111111");
    const filtered = context.qualityYearSummary([{year: 2024, grade: "B", pages: 4}], [grades[1]], 2024, 2024);
    assert.equal(filtered.years[0].grades.length, 1);
    assert.equal(filtered.legend[0], grades[1]);
    const grouped = context.qualityYearSummary(
        [{year: 2024, grade: "B", pages: 2}, {year: 2024, grade: "BL", pages: 7}],
        [grades[1]], 2024, 2024, {BL: "B"},
    );
    assert.equal(grouped.years[0].grades[0], 9);
    assert.equal(context.qualityYearSummary([], [], 2025, 2026).legend.length, 0);
});

test("violin quartiles use exact counted lengths and preserve the existing percentile intervals", () => {
    const result = context.combineCells([{pages: 5, measured: 4,
        histogram: [{value: 0, count: 1}, {value: 1, count: 1}, {value: 2, count: 1}, {value: 3, count: 1}], density: []}]);
    assert.equal(result.quartiles[0], .75);
    assert.equal(result.quantiles[2], 1.5);
    assert.equal(result.quartiles[1], 2.25);
    assert.equal(result.quantiles.length, 5);
    assert.equal(result.pages, 5);
    assert.equal(result.measured, 4);
    assert.equal(result.minimum, 0);
    assert.equal(result.maximum, 3);
    assert.equal(context.violinSummary(result, "Total {pages}; measured {measured}; minimum {minimum}; P25 {p25}; P50 {p50}; P75 {p75}; maximum {maximum}"),
        "Total 5; measured 4; minimum 0; P25 1; P50 2; P75 2; maximum 3");
});

test("violin means weight observed lengths, including zero and excluding missing or empty bins", () => {
    const result = context.combineCells([{pages: 4, measured: 3,
        histogram: [{value: 0, count: 1}, {value: 1000, count: 2}, {value: 100000, count: 0}], density: []}]);
    assert.equal(result.mean, 2000 / 3);
    assert.equal(context.combineCells([{pages: 1, measured: 0, histogram: [], density: []}]).mean, null);
    for (const value of [0, 52318]) {
        assert.equal(context.combineCells([{pages: 1, measured: 1, histogram: [{value, count: 1}], density: []}]).mean, value);
    }
});

test("violin marker tooltips use localized names and tenths of a thousand", () => {
    const kinds = ["minimum", "p25", "p50", "p75", "maximum", "mean"];
    for (const locale of ["en", "zh-hans", "zh-hant"]) {
        const labels = Object.fromEntries(kinds.map(kind => ['violin_' + kind, interfaceMessages['quality_analysis.violin_' + kind][locale]]));
        labels.words = interfaceMessages['quality_analysis.words'][locale];
        for (const kind of kinds) {
            const title = context.violinMarkerTitle(kind, 52318, labels);
            assert.equal(title, labels['violin_' + kind].replace('{value}', '52.3').replace('{unit}', labels.words));
            assert.match(title, /^52\.3.*[（(]/);
            assert.doesNotMatch(title, /P25|P50|P75|articles|条目|條目|\{value\}|\{unit\}/);
        }
    }
    assert.equal(context.violinMarkerTitle("p75", 11500, {
        words: "千字",
        violin_p75: interfaceMessages["quality_analysis.violin_p75"]["zh-hant"],
    }), "11.5千字（上四分位值）");
});

test("the original length positions remain fixed", () => {
    const position = length => context.proseLengthPosition(length, 100000);
    assert.equal(position(0), 0);
    assert.equal(position(10000), 360);
    assert.equal(position(25000), 900);
    assert.equal(position(50000), 950);
    assert.equal(position(100000), 1000);
});

test("bounded violins reserve full height for the largest measured cohort", () => {
    const density = [[0, 1], [50, 3], [100, 4], [200, 2], [30000, 1.5], [90000, 1]];
    const maximumMeasured = 10000;
    for (const [measured, maximum, target] of [[10000, 80000, 1], [1000, 210, 0.9], [100, 80000, 0.8]]) {
        const bounded = context.violinHeightDensity({density, minimum: 40, maximum});
        const height = context.violinHeight(measured, maximumMeasured);
        assert.equal(bounded[0][0], 40);
        assert.ok(bounded[0][1] > 0);
        assert.equal(bounded.at(-1)[0], maximum);
        assert.ok(bounded.at(-1)[1] > 0);
        assert.equal(Math.max(...bounded.map(([, peak]) => peak)) * height, target);
    }
});

test("violin scale maximum uses all observed catalog lengths and ignores empty bins", () => {
    const cells = [{histogram: [{value: 9000, count: 1}]}, {histogram: [{value: 100000, count: 1}, {value: 999999, count: 0}]}];
    assert.equal(context.proseLengthMaximum(cells), 100000);
    assert.equal(context.proseLengthMaximum([]), 25000);
    assert.equal(context.proseLengthMaximum([{histogram: []}, {histogram: [{value: 0, count: 1}]}]), 25000);
});

test("violin positions stay fixed when other groups and long articles are filtered", () => {
    const cell = maximum => ({pages: 3, measured: 3,
        histogram: [{value: 0, count: 1}, {value: 50000, count: 1}, {value: maximum, count: 1}]});
    const all = [cell(75000), cell(100000)], maximum = context.proseLengthMaximum(all);
    for (const selected of [[all[0]], [all[1]], all]) {
        const statistics = context.combineCells(selected);
        const expected = context.proseLengthPosition(50000, 100000);
        assert.equal(context.proseLengthPosition(statistics.quantiles[2], maximum), expected);
        assert.equal(statistics.density[0][0], 0);
        assert.equal(statistics.density.at(-1)[0], statistics.maximum);
    }
});

test("violin missing measurements remain unknown while zero and constant quartiles stay observed", () => {
    const missing = context.combineCells([{pages: 2, measured: 0, histogram: [], density: []}]);
    assert.equal(missing.quartiles[0], null);
    assert.equal(missing.quartiles[1], null);
    assert.equal(missing.minimum, null);
    assert.equal(missing.maximum, null);
    assert.equal(context.violinSummary(missing, "{pages}/{measured} minimum {minimum} P25 {p25} P50 {p50} P75 {p75} maximum {maximum}"), "2/0 minimum — P25 — P50 — P75 — maximum —");
    for (const value of [0, 1200]) {
        const constant = context.combineCells([{pages: 3, measured: 3, histogram: [{value, count: 3}], density: []}]);
        assert.equal(constant.quartiles[0], value);
        assert.equal(constant.quantiles[2], value);
        assert.equal(constant.quartiles[1], value);
        assert.equal(constant.minimum, value);
        assert.equal(constant.maximum, value);
        assert.doesNotMatch(context.violinSummary(constant, "minimum {minimum} P25 {p25} P50 {p50} P75 {p75} maximum {maximum}"), /—/);
    }
});

test("chart sorting maps its prose column to article measurements and leaves missing values last", () => {
    const small = row(6, "9"), large = row(6, "100"), missing = row(6, "");
    const original = [large, missing, small];
    const ascending = context.orderChartArticles(original, 5, false, "en");
    assert.equal(ascending[0], small);
    assert.equal(ascending[1], large);
    assert.equal(ascending[2], missing);
    const descending = context.orderChartArticles(original, 5, true, "en");
    assert.equal(descending[0], large);
    assert.equal(descending[1], small);
    assert.equal(descending[2], missing);
    assert.equal(original[0], large);
    assert.equal(original[1], missing);
});

test("chart sorting handles title, grade, importance and default dates with stable ties", () => {
    for (const [column, first, second] of [[1, "Alpha", "Beta"], [2, "2", "10"], [3, "1", "4"], [4, "2025-01-01", "2026-01-01"]]) {
        const left = row(column, first), right = row(column, second), unknown = row(column, "");
        const ascending = context.orderChartArticles([right, unknown, left], column, false, "en");
        assert.equal(ascending[0], left);
        assert.equal(ascending[2], unknown);
        const descending = context.orderChartArticles([left, unknown, right], column, true, "en");
        assert.equal(descending[0], right);
        assert.equal(descending[2], unknown);
    }
    const same1 = row(4, "2026-01-01"), same2 = row(4, "2026-01-01");
    const tied = context.orderChartArticles([same1, same2], 4, true, "en");
    assert.equal(tied[0], same1);
    assert.equal(tied[1], same2);
});

function chartPaginationFixture(locale, total, request) {
    const {context, Element} = attributionFixture();
    const body = new Element("tbody"), count = new Element("p"), heading = new Element("h3"), table = new Element("table");
    body.closest = () => table;
    const {nav, status, size, buttons} = pagerFixture(Element, interfaceMessages["reports.page_status"][locale], "20");
    const dialog = new Element("dialog"), headings = Array.from({length: 7}, () => new Element("th"));
    const loading = {hidden: true}, results = new Element("div"), error = {hidden: true};
    const tableHeader = new Element("div");
    results.hidden = true;
    results.contains = () => false;
    results.querySelector = selector => selector === ".ui-table__header" ? tableHeader : null;
    const listeners = {};
    count.dataset.label = interfaceMessages["quality_analysis.chart_article_count"][locale];
    dialog.querySelector = selector => ({"[data-chart-article-rows]": body, "[data-chart-article-count]": count, '[data-table-pager="chart"]': nav,
        "[data-chart-loading]": loading, "[data-chart-results]": results, "[data-chart-error]": error})[selector];
    dialog.querySelectorAll = () => headings;
    dialog.isConnected = true;
    dialog.showModal = () => {dialog.open = true;};
    context.document.documentElement.lang = locale;
    context.document.getElementById = id => id === "analysis-chart-articles" ? dialog : heading;
    context.document.querySelector = () => ({dataset: {sortCaption: "Sort by {caption}"}});
    context.document.addEventListener = (name, handler) => {(listeners[name] ||= []).push(handler);};
    const rows = Array.from({length: total}, (_, index) => {
        const record = new Element("tr");
        record.dataset = {title: `Article ${index + 1}`, grade: "GA", cohort: "1", year: "2026"};
        for (const value of [index + 1, `Article ${index + 1}`, 4, 1, `2026-01-${String(index + 1).padStart(2, "0")}`, "Contributor", index + 1, 100]) {
            const cell = new Element("td");
            cell.dataset.sort = String(value);
            cell.textContent = String(value);
            record.append(cell);
        }
        return record;
    });
    if (request) Object.assign(context, {AbortController, requestQualityPage: request, directoryRows: (_metadata, records) => records, qualityMetadata: () => null});
    const loadingPage = interfaceMessages["quality_analysis.loading_page"][locale];
    context.initializeChartArticles(rows, request ? {dataset: {directoryUrl: "/articles", loadingPage, pageFailed: "Failed"}} : undefined);
    function open(grade = "GA") {
        const link = {dataset: {chartGroup: "grade", chartValue: grade, chartLabel: grade}, focus() {}};
        listeners.click[0]({target: {closest: () => link}, preventDefault() {}, stopPropagation() {}});
    }
    return {body, status, count, size, headings, controls: buttons, open, loading, results, error, rows, table};
}

test("remote chart dialogs show progress until their result or error replaces it", async () => {
    const requests = [];
    const view = chartPaginationFixture("zh-hans", 1, (_form, _selection, _options, signal) =>
        new Promise((resolve, reject) => requests.push({resolve, reject, signal})));
    view.open();
    assert.equal(view.loading.hidden, false);
    assert.equal(view.results.hidden, true);
    view.open("B");
    assert.equal(requests[0].signal.aborted, true);
    requests[0].resolve({total: 1, page: 1, rows: view.rows});
    await new Promise(setImmediate);
    assert.equal(view.loading.hidden, false);
    assert.equal(view.results.hidden, true);
    requests[1].resolve({total: 1, page: 1, rows: view.rows});
    await new Promise(setImmediate);
    assert.equal(view.loading.hidden, true);
    assert.equal(view.results.hidden, false);
    assert.equal(view.status.textContent, "第1–1项，共1项");
    const resultCount = view.count.textContent;
    const sort = view.headings[5];
    sort.childNodes[0].handlers.click[0]();
    assert.equal(view.loading.hidden, true);
    assert.equal(view.results.hidden, false);
    assert.equal(view.table.getAttribute("aria-busy"), "true");
    assert.equal(view.count.textContent, resultCount);
    assert.ok(sort.childNodes[0].hasAttribute("data-quality-page-loading"));
    assert.ok(!sort.hasAttribute("data-quality-sort-loading"));
    requests[2].resolve({total: 1, page: 1, rows: view.rows});
    await new Promise(setImmediate);
    assert.ok(!view.table.hasAttribute("aria-busy"));
    assert.equal(view.count.textContent, resultCount);
    assert.equal(sort.getAttribute("aria-sort"), "ascending");
    view.headings[6].childNodes[0].handlers.click[0]();
    requests[3].reject();
    await new Promise(setImmediate);
    assert.equal(view.results.hidden, false);
    assert.equal(view.count.textContent, resultCount);
    assert.equal(sort.getAttribute("aria-sort"), "ascending");
    view.open();
    requests[4].reject();
    await new Promise(setImmediate);
    assert.equal(view.loading.hidden, true);
    assert.equal(view.results.hidden, true);
    assert.equal(view.error.textContent, "Failed");
    assert.equal(view.error.hidden, false);
});

test("four sector articles use each actual translated item-range template after size and sort changes", () => {
    const expected = {en: "Showing results 1–4 of 4", "zh-hans": "第1–4项，共4项", "zh-hant": "第1–4項，共4項"};
    for (const [locale, label] of Object.entries(expected)) {
        const view = chartPaginationFixture(locale, 4);
        view.open();
        assert.equal(view.body.childNodes.length, 4);
        assert.equal(view.status.textContent, label);
        assert.equal(view.controls.next.disabled, true);
        assert.doesNotMatch(view.status.textContent, /\{[^}]+\}/);
        view.size.value = "50";
        view.size.handlers.change[0]();
        assert.equal(view.status.textContent, label);
        view.headings[5].childNodes[0].handlers.click[0]();
        assert.equal(view.status.textContent, label);
        assert.equal(view.body.childNodes[0].cells[5].dataset.sort, "1");
        view.headings[5].childNodes[0].handlers.click[0]();
        assert.equal(view.status.textContent, label);
        assert.equal(view.body.childNodes[0].cells[5].dataset.sort, "4");
        view.open("B");
        assert.equal(view.body.childNodes.length, 0);
        const empty = {en: "Showing results 0–0 of 0", "zh-hans": "第0–0项，共0项", "zh-hant": "第0–0項，共0項"};
        assert.equal(view.status.textContent, empty[locale]);
    }
});

test("sector pagination reports the tail article range and sorting resets to its first item", () => {
    const view = chartPaginationFixture("zh-hans", 24);
    view.open();
    assert.equal(view.status.textContent, "第1–20项，共24项");
    view.controls.next.handlers.click[0]();
    assert.equal(view.status.textContent, "第21–24项，共24项");
    assert.equal(view.body.childNodes.length, 4);
    assert.equal(view.body.childNodes[0].cells[0].textContent, "21");
    view.headings[5].childNodes[0].handlers.click[0]();
    assert.equal(view.status.textContent, "第1–20项，共24项");
    assert.equal(view.body.childNodes[0].cells[0].textContent, "1");
    assert.equal(view.body.childNodes[0].cells[5].dataset.sort, "1");
    view.size.value = "50";
    view.size.handlers.change[0]();
    assert.equal(view.status.textContent, "第1–24项，共24项");
    assert.equal(view.controls.next.disabled, true);
    view.open();
    assert.equal(view.headings[4].getAttribute("aria-sort"), "descending");
    assert.equal(view.status.textContent, "第1–24项，共24项");
});

test("actual localized violin templates interpolate every count and digit-containing percentile token", () => {
    for (const locale of ["en", "zh-hans", "zh-hant"]) {
        const template = interfaceMessages["quality_analysis.violin_summary"][locale];
        const summary = context.violinSummary({pages: 4, measured: 3, minimum: 0, maximum: 12345, quartiles: [.25, 2.75], quantiles: [null, null, 1.5]}, template);
        assert.doesNotMatch(summary, /\{[^}]+\}/);
        assert.equal(summary, template.replace("{pages}", "4").replace("{measured}", "3")
            .replace("{minimum}", "0").replace("{p25}", "0").replace("{p50}", "2").replace("{p75}", "3").replace("{maximum}", "12\u2009000"));
        assert.match(summary, /12\u2009000/);
        const repeated = context.violinSummary({pages: 0, measured: 0, minimum: null, maximum: null, quartiles: [null, null], quantiles: [null, null, null]}, `${template} {p50}/{p50}`);
        assert.doesNotMatch(repeated, /\{[^}]+\}/);
        assert.ok(repeated.endsWith("—/—"));
    }
});

test("violin extrema use observed lengths rather than density bounds or central percentiles", () => {
    const result = context.combineCells([
        {pages: 3, measured: 3, histogram: [{value: 0, count: 1}, {value: 1000, count: 2}], density: [{position: -100, density: .1}, {position: 15000, density: .1}]},
        {pages: 2, measured: 2, histogram: [{value: 1000, count: 1}, {value: 12345, count: 1}, {value: 99999, count: 0}], density: []},
    ]);
    assert.equal(result.minimum, 0);
    assert.equal(result.maximum, 12345);
    assert.ok(result.quantiles[0] > result.minimum);
    assert.ok(result.quantiles[4] < result.maximum);
    assert.equal(context.violinSummary(result, "{minimum}/{p25}/{p50}/{p75}/{maximum}"), "0/1\u2009000/1\u2009000/1\u2009000/12\u2009000");
});

test("five-number tooltip rounds half lengths upward without changing the saved marker values", () => {
    const statistics = {pages: 4, measured: 4, minimum: 0, maximum: 1234.5,
        quartiles: [.5, 2.5], quantiles: [null, null, 1.5]};
    assert.equal(context.violinSummary(statistics, "{minimum}/{p25}/{p50}/{p75}/{maximum}"), "0/1/2/3/1\u2009200");
    assert.deepEqual(statistics.quartiles, [.5, 2.5]);
    assert.equal(statistics.quantiles[2], 1.5);
    assert.equal(statistics.maximum, 1234.5);
});

test("tooltip lengths use two significant digits with integer display while article counts stay exact", () => {
    const statistics = {pages: 15412, measured: 654, minimum: .5, maximum: 15412,
        quartiles: [75.5, 654], quantiles: [null, null, 995]};
    assert.equal(context.violinSummary(statistics, "{pages}/{measured}: {minimum}/{p25}/{p50}/{p75}/{maximum}"),
        "15\u2009412/654: 1/76/1\u2009000/650/15\u2009000");
    assert.deepEqual(statistics.quartiles, [75.5, 654]);
    assert.equal(statistics.maximum, 15412);
    assert.equal(statistics.quantiles[2], 995);
});


test("violin paths mirror the sampled density and close at the measured endpoints", () => {
    const curve = context.violinDensityPath([[0, .2], [100, 1], [200, .1]], 25000);
    assert.equal(curve, "M 10.000 18.400 L 13.600 4.000 L 17.200 20.200 L 17.200 23.800 L 13.600 40.000 L 10.000 25.600 Z");
    assert.equal(context.violinDensityPath([[0, 1]], 25000), "");
});

test("annual ticks are plain rounded integers", () => {
    assert.deepEqual(Array.from(context.annualCountTicks(2200)), [0, 500, 1000, 1500, 2000, 2500]);
    assert.deepEqual(Array.from(context.annualCountTicks(2)), [0, 1, 2]);
    assert.equal(context.groupedNumber(13088), "13\u2009088");
});

/* Verify truthful coverage and bidirectional, grade-selected comparisons. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const source = fs.readFileSync(path.join(__dirname, "../../src/webservice/public_html/quality_coverage.js"), "utf8")
    .replace(/^import .*;$/gm, "").replaceAll("export function", "function");
const context = {};
vm.runInNewContext(source, context);

test("coverage distinguishes banner dates, measured zero and empty acquired attribution", () => {
    const rows = [
        {dataset: {cohort: "1", year: "", assessmentYear: "2026"}, article: {authorship: {available: true, editors: []}, prose_characters: 0}},
        {dataset: {cohort: "1", year: "2005", assessmentYear: ""}, article: {listed_date: "2026-01-01"}},
        {dataset: {cohort: "1", coverageAuthorship: "1", year: "2025", measured: "1"}},
        {dataset: {cohort: "0", coverageAuthorship: "1", year: "2025", measured: "1"}},
    ];
    assert.equal(JSON.stringify(context.coverageSummary(rows)), JSON.stringify({total: 3, authorship: 2, dates: 2, length: 2}));
});

test("comparison includes either side's selected grade and keeps multiple categories", () => {
    const comparison = {available: true, rows: [
        {page_id: 1, category_grades: ["FA"], pageassessments_grade: null, kind: "only_categories"},
        {page_id: 2, category_grades: [], pageassessments_grade: "FA", kind: "only_pageassessments"},
        {page_id: 3, category_grades: ["GA", "FA"], pageassessments_grade: "B", kind: "grade_mismatch"},
        {page_id: 4, category_grades: ["B"], pageassessments_grade: "FA", kind: "grade_mismatch"},
        {page_id: 5, category_grades: ["B"], pageassessments_grade: null, kind: "only_categories"},
    ]};
    const selected = context.comparisonSelection(comparison, new Set(["FA"]));
    assert.deepEqual(Array.from(selected, row => row.page_id), [1, 2, 3, 4]);
    assert.deepEqual(selected[2].category_grades, ["GA", "FA"]);
    assert.equal(context.comparisonSelection(comparison, new Set()).length, 0);
    assert.equal(context.comparisonSelection({available: false, rows: comparison.rows}, new Set(["FA"])).length, 0);
});

test("remote coverage replaces the table with progress until its rows arrive", async () => {
    const events = {};
    const caption = {};
    const table = {caption, hidden: true, querySelector: () => null, closest: () => null};
    const visibleCaption = {};
    const header = {hidden: true, querySelector: () => visibleCaption};
    const body = {
        closest: () => table,
        replaceChildren(...rows) { this.rows = rows; },
    };
    const loading = {hidden: true};
    const empty = {hidden: true};
    const nav = {setAttribute(name, value) { this[name] = value; }};
    const status = {};
    const title = {};
    const dialog = {
        open: false,
        querySelector: selector => ({
            "[data-coverage-rows]": body,
            "[data-coverage-empty]": empty,
            "[data-coverage-loading]": loading,
            '[data-table-pager="coverage"]': nav,
            ".ui-table__header": header,
            ".ui-dialog__header__title": title,
        })[selector],
        querySelectorAll: () => [],
        showModal() { this.open = true; },
        addEventListener(name, handler) { events[name] = handler; },
    };
    const opener = {
        hidden: true,
        dataset: {coverageOpen: "authorship"},
        addEventListener(name, handler) { events[name] = handler; },
    };
    const host = {
        dataset: {coverageLabels: JSON.stringify({missing_authorship: "Missing contributors"})},
        querySelectorAll: selector => selector === "button[data-coverage-open]" ? [opener] : [],
    };
    const form = {dataset: {directoryUrl: "/coverage", loadingPage: "Loading", pageFailed: "Failed"}};
    const document = {
        getElementById: () => dialog,
        querySelector: selector => selector === "[data-quality-coverage]" ? host : form,
        addEventListener() {},
        createElement: tagName => ({
            tagName,
            children: [],
            append(...nodes) { this.children.push(...nodes); },
        }),
    };
    let resolve;
    const response = new Promise(settle => { resolve = settle; });
    const browser = {
        document,
        AbortController,
        groupedNumber: String,
        applyPageAtCurrentScroll: (_nav, show) => show(),
        initializeLocalPager: () => ({size: {value: "10"}, status, show() {}}),
        pageWindow: () => ({page: 1, start: 0}),
        qualityMetadata: () => null,
        createQualityPager: () => ({
            load: async () => ({response: await response, shown() {}}),
        }),
    };
    vm.runInNewContext(source, browser);
    browser.initializeQualityCoverage();
    assert.equal(opener.hidden, false);
    assert.equal(opener.title, "Missing contributors");
    events.click();
    assert.equal(title.textContent, opener.title);
    assert.equal(caption.textContent, "Missing contributors");
    assert.equal(visibleCaption.textContent, caption.textContent);
    assert.equal(nav["aria-label"], caption.textContent);
    assert.equal(loading.hidden, false);
    assert.equal(table.hidden, true);
    assert.equal(header.hidden, true);
    assert.equal(nav.hidden, true);
    assert.equal(status.textContent, "Loading");
    resolve({rows: [{title: "Example"}], total: 1, page: 1});
    await new Promise(setImmediate);
    assert.equal(loading.hidden, true);
    assert.equal(table.hidden, false);
    assert.equal(header.hidden, false);
    assert.equal(nav.hidden, false);
    assert.equal(body.rows.length, 1);
    assert.equal(body.rows[0].children[0].tagName, "th");
    assert.equal(body.rows[0].children[0].scope, "row");
});

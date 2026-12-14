/* Exercise dialog-local edit activity and cached, UTC-aligned assessment spans. */
const assert = require("node:assert/strict");
const test = require("node:test");
const {initializeQualityActivities, prepareQualityActivities} = require("../../src/webservice/public_html/quality_activity.js");
const {requestQualityPage} = require("../../src/webservice/public_html/quality_matrix.js");

class Node {
    constructor(name) {
        this.nodeName = name.toUpperCase();
        this.attributes = new Map();
        this.children = [];
        this.dataset = {};
        this.isConnected = true;
    }

    get firstChild() {return this.children[0];}
    get firstElementChild() {return this.firstChild;}
    append(...children) {this.children.push(...children);}
    replaceChildren(...children) {this.children = children;}
    setAttribute(name, value) {this.attributes.set(name, value);}
    getAttribute(name) {return this.attributes.get(name);}
    getBoundingClientRect() {return {width: 360};}

    getBBox() {
        if (this.nodeName === "SVG") return {x: 42, y: 36, width: 291, height: 143};
        if (this.nodeName === "TEXT") return {width: String(this.textContent).length * 6};
        const width = Math.max(...this.children.map(node => node.textContent.length * 6));
        const first = this.firstChild;
        const x = Number(first.getAttribute("x"));
        const anchor = first.getAttribute("text-anchor");
        if (anchor === "middle") return {x: x - 6, width: 12};
        return {x: anchor === "end" ? x - width : x, width};
    }
}

function yearTicks(svg) {
    return svg.children.find(node => node.getAttribute("class") === "analysis-activity-years").children;
}

function scaleTicks(svg, anchor) {
    return svg.children.flatMap(node => node.children).filter(node => node.nodeName === "TEXT" &&
        node.getAttribute("dominant-baseline") === "middle" && node.getAttribute("text-anchor") === anchor);
}

function headingGroup(svg, series) {
    return svg.children.find(node => node.nodeName === "G" &&
        node.firstChild.getAttribute("class")?.includes(`analysis-activity-${series}-label`));
}

function dialogWithActivity(chart, pageId, inline = false) {
    const dialog = new Node("dialog"), host = new Node("div");
    host.closest = () => dialog;
    host.dataset.activityLabel = "編輯次數";
    host.dataset.proseLabel = "篇幅字數";
    host.dataset.proseUnit = "字";
    host.dataset.editTooltip = "{year}年 {value}次編輯";
    host.dataset.proseTooltip = "{year}年 {value}";
    host.dataset.assessmentLabel = "評級歷史";
    host.dataset.pageId = pageId;
    if (inline) host.dataset.qualityEditActivity = JSON.stringify(chart);
    else host.qualityEditActivity = chart;
    dialog.hosts = [host];
    dialog.querySelectorAll = () => dialog.hosts;
    return {dialog, host};
}

test("article activity prepares prose, calendar grade labels, and annual totals before opening", async t => {
    const chart = {years: [
        {year: 2016, edits: 0}, {year: 2019, edits: 3}, {year: 2021, edits: 9},
        {year: 2025, edits: 57}, {year: 2026, edits: 0},
    ]};
    const editor = dialogWithActivity({first: 2018, last: 2018, points: "108.0,4.0", peak_year: 2018});
    const first = dialogWithActivity(chart, "42", true), second = dialogWithActivity(chart, "42");
    const unavailable = dialogWithActivity(chart, "43");
    second.dialog.dataset.qualityDetailUrl = "/article-list/resources/saved";
    editor.dialog.hosts.push(first.host);
    editor.dialog.open = true;
    let changed, resized, resolve, rejects = false, now = 100000;
    const requests = [];
    global.document = {
        documentElement: {lang: "zh-Hant-TW"},
        createElement: name => new Node(name),
        createElementNS: (_namespace, name) => new Node(name),
        querySelectorAll: () => [editor.dialog],
    };
    global.MutationObserver = class {
        constructor(callback) {changed = callback;}
        observe() {}
    };
    global.ResizeObserver = class {
        constructor(callback) {resized = callback;}
        observe() {}
        unobserve() {}
    };
    t.after(() => {
        delete global.document;
        delete global.MutationObserver;
        delete global.ResizeObserver;
    });
    t.mock.method(Date, "now", () => now);
    t.mock.method(global, "fetch", url => {
        requests.push(url);
        return rejects ? Promise.reject(new Error("fixture offline")) : new Promise(done => {resolve = done;});
    });
    const flush = () => new Promise(setImmediate);
    const setOpen = (entry, open) => {
        entry.dialog.open = open;
        changed([{target: entry.dialog}]);
    };

    initializeQualityActivities();
    assert.equal(editor.host.firstChild.nodeName, "SVG");
    assert.equal(first.host.firstChild, undefined);
    assert.deepEqual(requests, []);

    const firstReading = prepareQualityActivities(first.dialog);
    const secondReading = prepareQualityActivities(second.dialog);
    assert.deepEqual(requests, ["/article-list/assessment-history/zh-hant/42.json"]);
    assert.equal(first.host.firstChild, undefined);
    const created = "2019-09-06T00:00:00Z", firstStart = "2020-07-02T12:00:00Z";
    const boundary = "2022-01-15T00:00:00Z", lastEnd = "2023-03-01T00:00:00Z";
    const latest = "2026-02-01T00:00:00Z";
    resolve({
        ok: true,
        headers: {get: () => "application/json; charset=utf-8"},
        json: async () => ({
            created_at: created,
            prose: [
                {at: created, count: 40},
                {at: "2019-12-10T00:00:00Z", count: 108},
                {at: "2021-09-01T00:00:00Z", count: 28900},
                {at: "2025-08-01T00:00:00Z", count: 110000},
                {at: latest, count: 980},
            ],
            spans: [
                {start: created, end: firstStart, grade: "not-listed", tooltip: "無專題橫幅：2019年9月6日—2020年7月2日（9個月26日）"},
                {start: firstStart, end: boundary, grade: "GA"},
                {start: boundary, end: lastEnd, grade: "FA", tooltip: "典範條目：2022年1月15日—今（1年1個月）"},
            ],
            colors: {"not-listed": "#000000", GA: "#00ff00", FA: "#abcdef"},
            labels: {"not-listed": "無專題橫幅", GA: "優良條目", FA: "典範條目"},
        }),
    });
    await Promise.all([firstReading, secondReading]);
    assert.equal(second.dialog.open, undefined);
    assert.equal(first.host.children.length, 1);
    assert.equal(second.host.children.length, 1);
    const [svg] = second.host.children;
    assert.equal(svg.getAttribute("data-yearly-edits-chart"), "");
    assert.equal(svg.getAttribute("data-revision-prose-chart"), "");
    const line = svg.children.find(node => node.getAttribute("class") === "analysis-prose-curve");
    const underlay = svg.children.find(node => node.getAttribute("class") === "analysis-prose-underlay");
    assert.match(line.getAttribute("d"), /^M [\d.]+,\S+ C /);
    assert.equal(underlay.getAttribute("d"), line.getAttribute("d"));
    const points = svg.children.filter(node => node.getAttribute("data-revision-prose"));
    assert.deepEqual(points.map(point => point.getAttribute("data-revision-prose")), ["28900", "110000"]);
    const editTicks = scaleTicks(svg, "end"), proseTicks = scaleTicks(svg, "start");
    assert.deepEqual(editTicks.map(tick => tick.textContent), ["60", "30", "0"]);
    assert.deepEqual(proseTicks.map(tick => tick.textContent), ["120k", "60k", "0"]);
    const tickPositions = ticks => ticks.map(tick => Number(tick.getAttribute("y")));
    const [top, middle, baseline] = tickPositions(editTicks);
    assert.equal(middle, (top + baseline) / 2);
    assert.deepEqual(tickPositions(proseTicks), [top, middle, baseline]);
    assert.deepEqual(points.map(point => point.nodeName), ["CIRCLE", "CIRCLE"]);
    const editsHeading = headingGroup(svg, "edits").firstChild;
    const proseHeading = headingGroup(svg, "prose").firstChild;
    assert.equal(editsHeading.textContent, "編輯次數");
    assert.equal(proseHeading.textContent, "篇幅字數");
    assert.ok(svg.getAttribute("aria-label").includes("篇幅字數"));
    assert.ok(editsHeading.getAttribute("class").includes("analysis-activity-upright"));
    assert.ok(proseHeading.getAttribute("class").includes("analysis-activity-upright"));
    assert.equal(editsHeading.getAttribute("transform"), undefined);
    assert.equal(proseHeading.getAttribute("transform"), undefined);
    const bars = svg.children.filter(node => node.getAttribute("data-edit-year"));
    assert.equal(bars.length, 11);
    assert.deepEqual(bars.map(bar => bar.getAttribute("data-edit-count")), ["0", "0", "0", "3", "0", "9", "0", "0", "0", "57", "0"]);
    const peakBar = bars.find(bar => bar.getAttribute("data-edit-year") === "2025");
    assert.equal(peakBar.firstChild.textContent, "2025年 57次編輯");
    assert.equal(points.at(-1).firstChild.textContent, "2025年 110\u2009000 字");
    assert.ok(Math.abs(Number(peakBar.getAttribute("height")) / (baseline - top) - 57 / 60) < 1e-8);
    assert.ok(Math.abs((baseline - Number(points.at(-1).getAttribute("cy"))) / (baseline - top) - 110 / 120) < 1e-8);
    const [unlisted, ga, fa] = svg.children.filter(node => node.getAttribute("data-assessment-grade"));
    const start = Date.UTC(2016, 0, 1), end = Date.UTC(2027, 0, 1);
    const monthPosition = date => 84 + 186 * (Date.parse(date) - start) / (end - start);
    const center = marker => Number(marker.getAttribute("x")) + Number(marker.getAttribute("width")) / 2;
    const path = line.getAttribute("d");
    assert.ok(path.startsWith(`M ${monthPosition(created)},`));
    assert.equal(Number(path.split(" ").at(-1).split(",")[0]), monthPosition(latest));
    assert.equal(Number(points[0].getAttribute("cx")), monthPosition("2021-07-01T00:00:00Z"));
    assert.equal(Number(points[1].getAttribute("cx")), monthPosition("2025-07-01T00:00:00Z"));
    for (const bar of bars) {
        const year = bar.getAttribute("data-edit-year");
        assert.ok(Math.abs(center(bar) - monthPosition(`${year}-07-01T00:00:00Z`)) < 1e-8);
    }
    const ticks = yearTicks(svg);
    assert.deepEqual(ticks.map(node => node.textContent), [2016, 2026]);
    assert.deepEqual(ticks.map(node => Number(node.getAttribute("x"))),
        [2016, 2026].map(year => monthPosition(`${year}-07-01T00:00:00Z`)));
    assert.equal(Number(unlisted.getAttribute("x")), monthPosition(created));
    assert.equal(unlisted.getAttribute("fill"), "transparent");
    assert.equal(unlisted.getAttribute("height"), "10");
    assert.equal(unlisted.getAttribute("y"), bars[1].getAttribute("y"));
    assert.equal(Number(ga.getAttribute("x")), monthPosition(firstStart));
    assert.equal(Number(fa.getAttribute("x")), monthPosition(boundary));
    assert.equal(Number(ga.getAttribute("x")) + Number(ga.getAttribute("width")), Number(fa.getAttribute("x")));
    assert.equal(fa.getAttribute("fill"), "#abcdef");
    assert.equal(unlisted.firstChild.textContent, "無專題橫幅：2019年9月6日—2020年7月2日（9個月26日）");
    assert.equal(fa.firstChild.textContent, "典範條目：2022年1月15日至今（1年1個月）");
    assert.equal(fa.getAttribute("data-assessment-end"), lastEnd);

    const assembled = first.host.firstChild;
    const editPosition = () => headingGroup(assembled, "edits").getAttribute("transform");
    const prosePosition = () => headingGroup(assembled, "prose").getAttribute("transform");
    assert.equal(editPosition(), "translate(12 0)");
    assert.equal(prosePosition(), "translate(348 0)");
    setOpen(first, true);
    await flush();
    assert.equal(first.host.firstChild, assembled);
    assert.equal(editPosition(), "translate(53 0)");
    assert.equal(prosePosition(), "translate(313 0)");
    assert.equal(assembled.getAttribute("viewBox"), "38 32 299 151");
    const listedYears = () => yearTicks(assembled).map(node => node.textContent);
    assert.deepEqual(listedYears(), [2016, 2018, 2020, 2022, 2024, 2026]);
    resized([{target: first.host, contentRect: {width: 100}}]);
    assert.deepEqual(listedYears(), [2016, 2019, 2023, 2026]);
    resized([{target: first.host, contentRect: {width: 360}}]);
    assert.deepEqual(listedYears(), [2016, 2018, 2020, 2022, 2024, 2026]);
    assert.equal(requests.length, 1);

    setOpen(first, false);
    now += 61000;
    rejects = true;
    setOpen(first, true);
    await flush();
    assert.equal(requests.length, 1);
    assert.equal(first.host.children.length, 1);
    setOpen(unavailable, true);
    await flush();
    assert.equal(unavailable.host.children.length, 1);
    setOpen(unavailable, false);
    setOpen(unavailable, true);
    await flush();
    assert.equal(requests.length, 2);
    now += 9000;
    setOpen(unavailable, false);
    setOpen(unavailable, true);
    await flush();
    assert.equal(requests.length, 3);

    setOpen(second, false);
    setOpen(second, true);
    await flush();
    assert.equal(second.host.children.length, 1);
    assert.equal(requests.length, 3);
});

test("prose ticks abbreviate thousands without rounding away the midpoint", t => {
    global.document = {
        documentElement: {lang: "zh-Hant"},
        createElementNS: (_namespace, name) => new Node(name),
    };
    t.after(() => {delete global.document;});
    for (const [count, ticks] of [
        [521, ["600", "300", "0"]],
        [970, ["1k", "500", "0"]],
        [2800, ["3k", "1.5k", "0"]],
        [15000, ["16k", "8k", "0"]],
    ]) {
        const {dialog, host} = dialogWithActivity(null);
        host.dataset.qualityHistory = JSON.stringify({spans: [], prose: [{at: "2026-09-08T00:00:00Z", count}]});
        prepareQualityActivities(dialog);
        assert.deepEqual(scaleTicks(host.firstChild, "start").map(tick => tick.textContent), ticks);
    }
});

test("annual values distinguish missing observations, exact zeros and the final sample each year", t => {
    global.document = {
        documentElement: {lang: "zh-Hant"},
        createElement: name => new Node(name),
        createElementNS: (_namespace, name) => new Node(name),
    };
    t.after(() => {delete global.document;});
    function readings(history) {
        const {dialog, host} = dialogWithActivity(null);
        host.dataset.annualValues = "各年資料";
        host.dataset.yearLabel = "年份";
        host.dataset.qualityHistory = JSON.stringify({spans: [], ...history});
        prepareQualityActivities(dialog);
        const [, details] = host.children;
        if (!details) return null;
        assert.equal(details.nodeName, "DETAILS");
        const [summary, content] = details.children;
        assert.equal(summary.firstChild.firstChild.textContent, "各年資料");
        const table = content.firstChild;
        assert.equal(table.getAttribute("aria-label"), "各年資料");
        return table.children.flatMap(section => section.children.map(row => row.children.map(cell => cell.textContent)));
    }
    const years = [{year: 2024, edits: 7}, {year: 2025, edits: 0}];
    const prose = [
        {at: "2024-01-02T00:00:00Z", count: 890},
        {at: "2024-11-30T00:00:00Z", count: 10845},
        {at: "2026-05-06T00:00:00Z", count: 0},
    ];
    assert.deepEqual(readings({years, prose}), [
        ["年份", "編輯次數", "篇幅字數"], [2024, "7", "10\u2009845"], [2025, "0", "—"], [2026, "—", "0"],
    ]);
    assert.deepEqual(readings({years})[0], ["年份", "編輯次數"]);
    assert.deepEqual(readings({prose})[0], ["年份", "篇幅字數"]);
    assert.equal(readings({spans: [{start: prose[0].at, end: prose[1].at, grade: "GA"}]}), null);
});

test("annual English prose markers use words and include the covered partial year", t => {
    global.document = {
        documentElement: {lang: "en"},
        createElementNS: (_namespace, name) => new Node(name),
    };
    t.after(() => {delete global.document;});
    const activity = dialogWithActivity(null);
    activity.host.dataset.proseLabel = "Word count";
    activity.host.dataset.proseUnit = "words";
    activity.host.dataset.proseTooltip = "{year} · {value}";
    const created = "2003-05-10T00:00:00Z", latest = "2026-09-08T00:00:00Z";
    activity.host.dataset.qualityHistory = JSON.stringify({
        created_at: created,
        spans: [],
        prose: [
            {at: created, count: 400},
            {at: "2003-11-04T00:00:00Z", count: 4800},
            {at: "2007-10-11T00:00:00Z", count: 7200},
            {at: latest, count: 9100},
        ],
        years: [{year: 2003, edits: 2}, {year: 2026, edits: 12}],
    });
    prepareQualityActivities(activity.dialog);
    const [svg] = activity.host.children;
    assert.equal(headingGroup(svg, "prose").firstChild.textContent, "Word count");
    assert.deepEqual(scaleTicks(svg, "start").map(tick => tick.textContent), ["10k", "5k", "0"]);
    assert.deepEqual(yearTicks(svg).map(node => node.textContent), [2003, 2026]);
    const from = Date.UTC(2003, 0, 1), until = Date.UTC(2027, 0, 1);
    const plotX = stamp => 84 + 186 * (Date.parse(stamp) - from) / (until - from);
    const markers = svg.children.filter(node => node.nodeName === "CIRCLE");
    assert.deepEqual(markers.map(node => node.getAttribute("data-revision-prose")), ["4800", "7200", "9100"]);
    assert.deepEqual(markers.map(node => Number(node.getAttribute("cx"))), [2003, 2007, 2026].map(year =>
        plotX(`${year}-07-01T00:00:00Z`)));
    assert.equal(markers.at(-1).firstChild.textContent, "2026 · 9\u2009100 words");
    const curve = svg.children.find(node => node.nodeName === "PATH").getAttribute("d");
    assert.ok(curve.startsWith(`M ${plotX(created)},`));
    assert.equal(Number(curve.split(" ").at(-1).split(",")[0]), plotX(latest));
    for (const [scale, rotation] of [["edits", -90], ["prose", 90]]) {
        const label = headingGroup(svg, scale).firstChild;
        assert.match(label.getAttribute("transform"), new RegExp(`^rotate\\(${rotation} `));
    }
});

test("legacy bytes are ignored and one measured zero renders a prose marker", t => {
    global.document = {
        documentElement: {lang: "zh-Hans"},
        createElementNS: (_namespace, name) => new Node(name),
    };
    t.after(() => {delete global.document;});
    const at = "2026-10-01T00:00:00Z";
    const history = {
        spans: [], years: [{year: 2026, edits: 1}], sizes: [{at, bytes: 28900}],
    };
    const legacy = dialogWithActivity(null);
    legacy.host.dataset.qualityHistory = JSON.stringify(history);
    prepareQualityActivities(legacy.dialog);
    assert.equal(legacy.host.firstChild.getAttribute("data-yearly-edits-chart"), "");
    assert.equal(legacy.host.firstChild.getAttribute("data-revision-prose-chart"), undefined);

    const current = dialogWithActivity(null);
    current.host.dataset.qualityHistory = JSON.stringify({...history, prose: [{at, count: 0}]});
    prepareQualityActivities(current.dialog);
    const marker = current.host.firstChild.children.find(node => node.nodeName === "CIRCLE");
    assert.equal(marker.getAttribute("data-revision-prose"), "0");
    assert.equal(marker.firstChild.textContent, "2026年 0 字");
});

test("all years are shown when a short history has room for them", t => {
    global.document = {
        documentElement: {lang: "en"},
        createElementNS: (_namespace, name) => new Node(name),
    };
    t.after(() => {delete global.document;});
    const {dialog, host} = dialogWithActivity({years: [{year: 2024, edits: 8}, {year: 2026, edits: 12}]});
    dialog.open = true;
    prepareQualityActivities(dialog);
    const [svg] = host.children;
    assert.deepEqual(yearTicks(svg).map(node => node.textContent), [2024, 2025, 2026]);
});

test("saved cohort summaries survive page eviction and live expressions bypass saved browser data", async t => {
    global.location = new URL("https://aranami.example/article-list/");
    t.after(() => {delete global.location;});
    const summary = {cells: [], lengths: {grade: {}, importance: {}}, coverage: {}, author_counts: {}};
    const queries = [];
    t.mock.method(global, "fetch", async url => {
        const query = JSON.parse(Buffer.from(url.searchParams.get("q"), "base64url"));
        queries.push(query);
        return {
            ok: true,
            headers: {get: () => "application/json"},
            json: async () => query.view === "summary" ? summary : {rows: [], page: query.page, total: 0},
        };
    });
    const form = {dataset: {directoryUrl: "/article-list/directory/example"}};
    const selection = {chosen: new Set(["GA:High", "FA:High"])};
    const read = options => requestQualityPage(form, selection, options);
    const both = await Promise.all([read({view: "summary"}), read({view: "summary"})]);
    assert.deepEqual(both, [summary, summary]);
    assert.equal(queries.length, 1);
    for (let page = 1; page <= 4; page++) await read({view: "articles", page, size: 10});
    await read({view: "summary"});
    await read({view: "articles", page: 4, size: 10});
    assert.equal(queries.length, 5);
    await read({view: "articles", page: 1, size: 10});
    for (let index = 0; index < 2; index++)
        await read({view: "articles", page: 1, size: 10, expression: "example"});
    assert.equal(queries.length, 8);
});

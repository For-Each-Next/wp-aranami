/* Verify bounded adjacent-page reads and the shared directory request slot. */
const assert = require("node:assert/strict");
const test = require("node:test");
const {setImmediate: flush} = require("node:timers/promises");
const {createAdjacentPageCache, fetchQualityDirectory, matchesFragmentPage, qualityPageURL, runQualityDirectoryRequest, siblingPageNumbers, tablePageWindow} = require("../../src/webservice/public_html/page_fragments.js");
const {createQualityPager} = require("../../src/webservice/public_html/quality_matrix.js");

function browserClock(t) {
    t.mock.timers.enable({apis: ["setTimeout", "Date"], now: 0});
    return async (milliseconds = 101) => {
        t.mock.timers.tick(milliseconds);
        await flush();
    };
}

function browserLocation(t) {
    const record = Object.getOwnPropertyDescriptor(global, "location");
    Object.defineProperty(global, "location", {
        configurable: true,
        value: new URL("https://aranami.example/article-list/"),
    });
    t.after(() => {
        if (record) Object.defineProperty(global, "location", record);
        else delete global.location;
    });
}

test("each displayed table gets an immediate low-priority read before more distant pages", async t => {
    const advance = browserClock(t);
    const calls = [];
    const makeTable = name => {
        const pager = createAdjacentPageCache((page, signal, speculative) =>
            new Promise(resolve => calls.push({name, page, speculative, resolve})));
        t.after(() => pager.clear());
        pager.show(1, {page: 1}, [2, 3]);
        return pager;
    };
    const articles = makeTable("articles");
    const authors = makeTable("authors");
    const closed = makeTable("closed");
    await advance(0);
    assert.equal(calls.length, 1);
    closed.clear();
    calls[0].resolve({page: 2});
    await flush();
    assert.deepEqual(calls.map(({name, page, speculative}) => [name, page, speculative]),
        [["articles", 2, true], ["authors", 2, true]]);
    calls[1].resolve({page: 2});
    await flush();
    for (const pager of [articles, authors]) {
        assert.deepEqual(await pager.read(2, new AbortController().signal), {page: 2});
    }
    await advance();
    assert.equal(calls.length, 2);
});

test("only the displayed page and its immediate neighbors survive navigation", async t => {
    const advance = browserClock(t);
    const calls = [];
    const pager = createAdjacentPageCache(async (page, _signal, speculative) => {
        calls.push({page, speculative});
        return {page};
    });
    t.after(() => pager.clear());
    pager.show(3, {page: 3}, [4, 2]);
    assert.deepEqual(calls, []);
    await advance();
    await advance();
    assert.deepEqual(calls, [{page: 4, speculative: true}, {page: 2, speculative: true}]);

    const navigate = page => pager.read(page, new AbortController().signal);
    assert.deepEqual(await navigate(2), {page: 2});
    const fourth = await navigate(4);
    pager.show(4, fourth, [5, 3]);
    assert.deepEqual(await navigate(3), {page: 3});
    assert.equal(calls.length, 2);
    assert.deepEqual(await navigate(2), {page: 2});
    assert.deepEqual(calls.at(-1), {page: 2, speculative: false});
});

test("a foreground click joins its in-flight neighbor and closing releases the window", async t => {
    const advance = browserClock(t);
    const calls = [];
    const pager = createAdjacentPageCache((page, signal, speculative) =>
        new Promise(resolve => calls.push({page, signal, speculative, resolve})));
    t.after(() => pager.clear());
    const navigation = new AbortController();
    pager.show(2, {page: 2}, [3, 1]);
    await advance();
    const third = pager.read(3, navigation.signal);
    assert.equal(calls.length, 1);
    calls[0].resolve({page: 3});
    pager.show(3, await third, [4, 2]);
    assert.equal(calls.length, 1);

    await advance();
    pager.clear();
    assert.equal(calls[1].signal.aborted, true);
    calls[1].resolve({page: 4});
    await flush();
    const reopened = pager.read(4, navigation.signal);
    assert.equal(calls[2].speculative, false);
    calls[2].resolve({page: 4});
    assert.deepEqual(await reopened, {page: 4});
});

test("mutable pages warm only matching revisions and expire without extending cached reads", async t => {
    const advance = browserClock(t);
    let revision = "first";
    let calls = 0;
    const pager = createAdjacentPageCache(async page => ({page, revision, request: ++calls}), {
        identity: page => page.revision,
        lifetime: 500,
    });
    t.after(() => pager.clear());
    const signal = new AbortController().signal;
    pager.show(1, {page: 1, revision}, [2]);
    revision = "second";
    await advance();
    const second = await pager.read(2, signal);
    assert.deepEqual(second, {page: 2, revision: "second", request: 2});
    pager.show(2, second, [1]);
    await advance();
    assert.equal((await pager.read(1, signal)).revision, "second");
    await advance(200);
    pager.show(2, await pager.read(2, signal), [1]);
    await advance(200);
    assert.equal((await pager.read(2, signal)).request, 4);
});

test("directory requests share the server slot and skip aborted queued work", async () => {
    const calls = [];
    let release;
    const neighbor = runQualityDirectoryRequest(() => new Promise(resolve => {
        calls.push("neighbor");
        release = resolve;
    }));
    const canceled = new AbortController();
    const obsolete = runQualityDirectoryRequest(() => calls.push("obsolete"), canceled.signal);
    const current = runQualityDirectoryRequest(() => calls.push("current"));
    canceled.abort();
    assert.deepEqual(calls, ["neighbor"]);
    release();
    await neighbor;
    await assert.rejects(obsolete, {name: "AbortError"});
    await current;
    assert.deepEqual(calls, ["neighbor", "current"]);
});

test("busy directory retries outlast a canceled server read and stop with the navigation", async t => {
    const advance = browserClock(t);
    const url = new URL("https://aranami.example/article-list/directory");
    const requests = [];
    let busyUntil = 700;
    t.mock.method(global, "fetch", async (_, {priority}) => {
        requests.push([Date.now(), priority]);
        return new Response(null, {status: Date.now() < busyUntil ? 429 : 200});
    });
    const signal = new AbortController().signal;
    const page = fetchQualityDirectory(url, signal, false, "text/html");
    await flush();
    for (const delay of [125, 250, 500]) await advance(delay);
    assert.equal((await page).status, 200);
    assert.deepEqual(requests, [[0, "auto"], [125, "auto"], [375, "auto"], [875, "auto"]]);

    busyUntil = 3000;
    assert.equal((await fetchQualityDirectory(url, signal, true)).status, 429);
    const obsolete = new AbortController();
    const canceled = assert.rejects(fetchQualityDirectory(url, obsolete.signal, false), {name: "AbortError"});
    await flush();
    obsolete.abort();
    await canceled;
    await advance(1000);
    assert.deepEqual(requests.slice(4), [[875, "low"], [875, "auto"]]);
});

test("a directory page gets its read deadline after the background slot clears", async t => {
    const advance = browserClock(t);
    const deadlines = [];
    t.mock.method(AbortSignal, "timeout", milliseconds => {
        deadlines.push(Date.now());
        const deadline = new AbortController();
        setTimeout(() => deadline.abort(), milliseconds);
        return deadline.signal;
    });
    t.mock.method(global, "fetch", async (_, {signal}) => {
        signal.throwIfAborted();
        return new Response(null, {status: 200});
    });
    const background = Promise.withResolvers();
    const warming = runQualityDirectoryRequest(() => background.promise);
    const page = fetchQualityDirectory(new URL("https://aranami.example/directory"), new AbortController().signal, false);
    await advance(15000);
    assert.deepEqual(deadlines, []);
    background.resolve();
    await warming;
    assert.equal((await page).status, 200);
    assert.deepEqual(deadlines, [15000]);
});

test("native table fragments can clamp to their last page but cannot replace it with a stale first page", t => {
    const url = new URL("https://aranami.example/data/?page=5");
    const input = {max: "5"};
    const pager = {closest: () => null, querySelector: () => input};
    assert.equal(matchesFragmentPage(pager, url, 1, false), false);
    assert.equal(matchesFragmentPage(pager, url, 5, false), true);
    input.max = "3";
    assert.equal(matchesFragmentPage(pager, url, 3, false), true);
    assert.equal(matchesFragmentPage(pager, url, 3, true), false);

    browserLocation(t);
    const directory = {dataset: {size: "10", total: "21"}};
    const directoryPager = {closest: () => directory};
    const contributorPage = qualityPageURL("/directory", {view: "authors", page: 5, size: 10});
    assert.equal(matchesFragmentPage(directoryPager, contributorPage, 1, false), false);
    assert.equal(matchesFragmentPage(directoryPager, contributorPage, 3, false), true);
});

test("directory last jumps retry an unexpected page and do not cache it", async t => {
    browserLocation(t);
    const requests = [];
    let alwaysWrong = false;
    t.mock.method(global, "fetch", async (url, {cache}) => {
        const {view, page, size} = JSON.parse(Buffer.from(url.searchParams.get("q"), "base64url"));
        requests.push({view, page, size, cache});
        const actual = alwaysWrong || cache !== "no-store" ? 1 : 4;
        return new Response(JSON.stringify({
            page: actual, total: 32, rows: actual === 4 ? [31, 32] : Array.from({length: 10}, (_, index) => index + 1),
        }), {headers: {"Content-Type": "application/json"}});
    });
    const form = {dataset: {directoryUrl: "/directory"}};
    const pager = createQualityPager(form);
    t.after(() => pager.clear());
    const signal = new AbortController().signal;
    const target = {view: "articles", page: 4, size: 10};
    const {response, shown} = await pager.load(target, signal);
    assert.deepEqual(response, {page: 4, total: 32, rows: [31, 32]});
    shown();
    assert.deepEqual((await pager.load(target, signal)).response, response);
    assert.deepEqual(requests, [{...target, cache: "default"}, {...target, cache: "no-store"}]);

    alwaysWrong = true;
    await assert.rejects(pager.load({...target, view: "coverage"}, signal), /returned the wrong page/);
    assert.equal(requests.length, 4);
});

test("the sibling window stops at the first and last available rows", () => {
    assert.deepEqual(siblingPageNumbers(3, 10, 57324), [4, 2, 5, 1, ...Array.from({length: 18}, (_, i) => i + 6)]);
    assert.deepEqual(siblingPageNumbers(5, 100, 415), [4, 3]);
    assert.deepEqual(siblingPageNumbers(1, 10, 0, 100), []);
});

test("the first two page turns can reuse small reads while wider batches load", async t => {
    const advance = browserClock(t);
    const calls = [];
    const pager = createAdjacentPageCache(async (target, signal, speculative) => {
        calls.push({...target, speculative});
        return target;
    }, {key: ({page, size}) => page + "/" + size});
    t.after(() => pager.clear());
    const show = (page, initial) => {
        const {neighbors, keep} = tablePageWindow(page, 10, 57324, 100, initial);
        const target = {page, size: 10};
        pager.show(target, target, neighbors, keep);
    };
    show(1, true);
    await advance(0);
    await advance();
    await advance();
    assert.deepEqual(calls, [2, 3].map(page => ({page, size: 10, speculative: true})));
    const read = page => pager.read({page, size: 10}, new AbortController().signal);
    assert.equal((await read(2)).page, 2);
    show(2, false);
    await advance();
    assert.deepEqual(calls[2], {page: 1, size: 100, speculative: true});
    assert.equal((await read(3)).page, 3);
    assert.equal((await read(1)).page, 1);
    assert.equal(calls.length, 3);
    assert.deepEqual(tablePageWindow(1, 10, 10, 100, true).neighbors, []);
    assert.deepEqual(tablePageWindow(1, 10, 13, 100, true).neighbors, [{page: 1, size: 100}]);
});

test("both directories warm the batches covering 200 results on each side of the visible page", async t => {
    const advance = browserClock(t);
    browserLocation(t);
    const requests = [];
    t.mock.method(global, "fetch", async (url, request) => {
        const query = JSON.parse(Buffer.from(url.searchParams.get("q"), "base64url"));
        const start = (query.page - 1) * query.size;
        requests.push({path: url.pathname, query, priority: request.priority, prefer: request.headers.Prefer});
        return {
            ok: true,
            headers: {get: () => "application/json"},
            json: async () => ({page: query.page, total: 1000, rows: Array.from({length: query.size}, (_, index) => start + index + 1)}),
        };
    });
    const form = {
        dataset: {directoryUrl: "/article-list/resources/zh-hans/0/current/directory-first.json"},
        qualitySelection: {chosen: new Set(["GA:High"])},
    };
    const pager = createQualityPager(form);
    t.after(() => pager.clear());
    const controls = {view: "articles", page: 53, size: 10, column: 1, descending: false, search: "Example", author: "Editor"};
    const signal = new AbortController().signal;
    for (const view of ["articles", "authors"]) {
        const options = {...controls, view};
        const firstRequest = requests.length;
        pager.seed(options, {page: 53, total: 1000, rows: []});
        for (let batch = 0; batch < 5; batch++) await advance();
        assert.deepEqual(requests.slice(firstRequest), [6, 7, 5, 8, 4].map(page => ({
            path: form.dataset.directoryUrl, priority: "low", prefer: undefined,
            query: {cells: ["GA:High"], ...options, page, size: 100},
        })));
        for (const page of [33, 73]) {
            const {response} = await pager.load({...options, page}, signal);
            assert.equal(response.page, page);
            assert.deepEqual(response.rows, Array.from({length: 10}, (_, index) => (page - 1) * 10 + index + 1));
        }
        assert.equal(requests.length, firstRequest + 5);
    }
    form.dataset.directoryUrl = "/article-list/resources/en/0/current/directory-second.json";
    await pager.load({...controls, page: 2, size: 20, column: 4}, signal);
    const foreground = requests.at(-1);
    assert.equal(foreground.path, form.dataset.directoryUrl);
    assert.equal(foreground.query.size, 20);
    assert.equal(foreground.query.column, 4);
    assert.equal(foreground.priority, "auto");
    assert.equal(foreground.prefer, undefined);
    for (const path of [form.dataset.directoryUrl, "/article-list-enwiki/directory/en"]) {
        form.dataset.directoryUrl = path;
        const authors = {...controls, view: "authors", page: 1};
        const bounds = {contribution_from: "2026-01-01", contribution_to: "2026-12-26"};
        await pager.load({...authors, ...bounds}, signal);
        assert.equal(requests.at(-1).prefer, "wait=3");
        assert.equal(requests.at(-1).query.contribution_from, bounds.contribution_from);
        await pager.load(authors, signal);
        assert.equal(requests.at(-1).prefer, "wait=3");
        assert.equal(requests.at(-1).query.contribution_from, undefined);
    }
});

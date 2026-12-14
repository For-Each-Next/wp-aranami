/* Exercise the visible reader's polling schedule with an offline clock. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(
    path.join(__dirname, "../../src/webservice/public_html/observations.js"), "utf8",
);
const generation = "a".repeat(64);
const etag = 'W/"' + generation + '"';
const idle = () => new Promise(resolve => setImmediate(resolve));

function fixture(locale = "zh-tw", language = "zh-Hant-TW") {
    const location = new URL("https://aranami.test/discussions/?lang=zh-hant#discussion-week-1");
    const document = new EventTarget();
    const window = new EventTarget();
    const dataset = { observationGeneration: generation, observationLocale: locale };
    const content = { dataset, isConnected: true, contains: () => false };
    const requests = [];
    const timers = new Map();
    let time = 0;
    Object.assign(document, {
        hidden: false,
        documentElement: { lang: language },
        querySelector: selector => selector.startsWith("#main") ? content : null,
        querySelectorAll: () => [content, content],
        getSelection: () => null,
    });
    vm.runInNewContext(source, {
        AbortController, TextDecoder, URL, document, window, location,
        navigator: { onLine: true },
        performance: { now: () => time },
        setTimeout(callback, delay) {
            const id = Symbol();
            timers.set(id, { callback, deadline: time + delay });
            return id;
        },
        clearTimeout(id) { timers.delete(id); },
        fetch(url, options) {
            return new Promise((resolve, reject) => {
                requests.push({ url, options, resolve, reject });
            });
        },
    });
    async function advance(delay) {
        const end = time + delay;
        while (true) {
            const next = [...timers].sort((left, right) => left[1].deadline - right[1].deadline)[0];
            if (!next || next[1].deadline > end) break;
            const [id, timer] = next;
            time = timer.deadline;
            timers.delete(id);
            timer.callback();
            await idle();
        }
        time = end;
    }
    return { document, window, dataset, requests, advance };
}

function unchanged() {
    return new Response(null, {
        status: 304,
        headers: { "Content-Language": "zh-Hant-TW", ETag: etag },
    });
}

test("server-rendered observations delay the first check and pause hidden tabs", async () => {
    const page = fixture();
    page.window.dispatchEvent(new Event("pageshow"));
    await page.advance(29_999);
    assert.equal(page.requests.length, 0);
    await page.advance(1);
    assert.equal(page.requests.length, 1);
    const request = page.requests[0];
    assert.equal(request.url.href, "https://aranami.test/discussions/?locale=zh-tw");
    assert.equal(request.options.headers["If-None-Match"], etag);
    assert.equal(request.options.redirect, "error");
    request.resolve(unchanged());
    await idle();
    await page.advance(59_999);
    assert.equal(page.requests.length, 1);
    page.document.hidden = true;
    page.document.dispatchEvent(new Event("visibilitychange"));
    await page.advance(120_000);
    assert.equal(page.requests.length, 1);

    page.document.hidden = false;
    page.document.dispatchEvent(new Event("visibilitychange"));
    page.window.dispatchEvent(new Event("pageshow"));
    await page.advance(0);
    assert.equal(page.requests.length, 2);
    assert.equal(page.requests[1].options.headers["If-None-Match"], etag);
});

test("discussion refreshes pin the initial regional text choice", async () => {
    for (const [locale, language] of [
        ["zh-sg", "zh-Hans-SG"], ["zh-my", "zh-Hans-MY"], ["zh-mo", "zh-Hant-MO"],
    ]) {
        const page = fixture(locale, language);
        await page.advance(30_000);
        assert.equal(page.requests[0].url.search, "?locale=" + locale);
    }
});

test("page suspension aborts one in-flight request and rejects its late result", async () => {
    const page = fixture();
    await page.advance(30_000);
    const pending = page.requests[0];
    assert.equal(pending.options.signal.aborted, false);
    page.window.dispatchEvent(new Event("pagehide"));
    assert.equal(pending.options.signal.aborted, true);
    page.window.dispatchEvent(new Event("pageshow"));
    await page.advance(1_000);
    assert.equal(page.requests.length, 1);
    pending.resolve(unchanged());
    await idle();
    assert.equal(page.dataset.observationGeneration, generation);
    await page.advance(29_000);
    assert.equal(page.requests.length, 2);
});

test("reading with selected text defers automatic updates", async () => {
    const page = fixture();
    page.document.getSelection = () => ({
        isCollapsed: false,
        rangeCount: 1,
        getRangeAt: () => ({ intersectsNode: () => true }),
    });
    await page.advance(90_000);
    assert.equal(page.requests.length, 0);
    page.document.getSelection = () => null;
    await page.advance(30_000);
    assert.equal(page.requests.length, 1);
});

test("invalid responses retain the displayed validator and bound failure retries", async () => {
    const page = fixture();
    await page.advance(30_000);
    page.requests[0].resolve(new Response("{", {
        headers: {
            "Content-Type": "application/vnd.aranami.observations+json",
            "Content-Language": "zh-Hant-TW",
        },
    }));
    await idle();
    for (const [index, delay] of [30_000, 60_000, 120_000, 120_000].entries()) {
        await page.advance(delay - 1);
        assert.equal(page.requests.length, index + 1);
        await page.advance(1);
        assert.equal(page.requests.length, index + 2);
        const request = page.requests.at(-1);
        assert.equal(request.options.headers["If-None-Match"], etag);
        request.reject(new Error("Offline"));
        await idle();
    }
    assert.equal(page.dataset.observationGeneration, generation);
});

"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const publicFiles = path.resolve(__dirname, "../../src/webservice/public_html");
const script = ["page_fragments.js", "wikitext.js", "newsletter.js"]
    .map(name => fs.readFileSync(path.join(publicFiles, name), "utf8")
        .replace(/^import [^;]+;$/gm, "").replace(/^export /gm, ""))
    .join("\n");

function fixture(clipboard) {
    const status = {textContent: ""};
    const accordion = {open: false, handlers: {}, addEventListener(type, handler) { this.handlers[type] = handler; }};
    const display = {
        value: "{{Original}}",
        textContent: "Unrelated initial text",
        focused: false,
        selected: false,
        rows: 8,
        scrollHeight: 432,
        closest: () => accordion,
        focus() { this.focused = true; },
        select() { this.selected = true; },
    };
    const source = display;
    const button = {
        hidden: false,
        disabled: false,
        dataset: {
            newsletterCopy: "draft",
            copySuccess: "Copied",
            copyFailure: "Select and copy manually",
        },
        parentElement: {querySelector: () => status},
        addEventListener(_type, handler) { this.click = handler; },
    };
    const navigated = [];
    const handlers = {};
    vm.runInNewContext(script, {
        document: {
            querySelector: () => null,
            querySelectorAll: selector => selector === "[data-newsletter-copy]" ? [button] : selector === "[data-newsletter-wikitext]" ? [source] : [],
            getElementById: () => source,
        },
        getComputedStyle: () => ({lineHeight: "20px", paddingTop: "16px", paddingBottom: "16px"}),
        addEventListener(type, handler) { handlers[type] = handler; },
        navigator: {clipboard},
        location: {assign(url) { navigated.push(url); }},
    });
    return {button, source, display, accordion, handlers, status, navigated};
}

test("copy preserves literal displayed wikitext and announces completion", async () => {
    let copied;
    let writes = 0;
    const {button, source, display, status, navigated} = fixture({writeText: async value => { copied = value; writes++; }});
    assert.equal(button.hidden, false);
    source.value = '\n{{模板|中文}}\n[[Article]]\n{{#invoke:PJ:VG/NL/graph|class_count|data={"FA":25,"GA":216} }}';
    await button.click();
    assert.equal(copied, source.value);
    assert.equal(writes, 1);
    assert.equal(status.textContent, "Copied");
    assert.equal(button.disabled, false);
    assert.equal(display.focused, false);
    assert.deepEqual(navigated, []);
});

test("missing or rejected clipboard selects source text for manual copying", async () => {
    for (const clipboard of [undefined, {writeText: async () => { throw new Error("Denied"); }}]) {
        const {button, source, display, accordion, status, navigated} = fixture(clipboard);
        await button.click();
        assert.equal(display.focused, true);
        assert.equal(accordion.open, true);
        assert.equal(source.selected, true);
        assert.equal(source.rows, 20);
        assert.equal(status.textContent, "Select and copy manually");
        assert.equal(button.disabled, false);
        assert.deepEqual(navigated, []);
    }
});

test("copy waits for its clipboard write without navigating", async () => {
    let finishCopy;
    let copied;
    const view = fixture({writeText: value => {
        copied = value;
        return new Promise(resolve => { finishCopy = resolve; });
    }});
    view.source.value = "{{模板|中文}}\n[[Target]]\n<source>";
    const complete = view.button.click();
    assert.equal(copied, view.source.value);
    assert.equal(view.button.disabled, true);
    assert.deepEqual(view.navigated, []);
    finishCopy();
    await complete;
    assert.deepEqual(view.navigated, []);
    assert.equal(view.status.textContent, "Copied");
    assert.equal(view.button.disabled, false);
});

test("draft text remains literal without highlighting or HTML interpretation", () => {
    const text = "== 中文 ==\n{{模板|foo=[[條目|label]]}}\n<!-- {{hidden}} -->\n</code><script>alert(1)</script>\n''italic''\n";
    const display = {value: text, closest: () => null};
    const created = [];
    vm.runInNewContext(script, {
        document: {
            querySelector: () => null,
            querySelectorAll: selector => selector === "[data-newsletter-wikitext]" ? [display] : [],
            createElement(tag) { created.push(tag); return {}; },
        },
        navigator: {},
        addEventListener() {},
    });
    assert.equal(display.value, text);
    assert.deepEqual(created, []);
});

test("fallback sizing measures wrapped text on expansion and viewport changes", () => {
    const view = fixture({writeText: async () => {}});
    assert.equal(view.source.rows, 8, "closed drafts retain the native fallback");
    view.accordion.open = true;
    view.accordion.handlers.toggle();
    assert.equal(view.source.rows, 20);
    view.source.scrollHeight = 232;
    view.handlers.resize();
    assert.equal(view.source.rows, 10, "wider layouts can shrink the text area");
    view.accordion.open = false;
    view.source.scrollHeight = 0;
    view.accordion.handlers.toggle();
    assert.equal(view.source.rows, 10, "hidden content must not replace measured rows");
});

function issueFixture({fetchAvailable = true} = {}) {
    function selection(value, choices = ["2026-10", "2027-01", "2027-04"].map(value => ({value})), archived = false) {
        const radios = choices.map(choice => ({
            name: "issue", disabled: false, checked: !archived && value === choice.value, textContent: choice.value, ...choice,
            focus() { document.activeElement = this; },
        }));
        return {
            children: archived ? [{dataset: {newsletterArchivedIssue: value}}, ...radios] : radios,
            get options() { return this.children.filter(option => option.name === "issue"); },
            get archive() { return this.children.find(option => option.dataset?.newsletterArchivedIssue); },
            get value() { return this.options.find(option => option.checked)?.value ?? this.archive?.dataset.newsletterArchivedIssue; },
            set value(value) { this.options.forEach(option => { option.checked = option.value === value; }); },
            contains(node) { return this.children.includes(node); },
            querySelector(selector) {
                if (selector === 'input[name="issue"]:checked') return this.options.find(option => option.checked);
                if (selector === 'input[name="issue"]') return this.options[0];
                if (selector === "[data-newsletter-archived-issue]") return this.archive;
                return null;
            },
            querySelectorAll(selector) { return selector === 'input[name="issue"]' ? this.options : []; },
            replaceChildren(...children) { this.children = children; },
        };
    }
    const issue = selection("2027-01");
    function languageLink(href) {
        return {
            lang: "zh-Hant", href,
            getAttribute(name) { return this[name]; },
            setAttribute(name, value) { this[name] = value; },
        };
    }
    const language = languageLink("?issue=2027-01&lang=zh-hant");
    const statusText = {textContent: ""};
    const status = {
        hidden: true, dataset: {failure: "Unable to load this issue"},
        querySelector: () => statusText,
        get textContent() { return statusText.textContent; },
    };
    const requests = [];
    const submissions = [];
    const addresses = [];
    function dateInput(selectedIssue, value = "2026-12-31") {
        const input = {
            id: "newsletter-data-date", value,
            form: {requestSubmit() { submissions.push({issue: selectedIssue, date: input.value}); }},
            focus() { document.activeElement = this; },
        };
        return input;
    }
    const dates = {
        children: [dateInput("2027-01")], handlers: {},
        get input() { return this.children[0]; },
        contains(node) { return this.children.includes(node); },
        querySelector: selector => selector === "#newsletter-data-date" ? dates.input : null,
        replaceChildren(...children) { this.children = children; },
        addEventListener(name, handler) { this.handlers[name] = handler; },
    };
    function result(text) {
        return {
            textContent: text, attrs: {},
            querySelector: () => null,
            querySelectorAll: () => [],
            setAttribute(name, value) { this.attrs[name] = value; },
            removeAttribute(name) { delete this.attrs[name]; },
            replaceWith(replacement) { current = replacement; },
        };
    }
    let current = result("Original draft");
    const form = {
        action: "/newsletter/", handlers: {}, attrs: {},
        querySelector: selector => selector === "[data-newsletter-issue-options]" ? issue : null,
        requestSubmit() { submissions.push({issue: issue.value}); },
        addEventListener(name, handler) { this.handlers[name] = handler; },
        setAttribute(name, value) { this.attrs[name] = value; },
        removeAttribute(name) { delete this.attrs[name]; },
    };
    const document = {
        querySelector: selector => ({
            "[data-newsletter-issue-form]": form,
            "[data-newsletter-date-controls]": dates,
            "[data-newsletter-load-status]": status,
            "[data-newsletter-result]": current,
        })[selector] || null,
        querySelectorAll(selector) {
            if (selector === ".language-switcher a[lang]") return [language];
            return [];
        },
    };
    class ResponseParser {
        parseFromString(text) {
            const values = JSON.parse(text);
            return {
                querySelector(selector) {
                    if (selector === "[data-newsletter-result]") return values.missing ? null : result(values.text);
                    if (selector === "[data-newsletter-issue-options]") return selection(values.issue, values.choices, values.archived);
                    if (selector === "[data-newsletter-date-controls]") return values.missingDates ? null : {children: [dateInput(values.issue, values.date)]};
                    return null;
                },
                querySelectorAll(selector) {
                    return selector === ".language-switcher a[lang]" && values.language
                        ? [languageLink(values.language)] : [];
                },
            };
        }
    }
    vm.runInNewContext(script, {
        document, URL, URLSearchParams, AbortController, AbortSignal,
        addEventListener() {},
        DOMParser: ResponseParser,
        FormData: class { *[Symbol.iterator]() { yield ["issue", issue.value]; yield ["lang", "zh-hant"]; } },
        location: {href: "https://example.test/newsletter/?issue=2027-01&date=2026-12-31", origin: "https://example.test"},
        history: {replaceState(_state, _title, url) { addresses.push(String(url)); }},
        fetch: fetchAvailable ? (url, options) => new Promise((resolve, reject) => requests.push({url, options, resolve, reject})) : undefined,
    });
    function respond(index, values, {ok = true, type = "text/html; charset=utf-8", url = ""} = {}) {
        requests[index].resolve({
            ok, url,
            headers: new Headers(type ? {"Content-Type": type} : {}),
            text: async () => JSON.stringify(values),
        });
    }
    function change() { return form.handlers.change({target: {name: "issue"}}); }
    return {issue, dates, status, requests, submissions, addresses, form, document, language, change, respond, result: () => current};
}

test("issue selection reads the new issue and replaces its draft without submission", async () => {
    const view = issueFixture();
    view.issue.value = "2026-10";
    const loaded = view.change();
    assert.equal(view.requests.length, 1);
    assert.equal(view.requests[0].url.pathname, "/newsletter/");
    assert.equal(view.requests[0].url.searchParams.get("issue"), "2026-10");
    assert.equal(view.requests[0].url.searchParams.get("lang"), "zh-hant");
    assert.equal(view.requests[0].url.searchParams.has("date"), false);
    assert.equal(view.requests[0].options.redirect, "error");
    assert.equal(view.result().attrs["aria-busy"], "true");
    assert.equal(view.form.attrs["data-quality-page-loading"], "");
    view.respond(0, {
        issue: "2026-10", text: "Previous issue draft", language: "?issue=2026-10&lang=zh-hant",
    }, {type: "Text/HTML; Charset=UTF-8"});
    await loaded;
    assert.equal(view.result().textContent, "Previous issue draft");
    assert.equal(view.result().attrs["aria-busy"], undefined);
    assert.equal(view.form.attrs["data-quality-page-loading"], undefined);
    assert.equal(view.issue.value, "2026-10");
    assert.equal(view.language.href, "?issue=2026-10&lang=zh-hant");
    assert.equal(view.status.hidden, true);
    assert.equal(view.addresses.length, 1);
});

test("failed or mismatched issue loads retain the displayed draft and explain recovery", async () => {
    const failures = [
        ["network"],
        ["http", {ok: false}],
        ["wrong-type", {type: "application/json"}],
        ["missing-type", {type: null}],
        ["wrong-origin", {url: "https://other.test/newsletter/"}],
        ["wrong-route", {url: "https://example.test/reports/"}],
        ["wrong-issue"],
        ["missing-result"],
        ["missing-dates"],
    ];
    for (const [failure, response] of failures) {
        const view = issueFixture();
        const choices = [...view.issue.options];
        view.issue.value = "2026-10";
        const loaded = view.change();
        if (failure === "network") view.requests[0].reject(new Error("Offline"));
        else view.respond(0, {
            issue: failure === "wrong-issue" ? "2027-04" : "2026-10",
            text: "Wrong draft", missing: failure === "missing-result", missingDates: failure === "missing-dates",
        }, response);
        await loaded;
        assert.equal(view.result().textContent, "Original draft", failure);
        assert.equal(view.issue.value, "2027-01", failure);
        assert.deepEqual(view.issue.options, choices, failure);
        assert.equal(view.result().attrs["aria-busy"], undefined, failure);
        assert.equal(view.status.textContent, "Unable to load this issue", failure);
        assert.equal(view.status.hidden, false, failure);
        assert.equal(view.addresses.length, 0, failure);
    }
});

test("successful issue loads refresh radios and restore focus to the selected issue", async () => {
    const view = issueFixture();
    const control = view.issue;
    const change = view.form.handlers.change;
    view.issue.value = "2027-04";
    view.issue.options[2].focus();
    const loaded = view.change();
    view.respond(0, {
        issue: "2027-04", text: "Upcoming draft",
        choices: [
            {value: "2027-04", textContent: "2027-04 (Scheduled)"},
            {value: "2026-10", textContent: "2026-10 (Unpublished)"},
        ],
    });
    await loaded;
    assert.equal(view.issue, control);
    assert.equal(view.form.handlers.change, change);
    assert.equal(view.document.activeElement, view.issue.options[0]);
    assert.deepEqual(view.issue.options.map(option => option.value), ["2027-04", "2026-10"]);
    assert.equal(view.issue.options[0].textContent, "2027-04 (Scheduled)");
    assert.equal(view.issue.value, "2027-04");
    assert.equal(view.result().textContent, "Upcoming draft");
});

test("an issue archived during loading remains readable but cannot be resubmitted", async () => {
    const view = issueFixture();
    view.issue.value = "2026-10";
    const loaded = view.change();
    view.respond(0, {
        issue: "2026-10", text: "Archived draft", archived: true,
        choices: [{value: "2027-01"}],
    });
    await loaded;
    assert.equal(view.issue.value, "2026-10");
    assert.equal(view.issue.archive.dataset.newsletterArchivedIssue, "2026-10");
    assert.equal(view.issue.options.some(option => option.checked), false);
    assert.equal(view.result().textContent, "Archived draft");
    assert.equal(view.status.hidden, true);
    assert.equal(view.addresses.length, 1);
    let prevented = false;
    view.form.handlers.submit({preventDefault() { prevented = true; }});
    await view.change();
    assert.equal(prevented, true);
    assert.equal(view.requests.length, 1, "an archive without a checked radio cannot produce a request");
    view.issue.value = "2027-01";
    const next = view.change();
    assert.equal(view.requests.length, 2, "available issues remain selectable from an archive");
    view.respond(1, {issue: "2027-01", text: "Upcoming draft"});
    await next;
    assert.equal(view.result().textContent, "Upcoming draft");
});

test("late issue responses cannot replace a more recent selection", async () => {
    const view = issueFixture();
    view.issue.value = "2026-10";
    const first = view.change();
    view.issue.value = "2027-04";
    const latest = view.change();
    assert.equal(view.requests[0].options.signal.aborted, true);
    assert.equal(view.requests[1].options.signal.aborted, false);
    view.respond(1, {issue: "2027-04", text: "Latest requested draft", choices: [{value: "2027-04"}]});
    await latest;
    view.respond(0, {issue: "2026-10", text: "Obsolete draft"});
    await first;
    assert.equal(view.result().textContent, "Latest requested draft");
    assert.equal(view.issue.value, "2027-04");
    assert.deepEqual(view.issue.options.map(option => option.value), ["2027-04"]);
    assert.equal(view.addresses.length, 1);
    assert.equal(view.status.hidden, true);
});

test("late failed requests cannot reset a successful current issue", async () => {
    const view = issueFixture();
    view.issue.value = "2026-10";
    const first = view.change();
    view.issue.value = "2027-04";
    const latest = view.change();
    view.respond(1, {issue: "2027-04", text: "Latest requested draft"});
    await latest;
    view.requests[0].reject(new Error("Late abort"));
    await first;
    assert.equal(view.result().textContent, "Latest requested draft");
    assert.equal(view.issue.value, "2027-04");
    assert.equal(view.status.hidden, true);
});

test("date selection submits the native form initially and after an issue replacement", async () => {
    const view = issueFixture();
    const originalDate = view.dates.input;
    const changeDate = view.dates.handlers.change;
    originalDate.value = "";
    changeDate({target: originalDate});
    assert.deepEqual(view.submissions, [], "clearing the date must not navigate");
    originalDate.value = "2026-12-30";
    changeDate({target: originalDate});
    assert.deepEqual(view.submissions, [{issue: "2027-01", date: "2026-12-30"}]);
    view.issue.value = "2026-10";
    const loaded = view.change();
    originalDate.focus();
    view.respond(0, {issue: "2026-10", text: "Previous issue draft", date: "2026-09-28"});
    await loaded;
    const date = view.dates.input;
    assert.notEqual(date, originalDate);
    assert.equal(view.document.activeElement, date);
    assert.equal(date.value, "2026-09-28");
    date.value = "2026-09-30";
    changeDate({target: date});
    assert.deepEqual(view.submissions.at(-1), {issue: "2026-10", date: "2026-09-30"});
});

test("issue changes submit natively when in-place loading is unavailable", () => {
    const view = issueFixture({fetchAvailable: false});
    view.issue.value = "2026-10";
    view.change();
    assert.deepEqual(view.submissions, [{issue: "2026-10"}]);
    assert.deepEqual(view.requests, []);
});

/* Exercise the real userscript with local storage and native editor controls. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { gzipSync } = require("node:zlib");

const source = fs.readFileSync(path.join(__dirname, "../../src/webservice/public_html/consistency-repair.user.js"), "utf8");
const checks = "https://aranami.toolforge.org/checks/";
const wiki = "https://zh.wikipedia.org/w/index.php";
const id = "e9".repeat(32);
const selector = "aranami-action-id";
const uuid = "12345678-1234-4000-8000-000000000001";
const ticket = Date.now() + "-" + uuid;
const key = "repair:" + ticket;
const editorURL = (title = "Talk:Game") => wiki + "?" + new URLSearchParams({
    title, [selector]: id, useskin: "monobook", safemode: "1", action: "edit", section: "0",
});
const handoffURL = (title = "Talk:Game") => editorURL(title) + "#aranami-repair=" + ticket;
const original = "{{WikiProject Video games|class=GA}}\n<!-- keep -->\n{{Article history|currentstatus=GA}}\n";
const fixed = original.replace("|currentstatus=GA", "|currentstatus=GA|maindateGA=2026-11-02");
const payload = (changes = {}) => ({schema: 2, action: {
    id, type: "edit_section", section: 0, title: "Talk:Game", revision_id: 201, talk_page_id: 2,
    timestamp: "2026-11-02T14:00:00+00:00", original_text: original,
    text: fixed, edit_summary: "Update recorded homepage appearances. [[toolforge:aranami|🌊]]", ...changes,
}});

async function openFromChecks({url = editorURL(), packet = payload(), trusted = true, fail = false} = {}) {
    const expired = "repair:1000000000000-" + uuid;
    const store = new Map([[expired, {}]]);
    const calls = {prevented: false, tabs: []};
    const feedback = {textContent: "", dataset: {consistencyOpenFailure: "Repair could not be opened."}};
    const button = {dataset: {
        consistencyOpen: url,
        consistencyPacket: gzipSync(JSON.stringify(packet)).toString("base64"),
    }, nextElementSibling: feedback};
    let click;
    vm.runInNewContext(source, {
        location: {href: checks},
        URL, TextEncoder, Uint8Array, Blob, Response, DecompressionStream, atob,
        crypto: {randomUUID: () => uuid},
        document: {addEventListener: (_type, listener) => {click = listener;}},
        GM: {
            setValue: async (storageKey, value) => {store.set(storageKey, value);},
            listValues: async () => [...store.keys()],
            deleteValue: async storageKey => {store.delete(storageKey);},
        },
        GM_openInTab(target, options) {
            if (fail) throw new Error("Tab unavailable");
            const opened = new URL(target);
            const stored = store.get("repair:" + opened.hash.split("=")[1]);
            assert.deepEqual(JSON.parse(JSON.stringify(stored)), packet);
            calls.tabs.push({target, active: options.active});
            return {};
        },
    });
    click({isTrusted: trusted, target: {closest: () => button}, preventDefault() {calls.prevented = true;}});
    const deadline = Date.now() + 1000;
    while (button.disabled && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 5));
    await new Promise(resolve => setImmediate(resolve));
    assert.ok(!button.disabled, "the repair control becomes available again");
    assert.equal(store.has(expired), false);
    return {calls, feedback, store};
}

async function run(options = {}) {
    const calls = {reads: [], deletes: [], diff: 0, preview: 0, save: 0, changes: [], notices: []};
    const location = {href: options.url ?? handoffURL()};
    const fields = {wpSection: {value: "0"}, editRevId: {value: "201"}, wpEdittime: {value: "20261102140000"}};
    const form = {action: wiki + "?title=Talk%3AGame&action=submit&" + selector + "=" + id,
        elements: {namedItem: name => fields[name]}, prepend: notice => calls.notices.push(notice)};
    const control = value => ({form, value, dispatchEvent: event => calls.changes.push(event.type)});
    const controls = {
        editform: form, wpTextbox1: control(options.initialText ?? original), wpSummary: control(options.initialSummary ?? "/* */ "),
        wpDiff: {form, disabled: false, click: () => {calls.diff++;}},
        wpPreview: {form, click: () => {calls.preview++;}},
        wpSave: {form, click: () => {calls.save++;}},
    };
    Object.assign(fields, options.fields);
    if (options.formAction) form.action = options.formAction;
    if (options.wrongForm) controls.wpTextbox1.form = {};
    if (options.disabledDiff || options.delayed) controls.wpDiff.disabled = true;
    const config = {wgNamespaceNumber: 1, wgPageName: "Talk:Game", wgCurRevisionId: 201, wgArticleId: 2, wgUserLanguage: "en", ...options.config};
    const jquery = textbox => ({textSelection: (action, value) => {
        if (action === "getContents") return textbox.value;
        if (action === "setContents") textbox.value = value;
    }});
    jquery.fn = {textSelection() {}};
    const mw = {config: {get: name => config[name]}};
    const store = options.store ?? new Map([[key, options.packet !== undefined ? options.packet : payload()]]);
    const context = {
        URL, TextEncoder, Event, location, window: {},
        navigator: {language: options.navigatorLanguage ?? "en"},
        document: {
            documentElement: {dataset: {}, lang: options.documentLanguage ?? "en"},
            body: {prepend: notice => calls.notices.push(notice)},
            getElementById: name => options.missingEditor ? null : controls[name],
            createElement: () => ({setAttribute() {}, textContent: ""}),
        },
        history: {state: null, replaceState: (_state, _title, url) => {calls.replaced = url;}},
        unsafeWindow: {mw: options.delayed ? undefined : mw, ...(options.textSelection ? {jQuery: jquery} : {})},
        GM: {
            getValue: async storageKey => {
                calls.reads.push(storageKey);
                options.beforeRead?.(controls);
                if (options.readFailure) throw new Error("Read unavailable");
                return store.get(storageKey);
            },
            deleteValue: async storageKey => {
                calls.deletes.push(storageKey);
                store.delete(storageKey);
            },
        },
        setTimeout: async callback => {
            await Promise.resolve();
            if (options.delayed) {
                if (context.unsafeWindow.mw) controls.wpDiff.disabled = false;
                context.unsafeWindow.mw = mw;
            }
            callback();
        },
    };
    vm.runInNewContext(source, context);
    for (let turn = 0; turn < 5; turn++) await new Promise(resolve => setImmediate(resolve));
    return {calls, controls};
}

test("the clicked proposal opens a new MonoBook tab with a locally stored, single-use repair", async () => {
    const {calls: opened, store} = await openFromChecks();
    assert.equal(opened.prevented, true);
    assert.equal(opened.tabs.length, 1);
    assert.equal(opened.tabs[0].active, true);
    const {target} = opened.tabs[0];
    const url = new URL(target);
    assert.equal(url.origin, "https://zh.wikipedia.org");
    assert.equal(url.searchParams.get("useskin"), "monobook");
    assert.match(url.hash, /^#aranami-repair=/);
    assert.equal(url.href.includes("Article history"), false);
    const {calls, controls} = await run({url: target, store, textSelection: true});
    assert.equal(calls.reads.length, 1);
    assert.deepEqual(calls.deletes, calls.reads);
    assert.equal(store.size, 0);
    assert.equal(controls.wpTextbox1.value, fixed);
    assert.equal(controls.wpSummary.value, payload().action.edit_summary);
    assert.deepEqual(calls.changes, ["input", "change", "input", "change"]);
    assert.equal(calls.preview + calls.save, 0);
    assert.equal(calls.diff, 1);
    assert.equal(new URL(calls.replaced).searchParams.has(selector), false);
    assert.equal(new URL(calls.replaced).hash, "");
    const submit = new URL(controls.editform.action);
    assert.equal(submit.searchParams.has(selector), false);
    assert.equal(submit.searchParams.get("useskin"), "monobook");
    assert.equal(submit.searchParams.get("safemode"), "1");
    const repeated = await run({url: target, store});
    assert.equal(repeated.calls.diff, 0);
    assert.match(repeated.calls.notices.at(-1).textContent, /select Repair again/);
});

test("an invalid or untrusted launch does not transfer a proposal", async () => {
    for (const options of [
        {trusted: false}, {fail: true}, {url: editorURL("Talk:Other")},
        {url: editorURL().replace("monobook", "timeless")},
        {url: editorURL().replace("zh.wikipedia.org", "example.com")},
        {packet: payload({type: "move"})},
    ]) {
        const {calls, store, feedback} = await openFromChecks(options);
        assert.equal(store.size, 0);
        assert.equal(calls.tabs.length, 0);
        assert.equal(Boolean(feedback.textContent), options.trusted !== false);
    }
});

test("unrelated or unticketed editor pages do not read a stored action", async () => {
    for (const url of [
        wiki, editorURL(), handoffURL().replace("section=0", "section=1"),
        handoffURL().replace("action=edit", "action=move"),
        handoffURL().replace("safemode=1", "safemode=0"),
        handoffURL().replace("monobook", "timeless"),
        handoffURL().replace(id, id.toUpperCase()),
        handoffURL().replace("#", "&title=Talk:Other#"),
        handoffURL().replace(ticket, "1000000000000-" + uuid),
        handoffURL().replace(ticket, "invalid"),
    ]) {
        const {calls} = await run({url});
        assert.equal(calls.reads.length + calls.diff + calls.save, 0);
    }
});

test("unusable editors, stale revisions, and modified drafts are preserved", async () => {
    for (const options of [
        {config: {wgNamespaceNumber: 0}}, {missingEditor: true}, {wrongForm: true},
        {disabledDiff: true}, {fields: {wpSection: {value: "1"}}},
        {fields: {editRevId: {value: "202"}}},
        {fields: {wpEdittime: {value: "20261102150000"}}},
        {config: {wgCurRevisionId: 202}}, {config: {wgArticleId: 3}},
        {config: {wgPageName: "Talk:Other"}}, {initialText: original + "draft"},
        {initialText: original + " "}, {initialText: original + "\n\n"},
        {initialSummary: "My unfinished edit"}, {url: handoffURL("Talk:Other")},
        {formAction: wiki + "?title=Talk:Other&action=submit"},
        {beforeRead: controls => {controls.wpSummary.value = "draft";}},
        {beforeRead: controls => {controls.wpTextbox1.value += "draft";}},
    ]) {
        const {calls, controls} = await run(options);
        assert.equal(calls.changes.length + calls.diff + calls.preview + calls.save, 0);
        assert.notEqual(controls.wpTextbox1.value, fixed);
    }
});

test("native section trimming, CRLF and one final newline match the checked source", async () => {
    const saved = original + " \t\n\n";
    for (const initialText of [saved.replaceAll("\n", "\r\n"), original.trimEnd(),
        original.trimEnd() + "\n", saved, saved + "\n"]) {
        const {calls, controls} = await run({initialText, packet: payload({original_text: saved})});
        assert.equal(calls.diff, 1);
        assert.equal(controls.wpTextbox1.value, fixed);
    }
    for (const initialText of [" " + original.trimEnd(), original.trimEnd() + " ",
        original.trimEnd().replace("<!-- keep -->", "<!-- changed -->")]) {
        const {calls, controls} = await run({initialText, packet: payload({original_text: saved})});
        assert.equal(calls.diff, 0);
        assert.equal(controls.wpTextbox1.value, initialText);
    }
});

test("invalid or missing local packets show a notice and never fill or submit", async () => {
    for (const packet of [null, {}, {...payload(), schema: 1}, ...[
        {id: "f".repeat(64)}, {type: "move"}, {section: 1}, {revision_id: "201"}, {talk_page_id: 0},
        {title: "Talk:Other"}, {timestamp: "bad"}, {text: null}, {text: ""}, {text: original},
        {original_text: "wrong"}, {edit_summary: ""}, {edit_summary: "遊".repeat(100)},
        {text: "x".repeat(131073)},
    ].map(changes => payload(changes))]) {
        const {calls, controls} = await run({packet});
        assert.equal(calls.changes.length + calls.diff + calls.preview + calls.save, 0);
        assert.equal(controls.wpTextbox1.value, original);
        assert.ok(calls.notices.at(-1).textContent);
    }
    const {calls} = await run({readFailure: true, config: {wgUserLanguage: undefined}, documentLanguage: "", navigatorLanguage: "zh-TW"});
    assert.equal(calls.diff, 0);
    assert.match(calls.notices.at(-1).textContent, /無法讀取修復內容/);
});

test("a delayed source editor still opens the diff using the same local packet", async () => {
    const {calls, controls} = await run({delayed: true});
    assert.deepEqual(calls.reads, [key]);
    assert.equal(controls.wpTextbox1.value, fixed);
    assert.equal(calls.diff, 1);
});

test("the script starts early and has no remote lookup or save action", () => {
    assert.match(source, /^\/\/ @run-at[ \t]+document-start$/m);
    assert.match(source, /wpDiff/);
    assert.doesNotMatch(source, /wpPreview|wpSave|@connect|GM_xmlhttpRequest|\bfetch\s*\(/);
});

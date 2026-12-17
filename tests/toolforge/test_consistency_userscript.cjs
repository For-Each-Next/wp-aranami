/* Exercise the real userscript with local storage and native editor controls. */
"use strict";

const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { gzipSync } = require("node:zlib");

const source = fs.readFileSync(path.join(__dirname, "../../src/webservice/public_html/aranami-helper.user.js"), "utf8");
const checks = "https://aranami.toolforge.org/checks/";
const newsletter = "https://aranami.toolforge.org/newsletter/?issue=2027-01&date=2026-12-12";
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
    text: fixed, edit_summary: "Update recorded homepage appearances. [[toolforge:aranami|🌀]]", ...changes,
}});

async function openFromTool({
    url = editorURL(), packet = payload(), expected = packet, trusted = true, fail = false, choices = {},
    sourceURL = checks, clickOptions = {},
} = {}) {
    const expired = "repair:1000000000000-" + uuid;
    const store = new Map([[expired, {}]]);
    const calls = {prevented: false, tabs: []};
    const feedback = {textContent: "", dataset: {
        consistencyOpenFailure: "Repair could not be opened.",
        newsletterOpenFailure: "Draft could not be opened.",
    }};
    const encoded = gzipSync(JSON.stringify(packet)).toString("base64");
    const button = {dataset: {
        consistencyOpen: url,
        consistencyPacket: encoded,
        newsletterOpen: url,
        newsletterPacket: encoded,
    }, nextElementSibling: feedback, closest: selector => selector === "[data-project-list-repair]" ? {
        querySelector: field => ({value: choices[field], reportValidity: () => Boolean(choices[field])}),
    } : null};
    let click;
    vm.runInNewContext(source, {
        location: {href: sourceURL},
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
            assert.deepEqual(JSON.parse(JSON.stringify(stored)), expected);
            calls.tabs.push({target, active: options.active});
            return {};
        },
    });
    click({isTrusted: trusted, button: 0, target: {closest: () => button},
        preventDefault() {calls.prevented = true;}, ...clickOptions});
    const deadline = Date.now() + 1000;
    while (calls.prevented && !calls.tabs.length && !feedback.textContent && Date.now() < deadline) {
        await new Promise(resolve => setTimeout(resolve, 5));
    }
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
        wpDiff: {form, name: "wpDiff", type: "submit", disabled: false,
            hasAttribute: name => name === "formaction" && Boolean(options.diffTarget), click: () => {calls.diff++;}},
        wpPreview: {form, click: () => {calls.preview++;}},
        wpSave: {form, click: () => {calls.save++;}},
    };
    controls.wpTextbox1.tagName = "TEXTAREA";
    controls.wpTextbox1.defaultValue = options.defaultText ?? controls.wpTextbox1.value;
    controls.wpSummary.defaultValue = options.defaultSummary ?? controls.wpSummary.value;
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
        crypto: {subtle: {digest: async (algorithm, bytes) => {
            assert.equal(algorithm, "SHA-256");
            options.duringHash?.(controls, fields, config);
            return createHash("sha256").update(bytes).digest();
        }}},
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
    const {calls: opened, store} = await openFromTool();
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
        const {calls, store, feedback} = await openFromTool(options);
        assert.equal(store.size, 0);
        assert.equal(calls.tabs.length, 0);
        assert.equal(Boolean(feedback.textContent), options.trusted !== false);
    }
});

const draftTitle = "WikiProject:電子遊戲/簡訊/2027-01/特優內容";
const draftText = "\n{{模板|內容}}\n<!-- draft -->\n\n";
const draftSummary = "[[toolforge:aranami/newsletter/|2026年12月12日资料]] [[toolforge:aranami|🌀]]";
const draftPacket = {schema: 2, action: {
    id, type: "edit_newsletter", title: draftTitle, text: draftText, edit_summary: draftSummary,
}};
const draftEditor = (title = draftTitle) => wiki + "?" + new URLSearchParams({
    title, [selector]: id, useskin: "monobook", safemode: "1", action: "edit",
});
const draftSubmit = (title = draftTitle) => wiki + "?" + new URLSearchParams({title, action: "submit"});

function runDraft({fields, config, ...options} = {}) {
    return run({
        url: draftEditor() + "#aranami-repair=" + ticket,
        packet: draftPacket,
        formAction: draftSubmit(),
        initialSummary: "",
        fields: {wpSection: {value: ""}, ...fields},
        config: {wgNamespaceNumber: 102, wgPageName: draftTitle, wgContentModel: "wikitext",
            wgAction: "edit", ...config},
        ...options,
    });
}

test("newsletter Edit page opens the native diff with the exact prepared draft", async () => {
    const {calls: opened, store} = await openFromTool({
        sourceURL: newsletter, url: draftEditor(), packet: draftPacket,
    });
    assert.equal(opened.prevented, true);
    assert.equal(opened.tabs.length, 1);
    const [{target, active}] = opened.tabs;
    assert.equal(active, true);
    assert.equal(new URL(target).searchParams.get("title"), draftTitle);
    assert.equal(new URL(target).searchParams.has("section"), false);
    const {calls, controls} = await runDraft({url: target, store, textSelection: true});
    assert.equal(store.size, 0);
    assert.equal(calls.diff, 1);
    assert.equal(calls.preview + calls.save, 0);
    assert.equal(controls.wpTextbox1.value, draftText);
    assert.equal(controls.wpSummary.value, draftSummary);
    assert.equal((await runDraft({url: target, store})).calls.diff, 0);
});

test("newsletter launches respect a normal link gesture and their appointed page", async () => {
    for (const options of [
        {sourceURL: newsletter, trusted: false},
        {sourceURL: newsletter, clickOptions: {ctrlKey: true}},
        {sourceURL: newsletter, clickOptions: {button: 1}},
        {sourceURL: newsletter, url: draftEditor(draftTitle.replace("2027-01", "2027-04"))},
        {sourceURL: newsletter, url: draftEditor("WikiProject:電子遊戲/簡訊/2027-01/其他")},
        {sourceURL: newsletter, url: draftEditor().replace("safemode=1", "safemode=0")},
        {sourceURL: checks},
        {sourceURL: newsletter, packet: {schema: 2, action: {...draftPacket.action,
            edit_summary: draftSummary.replace("🌀", "🌊")}}},
    ]) {
        const {calls, store} = await openFromTool({url: draftEditor(), packet: draftPacket, ...options});
        assert.equal(calls.tabs.length, 0);
        assert.equal(store.size, 0);
        if (options.trusted === false || options.clickOptions) assert.equal(calls.prevented, false);
    }
});

test("newsletter diffs accept empty creation forms and preserve changed or mismatched editors", async () => {
    const fresh = await runDraft({
        config: {wgCurRevisionId: 0, wgArticleId: 0},
        fields: {editRevId: {value: "0"}, wpEdittime: {value: ""}},
        initialText: "",
    });
    assert.equal(fresh.calls.diff, 1);
    assert.equal(fresh.controls.wpTextbox1.value, draftText);
    for (const options of [
        {config: {wgPageName: draftTitle.replace("2027-01", "2027-04")}},
        {config: {wgCurRevisionId: 202}}, {config: {wgContentModel: "json"}},
        {config: {wgAction: "submit"}}, {config: {wgNamespaceNumber: 1}},
        {fields: {wpTextbox2: {value: ""}}}, {fields: {mode: {value: "conflict"}}},
        {formAction: draftSubmit() + "&mode=conflict"}, {diffTarget: true},
        {formAction: draftSubmit(draftTitle.replace("特優內容", "宣告"))},
        {initialText: "My unsaved draft", defaultText: original},
        {initialSummary: "My summary", defaultSummary: ""},
        {beforeRead: controls => {controls.wpTextbox1.value += "draft";}},
    ]) {
        const {calls, controls} = await runDraft(options);
        assert.equal(calls.changes.length + calls.diff + calls.preview + calls.save, 0);
        assert.notEqual(controls.wpTextbox1.value, draftText);
        assert.notEqual(controls.wpSummary.value, draftSummary);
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

const fixture = name => fs.readFileSync(path.join(__dirname, "../fixtures/consistency", name + ".wikitext"), "utf8");
const project = "WikiProject:电子游戏/";
const listURL = title => editorURL(title).replace("&section=0", "");
const listPacket = (text, changes = {}) => ({schema: 2, action: {
    id, type: "edit_project_list", operation: "add", title: project + "甲级内容", grade: "A",
    revision_id: 201, page_id: 2, timestamp: "2026-11-02T14:00:00+00:00",
    article: "Game", listed_title: null, date: "2026-05-10", sections: [],
    sha256: createHash("sha256").update(text.replaceAll("\r\n", "\n")).digest("hex"),
    edit_summary: "添加 [[:Game]]。[[toolforge:aranami|🌀]]", ...changes,
}});

function listEditor(text, changes, options = {}) {
    const packet = listPacket(text, changes);
    const {title} = packet.action;
    return run({
        packet, initialText: text, url: listURL(title) + "#aranami-repair=" + ticket,
        formAction: wiki + "?" + new URLSearchParams({title, action: "submit"}),
        ...options,
        config: {wgNamespaceNumber: 102, wgPageName: title, ...options.config},
        fields: {wpSection: undefined, ...options.fields},
    });
}

test("a list ticket carries the editor's date and subsection into one full-page diff", async () => {
    const text = fixture("ga-94409217");
    const plan = {title: project + "优良条目", grade: "GA", sections: ["2020年代", "其他"]};
    const url = listURL(plan.title);
    const packet = listPacket(text, {...plan, date: null});
    const expected = listPacket(text, {...plan, subsection: "2020年代"});
    const choices = {"[data-project-list-date]": "2026-05-10", "[data-project-list-section]": "2020年代"};
    const {calls: opened, store} = await openFromTool({packet, expected, choices, url});
    assert.equal(opened.tabs.length, 1);
    const {target} = opened.tabs[0];
    assert.equal(new URL(target).searchParams.has("section"), false);
    const {calls, controls} = await listEditor(text, plan, {
        url: target, store, textSelection: true, initialText: text.replaceAll("\n", "\r\n"),
    });
    assert.equal(calls.diff, 1);
    assert.equal(calls.preview + calls.save + store.size, 0);
    const next = "# {{icon|GA}} [[:模擬美景攝影]]";
    assert.equal(controls.wpTextbox1.value, text.replace(next, "# {{icon|GA}} [[:Game]]<small>（2026-05-10）</small>\n" + next));
    assert.equal(controls.wpSummary.value, expected.action.edit_summary);
    assert.equal(new URL(controls.editform.action).searchParams.has("section"), false);
    for (const invalid of [{}, {...choices, "[data-project-list-date]": "2026-02-29"},
        {...choices, "[data-project-list-section]": "撤销内容"}]) {
        const result = await openFromTool({url, packet, choices: invalid});
        assert.equal(result.store.size + result.calls.tabs.length, 0);
        assert.ok(result.feedback.textContent);
    }
});

test("redirect and removal preserve other entries, variant labels and dates", async () => {
    const fa = fixture("fa-92059899");
    const old = "BanG Dream! 少女樂團派對";
    const redirected = await listEditor(fa, {
        title: project + "典范内容", grade: "FA", operation: "redirect", listed_title: old, date: "2025-05-13",
        edit_summary: "修復重定向 [[:" + old + "]] → [[:Game]]。[[toolforge:aranami|🌀]]",
    });
    assert.equal(redirected.calls.diff, 1);
    assert.equal(redirected.controls.wpTextbox1.value, fa.replace("[[:" + old + "|", "[[:Game|"));
    assert.match(redirected.controls.wpSummary.value, /修復重定向/);
    const bp = fixture("bpca-91951615");
    const removed = await listEditor(bp, {
        title: project + "乙上级条目", grade: "Bplus", operation: "remove",
        article: "哥倫比婭", listed_title: "哥倫比婭", date: "2026-03-13",
        edit_summary: "移除 [[:哥倫比婭]]。[[toolforge:aranami|🌀]]",
    });
    assert.equal(removed.calls.diff, 1);
    assert.equal(removed.controls.wpTextbox1.value, bp.replace("# {{class/icon|bplus}} [[:哥倫比婭]]<small>（2026-03-13）</small>\n", ""));
    assert.match(removed.controls.wpSummary.value, /移除/);
    assert.equal(redirected.calls.save + removed.calls.save, 0);
});

test("an empty grade marker is replaced on addition and restored on last removal", async () => {
    const text = fixture("acc-91872763");
    for (const grade of ["A", "AL"]) {
        const prefix = "# {{class/icon|" + grade.toLowerCase() + "}} ";
        const filled = text.replace(prefix + "（無）", prefix + "[[:Game]]<small>（2026-05-10）</small>");
        const added = await listEditor(text, {grade}, {fields: {wpSection: {value: ""}}});
        assert.equal(added.controls.wpTextbox1.value, filled);
        const removed = await listEditor(filled, {grade, operation: "remove", listed_title: "Game"});
        assert.equal(removed.controls.wpTextbox1.value, text);
        assert.equal(added.calls.diff + removed.calls.diff, 2);
    }
});

test("only an untouched native textarea can account for one extra trailing LF on a list", async () => {
    const text = fixture("acc-91872763");
    const filled = text.replace("（無）", "[[:Game]]<small>（2026-05-10）</small>");
    for (const ending of ["", "\n"]) {
        const {calls, controls} = await listEditor(text + ending, {}, {initialText: text + ending + "\n"});
        assert.equal(calls.diff, 1);
        assert.equal(controls.wpTextbox1.value, filled + ending);
    }
    for (const options of [
        {initialText: text + "\n", defaultText: text}, {initialText: text + "\n\n"},
        {initialText: text + " \n"}, {initialText: "\n" + text},
    ]) {
        const {calls, controls} = await listEditor(text, {}, options);
        assert.equal(calls.changes.length + calls.diff + calls.save, 0);
        assert.equal(controls.wpTextbox1.value, options.initialText);
    }
});

test("full-page edits require the exact checked list and unchanged native fields through hashing", async () => {
    const text = fixture("acc-91872763");
    for (const options of [
        {url: handoffURL(project + "甲级内容")}, {config: {wgNamespaceNumber: 1}},
        {config: {wgArticleId: null}}, {config: {wgCurRevisionId: 202}},
        {config: {wgPageName: project + "典范内容"}}, {fields: {wpSection: {value: "0"}}},
        {fields: {editRevId: {value: "202"}}}, {fields: {wpEdittime: {value: "20261102140001"}}},
        {initialText: text + " "}, {initialSummary: "draft"},
        {duringHash: controls => {controls.wpTextbox1.value = "draft";}},
        {duringHash: controls => {controls.wpSummary.value = "draft";}},
        {duringHash: (_controls, fields) => {fields.editRevId.value = "202";}},
    ]) {
        const {calls, controls} = await listEditor(text, {}, options);
        assert.equal(calls.changes.length + calls.diff + calls.preview + calls.save, 0);
        assert.ok([text, text + " ", "draft"].includes(controls.wpTextbox1.value));
        assert.ok(["/* */ ", "draft"].includes(controls.wpSummary.value));
    }
});

test("an invalid, ambiguous or out-of-scope row cannot be proposed", async () => {
    const row = "# {{class/icon|a}} [[:Old]]<small>（2026-05-10）</small>";
    const current = "== 当前甲级条目 ==\n";
    const remove = {operation: "remove", listed_title: "Old"};
    for (const [text, changes] of [
        [current + row, {article: "Old"}], [current + row, {article: "Game]]\n# [[Injected"}],
        [current + row, {grade: "FA"}], [current + row, {title: project + "其他"}],
        [current + row, {sha256: "0".repeat(64)}], [current + row, {...remove, date: "2026-05-11"}],
        [current + row + "\n" + row, remove],
        [current + row + "\n" + current + row, remove],
        [current + "{{div col|colwidth=22em}}\n" + row, remove],
        [current + "<!--\n" + row + "\n-->", remove],
        [current + "=== Games ===\n" + row + "\n=== Games ===\n" + row, {sections: ["Games"], subsection: "Games"}],
        [current + row + "\n== 参评甲级内容 ==\n" + row.replace("Old", "Candidate"), {...remove, listed_title: "Candidate"}],
        [current + row + "\n== 撤销内容 ==\n" + row.replace("Old", "Former"), {...remove, listed_title: "Former"}],
    ]) {
        const {calls, controls} = await listEditor(text, changes);
        assert.equal(calls.changes.length + calls.diff + calls.preview + calls.save, 0);
        assert.equal(controls.wpTextbox1.value, text);
    }
});

test("the script starts early and has no remote lookup or save action", () => {
    assert.match(source, /^\/\/ @run-at[ \t]+document-start$/m);
    assert.match(source, /wpDiff/);
    assert.doesNotMatch(source, /wpPreview|wpSave|@connect|GM_xmlhttpRequest|\bfetch\s*\(/);
});

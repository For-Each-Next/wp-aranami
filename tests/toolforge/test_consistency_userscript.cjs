/* Exercise the authored userscript against native source-editor controls. */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../../src/webservice/public_html/consistency-repair.user.js"), "utf8");
const id = "e9".repeat(32);
const endpoint = "https://zh.wikipedia.org/w/index.php";
const selector = "aranami-action-id";
const api = "https://aranami.toolforge.org/api/consistency-repair?" + selector + "=" + id;
const landingURL = (title = "Talk:Game", digest = id) => endpoint + "?" + new URLSearchParams({
  title, [selector]: digest, useskin: "timeless", safemode: "1",
});
const editURL = (title = "Talk:Game") => landingURL(title) + "&action=edit&section=0";
const original = "{{WikiProject Video games|class=GA}}\n<!-- keep -->\n{{Article history|currentstatus=GA}}\n";
const fixed = original.replace("|currentstatus=GA", "|currentstatus=GA|maindateGA=2026-11-02");
const payload = (changes = {}) => ({schema: 2, action: {
  id, type: "edit_section", section: 0, title: "Talk:Game", revision_id: 201, talk_page_id: 2,
  timestamp: "2026-11-02T14:00:00+00:00", original_text: original,
  text: fixed, edit_summary: "Update recorded homepage appearances. [[toolforge:aranami|🌊]]", ...changes,
}});

async function run(options = {}) {
  const calls = {requests: [], diff: 0, preview: 0, save: 0, changes: [], notices: []};
  const location = {href: options.url || editURL(), replace: url => {calls.destination = url;}};
  const fields = {wpSection: {value: "0"}, editRevId: {value: "201"}, wpEdittime: {value: "20261102140000"}};
  const form = {action: endpoint + "?title=Talk%3AGame&action=submit&" + selector + "=" + id,
    elements: {namedItem: name => fields[name]}, prepend: notice => calls.notices.push(notice)};
  const control = value => ({form, value, dispatchEvent: event => calls.changes.push(event.type)});
  const controls = {
    editform: form, wpTextbox1: control(options.initialText ?? original), wpSummary: control(options.initialSummary ?? "/* */ "),
    wpDiff: {form, disabled: false, click: () => {calls.diff++;}},
    wpPreview: {form, click: () => {calls.preview++;}},
    wpSave: {form, click: () => {calls.save++;}},
  };
  Object.assign(fields, options.fields || {});
  if (options.formAction) form.action = options.formAction;
  if (options.wrongForm) controls.wpTextbox1.form = {};
  if (options.disabledDiff) controls.wpDiff.disabled = true;
  const config = {wgNamespaceNumber: 1, wgPageName: "Talk:Game", wgCurRevisionId: 201, wgArticleId: 2, wgUserLanguage: "en", ...options.config};
  let effectiveText = controls.wpTextbox1.value;
  const jquery = textbox => ({textSelection: (action, value) => {
    if (action === "getContents") return effectiveText;
    if (action === "setContents") {effectiveText = value; textbox.value = value;}
  }});
  jquery.fn = {textSelection() {}};
  const body = {prepend: notice => calls.notices.push(notice)};
  const listeners = new Set();
  const document = {
    documentElement: options.early ? null : {dataset: {}, lang: "en"},
    body: options.early ? null : body,
    getElementById: name => options.missingEditor || !document.body ? null : controls[name],
    createElement: () => ({setAttribute() {}, textContent: ""}),
    addEventListener: (type, listener) => {if (type === "DOMContentLoaded") listeners.add(listener);},
  };
  const mw = {config: {get: key => config[key]}, loader: {using: async () => {
    if (options.loaderFailure) throw new Error("Module unavailable");
  }}};
  if (options.delayed) controls.wpDiff.disabled = true;
  const context = {
    URL, TextEncoder, Event, location, document, window: {},
    navigator: {language: options.navigatorLanguage ?? "en"},
    history: {state: null, replaceState: (_state, _title, url) => {calls.replaced = url;}},
    unsafeWindow: {mw: options.delayed ? undefined : mw, ...(options.textSelection ? {jQuery: jquery} : {})},
    GM_xmlhttpRequest(request) {
      calls.requests.push(request);
      calls.requestBeforeBody = !document.body;
      const respond = () => {
        options.beforeResponse?.({controls, fields, config});
        if (options.requestFailure) request[options.requestFailure]();
        else request.onload({status: options.status ?? 200, response: options.payload ?? payload()});
      };
      if (options.beforeResponse) setImmediate(respond);
      else respond();
    },
    setTimeout: callback => setImmediate(() => {
      if (options.delayed) {
        if (context.unsafeWindow.mw) controls.wpDiff.disabled = false;
        context.unsafeWindow.mw = mw;
      }
      callback();
    }),
  };
  vm.runInNewContext(source, context);
  if (options.early) {
    document.documentElement = {dataset: {}, lang: "en"};
    document.body = body;
    for (const listener of listeners) listener();
  }
  for (let turn = 0; turn < 5; turn++) await new Promise(resolve => setImmediate(resolve));
  return {calls, controls, fields, config};
}

test("only explicit isolated links with one digest can request the saved action", async () => {
  for (const url of [endpoint, editURL().replace("section=0", "section=1"),
    editURL().replace("action=edit", "action=move"), editURL() + "&oldid=201",
    landingURL() + "&" + selector + "=" + id, landingURL() + "&foo=1",
    landingURL().replace("useskin=timeless", "useskin=vector"),
    landingURL().replace("safemode=1", "safemode=0"),
    endpoint + "?title=Talk%3AGame&action=edit&section=0&aranami-check-job=201",
    ...["", "201", id.toUpperCase(), id.slice(1), id + "e"].map(value => landingURL("Talk:Game", value))]) {
    const {calls} = await run({url});
    assert.equal(calls.requests.length, 0);
    assert.equal(calls.destination, undefined);
    assert.equal(calls.diff + calls.preview + calls.save, 0);
  }
});

test("unusable native editors cannot be changed after the early lookup", async () => {
  for (const options of [{config: {wgNamespaceNumber: 0}}, {missingEditor: true}, {wrongForm: true},
    {disabledDiff: true}, {fields: {wpSection: {value: "1"}}}]) {
    const {calls} = await run(options);
    assert.equal(calls.requests.length, 1);
    assert.equal(calls.preview, 0);
    assert.equal(calls.diff + calls.save, 0);
  }
});

test("ready repair fills complete code and summary, and opens only the native diff", async () => {
  for (const options of [{}, {textSelection: true}, {loaderFailure: true}]) {
    const {calls, controls, fields} = await run(options);
    assert.equal(calls.requests.length, 1);
    assert.equal(calls.requests[0].url, api);
    assert.equal(calls.requests[0].method, "GET");
    assert.equal(calls.requests[0].anonymous, true);
    assert.equal(controls.wpTextbox1.value, fixed);
    assert.equal(controls.wpSummary.value, payload().action.edit_summary);
    assert.equal(fields.wpSection.value, "0");
    assert.equal(fields.editRevId.value, "201");
    assert.deepEqual(calls.changes, ["input", "change", "input", "change"]);
    assert.equal(calls.preview, 0);
    assert.equal(calls.diff, 1);
    assert.equal(calls.save, 0);
    assert.equal(new URL(calls.replaced).searchParams.has(selector), false);
    const submit = new URL(controls.editform.action);
    assert.equal(submit.searchParams.has(selector), false);
    assert.equal(submit.searchParams.get("useskin"), "timeless");
    assert.equal(submit.searchParams.get("safemode"), "1");
  }
});

test("saved source guards reject stale heads, wrong destinations and modified drafts", async () => {
  for (const options of [
    {fields: {editRevId: {value: "202"}}},
    {fields: {wpEdittime: {value: "20261102150000"}}},
    {config: {wgCurRevisionId: 202}}, {config: {wgArticleId: 3}},
    {config: {wgPageName: "Talk:Other"}}, {initialText: original + "draft"},
    {initialText: original + " "}, {initialText: original + "\n\n"},
    {initialSummary: "My unfinished edit"},
    {beforeResponse: ({controls}) => {controls.wpTextbox1.value += "draft";}},
    {beforeResponse: ({controls}) => {controls.wpSummary.value = "draft";}},
  ]) {
    const {calls, controls} = await run(options);
    assert.equal(calls.changes.length, 0);
    assert.equal(calls.preview, 0);
    assert.equal(calls.diff + calls.save, 0);
    assert.notEqual(controls.wpTextbox1.value, fixed);
  }
});

test("CRLF, native section trimming and one appended newline are source equivalents", async () => {
  for (const initialText of [original.replaceAll("\n", "\r\n"), original + "\n", original.trimEnd()]) {
    const {calls, controls} = await run({initialText});
    assert.equal(calls.diff, 1);
    assert.equal(controls.wpTextbox1.value, fixed);
  }
});

test("native section extraction removes saved boundary whitespace without accepting altered drafts", async () => {
  const saved = original + " \t\n\n";
  for (const initialText of [original.trimEnd(), original.trimEnd() + "\n", saved, saved + "\n"]) {
    const {calls, controls} = await run({initialText, payload: payload({original_text: saved})});
    assert.equal(calls.diff, 1);
    assert.equal(controls.wpTextbox1.value, fixed);
    assert.equal(calls.save, 0);
  }
  for (const initialText of [" " + original.trimEnd(), original.trimEnd() + " ", original.trimEnd().replace("<!-- keep -->", "<!-- changed -->")]) {
    const {calls, controls} = await run({initialText, payload: payload({original_text: saved})});
    assert.equal(calls.changes.length + calls.diff + calls.save, 0);
    assert.equal(controls.wpTextbox1.value, initialText);
  }
});

test("invalid saved API responses and transport failures cannot fill or submit", async () => {
  const invalid = [null, {}, {...payload(), schema: 1}, ...[
    {id: "f".repeat(64)}, {type: "move"}, {section: 1}, {revision_id: 202}, {revision_id: "201"}, {talk_page_id: 0}, {title: "Talk:Other"},
    {timestamp: "bad"}, {text: null}, {text: ""}, {text: original}, {original_text: "wrong"}, {edit_summary: ""},
    {edit_summary: "遊".repeat(77) + ". [[toolforge:aranami|🌊]]"}, {text: "x".repeat(131073)},
  ].map(changes => payload(changes))];
  for (const value of invalid) {
    const {calls, controls} = await run({payload: value || {schema: 1}});
    assert.equal(calls.changes.length, 0);
    assert.equal(calls.preview, 0);
    assert.equal(calls.diff + calls.save, 0);
    assert.equal(controls.wpTextbox1.value, original);
  }
  for (const options of [{status: 404}, {requestFailure: "onerror"}, {requestFailure: "ontimeout"}, {requestFailure: "onabort"}]) {
    const {calls} = await run(options);
    assert.equal(calls.changes.length + calls.preview + calls.diff + calls.save, 0);
  }
});

test("the source has no automatic page-preview or save control", () => {
  assert.match(source, /^\/\/ @run-at[ \t]+document-start$/m);
  assert.equal(source.includes("wpDiff"), true);
  assert.equal(source.includes("wpPreview"), false);
  assert.equal(source.includes("wpSave"), false);
});

test("a retired repair shows the revision warning without opening a form", async () => {
  const {calls} = await run({url: landingURL(), status: 410});
  assert.equal(calls.destination, undefined);
  assert.equal(calls.diff + calls.preview + calls.save, 0);
  assert.equal(calls.notices.at(-1).textContent,
    "Aranami: the talk page has changed. This correction needs a fresh check.");
});

test("a retired direct repair keeps the source and uses the browser's Chinese variant", async () => {
  const {calls, controls} = await run({early: true, status: 410,
    config: {wgUserLanguage: undefined}, navigatorLanguage: "zh-TW"});
  assert.equal(calls.requests.length, 1);
  assert.equal(calls.diff + calls.preview + calls.save, 0);
  assert.equal(controls.wpTextbox1.value, original);
  assert.match(calls.notices.at(-1).textContent, /需要重新檢查/);
});

test("a source editor that becomes ready without a DOM insertion still opens the diff", async () => {
  const {calls, controls} = await run({delayed: true});
  assert.equal(calls.requests.length, 1);
  assert.equal(calls.diff, 1);
  assert.equal(controls.wpTextbox1.value, fixed);
});

test("the action is fetched at document start before opening the native form", async () => {
  for (const title of ["Talk:Game", "Talk:海岛大亨系列", "讨论:海岛大亨系列", "討論:海岛大亨系列"]) {
    const canonical = title.replace(/^[^:]+:/, "Talk:");
    const selection = payload({title: canonical});
    const landing = await run({url: landingURL(title), early: true, payload: selection});
    assert.equal(landing.calls.requestBeforeBody, true);
    assert.equal(landing.calls.requests.length, 1);
    assert.equal(landing.calls.destination, editURL(canonical));
    assert.equal(landing.calls.diff + landing.calls.save, 0);
    const {calls, controls} = await run({
      url: landing.calls.destination,
      config: {wgPageName: canonical},
      formAction: endpoint + "?title=" + encodeURIComponent(title) + "&action=submit",
      payload: selection,
    });
    assert.equal(calls.requests.length, 1);
    assert.equal(calls.requests[0].url, api);
    assert.equal(controls.wpTextbox1.value, fixed);
    assert.equal(calls.diff, 1);
    assert.equal(calls.preview + calls.save, 0);
  }
});

test("URL titles cannot redirect a saved correction to a different page", async () => {
  for (const options of [
    {url: landingURL("Talk:Other"), early: true},
    {url: landingURL(), payload: payload({type: "move"})},
    {url: landingURL(), payload: payload({id: "a".repeat(64)})},
    {url: landingURL(), status: 404},
    {url: landingURL() + "&title=Talk:Other"},
    {url: editURL("Talk:Other")},
    {formAction: endpoint + "?title=Talk:Other&action=submit"},
  ]) {
    const {calls, controls} = await run(options);
    assert.equal(calls.destination, undefined);
    assert.equal(controls.wpTextbox1.value, original);
    assert.equal(calls.changes.length + calls.diff + calls.preview + calls.save, 0);
  }
});

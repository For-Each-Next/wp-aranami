// ==UserScript==
// @name              Aranami consistency corrections
// @namespace         https://aranami.toolforge.org/
// @version           2026.1203.10
// @description       Look up an Aranami action and open the native wiki diff.
// @match             https://zh.wikipedia.org/w/index.php*
// @connect           aranami.toolforge.org
// @grant             GM_xmlhttpRequest
// @grant             unsafeWindow
// @run-at            document-start
// @noframes
// @downloadURL       https://aranami.toolforge.org/consistency-repair.user.js
// @updateURL         https://aranami.toolforge.org/consistency-repair.user.js
// @license           CC0-1.0
// ==/UserScript==

(() => {
    "use strict";

    const pageURL = new URL(location.href);
    const params = pageURL.searchParams;
    const parameter = "aranami-action-id";
    const actionID = params.get(parameter);
    const title = params.get("title");
    const native = params.has("action");
    const keys = ["title", parameter, "useskin", "safemode"];
    if (native) keys.push("action", "section");
    if (pageURL.origin !== "https://zh.wikipedia.org" || pageURL.pathname !== "/w/index.php" ||
            !title || !actionID || !/^[0-9a-f]{64}$/.test(actionID) ||
            params.size !== keys.length || keys.some(key => params.getAll(key).length !== 1) ||
            params.get("useskin") !== "timeless" || params.get("safemode") !== "1" ||
            (native && (params.get("action") !== "edit" || params.get("section") !== "0"))) {
        return;
    }
    const marker = document.documentElement?.dataset;
    if (marker?.aranamiRepair === actionID) return;
    if (marker) marker.aranamiRepair = actionID;

    const page = typeof unsafeWindow === "undefined" ? window : unsafeWindow;
    const mediaWiki = () => page.mw?.config ? page.mw : window.mw;
    const config = key => mediaWiki()?.config?.get(key);
    const normalizeTitle = value => typeof value === "string" ? value.replaceAll("_", " ").normalize("NFC").replace(/^(?:talk|讨论|討論):/i, "Talk:") : "";
    const positiveID = value => Number.isSafeInteger(value) && value > 0;
    const language = String(config("wgUserLanguage") || document.documentElement?.lang || globalThis.navigator?.language || "en").toLowerCase();
    const traditional = /^(zh-(hant|tw|hk|mo))/.test(language);
    const chinese = language.startsWith("zh");
    const messages = chinese ? (traditional ? {
        loading: "Aranami：正在載入修正…",
        unavailable: "Aranami：這項修正已不可用。請回到維護資訊檢查頁重新選擇。",
        editor: "Aranami：請使用原始碼編輯器開啟討論頁第 0 節。",
        stale: "Aranami：討論頁已更新，這項修正需要重新檢查。",
        changed: "Aranami：編輯內容或摘要已變更，未填入修正。",
        opening: "Aranami：已填入修正，正在開啟差異。",
    } : {
        loading: "Aranami：正在载入修正…",
        unavailable: "Aranami：这项修正已不可用。请回到维护信息检查页重新选择。",
        editor: "Aranami：请使用源代码编辑器打开讨论页第 0 节。",
        stale: "Aranami：讨论页已更新，这项修正需要重新检查。",
        changed: "Aranami：编辑内容或摘要已变更，未填入修正。",
        opening: "Aranami：已填入修正，正在打开差异。",
    }) : {
        loading: "Aranami: loading the correction…",
        unavailable: "Aranami: this correction is unavailable. Choose it again from the maintenance checks.",
        editor: "Aranami: open talk-page section 0 in the source editor.",
        stale: "Aranami: the talk page has changed. This correction needs a fresh check.",
        changed: "Aranami: the text or summary changed; the correction was not filled.",
        opening: "Aranami: correction filled; opening the diff.",
    };

    let notice, status;
    /** Show a plain-text status only on an explicitly selected repair. */
    function show(message) {
        status = message;
        if (!document.body) {
            document.addEventListener("DOMContentLoaded", showStatus, {once: true});
            return;
        }
        showStatus();
    }

    function showStatus() {
        if (!notice) {
            notice = document.createElement("p");
            notice.id = "aranami-action-status";
            notice.setAttribute("role", "status");
            (document.getElementById("editform") || document.getElementById("mw-content-text") || document.body).prepend(notice);
        }
        notice.textContent = status;
    }

    /** Select native section-zero controls and their unchanged base guard. */
    function editor() {
        const form = document.getElementById("editform");
        const textbox = document.getElementById("wpTextbox1");
        const summary = document.getElementById("wpSummary");
        const diff = document.getElementById("wpDiff");
        if (!form || !textbox || !summary || !diff || diff.disabled ||
                textbox.form !== form || summary.form !== form || diff.form !== form) return null;
        const field = name => form.elements.namedItem(name)?.value;
        const formURL = new URL(form.action, pageURL);
        if (field("wpSection") !== "0" || !/^\d+$/.test(field("editRevId") || "") ||
                !/^\d{14}$/.test(field("wpEdittime") || "") ||
                formURL.origin !== pageURL.origin || formURL.pathname !== "/w/index.php" ||
                formURL.searchParams.getAll("action").join() !== "submit" ||
                formURL.searchParams.getAll("title").length !== 1) return null;
        return {form, textbox, summary, diff, field, formURL};
    }

    /** Wait for MediaWiki configuration and an enabled source editor. */
    async function waitForEditor() {
        // Configuration and the Diff button can become ready without new DOM nodes.
        for (let attempt = 0; attempt <= 120; attempt++) {
            const namespace = config("wgNamespaceNumber");
            if (namespace != null && namespace !== 1) break;
            const controls = namespace === 1 ? editor() : null;
            if (controls) return controls;
            if (attempt < 120) await new Promise(resolve => setTimeout(resolve, 100));
        }
        throw new Error("editor");
    }

    /** Fetch only the fixed Aranami endpoint and validate its bounded record. */
    function fetchAction() {
        return new Promise((resolve, reject) => {
            GM_xmlhttpRequest({
                method: "GET",
                url: "https://aranami.toolforge.org/api/consistency-repair?" + parameter + "=" + actionID,
                anonymous: true,
                timeout: 15000,
                responseType: "json",
                onload(response) {
                    if (response.status === 410) {
                        reject(new Error("stale"));
                        return;
                    }
                    try {
                        if (response.status !== 200) throw new Error("unavailable");
                        const result = response.response || JSON.parse(response.responseText);
                        const action = result?.action;
                        const bytes = new TextEncoder();
                        if (result?.schema !== 2 || action?.id !== actionID ||
                                action.type !== "edit_section" || action.section !== 0 ||
                                !positiveID(action.revision_id) || !positiveID(action.talk_page_id) ||
                                !/^Talk:.+$/u.test(normalizeTitle(action.title)) || action.title.length > 512 ||
                                typeof action.text !== "string" || typeof action.original_text !== "string" ||
                                !action.text.trim() || action.text === action.original_text ||
                                typeof action.edit_summary !== "string" || !action.edit_summary.trim() ||
                                bytes.encode(action.text).length > 131072 ||
                                bytes.encode(action.original_text).length > 131072 ||
                                bytes.encode(action.edit_summary).length > 255 ||
                                typeof action.timestamp !== "string" ||
                                !/^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})$/.test(action.timestamp) ||
                                !Number.isFinite(Date.parse(action.timestamp))) {
                            throw new Error("unavailable");
                        }
                        resolve(action);
                    } catch {
                        reject(new Error("unavailable"));
                    }
                },
                onerror: () => reject(new Error("unavailable")),
                ontimeout: () => reject(new Error("unavailable")),
                onabort: () => reject(new Error("unavailable")),
            });
        });
    }

    /** Match MediaWiki's section extraction without trimming a user's draft. */
    function sameSource(actual, original) {
        const text = actual.replaceAll("\r\n", "\n");
        const saved = original.replaceAll("\r\n", "\n");
        // Parser::getSection applies PHP rtrim to the extracted section.
        // The native textarea can additionally append one final newline.
        const section = saved.replace(/[ \t\n\r\0\v]+$/, "");
        return [saved, section].some(source =>
            text === source || (source !== "" && text === source + "\n"));
    }

    /** Resolve the action first, then delegate to or fill the native editor. */
    async function run() {
        try {
            const saved = fetchAction();
            show(messages.loading);
            if (!native) {
                const action = await saved;
                if (normalizeTitle(title) !== normalizeTitle(action.title)) throw new Error("stale");
                params.set("title", action.title.replaceAll(" ", "_"));
                params.set("action", "edit");
                params.set("section", String(action.section));
                location.replace(pageURL.href);
                return;
            }
            // A native form may still be loading when this request finishes.
            saved.catch(() => {});
            const controls = await waitForEditor();
            const wiki = mediaWiki();
            if (wiki?.loader?.using) {
                try {
                    await wiki.loader.using("jquery.textSelection");
                } catch {
                    // The native textarea is also supported in safe mode.
                }
            }
            const selection = page.jQuery?.fn?.textSelection ? page.jQuery(controls.textbox) : null;
            const readText = () => selection ? selection.textSelection("getContents") : controls.textbox.value;
            const initialText = readText();
            const initialSummary = controls.summary.value;
            if (!/^\s*(?:\/\*\s*\*\/\s*)?$/.test(initialSummary)) throw new Error("changed");
            const repair = await saved;
            const sourceTime = new Date(repair.timestamp).toISOString().replace(/\D/g, "").slice(0, 14);
            if (normalizeTitle(config("wgPageName")) !== normalizeTitle(repair.title) ||
                    normalizeTitle(title) !== normalizeTitle(repair.title) ||
                    normalizeTitle(controls.formURL.searchParams.get("title")) !== normalizeTitle(repair.title) ||
                    Number(controls.field("editRevId")) !== repair.revision_id ||
                    controls.field("wpEdittime") !== sourceTime ||
                    (config("wgCurRevisionId") != null && config("wgCurRevisionId") !== repair.revision_id) ||
                    (config("wgArticleId") != null && config("wgArticleId") !== repair.talk_page_id) ||
                    !sameSource(initialText, repair.original_text)) throw new Error("stale");
            const current = editor();
            if (!current || current.form !== controls.form || current.textbox !== controls.textbox ||
                    current.summary !== controls.summary || current.diff !== controls.diff ||
                    current.formURL.href !== controls.formURL.href || readText() !== initialText ||
                    controls.summary.value !== initialSummary) throw new Error("changed");

            if (selection) selection.textSelection("setContents", repair.text);
            else controls.textbox.value = repair.text;
            controls.textbox.dispatchEvent(new Event("input", {bubbles: true}));
            controls.textbox.dispatchEvent(new Event("change", {bubbles: true}));
            controls.summary.value = repair.edit_summary;
            controls.summary.dispatchEvent(new Event("input", {bubbles: true}));
            controls.summary.dispatchEvent(new Event("change", {bubbles: true}));
            // Clear the explicit handoff before the native diff request.
            params.delete(parameter);
            history.replaceState(history.state, "", pageURL.href);
            const formURL = controls.formURL;
            formURL.searchParams.delete(parameter);
            formURL.searchParams.set("useskin", "timeless");
            formURL.searchParams.set("safemode", "1");
            controls.form.action = formURL.href;
            show(messages.opening);
            controls.diff.click();
        } catch (error) {
            show(messages[error.message] || messages.unavailable);
        }
    }
    void run();
})();

// ==UserScript==
// @name              Aranami consistency corrections
// @namespace         https://aranami.toolforge.org/
// @version           2026.1213.14
// @description       Open the native wiki diff using a repair prepared on Aranami.
// @match             https://aranami.toolforge.org/checks/*
// @match             https://zh.wikipedia.org/w/index.php*
// @grant             GM.setValue
// @grant             GM.getValue
// @grant             GM.deleteValue
// @grant             GM.listValues
// @grant             GM_openInTab
// @grant             unsafeWindow
// @run-at            document-start
// @noframes
// @downloadURL       https://aranami.toolforge.org/consistency-repair.user.js
// @updateURL         https://aranami.toolforge.org/consistency-repair.user.js
// @license           CC0-1.0
// ==/UserScript==

(() => {
    "use strict";

    const wikiOrigin = "https://zh.wikipedia.org";
    const checksOrigin = "https://aranami.toolforge.org";
    const skin = "monobook";
    const actionParameter = "aranami-action-id";
    const ticketPrefix = "repair:";
    const ticketPattern = /^([0-9]{13})-[0-9a-f-]{36}$/u;
    const ticketLifetime = 10 * 60 * 1000;
    const repairSelector = "button[data-consistency-open][data-consistency-packet]";
    const pageURL = new URL(location.href);
    const normalizeTitle = value => typeof value === "string"
        ? value.replaceAll("_", " ").normalize("NFC").replace(/^(?:talk|讨论|討論):/i, "Talk:")
        : "";
    const positiveID = value => Number.isSafeInteger(value) && value > 0;

    /** Accept only the explicit Chinese Wikipedia section-zero editor URL. */
    function editorActionID(target) {
        const params = target.searchParams;
        const id = params.get(actionParameter);
        const keys = ["title", actionParameter, "useskin", "safemode", "action", "section"];
        if (target.origin !== wikiOrigin || target.pathname !== "/w/index.php" ||
                !/^Talk:.+$/u.test(normalizeTitle(params.get("title"))) ||
                !/^[0-9a-f]{64}$/.test(id) ||
                params.size !== keys.length || keys.some(key => params.getAll(key).length !== 1) ||
                params.get("useskin") !== skin || params.get("safemode") !== "1" ||
                params.get("action") !== "edit" || params.get("section") !== "0") return null;
        return id;
    }

    /** Check the complete saved action at either end of the browser handoff. */
    function checkedAction(result, target) {
        const action = result?.action;
        const id = editorActionID(target);
        const bytes = new TextEncoder();
        if (!id || result?.schema !== 2 || action?.id !== id ||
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
                !Number.isFinite(Date.parse(action.timestamp))) throw new Error("unavailable");
        if (normalizeTitle(target.searchParams.get("title")) !== normalizeTitle(action.title)) {
            throw new Error("stale");
        }
        return action;
    }

    function liveTicket(ticket) {
        const issued = Number(ticketPattern.exec(ticket)?.[1]);
        const age = Date.now() - issued;
        return age >= 0 && age < ticketLifetime;
    }

    async function discardExpiredTickets() {
        const keys = await GM.listValues();
        await Promise.all(keys.filter(key =>
            key.startsWith(ticketPrefix) && !liveTicket(key.slice(ticketPrefix.length))
        ).map(key => GM.deleteValue(key)));
    }

    /** Send the selected page's packet to a new tab through userscript storage. */
    async function openRepair(button, active = true) {
        const feedback = button.nextElementSibling;
        feedback.textContent = "";
        button.disabled = true;
        let key;
        try {
            const target = new URL(button.dataset.consistencyOpen);
            if (!editorActionID(target) || target.hash) throw new Error("unavailable");
            const compressed = Uint8Array.from(atob(button.dataset.consistencyPacket), char => char.charCodeAt(0));
            const source = new Blob([compressed]).stream().pipeThrough(new DecompressionStream("gzip"));
            const packet = JSON.parse(await new Response(source).text());
            checkedAction(packet, target);

            const ticket = Date.now() + "-" + crypto.randomUUID();
            key = ticketPrefix + ticket;
            target.hash = "aranami-repair=" + ticket;
            await GM.setValue(key, packet);
            const tab = GM_openInTab(target.href, {active});
            tab.onclose = () => { void GM.deleteValue(key).catch(() => {}); };
            return true;
        } catch {
            feedback.textContent = feedback.dataset.consistencyOpenFailure;
            if (key) void GM.deleteValue(key).catch(() => {});
            return false;
        } finally {
            button.disabled = false;
        }
    }

    /** Open the prepared row actions in the displayed history section. */
    async function openPageRepairs(button) {
        const rows = button.closest("[data-consistency-history]")?.querySelectorAll(
            `.consistency-table tbody ${repairSelector}:enabled`,
        );
        if (!rows?.length) return;
        const feedback = button.nextElementSibling;
        feedback.textContent = "";
        button.disabled = true;
        try {
            const opened = await Promise.all(Array.from(rows, row => openRepair(row, false)));
            if (opened.includes(false)) feedback.textContent = feedback.dataset.consistencyOpenFailure;
        } finally {
            button.disabled = false;
        }
    }

    if (pageURL.origin === checksOrigin && pageURL.pathname === "/checks/") {
        document.addEventListener("click", event => {
            if (!event.isTrusted || event.defaultPrevented) return;
            const button = event.target?.closest?.(`${repairSelector}, button[data-consistency-open-page]`);
            if (!button || button.disabled) return;
            event.preventDefault();
            if (button.dataset.consistencyOpenPage === undefined) void openRepair(button);
            else void openPageRepairs(button);
        }, {capture: true});
        void discardExpiredTickets().catch(() => {});
        return;
    }

    const actionID = editorActionID(pageURL);
    if (!actionID) return;

    /** Read and clear the ticket before preparing a native diff. */
    async function takeRepair() {
        const ticket = /^#aranami-repair=(.+)$/u.exec(pageURL.hash)?.[1];
        if (!liveTicket(ticket)) throw new Error("unavailable");
        const key = ticketPrefix + ticket;
        const packet = await GM.getValue(key);
        if (!packet) throw new Error("unavailable");
        await GM.deleteValue(key);
        return checkedAction(packet, pageURL);
    }

    const marker = document.documentElement?.dataset;
    if (marker?.aranamiRepair === actionID) return;
    if (marker) marker.aranamiRepair = actionID;

    const page = typeof unsafeWindow === "undefined" ? window : unsafeWindow;
    const mediaWiki = () => page.mw?.config ? page.mw : window.mw;
    const config = key => mediaWiki()?.config?.get(key);
    const language = String(config("wgUserLanguage") || document.documentElement?.lang || globalThis.navigator?.language || "en").toLowerCase();
    const traditional = /^(zh-(hant|tw|hk|mo))/.test(language);
    const chinese = language.startsWith("zh");
    const messages = chinese ? (traditional ? {
        unavailable: "Aranami：無法讀取修復內容。請回到維護資訊檢查頁，再按一次「修復」。",
        editor: "Aranami：請使用原始碼編輯器開啟討論頁第 0 節。",
        stale: "Aranami：討論頁已更新，這項修正需要重新檢查。",
        changed: "Aranami：編輯內容或摘要已變更，未填入修正。",
        opening: "Aranami：已填入修正，正在開啟差異。",
    } : {
        unavailable: "Aranami：无法读取修复内容。请回到维护信息检查页，再点一次「修复」。",
        editor: "Aranami：请使用源代码编辑器打开讨论页第 0 节。",
        stale: "Aranami：讨论页已更新，这项修正需要重新检查。",
        changed: "Aranami：编辑内容或摘要已变更，未填入修正。",
        opening: "Aranami：已填入修正，正在打开差异。",
    }) : {
        unavailable: "Aranami: the repair could not be loaded. Go back to the maintenance checks and select Repair again.",
        editor: "Aranami: open talk-page section 0 in the source editor.",
        stale: "Aranami: the talk page has changed. This correction needs a fresh check.",
        changed: "Aranami: the text or summary changed; the correction was not filled.",
        opening: "Aranami: correction filled; opening the diff.",
    };

    /** Show a plain-text status when the native document is ready. */
    function show(message) {
        if (!document.body) {
            document.addEventListener("DOMContentLoaded", () => show(message), {once: true});
            return;
        }
        const notice = document.createElement("p");
        notice.id = "aranami-action-status";
        notice.setAttribute("role", "status");
        notice.textContent = message;
        (document.getElementById("editform") || document.getElementById("mw-content-text") || document.body).prepend(notice);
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

    /** Match MediaWiki's section extraction without trimming a user's draft. */
    function sameSource(actual, original) {
        const text = actual.replaceAll("\r\n", "\n");
        const saved = original.replaceAll("\r\n", "\n");
        // Parser::getSection trims the section boundary. The textarea can add one newline.
        const section = saved.replace(/[ \t\n\r\0\v]+$/, "");
        return [saved, section].some(source =>
            text === source || (source !== "" && text === source + "\n"));
    }

    /** Fill only the matching editor and let MediaWiki show the pending diff. */
    async function run() {
        try {
            const repair = await takeRepair();
            const controls = await waitForEditor();
            const selection = page.jQuery?.fn?.textSelection ? page.jQuery(controls.textbox) : null;
            const original = selection ? selection.textSelection("getContents") : controls.textbox.value;
            if (!/^\s*(?:\/\*\s*\*\/\s*)?$/.test(controls.summary.value)) throw new Error("changed");
            const sourceTime = new Date(repair.timestamp).toISOString().replace(/\D/g, "").slice(0, 14);
            if (normalizeTitle(config("wgPageName")) !== normalizeTitle(repair.title) ||
                    normalizeTitle(controls.formURL.searchParams.get("title")) !== normalizeTitle(repair.title) ||
                    Number(controls.field("editRevId")) !== repair.revision_id ||
                    controls.field("wpEdittime") !== sourceTime ||
                    (config("wgCurRevisionId") != null && config("wgCurRevisionId") !== repair.revision_id) ||
                    (config("wgArticleId") != null && config("wgArticleId") !== repair.talk_page_id) ||
                    !sameSource(original, repair.original_text)) throw new Error("stale");

            if (selection) selection.textSelection("setContents", repair.text);
            else controls.textbox.value = repair.text;
            controls.textbox.dispatchEvent(new Event("input", {bubbles: true}));
            controls.textbox.dispatchEvent(new Event("change", {bubbles: true}));
            controls.summary.value = repair.edit_summary;
            controls.summary.dispatchEvent(new Event("input", {bubbles: true}));
            controls.summary.dispatchEvent(new Event("change", {bubbles: true}));

            pageURL.searchParams.delete(actionParameter);
            pageURL.hash = "";
            history.replaceState(history.state, "", pageURL.href);
            const formURL = controls.formURL;
            formURL.searchParams.delete(actionParameter);
            formURL.searchParams.set("useskin", skin);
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

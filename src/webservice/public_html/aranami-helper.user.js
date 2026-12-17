// ==UserScript==
// @name              aranami-helper
// @namespace         https://aranami.toolforge.org/
// @version           2026.1217.4
// @description       Open the native wiki diff for a repair or newsletter draft prepared on Aranami.
// @match             https://aranami.toolforge.org/checks/*
// @match             https://aranami.toolforge.org/newsletter/*
// @match             https://zh.wikipedia.org/w/index.php*
// @grant             GM.setValue
// @grant             GM.getValue
// @grant             GM.deleteValue
// @grant             GM.listValues
// @grant             GM_openInTab
// @grant             unsafeWindow
// @run-at            document-start
// @noframes
// @downloadURL       https://aranami.toolforge.org/aranami-helper.user.js
// @updateURL         https://aranami.toolforge.org/aranami-helper.user.js
// @license           CC0-1.0
// ==/UserScript==

(() => {
    "use strict";

    const wikiOrigin = "https://zh.wikipedia.org";
    const toolOrigin = "https://aranami.toolforge.org";
    const skin = "monobook";
    const actionParameter = "aranami-action-id";
    const ticketPrefix = "repair:";
    const ticketPattern = /^([0-9]{13})-[0-9a-f-]{36}$/u;
    const ticketLifetime = 10 * 60 * 1000;
    const repairSelector = "button[data-consistency-open][data-consistency-packet]";
    const newsletterSelector = "a[data-newsletter-open][data-newsletter-packet]";
    const pageURL = new URL(location.href);
    const newsletterPage = pageURL.origin === toolOrigin && pageURL.pathname === "/newsletter/";
    const normalizeTitle = value => typeof value === "string"
        ? value.replaceAll("_", " ").normalize("NFC").replace(/^(?:talk|讨论|討論):/i, "Talk:")
            .replace(/^(?:wikiproject|专题|專題):/i, "WikiProject:")
        : "";
    const positiveID = value => Number.isSafeInteger(value) && value > 0;
    const projectLists = new Map([
        ["WikiProject:电子游戏/典范内容", {FA: "当前典范条目", FL: "当前特色列表"}],
        ["WikiProject:电子游戏/甲级内容", {A: "当前甲级条目", AL: "当前甲级列表"}],
        ["WikiProject:电子游戏/优良条目", {GA: "当前优良条目"}],
        ["WikiProject:电子游戏/乙上级条目", {Bplus: "当前乙上级条目"}],
    ]);
    const listAction = action => action?.type === "edit_project_list";
    const draftAction = action => action?.type === "edit_newsletter";
    const newsletterTitle = title => /^WikiProject:電子遊戲\/簡訊\/[1-9]\d{3}-(?:01|04|07|10)(?:\/(?:宣告|特優內容|專題|訪談))?$/u.test(title);
    const wikiTitle = normalizeTitle(pageURL.searchParams.get("title"));
    const wikiNewsletter = pageURL.origin === wikiOrigin && newsletterTitle(wikiTitle);

    /** Limit the helper to supported editors on Chinese Wikipedia. */
    function editorActionID(target) {
        const params = target.searchParams;
        const id = params.get(actionParameter);
        const title = normalizeTitle(params.get("title"));
        const keys = ["title", actionParameter, "useskin", "safemode", "action"];
        if (!projectLists.has(title) && !newsletterTitle(title)) {
            if (!/^Talk:.+$/u.test(title) || params.get("section") !== "0") return null;
            keys.push("section");
        }
        if (target.origin !== wikiOrigin || target.pathname !== "/w/index.php" ||
                target.username || target.password ||
                !/^[0-9a-f]{64}$/.test(id) ||
                params.size !== keys.length || keys.some(key => params.getAll(key).length !== 1) ||
                params.get("useskin") !== skin || params.get("safemode") !== "1" ||
                params.get("action") !== "edit") return null;
        return id;
    }

    function listingDate(value) {
        return typeof value === "string" && /^[1-9]\d{3}-\d{2}-\d{2}$/.test(value) &&
            Number.isFinite(Date.parse(value)) && new Date(value).toISOString().startsWith(value);
    }

    function listLabel(value) {
        return typeof value === "string" && value.trim() === value && /^[^:\s]/u.test(value) &&
            !/[\x00-\x1f\x7f\ud800-\udfff#<>\[\]{}|]/u.test(value);
    }
    const subject = value => listLabel(value) && new TextEncoder().encode(value).length <= 255;

    /** Resolve the editor's date and subsection once, before issuing a ticket. */
    function validateList(action, button) {
        const {operation, sections, listed_title: listed} = action;
        const grades = projectLists.get(action.title);
        if (!grades || typeof action.grade !== "string" || !Object.hasOwn(grades, action.grade) ||
                !positiveID(action.page_id) ||
                typeof action.sha256 !== "string" || !/^[a-f0-9]{64}$/.test(action.sha256) ||
                !subject(action.article) || !Array.isArray(sections) || sections.length > 64 ||
                new Set(sections).size !== sections.length ||
                !sections.every(label => listLabel(label) && [...label].length <= 120) ||
                action.section !== undefined) throw new Error("unavailable");
        if (operation === "add") {
            if (listed !== null) throw new Error("unavailable");
            if (button && (action.date === null || sections.length)) {
                const options = button.closest("[data-project-list-repair]");
                const value = selector => {
                    const control = options?.querySelector(selector);
                    if (!control?.reportValidity()) throw new Error("unavailable");
                    return control.value;
                };
                if (action.date === null) action.date = value("[data-project-list-date]");
                if (sections.length) action.subsection = value("[data-project-list-section]");
            }
            if (sections.length ? !sections.includes(action.subsection) : action.subsection != null)
                throw new Error("unavailable");
        } else if (!["redirect", "remove"].includes(operation) || !subject(listed) ||
                sections.length || action.subsection != null ||
                (operation === "redirect" && normalizeTitle(action.article) === normalizeTitle(listed))) {
            throw new Error("unavailable");
        }
        if (!listingDate(action.date)) throw new Error("unavailable");
    }

    /** Check the complete saved action at either end of the browser handoff. */
    function checkedAction(result, target, button) {
        const action = result?.action;
        const id = editorActionID(target);
        const bytes = new TextEncoder();
        if (!id || result?.schema !== 2 || action?.id !== id ||
                typeof action.edit_summary !== "string" || !action.edit_summary.trim() ||
                bytes.encode(action.edit_summary).length > 255) throw new Error("unavailable");
        if (normalizeTitle(target.searchParams.get("title")) !== normalizeTitle(action.title)) {
            throw new Error("stale");
        }
        if (draftAction(action)) {
            if (!newsletterTitle(normalizeTitle(action.title)) || action.section !== undefined ||
                    typeof action.text !== "string" || !action.text.trim() || /[\0\r]/u.test(action.text) ||
                    bytes.encode(action.text).length > 1024 * 1024 ||
                    !action.edit_summary.endsWith(" [[toolforge:aranami|🌀]]")) throw new Error("unavailable");
            return action;
        }
        if (!positiveID(action.revision_id) || typeof action.timestamp !== "string" ||
                !/^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-9]{2})$/.test(action.timestamp) ||
                !Number.isFinite(Date.parse(action.timestamp))) throw new Error("unavailable");
        if (listAction(action)) validateList(action, button);
        else if (action.type !== "edit_section" || action.section !== 0 ||
                !positiveID(action.talk_page_id) ||
                !/^Talk:.+$/u.test(normalizeTitle(action.title)) || action.title.length > 512 ||
                typeof action.text !== "string" || typeof action.original_text !== "string" ||
                !action.text.trim() || action.text === action.original_text ||
                bytes.encode(action.text).length > 131072 ||
                bytes.encode(action.original_text).length > 131072) throw new Error("unavailable");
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

    const launching = new WeakSet();

    /** Send the selected page's packet to a new tab through userscript storage. */
    async function openAction(control, active = true) {
        const feedback = control.nextElementSibling;
        if (!feedback || launching.has(control)) return false;
        feedback.textContent = "";
        launching.add(control);
        if (!newsletterPage) control.disabled = true;
        let key;
        try {
            const {consistencyOpen, consistencyPacket, newsletterOpen, newsletterPacket} = control.dataset;
            const target = new URL(newsletterPage ? newsletterOpen : consistencyOpen);
            if (!editorActionID(target) || target.hash) throw new Error("unavailable");
            const compressed = Uint8Array.from(atob(newsletterPage ? newsletterPacket : consistencyPacket), char => char.charCodeAt(0));
            const source = new Blob([compressed]).stream().pipeThrough(new DecompressionStream("gzip"));
            const packet = JSON.parse(await new Response(source).text());
            const action = checkedAction(packet, target, control);
            if (draftAction(action) !== newsletterPage) throw new Error("unavailable");

            const ticket = Date.now() + "-" + crypto.randomUUID();
            key = ticketPrefix + ticket;
            target.hash = "aranami-repair=" + ticket;
            await GM.setValue(key, packet);
            const tab = GM_openInTab(target.href, {active});
            tab.onclose = () => { void GM.deleteValue(key).catch(() => {}); };
            return true;
        } catch {
            feedback.textContent = newsletterPage ? feedback.dataset.newsletterOpenFailure : feedback.dataset.consistencyOpenFailure;
            if (key) void GM.deleteValue(key).catch(() => {});
            return false;
        } finally {
            launching.delete(control);
            if (!newsletterPage) control.disabled = false;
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
            const opened = await Promise.all(Array.from(rows, row => openAction(row, false)));
            if (opened.includes(false)) feedback.textContent = feedback.dataset.consistencyOpenFailure;
        } finally {
            button.disabled = false;
        }
    }

    if (newsletterPage || (pageURL.origin === toolOrigin && pageURL.pathname === "/checks/")) {
        document.addEventListener("click", event => {
            if (!event.isTrusted || event.defaultPrevented) return;
            if (newsletterPage) {
                if (event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
                const link = event.target?.closest?.(newsletterSelector);
                if (!link) return;
                event.preventDefault();
                void openAction(link);
                return;
            }
            const button = event.target?.closest?.(`${repairSelector}, button[data-consistency-open-page]`);
            if (!button || button.disabled) return;
            event.preventDefault();
            if (button.dataset.consistencyOpenPage === undefined) void openAction(button);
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
        unavailable: wikiNewsletter ? "Aranami：無法讀取簡訊草稿。請回到簡訊頁並重新選擇「編輯頁面」。" : "Aranami：無法讀取修復內容。請回到維護資訊檢查頁，再按一次「修復」。",
        editor: "Aranami：請使用原始碼編輯器開啟指定的頁面或章節。",
        stale: wikiNewsletter ? "Aranami：請從簡訊頁重新開啟目標頁面的目前版本。" : "Aranami：頁面已更新，這項修正需要重新檢查。",
        changed: wikiNewsletter ? "Aranami：已保留編輯器中的內容與摘要。" : "Aranami：編輯內容或摘要已變更，未填入修正。",
        opening: wikiNewsletter ? "Aranami：已填入簡訊草稿，正在開啟差異。" : "Aranami：已填入修正，正在開啟差異。",
    } : {
        unavailable: wikiNewsletter ? "Aranami：无法读取简讯草稿。请回到简讯页并重新选择「编辑页面」。" : "Aranami：无法读取修复内容。请回到维护信息检查页，再点一次「修复」。",
        editor: "Aranami：请使用源代码编辑器打开指定的页面或章节。",
        stale: wikiNewsletter ? "Aranami：请从简讯页重新打开目标页面的当前版本。" : "Aranami：页面已更新，这项修正需要重新检查。",
        changed: wikiNewsletter ? "Aranami：已保留编辑器中的内容与摘要。" : "Aranami：编辑内容或摘要已变更，未填入修正。",
        opening: wikiNewsletter ? "Aranami：已填入简讯草稿，正在打开差异。" : "Aranami：已填入修正，正在打开差异。",
    }) : {
        unavailable: wikiNewsletter ? "Aranami: return to the newsletter and select Edit page again to load the draft." : "Aranami: the repair could not be loaded. Go back to the maintenance checks and select Repair again.",
        editor: "Aranami: open the requested page or section in the source editor.",
        stale: wikiNewsletter ? "Aranami: reopen the current revision from the newsletter page." : "Aranami: the page has changed. This correction needs a fresh check.",
        changed: wikiNewsletter ? "Aranami: the current editor text and summary were preserved." : "Aranami: the text or summary changed; the correction was not filled.",
        opening: wikiNewsletter ? "Aranami: newsletter draft filled. Opening the diff." : "Aranami: correction filled; opening the diff.",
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

    /** Select the native editor for exactly the requested scope. */
    function editor(fullPage, newsletter = false) {
        const form = document.getElementById("editform");
        const textbox = document.getElementById("wpTextbox1");
        const summary = document.getElementById("wpSummary");
        const diff = document.getElementById("wpDiff");
        if (!form || !textbox || !summary || !diff || diff.disabled ||
                textbox.form !== form || summary.form !== form || diff.form !== form) return null;
        const field = name => form.elements.namedItem(name)?.value;
        const formURL = new URL(form.action, pageURL);
        const editTime = field("wpEdittime");
        const editRevision = field("editRevId");
        if ((field("wpSection") ?? "") !== (fullPage ? "" : "0") ||
                (fullPage && formURL.searchParams.has("section")) ||
                !/^\d+$/.test(editRevision || "") ||
                (!/^\d{14}$/.test(editTime || "") && !(newsletter && editRevision === "0" && editTime === "")) ||
                formURL.origin !== pageURL.origin || formURL.pathname !== "/w/index.php" ||
                formURL.searchParams.getAll("action").join() !== "submit" ||
                formURL.searchParams.getAll("title").length !== 1) return null;
        return {form, textbox, summary, diff, field, formURL};
    }

    /** Wait for MediaWiki configuration and an enabled source editor. */
    async function waitForEditor(fullPage, newsletter) {
        // Configuration and the Diff button can become ready without new DOM nodes.
        const expectedNamespace = fullPage ? 102 : 1;
        for (let attempt = 0; attempt <= 120; attempt++) {
            const namespace = config("wgNamespaceNumber");
            if (namespace != null && namespace !== expectedNamespace) break;
            const controls = namespace === expectedNamespace ? editor(fullPage, newsletter) : null;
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

    /** Read only literal numbered rows under the checked current-grade heading. */
    function listRows(lines, repair) {
        const heading = projectLists.get(repair.title)[repair.grade];
        const rows = [];
        const subsections = new Set();
        let found = false, current = false, columns = false, subsection = null;
        for (const [index, line] of lines.entries()) {
            const header = /^(={2,6})\s*([^=]+?)\s*\1\s*$/u.exec(line);
            if (header) {
                if (columns) throw new Error("unavailable");
                if (header[1] === "==") {
                    current = header[2] === heading;
                    if (current && found) throw new Error("unavailable");
                    found ||= current;
                    subsection = null;
                } else if (current) {
                    subsection = header[2];
                    if (subsections.has(subsection)) throw new Error("unavailable");
                    subsections.add(subsection);
                }
                continue;
            }
            if (!current || !line.trim()) continue;
            if (line.trim() === (columns ? "{{div col end}}" : "{{div col|colwidth=22em}}")) {
                columns = !columns;
                continue;
            }
            const icon = /^\s*#\s+\{\{\s*(?:class\/)?icon\s*\|\s*(\w+)\s*\}\}\s*/iu.exec(line);
            if (!icon || icon[1].toLowerCase() !== repair.grade.toLowerCase()) throw new Error("unavailable");
            const row = {index, subsection, icon: icon[0]};
            const entry = line.slice(row.icon.length);
            if (entry.trim() !== "（無）") {
                const match = /^(\[\[\s*:?\s*)([^\[\]|]+?)(\s*(?:\|[^\[\]<>|]+)?\]\]\s*<small>\s*（(\d{4}-\d{2}-\d{2})）\s*<\/small>\s*)$/iu.exec(entry);
                if (!match || !subject(match[2]) || !listingDate(match[4]) ||
                        /\{\{|\}\}/u.test(entry)) throw new Error("unavailable");
                Object.assign(row, {before: match[1], title: match[2], after: match[3], date: match[4]});
            }
            rows.push(row);
        }
        if (columns || !rows.length || (subsections.size && rows.some(row => !row.subsection || !row.title)) ||
                (rows.length > 1 && rows.some(row => !row.title))) throw new Error("unavailable");
        return rows;
    }

    /** Change a single list row in the verified full-page editor. */
    function amendList(source, repair) {
        const lines = source.split("\n");
        const rows = listRows(lines, repair);
        const {operation, article, date} = repair;
        if (operation !== "remove" && rows.some(row => normalizeTitle(row.title) === normalizeTitle(article)))
            throw new Error("unavailable");
        if (operation === "add") {
            const selected = rows.filter(row => row.subsection === (repair.subsection ?? null));
            if (!selected.length) throw new Error("unavailable");
            const row = selected[0];
            const entry = row.icon + "[[:" + article + "]]<small>（" + date + "）</small>";
            if (row.title) {
                const index = selected.find(item => item.date < date)?.index ?? selected.at(-1).index + 1;
                lines.splice(index, 0, entry);
            } else lines[row.index] = entry;
        } else {
            const matches = rows.filter(row => row.title === repair.listed_title);
            if (matches.length !== 1 || matches[0].date !== date) throw new Error("unavailable");
            const [row] = matches;
            if (operation === "redirect") lines[row.index] = row.icon + row.before + article + row.after;
            else if (rows.length === 1) lines[row.index] = row.icon + "（無）";
            else lines.splice(row.index, 1);
        }
        return lines.join("\n");
    }

    async function sha256(bytes) {
        const digest = await crypto.subtle.digest("SHA-256", bytes);
        return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
    }

    /** Verify all saved bytes, accounting for one LF from a pristine native textarea. */
    async function checkedListText(original, repair, textbox) {
        const source = original.replaceAll("\r\n", "\n");
        const bytes = new TextEncoder().encode(source);
        const limit = 1024 * 1024;
        if (bytes.length > limit + 1) throw new Error("unavailable");
        if (bytes.length <= limit && await sha256(bytes) === repair.sha256) return amendList(source, repair);
        if (source.endsWith("\n") && textbox.defaultValue === original && textbox.value === original &&
                await sha256(bytes.subarray(0, -1)) === repair.sha256) return amendList(source.slice(0, -1), repair);
        throw new Error("stale");
    }

    function matchingTitle(controls, action) {
        const title = normalizeTitle(action.title);
        return normalizeTitle(config("wgPageName")) === title &&
            normalizeTitle(controls.formURL.searchParams.get("title")) === title;
    }

    /** The draft's comparison base comes from the untouched native editor. */
    function checkedDraftText(controls, draft, original) {
        const {form, formURL, textbox, summary, diff, field} = controls;
        if (textbox.tagName !== "TEXTAREA" || textbox.disabled || textbox.readOnly ||
                diff.name !== "wpDiff" || diff.type !== "submit" || diff.hasAttribute("formaction") ||
                config("wgContentModel") !== "wikitext" || config("wgAction") !== "edit") throw new Error("editor");
        if (form.elements.namedItem("wpTextbox2") || field("mode") === "conflict" || formURL.searchParams.has("mode") ||
                original !== textbox.defaultValue || textbox.value !== textbox.defaultValue ||
                summary.value !== "" || summary.defaultValue !== "") throw new Error("changed");
        const current = config("wgCurRevisionId");
        const article = config("wgArticleId");
        if (!matchingTitle(controls, draft) || Number(field("editRevId")) !== current ||
                (current === 0 ? article !== 0 || Boolean(original.trim()) : !positiveID(current) || !positiveID(article))) {
            throw new Error("stale");
        }
        return draft.text;
    }

    /** Fill only the matching editor and let MediaWiki show the pending diff. */
    async function run() {
        try {
            const repair = await takeRepair();
            const newsletter = draftAction(repair);
            const list = listAction(repair);
            if (newsletter && document.readyState === "loading") {
                await new Promise(resolve => document.addEventListener("DOMContentLoaded", resolve, {once: true}));
            }
            const controls = await waitForEditor(newsletter || list, newsletter);
            const selection = page.jQuery?.fn?.textSelection ? page.jQuery(controls.textbox) : null;
            const contents = () => selection ? selection.textSelection("getContents") : controls.textbox.value;
            const original = contents();
            let replacement;
            if (newsletter) replacement = checkedDraftText(controls, repair, original);
            else {
                const summary = controls.summary.value;
                if (!/^\s*(?:\/\*\s*\*\/\s*)?$/.test(summary)) throw new Error("changed");
                replacement = list ? await checkedListText(original, repair, controls.textbox) : repair.text;
                if (list) {
                    const current = editor(true);
                    if (!current || current.formURL.href !== controls.formURL.href ||
                            ["form", "textbox", "summary", "diff"].some(key => current[key] !== controls[key]) ||
                            contents() !== original || controls.summary.value !== summary) throw new Error("changed");
                    if (config("wgNamespaceNumber") !== 102 || config("wgArticleId") !== repair.page_id ||
                            config("wgCurRevisionId") !== repair.revision_id) throw new Error("stale");
                } else if (!sameSource(original, repair.original_text) ||
                        (config("wgArticleId") != null && config("wgArticleId") !== repair.talk_page_id))
                    throw new Error("stale");
                const sourceTime = new Date(repair.timestamp).toISOString().replace(/\D/g, "").slice(0, 14);
                if (!matchingTitle(controls, repair) || Number(controls.field("editRevId")) !== repair.revision_id ||
                        controls.field("wpEdittime") !== sourceTime ||
                        (config("wgCurRevisionId") != null && config("wgCurRevisionId") !== repair.revision_id))
                    throw new Error("stale");
            }

            if (selection) selection.textSelection("setContents", replacement);
            else controls.textbox.value = replacement;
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

/* Check rendered synthetic pages at audit widths with native Chromium/CDP.
 * Usage: node tests/toolforge/check_interface.cjs FIXTURE_DIR OUTPUT_DIR
 * The local server reads only the fixture directory and public assets.
 * Set ARANAMI_CHECK_RENDER=vue to audit the compatibility documents.
 */
"use strict";
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { once } = require("node:events");
const { gunzipSync, gzipSync } = require("node:zlib");

const fixtureRoot = path.resolve(process.argv[2]);
const outputRoot = path.resolve(process.argv[3]);
const assetSourceRoot = path.resolve(__dirname, "../../src/webservice/public_html");
const interfaceMessages = JSON.parse(fs.readFileSync(path.resolve(__dirname, "../../src/webservice/messages.json"), "utf8"));
const chromium = process.env.ARANAMI_CHROMIUM || "/Applications/Chromium.app/Contents/MacOS/Chromium";
const widths = [320, 390, 600, 601, 639, 640, 641, 768, 943, 944, 1120, 1440, 1680, 1920];
const locales = ["en", "zh-hans", "zh-hant"];
const selectedSurfaces = process.env.ARANAMI_CHECK_SURFACES?.split(",");
const renderVue = process.env.ARANAMI_CHECK_RENDER === "vue";
const historySurfaces = ['quality-history', 'quality-history-enwiki'];
const surfaces = ["home", "discussions", "quality-analysis", "enwiki-articles", ...historySurfaces, "article-badges", "checks", "consistency", "quarterly", "monitor", "monitor2", "logs", "dataset", "about", "contentcredits", "maintenancecredits", "codex", "gpl", "lgpl", "error", "newsletter"].filter(surface => !selectedSurfaces || selectedSurfaces.includes(surface));
const usesVue = surface => renderVue && !['enwiki-articles', ...historySurfaces, 'article-badges'].includes(surface);
const pagerAssets = ["/number_format.js", "/table_pager.js"];
const enhancementAssets = {
    home: [], discussions: [], about: [], contentcredits: [], checks: [],
    maintenancecredits: pagerAssets, "quality-analysis": pagerAssets, "enwiki-articles": pagerAssets, "quality-history": pagerAssets,
    "quality-history-enwiki": pagerAssets,
    monitor: pagerAssets, dataset: pagerAssets,
    consistency: [...pagerAssets, "/wikitext.js"], newsletter: ["/wikitext.js"],
};
const maintenanceCategories = [
    ['afd', '条目删除候选'],
    ['csd', '快速删除候选'],
    ['copyvio', '怀疑侵犯版权页面', '內容疑似拷貝後貼上的頁面', '指明來源的內容疑似拷貝後貼上的頁面'],
    ['notability', '主題不滿足收錄標準的條目', '所有主題不滿足收錄標準的條目'],
    ['unreferenced', '缺少来源的条目'],
    ['references', '需补充来源的条目'],
    ['footnotes', '缺少注脚的条目'],
    ['unreliable', '可能有不可靠來源的條目'],
    ['unsourced', '有未列明来源语句的条目'],
    ['blp_sources', '缺少可靠来源的条目'],
    ['verify', '需要查證來源的維基百科條目'],
    ['accuracy', '准确性有争议的作品'],
    ['neutrality', '中立性有争议的作品'],
    ['update', '待更新条目'],
    ['original_research', '可能带有原创研究的条目'],
    ['fiction', '需要區分事實與虛構的條目'],
    ['globalize', '部分地区的观点'],
    ['trivia', '需要清理的內容瑣碎條目'],
    ['expand_english', '需要從英語維基百科翻譯的條目'],
    ['expand_japanese', '需要從日語維基百科翻譯的條目'],
    ['translation', '粗劣翻译'],
    ['proofread_translation', '需要校對的翻譯頁面'],
    ['dead_links', '带有失效链接的条目'],
    ['orphan', '缺少链入页面的条目'],
    ['underlinked', '需要更多内部链接的条目'],
    ['expand', '扩充中的条目', '所有扩充中的条目'],
    ['lead', '需要清理導言的頁面', '缺失序言章节的条目'],
    ['merge', '需要合併的條目', '全部需要合併的條目頁面'],
    ['split', '需要拆分的条目'],
    ['copyedit', '需要校對的頁面'],
    ['rewrite', '维基百科需要重写的条目'],
    ['style', '维基百科需要风格编辑的条目'],
    ['weasel', '有非常模棱两可或者十分空泛语句的条目'],
    ['advert', '需要清理的疑似广告条目'],
    ['selfpromotion', '含有自我宣傳內容的作品'],
    ['coi', '可能存在利益衝突的維基百科條目'],
    ['cleanup', '需要清理的条目'],
    ['wikify', '需要维基化的页面'],
    ['uncategorized', '缺少頁面分類的頁面'],
    ['expert', '所有需要專家關注的頁面', '其他需要專家關注的頁面', '需要专业人士关注的页面'],
].map(([task, ...titles]) => [
    task,
    titles.map(title => [title, `https://zh.wikipedia.org/wiki/Category:${encodeURIComponent(title)}`]),
]);
const failures = [];
const pagerGeometry = {comparisons: 0, maxMovement: 0};
fs.mkdirSync(outputRoot, { recursive: true });

function enhancementRequests() {
    return performance.getEntriesByType('resource')
        .map(entry => new URL(entry.name).pathname)
        .filter(path => /^\/(?:number_format|table_pager|wikitext)\.js$/.test(path))
        .sort();
}

function pagerProblems(root = document) {
    const middle = box => (box.left + box.right) / 2;
    const line = box => (box.top + box.bottom) / 2;
    const close = (first, second) => Math.abs(first - second) < 2;
    return [...root.querySelectorAll('.ui-table-pager')].flatMap(pager => {
        const groups = ['start', 'center', 'end'].map(name => pager.querySelector(`:scope > .ui-table-pager__${name}`));
        const box = pager.getBoundingClientRect();
        if (!box.width || groups.some(group => !group) || !groups[1].textContent.trim()) return [];
        const [start, range, end] = groups.map(group => group.getBoundingClientRect());
        const gap = parseFloat(getComputedStyle(pager).columnGap);
        const firstRow = start.width + gap + range.width;
        let valid;
        if (firstRow + gap + end.width <= box.width) {
            valid = close(start.left, box.left) && close(end.right, box.right) &&
                close(middle(range), (start.right + end.left) / 2) &&
                close(line(start), line(range)) && close(line(range), line(end));
        } else if (firstRow <= box.width) {
            valid = close(start.left, box.left) && close(range.right, box.right) &&
                close(line(start), line(range)) && end.top > range.bottom && close(middle(end), middle(box));
        } else {
            valid = start.bottom < range.top && range.bottom < end.top &&
                [start, range, end].every(group => close(middle(group), middle(box)));
        }
        const extraBorder = pager.closest('dialog') && getComputedStyle(pager).borderBlockStartWidth !== '0px';
        return valid && !extraBorder ? [] : [{title: pager.getAttribute('aria-label'), width: box.width, mode: pager.dataset.pagerRows}];
    });
}

function pagerControlBoxes(pager) {
    return [...pager.querySelectorAll('.ui-button, select, input[type="number"]')].filter(control => control.getClientRects().length).map(control => {
        const { x, y, width, height } = control.getBoundingClientRect();
        return [x, y, width, height];
    });
}

function pagerMovement(before, after) {
    if (before.length !== after.length) return Infinity;
    return Math.max(0, ...after.flatMap((box, i) => box.map((edge, j) => Math.abs(edge - before[i][j]))));
}

function assertStablePager(first, later, label) {
    const deltas = later.map(boxes => pagerMovement(first, boxes));
    pagerGeometry.comparisons += deltas.length;
    pagerGeometry.maxMovement = Math.max(pagerGeometry.maxMovement, ...deltas);
    assert.ok(deltas.every(delta => delta <= 1), `${label} pager shifted after a page change: ${deltas}`);
}

function formSpacingProblems() {
    const mobile = matchMedia('(width < 640px)').matches;
    const visible = selector => [...document.querySelectorAll(selector)].filter(node => node.getClientRects().length);
    const box = node => node.getBoundingClientRect();
    const close = (actual, expected) => Math.abs(actual - expected) < 1;
    const problems = [];
    for (const module of visible('.form-module')) {
        const style = getComputedStyle(module);
        if ([style.paddingBlockStart, style.paddingInlineStart, style.marginBlockStart, style.marginBlockEnd].some(value => value !== '24px')) {
            problems.push(`module spacing: ${module.className}`);
        }
    }
    for (const field of visible('.form-field')) {
        const label = box(field.firstElementChild);
        const control = box(field.lastElementChild);
        const gap = control.top - label.bottom;
        if (!close(gap, mobile ? 8 : 4)) {
            problems.push(`label spacing: ${field.firstElementChild.textContent.trim()}`);
        }
    }
    for (const columns of visible('.form-columns')) {
        const [first, second] = [...columns.children].map(box);
        const stacked = mobile;
        const gap = stacked ? second.top - first.bottom : Math.max(second.left - first.right, first.left - second.right);
        if (!close(first.width, second.width) || !close(gap, stacked ? 16 : 24)) problems.push(`field columns: ${columns.className}`);
    }
    for (const group of visible('.form-options, .form-actions')) {
        if (getComputedStyle(group).gap !== '12px') problems.push(`option or action spacing: ${group.className}`);
    }
    if (mobile) {
        const actions = visible('.form-actions > :is(.ui-button, .cdx-button), .form-layout > noscript > button');
        for (const action of actions) {
            if (!close(box(action).width, box(action.parentElement).width)) problems.push(`action width: ${action.textContent.trim()}`);
        }
    }
    return problems;
}

function buildArticleMetadataFilter(dialog) {
    const code = dialog.querySelector('.article-query-code');
    const terms = () => [...dialog.querySelectorAll('.article-query-term')];
    const choice = (term, option) => term.querySelector('select:has(option[value="' + option + '"])');
    const set = (control, value) => {
        control.value = value;
        control.dispatchEvent(new Event(control.matches('select') ? 'change' : 'input'));
    };
    const add = name => set(dialog.querySelector('[data-add-filter]'), name);
    add('created');
    const focusedDate = document.activeElement.matches('input[type=date]');
    set(document.activeElement, '2024-01-01');
    set(choice(terms()[0], 'range'), 'range');
    const openEnd = code.value;
    const end = terms()[0].querySelectorAll('fieldset')[1];
    set(choice(end, 'minute'), 'second');
    set(end.querySelector('input'), '2024-12-31T23:59:00');
    add('last_edit');
    const lastEdit = terms()[1];
    set(choice(lastEdit, 'minute'), 'minute');
    set(lastEdit.querySelector('input'), '2025-03-01T09:30');
    add('author');
    set(document.activeElement, 'Alice');
    set(choice(terms()[2], 'significant'), 'significant');
    terms()[2].querySelector('[data-query-values] > button').click();
    const names = terms()[2].querySelectorAll('input');
    const focusedNewName = document.activeElement === names[1];
    set(names[1], 'Bob');
    const labels = JSON.parse(dialog.querySelector('[data-article-query]').dataset.articleQuery);
    const controls = terms().flatMap(term => [...term.querySelectorAll('select, input')]);
    return {
        openEnd, expression: code.value, focusedDate, focusedNewName,
        labeled: controls.every(control => control.labels.length === 1 && control.labels[0].textContent.trim()),
        wikiOptions: controls.filter(control => [labels.site, labels.on].includes(control.getAttribute('aria-label'))).length,
        predicateLabels: terms().map(term => choice(term, 'created').selectedOptions[0].textContent),
    };
}

async function bounded(operation, label, milliseconds = 10000) {
    let deadline;
    try {
        return await Promise.race([operation, new Promise((_, reject) => {
            deadline = setTimeout(() => {
                const error = new Error(`${label} timed out after ${milliseconds} ms`);
                error.code = "CHECK_TIMEOUT";
                reject(error);
            }, milliseconds);
        })]);
    } finally { clearTimeout(deadline); }
}

async function main() {
    const assetRoot = fs.mkdtempSync(path.join(os.tmpdir(), "aranami-browser-assets-"));
    try {
        // Keep one fixed copy while source edits or other checks run.
        fs.cpSync(assetSourceRoot, assetRoot, {recursive: true});
        await checkInterface(assetRoot);
    } finally {
        fs.rmSync(assetRoot, {recursive: true, force: true});
    }
}

async function checkInterface(assetRoot) {
    let pendingStartupScripts;
    let pendingQualityCatalogs;
    let pendingQualityDetails;
    let pendingQualityPages;
    let busyDirectory;
    let qualityCatalogFailures = 0;
    let qualityDetailFailures = 0;
    let qualityDetailScriptsUnavailable = false;
    const qualityResourceRequests = [];
    const checksHistoryRequests = [];
    const server = http.createServer((request, response) => {
        const requestURL = new URL(request.url, "http://localhost");
        const locale = locales.includes(requestURL.searchParams.get('lang')) ? requestURL.searchParams.get('lang') : 'en';
        if (requestURL.pathname === '/article-list/charts/') {
            response.writeHead(500).end('Figures must render in the browser.');
            return;
        }
        if (requestURL.pathname.startsWith('/article-list/assessment-history/')) {
            response.writeHead(500).end('Article dialogs use prepared history.');
            return;
        }
        const issues = requestURL.searchParams.getAll('issue').filter(Boolean);
        const checksPage = ({'1': 'checks-history', '2': 'checks-history-page2'})[requestURL.searchParams.get('page')];
        const checksFixture = issues.length === 1 && issues[0] === 'dyk' ? 'checks-history-filtered' :
            checksPage ?? (issues.length ? 'checks-history' : 'checks');
        const checksMediaType = 'application/vnd.aranami.checks-history+html';
        if (requestURL.pathname === '/checks/' && request.headers.accept === checksMediaType) {
            const file = path.join(fixtureRoot, locale, checksFixture + '-fragment.html');
            if (!fs.existsSync(file)) {
                response.writeHead(404).end();
                return;
            }
            const html = fs.readFileSync(file, 'utf8');
            const tag = 'W/"' + /data-validator="([a-f0-9]{64})"/.exec(html)?.[1] + '"';
            const status = request.headers['if-none-match'] === tag ? 304 : 200;
            checksHistoryRequests.push({fixture: checksFixture, status});
            response.writeHead(status, {
                'Content-Type': checksMediaType,
                'Content-Language': ({en: 'en', 'zh-hans': 'zh-Hans', 'zh-hant': 'zh-Hant'})[locale],
                ETag: tag,
                'Cache-Control': 'no-store',
            }).end(status === 200 ? html : undefined);
            return;
        }
        const historyFixture = requestURL.searchParams.has('title') ? 'quality-history-list-filtered' :
            ({'2026-01-03': 'quality-history-filtered', '2027-01-01': 'quality-history-empty'})[requestURL.searchParams.get('date_from')]
            ?? (requestURL.searchParams.get('sort') === 'article' ? 'quality-history-article' : 'quality-history');
        const fixture = {
            '/': 'home',
            '/checks/': requestURL.searchParams.get('task') === 'consistency_history'
                ? (requestURL.searchParams.get('q') ? 'consistency-filtered' : 'consistency') : checksFixture,
            '/discussions/': 'discussions',
            '/article-list/': 'quality-analysis',
            '/article-list-enwiki/': 'enwiki-articles',
            '/quality-history/': historyFixture,
            '/quality-history-enwiki/': requestURL.searchParams.has('title') ? 'quality-history-enwiki-filtered' : 'quality-history-enwiki',
            '/badges/': requestURL.searchParams.getAll('badge').join(',') === 'none' ? 'article-badges-empty' :
                (({'100': 'article-badges100', '20': 'article-badges20'})[requestURL.searchParams.get('size')] ||
                (requestURL.searchParams.get('page') === '2' ? 'article-badges2' : 'article-badges')),
            '/about/': 'about',
            '/monitor/': requestURL.searchParams.has('report') ? 'monitor-report' :
                requestURL.searchParams.has('run_id') ? 'monitor-run' :
                requestURL.searchParams.get('page') === '2' ? 'monitor2' : 'monitor',
            '/data/': requestURL.searchParams.get('page') === '2' ? 'dataset2' : 'dataset',
            '/logs/': requestURL.searchParams.get('q') ? 'logs-filtered' : 'logs',
            '/assets/icons/credits.html': 'contentcredits',
            '/assets/icons/maintenance/credits.html': 'maintenancecredits',
            '/codex-license.html': 'codex',
            '/assets/icons/gpl-2.0.html': 'gpl',
            '/assets/icons/lgpl-2.1.html': 'lgpl',
        }[requestURL.pathname];
        let pathname = fixture ? `/${locale}/${fixture}.html` : requestURL.pathname;
        const englishDirectory = /^\/article-list-enwiki\/directory\/(en|zh-hans|zh-hant)$/.exec(pathname);
        if (englishDirectory) {
            const root = `/${englishDirectory[1]}/enwiki-fragments`;
            try {
                const controls = JSON.parse(Buffer.from(requestURL.searchParams.get('q'), 'base64url'));
                const fragments = JSON.parse(fs.readFileSync(path.join(fixtureRoot, root, 'manifest.json')));
                const entry = Object.entries(fragments).find(([, selection]) =>
                    ['contribution_from', 'contribution_to'].every(key => controls[key] === selection[key]) &&
                    Object.entries(selection).every(([key, value]) => JSON.stringify(controls[key]) === JSON.stringify(value)));
                if (!entry) { response.writeHead(404).end(); return; }
                pathname = `${root}/${entry[0]}`;
            } catch { response.writeHead(400).end(); return; }
        }
        const directory = /^\/article-list\/resources\/(en|zh-hans|zh-hant)\/0\/current\/(directory-[0-9a-f]{64}\.json)$/.exec(pathname);
        let pagingView, directoryPage;
        if (directory) {
            try {
                directoryPage = JSON.parse(Buffer.from(requestURL.searchParams.get('q'), 'base64url'));
                const {view, size, page, contribution_from: from, contribution_to: to, active_days: days} = directoryPage;
                if (['articles', 'authors'].includes(view) && [10, 20, 100].includes(size) && [1, 2].includes(page)) {
                    const day = view === 'authors' && from === '2026-01-02' && to === from;
                    if (((from || to) && !day) || days !== (day ? 0 : undefined)) { response.writeHead(400).end(); return; }
                    const fragment = `/${directory[1]}/fragments/${directory[2]}/${view}-${size}-${page}${day ? "-day" : ""}.html`;
                    if (fs.existsSync(path.join(fixtureRoot, fragment))) {
                        pathname = fragment;
                        if (size === 100) pagingView = view;
                    }
                }
            } catch { response.writeHead(400).end(); return; }
        }
        if (requestURL.searchParams.get('render') === 'html' && /\/(?:quality-analysis|enwiki-articles)\.html$/.test(pathname))
            pathname = pathname.replace(/\.html$/, '-eager.html');
        if (renderVue && request.headers['sec-fetch-mode'] === 'navigate' &&
                requestURL.searchParams.get('render') !== 'html' && pathname.endsWith('.html')) {
            const client = pathname.replace(/\.html$/, '.vue.html');
            if (fs.existsSync(path.join(fixtureRoot, client))) pathname = client;
        }
        if (qualityDetailScriptsUnavailable && pathname.endsWith('.js')) {
            response.writeHead(503).end(); return;
        }
        const filename = ((pathname.endsWith(".js") || pathname.endsWith(".css")) || pathname.startsWith("/assets/"))
            ? path.join(assetRoot, pathname) : path.join(fixtureRoot, pathname);
        if (!filename.startsWith(fixtureRoot + path.sep) && !filename.startsWith(assetRoot + path.sep)) {
            response.writeHead(404).end(); return;
        }
        try {
            response.setHeader("Content-Security-Policy", "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'");
            response.setHeader("Content-Type", ({ ".html": "text/html; charset=utf-8", ".json": "application/json", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png" })[path.extname(filename)] || "text/plain");
            const send = () => response.end(fs.readFileSync(filename));
            // A late preload after clearing the previous page's dates must
            // not acquire the simulated slot of the next navigation.
            if (directory && busyDirectory && request.headers.referer?.endsWith(`?last-jump=${busyDirectory.target}`)) {
                const slot = busyDirectory;
                if (slot.active || pagingView === slot.target) {
                    response.writeHead(429).end(); return;
                }
                if (pagingView && !slot.release) {
                    slot.active = true;
                    slot.release = () => {
                        if (!slot.active) return;
                        slot.active = false;
                        if (!response.destroyed) send();
                    };
                    slot.started();
                    return;
                }
                if (directoryPage.view === slot.target && directoryPage.page === 2 && !slot.sentWrongPage) {
                    slot.sentWrongPage = true;
                    response.end(fs.readFileSync(filename.replace(/-2\.html$/, '-1.html')));
                    return;
                }
            }
            if (pagingView && pendingQualityPages) {
                pendingQualityPages.push({view: pagingView, send});
                return;
            }
            if (pathname.startsWith('/article-list/resources/')) {
                qualityResourceRequests.push(pathname);
                if (pathname.endsWith('.html') && qualityDetailFailures > 0) {
                    qualityDetailFailures--;
                    response.writeHead(503).end(); return;
                }
                if (pathname.endsWith('.html') && pendingQualityDetails) {
                    pendingQualityDetails.push(send); return;
                }
                if (pathname.endsWith('.json')) {
                    if (qualityCatalogFailures > 0) {
                        qualityCatalogFailures--;
                        response.writeHead(503).end(); return;
                    }
                    if (pendingQualityCatalogs) {
                        pendingQualityCatalogs.push(send); return;
                    }
                }
            }
            if (pendingStartupScripts && pathname.endsWith(".js") && pathname !== "/app.js") {
                pendingStartupScripts.push(send);
            }
            else send();
        } catch { response.writeHead(404).end(); }
    });
    server.listen(0, "127.0.0.1");
    await bounded(once(server, "listening"), "local fixture server startup");
    const base = `http://127.0.0.1:${server.address().port}`;
    const profile = fs.mkdtempSync(path.join(os.tmpdir(), "aranami-browser-"));
    // Headless Linux has no hardware mouse; select desktop input explicitly.
    // This is the headless Chromium setup used by Playwright's launcher.
    const desktopInput = "--blink-settings=primaryHoverType=2,availableHoverTypes=2,primaryPointerType=4,availablePointerTypes=4";
    const browser = spawn(chromium, ["--headless", desktopInput, "--disable-gpu", "--no-first-run", "--disable-background-networking", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
    let socket;
    try {
        const endpoint = await new Promise((resolve, reject) => {
            let output = "";
            const deadline = setTimeout(() => reject(new Error("Chromium CDP startup timed out")), 15000);
            browser.stderr.on("data", chunk => {
                output += chunk.toString();
                const match = output.match(/DevTools listening on (ws:\/\/\S+)/);
                if (match) { clearTimeout(deadline); resolve(match[1]); }
            });
            browser.on("exit", code => { clearTimeout(deadline); reject(new Error(`Chromium exited ${code}: ${output.slice(-500)}`)); });
        });
        socket = new WebSocket(endpoint);
        await bounded(once(socket, "open"), "CDP WebSocket connection");
        let sequence = 0;
        const pending = new Map();
        const events = new Map();
        socket.addEventListener("message", event => {
            const message = JSON.parse(event.data);
            if (message.id) {
                const operation = pending.get(message.id);
                pending.delete(message.id);
                if (message.error) operation?.reject(new Error(JSON.stringify(message.error)));
                else operation?.resolve(message.result);
            } else {
                const key = `${message.sessionId}:${message.method}`;
                const operation = events.get(key);
                events.delete(key);
                operation?.resolve(message.params);
            }
        });
        socket.addEventListener("close", () => {
            const error = new Error("CDP WebSocket closed");
            error.code = "CDP_CLOSED";
            for (const operation of [...pending.values(), ...events.values()]) operation.reject(error);
            pending.clear();
            events.clear();
        });
        const call = async (method, params = {}, sessionId, timeout) => {
            const id = ++sequence;
            const label = method === "Runtime.evaluate"
                ? `CDP ${method} (${params.expression.trim().replace(/\s+/g, " ").slice(0, 160)})`
                : `CDP ${method}`;
            try {
                return await bounded(new Promise((resolve, reject) => {
                    if (socket.readyState !== WebSocket.OPEN) {
                        const error = new Error("CDP WebSocket is not open");
                        error.code = "CDP_CLOSED";
                        reject(error); return;
                    }
                    pending.set(id, { resolve, reject });
                    socket.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
                }), label, timeout);
            } finally { pending.delete(id); }
        };
        const wait = async (method, sessionId) => {
            const key = `${sessionId}:${method}`;
            try {
                return await bounded(new Promise((resolve, reject) => events.set(key, { resolve, reject })), `CDP event ${method}`);
            } finally { events.delete(key); }
        };
        const browserVersion = (await call("Browser.getVersion")).product;
        const { targetId } = await call("Target.createTarget", { url: "about:blank" });
        const { sessionId } = await call("Target.attachToTarget", { targetId, flatten: true });
        await call("Page.enable", {}, sessionId);
        await call("Network.enable", {}, sessionId);
        await call("Network.setCacheDisabled", {cacheDisabled: true}, sessionId);
        await call("Page.addScriptToEvaluateOnNewDocument", {source: `
            window.aranamiStartupErrors = [];
            addEventListener('error', event => window.aranamiStartupErrors.push(event.message));
            window.aranamiCspViolations = [];
            addEventListener('securitypolicyviolation', event => window.aranamiCspViolations.push({directive: event.effectiveDirective, blocked: event.blockedURI}));
            window.aranamiPagingReads = [];
            const nativeFetch = window.fetch.bind(window);
            window.fetch = (resource, options) => {
                const url = new URL(resource instanceof Request ? resource.url : resource, location.href);
                const qualityPage = url.pathname.includes('/directory-');
                if (!qualityPage && !['/monitor/', '/data/'].includes(url.pathname)) return nativeFetch(resource, options);
                let controls;
                if (qualityPage) {
                    const encoded = url.searchParams.get('q');
                    if (encoded) controls = JSON.parse(atob(encoded.replaceAll('-', '+').replaceAll('_', '/')));
                }
                const record = {url: url.href, path: url.pathname, page: url.searchParams.get('page'), controls,
                    method: options?.method || 'GET', priority: options?.priority, cache: options?.cache};
                window.aranamiPagingReads.push(record);
                return nativeFetch(resource, options).then(response => {
                    record.status = response.status;
                    return response;
                });
            };
        `}, sessionId);
        const evaluate = async (expression, timeout) => {
            const result = await call("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true }, sessionId, timeout);
            if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
            return result.result.value;
        };
        const waitForApp = async () => evaluate(`new Promise(resolve => {
            const check = () => {
                const root = document.getElementById('aranami-app');
                if (!root || root.dataset.ready === 'true') resolve(root?.dataset.rendered);
                else setTimeout(check, 10);
            };
            check();
        })`);
        const waitForQuality = async (state = 'ready') => evaluate(`new Promise(resolve => {
            const check = () => {
                const form = document.querySelector('[data-quality-matrix]');
                if (!form || (${JSON.stringify(state)} === 'ready' ? form.dataset.qualityReady === '1' : form.dataset.qualityLoadState === ${JSON.stringify(state)})) resolve();
                else setTimeout(check, 10);
            };
            check();
        })`);
        const checkColumnHelp = async (locale, english) => {
            const hints = await evaluate(`['articles', 'contributors'].flatMap(key => {
                const panel = document.querySelector('[data-column-settings="' + key + '"]');
                const dialog = panel.querySelector('[data-column-dialog]');
                panel.querySelector('[data-column-adjust]').click();
                const definitions = [...dialog.querySelectorAll('[data-column-help]')]
                    .sort((a, b) => Number(a.dataset.columnHelp) - Number(b.dataset.columnHelp));
                const result = definitions.map(help => {
                    const text = help.getAttribute('aria-label');
                    const content = () => getComputedStyle(help, '::after').content;
                    help.focus({preventScroll: true});
                    const shown = help.matches('.analysis-contribution-help[role="img"][tabindex="0"]:focus') && content().includes(text);
                    help.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true}));
                    const dismissed = content() === 'none' && document.activeElement === help;
                    help.blur();
                    return [key, help.dataset.columnHelp, text, shown && dismissed];
                });
                dialog.close();
                return result;
            })`);
            const expected = [['articles', '5', interfaceMessages[english ? 'enwiki_articles.contribution_main_help' : 'quality_analysis.contribution_main_help'][locale], true]];
            if (!english) expected.push(['articles', '8', interfaceMessages['quality_analysis.daily_views_help'][locale], true],
                ['contributors', '6', interfaceMessages['quality_authorship.weighted_hint'][locale], true],
                ['contributors', '7', interfaceMessages['quality_authorship.edit_count_hint'][locale], true],
                ['contributors', '9', interfaceMessages['quality_authorship.edited_article_count_hint'][locale], true]);
            assert.deepEqual(hints, expected, 'column help uses the directory’s definitions and Escape dismisses it without losing focus');
        };
        const checkAuthorArticleColumnHelp = async (id, locale, surface, width) => {
            const author = `document.getElementById(${JSON.stringify(id)})`;
            const settings = `${author}.querySelector('[data-column-dialog]')`;
            await evaluate(`${author}.querySelector('[data-column-adjust]').click()`);
            const hints = await evaluate(`[5, 6].map(index => {
                const help = ${settings}.querySelector('[data-column-help="' + index + '"]');
                if (!help) return null;
                help.focus();
                const description = help.getAttribute('aria-label');
                return [help.previousSibling.textContent.trim(), description,
                    help.matches(':focus') && getComputedStyle(help, '::after').content.includes(description),
                    help.querySelector('use').getAttribute('href').endsWith('#help-notice')];
            })`);
            assert.deepEqual(hints, [['prose', 'article_prose_hint'], ['source_size', 'article_size_hint']]
                .map(([label, hint]) => [interfaceMessages['quality_analysis.' + label][locale],
                    interfaceMessages['quality_authorship.' + hint][locale], true, true]),
            'contribution tables explain the editor’s prose and size beside the localized fields');
            const shot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
            fs.writeFileSync(path.join(outputRoot, `${locale}-${surface}-author-column-help-${width}.png`), Buffer.from(shot.data, 'base64'));
            await press('Escape', 27);
            assert.ok(await evaluate(`${settings}.matches(':modal') &&
                getComputedStyle(${settings}.querySelector('[data-column-help="6"]'), '::after').content === 'none'`));
            await evaluate(`${settings}.close()`);
        };
        const checkArticleColumns = async (locale, width) => {
            const view = `const panel = document.querySelector('[data-column-settings="articles"]');
                const opener = panel.querySelector('[data-column-adjust]');
                const dialog = panel.querySelector('[data-column-dialog]');
                const table = document.querySelector('[data-quality-analysis] table');
                const visible = row => [...row.cells].filter(cell => !cell.hidden).map(cell => Number(cell.dataset.columnIndex));
                const fields = () => visible(table.tHead.rows[0]);
                const control = (action, index) => panel.querySelector('button[data-column-' + action + '="' + index + '"]');
                const actions = ['up', 'down', 'remove'];
                const focusedOn = index => actions.some(action => control(action, index) === document.activeElement);`;
            const defaults = await evaluate(`(() => {
                ${view}
                opener.click();
                const focused = document.activeElement === dialog.querySelector('.ui-dialog__header__close-button');
                const groups = [...dialog.querySelectorAll('fieldset')];
                const [left, right] = groups.map(group => group.getBoundingClientRect());
                const rows = [...panel.querySelectorAll('fieldset li')];
                const buttons = rows.flatMap(row => [...row.querySelectorAll('button')]);
                const named = rows.every(row => {
                    const expected = row.closest('fieldset') === groups[0] ? actions : ['add'];
                    const controls = [...row.querySelectorAll('button')];
                    return controls.length === expected.length && controls.every((button, index) =>
                        button.hasAttribute('data-column-' + expected[index]));
                }) && buttons.every(button => {
                    const icon = button.querySelector('svg, .cdx-icon');
                    return button.matches('.cdx-button--weight-quiet.cdx-button--icon-only') &&
                        button.getAttribute('aria-label')?.trim() && icon?.getBoundingClientRect().width > 0;
                });
                const handles = rows.every(row => {
                    const handle = row.querySelector('.column-name > [data-column-drag]');
                    return handle === handle.parentNode.firstChild && handle.nextSibling.nodeType === Node.TEXT_NODE &&
                        handle.checkVisibility() && Boolean(handle.title);
                });
                control('add', 9).focus();
                return {title: dialog.querySelector('.ui-dialog__header__title').textContent,
                    button: opener.textContent, columns: fields(),
                    announced: opener.getAttribute('aria-controls') === dialog.id &&
                        opener.getAttribute('aria-haspopup') === 'dialog' &&
                        document.getElementById(dialog.getAttribute('aria-labelledby')).textContent ===
                            dialog.querySelector('.ui-dialog__header__title').textContent,
                    focused, modal: dialog.matches(':modal'),
                    caption: panel.closest('.ui-table__header').querySelector('.ui-table__header__caption').textContent.trim() ===
                        table.caption.textContent.trim() && !panel.closest('.table-scroll'),
                    groups: groups.map(group => group.querySelector('legend').textContent.trim()),
                    equal: Math.abs(left.width - right.width) <= 1,
                    stacked: right.top >= left.bottom, choices: rows.length, named, handles,
                    controls: buttons.length, checkboxes: panel.querySelectorAll('input[type=checkbox]').length,
                    plain: rows.every(row => getComputedStyle(row).borderBlockEndWidth === '0px'),
                    contributors: visible(document.querySelector('.quality-author-directory thead tr')),
                    fits: dialog.scrollWidth <= dialog.clientWidth + 1 && document.documentElement.scrollWidth <= innerWidth + 1};
            })()`);
            assert.deepEqual(defaults, {title: interfaceMessages['table_settings.title'][locale],
                button: interfaceMessages['table_settings.adjust'][locale], columns: [0,1,2,3,6,8,5],
                announced: true, focused: true, modal: true, caption: true,
                groups: ['visible', 'hidden'].map(key => interfaceMessages['table_settings.' + key][locale]),
                equal: true, stacked: width === 320, choices: 12, named: true, handles: true, controls: 24, checkboxes: 0, plain: true,
                contributors: [0,1,2,3,5], fits: true});
            const shot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
            fs.writeFileSync(path.join(outputRoot, `${locale}-article-columns-${width}.png`), Buffer.from(shot.data, 'base64'));
            await press(' ', 32);
            assert.ok(await evaluate(`(() => {
                ${view}
                return focusedOn(9) && !control('add', 9) && fields().at(-1) === 9;
            })()`), 'showing a field appends it and keeps keyboard focus on that field');
            const touch = width === 320;
            const row = index => `li:has([data-column-drag="${index}"])`;
            const hiddenList = 'fieldset:last-child .column-options';
            const drag = async (index, target, fraction, expected) => {
                const [start, end] = await evaluate(`(async () => {
                    ${view}
                    dialog.querySelector('.ui-dialog__body').scrollTop = 0;
                    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                    const handle = panel.querySelector('[data-column-drag="${index}"]');
                    const source = handle.getBoundingClientRect();
                    const target = dialog.querySelector(${JSON.stringify(target)}).getBoundingClientRect();
                    const start = {x: source.left + source.width / 2, y: source.top + source.height / 2};
                    if (document.elementFromPoint(start.x, start.y)?.closest('[data-column-drag]') !== handle)
                        throw new Error('Column drag handle is outside the visible table settings');
                    return [start, {x: target.left + target.width / 2, y: target.top + target.height * ${fraction}}];
                })()`);
                if (touch) {
                    await call('Input.dispatchTouchEvent', {type: 'touchStart', touchPoints: [start]}, sessionId);
                    await call('Input.dispatchTouchEvent', {type: 'touchMove', touchPoints: [end]}, sessionId);
                } else {
                    await call('Input.dispatchMouseEvent', {type: 'mousePressed', button: 'left', clickCount: 1, ...start}, sessionId);
                    await call('Input.dispatchMouseEvent', {type: 'mouseMoved', buttons: 1, ...end}, sessionId);
                }
                await evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))');
                const marker = await evaluate('document.querySelector("[data-column-drop]")?.dataset.columnDrop');
                if (touch) {
                    await call('Input.dispatchTouchEvent', {type: 'touchEnd', touchPoints: []}, sessionId);
                } else {
                    await call('Input.dispatchMouseEvent', {type: 'mouseReleased', button: 'left', clickCount: 1, ...end}, sessionId);
                }
                assert.equal(marker, expected);
            };
            if (touch) await call('Emulation.setTouchEmulationEnabled', {enabled: true, maxTouchPoints: 1}, sessionId);
            try {
                await drag(9, row(1), 0.25, 'before');
                const first = await evaluate(`(() => {
                    ${view}
                    return {fields: fields(), atTop: focusedOn(9) && control('up', 9).disabled};
                })()`);
                assert.deepEqual(first, {fields: [0,9,1,2,3,6,8,5], atTop: true},
                    'dragging to the start keeps focus on the field and the row number first');
                await drag(9, hiddenList, 0.25, 'inside');
                assert.ok(await evaluate(`(() => {
                    ${view}
                    return fields().join() === '0,1,2,3,6,8,5' && document.activeElement === control('add', 9);
                })()`), 'dragging a visible field into Hidden columns hides it and preserves focus');
                await drag(9, row(5), 0.25, 'before');
                assert.ok(await evaluate(`(() => {
                    ${view}
                    return fields().join() === '0,1,2,3,6,8,9,5' && focusedOn(9);
                })()`), 'dragging a hidden field into Visible columns inserts it at the marked position');
                await drag(9, row(5), 0.75, 'after');
            } finally {
                if (touch) await call('Emulation.setTouchEmulationEnabled', {enabled: false}, sessionId);
            }
            const last = await evaluate(`(() => {
                ${view}
                const atBottom = focusedOn(9) && control('down', 9).disabled;
                control('up', 9).focus();
                return {fields: fields(), atBottom};
            })()`);
            assert.deepEqual(last, {fields: [...defaults.columns, 9], atBottom: true},
                'dragging to the end restores the original order of the other fields');
            await press('Enter', 13);
            const order = await evaluate(`(async () => {
                ${view}
                const focused = document.activeElement === control('up', 9);
                control('add', 4).click();
                control('remove', 4).click();
                const removed = document.activeElement === control('add', 4) && !control('remove', 4);
                control('down', 1).click();
                const selected = fields();
                dialog.close();
                const pager = document.querySelector('[data-table-pager="articles"]');
                pager.querySelector('[data-page-action="next"]').click();
                await Promise.resolve();
                const next = [...table.tBodies[0].rows].every(row =>
                    String(visible(row)) === String(selected) && row.cells[2].querySelector('a'));
                pager.querySelector('[data-page-action="previous"]').click();
                opener.click();
                for (const index of selected) if (index > 1) control('remove', index).click();
                const minimum = actions.every(action => control(action, 1).disabled) && fields().join() === '0,1' &&
                    panel.querySelector('[data-column-drag="1"]').hidden;
                const hiddenHelp = [...control('add', 5).closest('fieldset').querySelectorAll('[data-column-help]')]
                    .map(help => help.getAttribute('aria-label'));
                panel.querySelector('[data-column-reset]').click();
                return {focused, removed, selected, next, minimum, hiddenHelp, reset: fields()};
            })()`);
            assert.deepEqual(order, {focused: true, removed: true, selected: [0,2,1,3,6,8,9,5], next: true, minimum: true,
                hiddenHelp: ['contribution_main_help', 'daily_views_help'].map(key => interfaceMessages['quality_analysis.' + key][locale]),
                reset: defaults.columns}, 'Keyboard and pointer changes preserve row identity, field help and the selection on later pages');
            if (!touch) {
                const all = await evaluate(`(() => {
                    ${view}
                    for (const button of dialog.querySelectorAll('[data-column-add]')) button.click();
                    return fields();
                })()`);
                await drag(9, hiddenList, 0.5, 'inside');
                assert.deepEqual(await evaluate(`(() => { ${view} return fields(); })()`),
                    all.filter(index => index !== 9), 'the empty hidden list accepts a drop');
                await evaluate(`(() => { ${view} dialog.querySelector('[data-column-reset]').click(); })()`);
            }
            await press('Escape', 27);
            assert.ok(await evaluate(`(() => {
                ${view}
                return !dialog.open && document.activeElement === opener;
            })()`), 'Escape returns focus to Adjust columns');
        };
        const checkQualityOrdinals = async () => {
            const columns = await evaluate(`(() => {
                const selectors = '.analysis-directory .ui-table__table, .quality-authorship-table .ui-table__table, .analysis-chart-article-table';
                return [...document.querySelectorAll(selectors)].filter(table => table.getBoundingClientRect().width > 0).map(table => {
                    const heading = table.tHead.rows[0].cells[0];
                    const cell = [...table.tBodies[0].rows].find(row => !row.hidden)?.cells[0];
                    const fontSize = parseFloat(getComputedStyle(heading).fontSize);
                    const width = heading.getBoundingClientRect().width, max = fontSize * 6;
                    if (!cell) return {width, max, fits: true};
                    const original = cell.textContent;
                    cell.textContent = '999999';
                    const range = document.createRange(); range.selectNodeContents(cell);
                    const text = range.getBoundingClientRect(), box = cell.getBoundingClientRect();
                    const fits = text.left >= box.left && text.right <= box.right && getComputedStyle(cell).whiteSpace === 'nowrap';
                    cell.textContent = original;
                    const style = getComputedStyle(cell);
                    return {width, max, fits,
                        rowHeader: cell.matches('th[scope="row"]'),
                        aligned: getComputedStyle(heading).textAlign === 'center' && style.textAlign === 'center' && Number(style.fontWeight) >= 700};
                });
            })()`);
            assert.ok(columns.length > 0 && columns.every(column => column.width <= column.max && column.fits && column.rowHeader !== false && column.aligned !== false),
                'quality ordinal columns use row headers and fit six-digit centered numbers: ' + JSON.stringify(columns));
        };
        const checkQualityTableLayout = async locale => {
            const tables = await evaluate(`(() => {
            function textRects(node) {
                const range = document.createRange(); range.selectNodeContents(node);
                return [...range.getClientRects()].filter(rect => rect.width && rect.height);
            }
            function fitsOnOneLine(cell) {
                const button = cell.querySelector('button');
                const rects = textRects(button ?? cell);
                const box = cell.getBoundingClientRect();
                const horizontal = button ? [...rects, button.getBoundingClientRect()] : rects;
                return !rects.length || (
                    horizontal.every(rect => rect.left >= box.left - 1 && rect.right <= box.right + 1) &&
                    Math.max(...rects.map(rect => rect.bottom)) - Math.min(...rects.map(rect => rect.top)) <= parseFloat(getComputedStyle(cell).lineHeight) + 1
                );
            }
            function unusedWidth(cells) {
                const needed = cells.map(cell => {
                    const button = cell.querySelector('button');
                    const rects = textRects(button ?? cell);
                    const content = rects.length ? Math.max(...rects.map(rect => rect.right)) - Math.min(...rects.map(rect => rect.left)) : 0;
                    const style = getComputedStyle(cell);
                    const buttonStyle = button ? getComputedStyle(button) : null;
                    const buttonPadding = buttonStyle ? parseFloat(buttonStyle.paddingLeft) + parseFloat(buttonStyle.paddingRight) : 0;
                    return content + buttonPadding + parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
                });
                return cells[0].getBoundingClientRect().width - Math.max(...needed);
            }
            return [...document.querySelectorAll('.quality-data-table')].filter(table => table.getBoundingClientRect().width > 0).map(table => {
                const columns = [...table.querySelectorAll('colgroup col')], headings = [...table.tHead.rows[0].cells];
                const widths = headings.map(cell => cell.getBoundingClientRect().width), title = columns.findIndex(column => column.classList.contains('quality-column-title'));
                const compact = columns.flatMap((column, index) => /quality-column-(grade|importance|prose|size|count)$/.test(column.className) ? [widths[index]] : []);
                const date = columns.findIndex(column => column.classList.contains('quality-column-listed'));
                const rows = [...table.tBodies[0].rows].filter(row => !row.hidden);
                const missing = date < 0 ? [] : rows.filter(row => !row.cells[date].dataset.sort).map(row => row.cells[date].textContent.trim());
                const scroller = table.closest('.table-scroll'), dialog = table.closest('dialog');
                const dateRanges = rows.flatMap(row => [...row.querySelectorAll('td:not([hidden]) time')]);
                const datesSingleLine = dateRanges.every(time => getComputedStyle(time).whiteSpace === 'nowrap' && textRects(time).length === 1);
                const gradeGaps = columns.flatMap((column, index) => !column.hidden && /quality-column-(grade|importance)$/.test(column.className)
                    ? [unusedWidth([headings[index], ...rows.map(row => row.cells[index])])] : []);
                let authorDirectory = null;
                if (table.classList.contains('quality-author-directory')) {
                    const originalWidth = table.getBoundingClientRect().width;
                    const cell = rows[0]?.cells[title], link = cell?.querySelector('a');
                    let wraps = false;
                    if (link) {
                        const original = link.textContent, name = 'LongUnbrokenEditorName'.repeat(12);
                        link.textContent = name;
                        const lines = textRects(link), box = cell.getBoundingClientRect();
                        wraps = lines.length > 1 && lines.every(line => line.left >= box.left - 1 && line.right <= box.right + 1);
                        wraps &&= link.textContent === name && Math.abs(table.getBoundingClientRect().width - originalWidth) <= 1;
                        link.textContent = original;
                    }
                    const active = columns.findIndex(column => column.classList.contains('quality-column-active') && !column.hidden);
                    authorDirectory = {fills:originalWidth >= scroller.clientWidth - 1,
                        activeSingleLine:active < 0 || rows.filter(row => row.cells[active].querySelector('time')).every(row => fitsOnOneLine(row.cells[active])),
                        nameHeading:headings[title].textContent.trim(),
                        hasMeasurements:columns.some(column => column.classList.contains('quality-column-prose')),
                        wraps};
                }
                const articleDirectory = table.closest('.analysis-directory');
                const wrapped = [];
                const sortIndicators = headings.every(heading => {
                    const button = heading.querySelector('.ui-table__table__sort-button');
                    if (!button) return true;
                    const active = heading.getAttribute('aria-sort');
                    const suffix = active === 'ascending' ? 'asc' : active === 'descending' ? 'desc' : 'none';
                    const icon = button.querySelector('.ui-table__table__sort-icon');
                    const visible = [...(icon?.querySelectorAll('use') ?? [])].filter(symbol => getComputedStyle(symbol).display !== 'none');
                    return icon?.getAttribute('aria-hidden') === 'true' && visible.length === 1 &&
                        visible[0].getAttribute('href').endsWith('#sort-' + suffix);
                });
                if (articleDirectory) {
                    for (const heading of headings) {
                        const sort = heading.getAttribute('aria-sort');
                        if (heading.querySelector('button')) heading.setAttribute('aria-sort', 'descending');
                        if (!fitsOnOneLine(heading)) wrapped.push(heading.textContent.trim());
                        if (sort === null) heading.removeAttribute('aria-sort');
                        else heading.setAttribute('aria-sort', sort);
                    }
                    const metadataColumns = columns.flatMap((column, index) => /quality-column-(ordinal|grade|importance|listed|prose|size)$/.test(column.className) ? [index] : []);
                    for (const row of rows) {
                        for (const index of metadataColumns) {
                            const cell = row.cells[index];
                            if (!fitsOnOneLine(cell)) wrapped.push(cell.textContent.trim());
                        }
                    }
                }
                const tableStyle = getComputedStyle(table);
                const expectedFont = parseFloat(tableStyle.getPropertyValue('--font-size-small')) * parseFloat(getComputedStyle(document.documentElement).fontSize);
                const compactFont = parseFloat(tableStyle.fontSize) === expectedFont;
                const aligned = rows.every(row => [...row.querySelectorAll('td.analysis-number:not(:first-child)')].every(cell => getComputedStyle(cell).textAlign === 'end'));
                return {kind:table.className, widths, centered: headings.every(cell => getComputedStyle(cell).textAlign === 'center' && (!cell.querySelector('button') || getComputedStyle(cell.querySelector('button')).justifyContent === 'center')), widerTitle: compact.every(width => widths[title] > width * 1.2),
                    localScroll: table.getBoundingClientRect().width <= scroller.clientWidth + 1 || ['auto', 'scroll'].includes(getComputedStyle(scroller).overflowX),
                    fits: document.documentElement.scrollWidth <= innerWidth + 1 && (!dialog || dialog.scrollWidth <= dialog.clientWidth + 1),
                    articleDirectoryFills: !articleDirectory || table.getBoundingClientRect().width >= scroller.clientWidth - 1,
                    articleTitleBounded: !articleDirectory || widths[title] <= 320.5,
                    datesSingleLine, gradeGaps, aligned, compactFont, missing, wrapped, authorDirectory, sortIndicators, missingLabel: ${JSON.stringify(interfaceMessages['quality_analysis.unknown_listing'][locale])}};
            }); })()`);
            assert.ok(tables.length > 0 && tables.every(table => table.centered && table.widerTitle && table.localScroll && table.fits && table.articleDirectoryFills && table.articleTitleBounded), 'article/user names need more room than compact columns and the article directory must fill its scroller: ' + JSON.stringify(tables));
            const wrapped = tables.flatMap(table => table.wrapped);
            assert.deepEqual(wrapped, [], 'article headers and compact values must fit within single-line cells');
            assert.ok(tables.every(table => table.datesSingleLine && table.aligned && table.compactFont && table.gradeGaps.every(gap => Math.abs(gap) <= 3)), 'quality metadata must fit its content with single-line dates and aligned numbers: ' + JSON.stringify(tables));
            assert.ok(tables.every(table => table.sortIndicators), 'sortable headings show the Codex indicator matching their active state');
            assert.ok(tables.every(table => table.missing.every(text => text.includes(table.missingLabel))), 'missing listing dates must use the localized unavailable date label: ' + JSON.stringify(tables));
            const directories = tables.flatMap(table => table.authorDirectory ? [table.authorDirectory] : []);
            assert.ok(directories.every(table => table.fills && table.activeSingleLine && table.nameHeading === interfaceMessages[table.hasMeasurements ? 'quality_analysis.author_filter' : 'quality_analysis.contributors'][locale] && table.wraps), 'author directories must fill the available width, wrap long names and keep timestamps on one line: ' + JSON.stringify(directories));
        };
        const checkQualityText = async phase => {
            const unresolved = await evaluate(`(() => {
                const texts = [document.querySelector('main').innerText];
                for (const element of document.querySelectorAll('main [title], main [aria-label], main svg title')) {
                    if (!element.closest('[hidden]') && (!element.closest('dialog') || element.closest('dialog').open)) {
                        texts.push(element.getAttribute('title') || '', element.getAttribute('aria-label') || '', element.tagName.toLowerCase() === 'title' ? element.textContent : '');
                    }
                }
                return texts.flatMap(text => text.match(/\\{[a-z][a-z0-9_]*\\}/gi) || []);
            })()`);
            assert.deepEqual(unresolved, [], phase + ': visible text, hover text and accessible labels must interpolate every placeholder');
        };
        const checkQualityPagination = async locale => {
            const {states, geometry} = await evaluate(`(async () => {
                const template = ${JSON.stringify(interfaceMessages['reports.page_status'][locale])};
                const expected = (start, end, total) => template.replace('{start}', String(start)).replace('{end}', String(end)).replace('{total}', String(total));
                const states = [], host = document.querySelector('[data-quality-analysis]'), form = document.querySelector('[data-quality-matrix]');
                const boxes = ${pagerControlBoxes.toString()};
                const frame = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                const cells = [...form.querySelectorAll('[data-matrix-cell]')], checked = cells.map(input => input.checked);
                const apply = async () => {
                    form.querySelector('[data-matrix-apply]').click();
                    while (form.dataset.qualityChartsLoading) await new Promise(resolve => setTimeout(resolve, 10));
                };
                cells.forEach(input => input.checked = true); cells[0].dispatchEvent(new Event('change')); await apply();
                const mainPager = host.querySelector('[data-table-pager="articles"]');
                const size = mainPager.querySelector('select'), search = form.querySelector('[data-analysis-search]');
                const record = (name, pager, start, end, total) => states.push({name, actual: pager.querySelector('.ui-table-pager__center').textContent, expected: expected(start, end, total), rows:document.querySelectorAll(pager === mainPager ? '[data-analysis-row]' : '[data-chart-article]').length, expectedRows:total ? end - start + 1 : 0});
                const longerTitle = table => {
                    const height = table.getBoundingClientRect().height;
                    const cell = table.tBodies[0].rows[0].cells[1], link = cell.querySelector('a[href]');
                    const title = '长标题　' + 'UnbrokenArticleTitle'.repeat(12), original = link.textContent;
                    link.textContent = title;
                    const range = document.createRange(); range.selectNodeContents(link);
                    const rects = [...range.getClientRects()], box = cell.getBoundingClientRect();
                    const readable = table.getBoundingClientRect().height > height && rects.length > 1 &&
                        rects.every(rect => rect.left >= box.left - 1 && rect.right <= box.right + 1) &&
                        link.textContent === title && link.tabIndex === 0;
                    return {readable, restore: () => {link.textContent = original;}};
                };
                size.value = '20'; size.dispatchEvent(new Event('change'));
                record('main first', mainPager, 1, 20, 48);
                const mainNext = mainPager.querySelector('[data-page-action="next"]');
                const mainTable = host.querySelector('table');
                const mainTitle = longerTitle(mainTable);
                mainNext.scrollIntoView({block: 'center'});
                mainNext.focus({preventScroll: true});
                await frame();
                const mainBoxes = [boxes(mainPager)];
                mainNext.click(); await frame(); mainBoxes.push(boxes(mainPager));
                mainTitle.restore();
                record('main next', mainPager, 21, 40, 48);
                mainPager.querySelector('[data-page-action="last"]').click();
                await frame(); mainBoxes.push(boxes(mainPager));
                record('main last', mainPager, 41, 48, 48);
                const pageInput = mainPager.querySelector('.quality-page-number input');
                pageInput.value = '2'; pageInput.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', bubbles:true, cancelable:true}));
                await frame(); mainBoxes.push(boxes(mainPager));
                record('typed page number', mainPager, 21, 40, 48);
                size.value = '50'; size.dispatchEvent(new Event('change'));
                record('main larger page', mainPager, 1, 48, 48);
                size.value = '20'; size.dispatchEvent(new Event('change'));
                mainPager.querySelector('[data-page-action="next"]').click(); host.querySelector('thead th:nth-child(2) button').click();
                record('main sort resets page', mainPager, 1, 20, 48);
                search.value = 'No matching article for pagination audit'; search.dispatchEvent(new Event('input'));
                await apply();
                record('main empty', mainPager, 0, 0, 0);
                states.at(-1).footer = !mainPager.hidden && [...mainPager.querySelectorAll('button')].every(button => button.disabled);
                const regex = form.querySelector('[data-analysis-regex]');
                regex.checked = true; regex.dispatchEvent(new Event('change'));
                search.value = '^.*$'; search.dispatchEvent(new Event('input'));
                await apply();
                record('regex matches all titles', mainPager, 1, 20, 48);
                search.value = '['; search.dispatchEvent(new Event('input'));
                await apply();
                record('invalid regex', mainPager, 1, 20, 48);
                const error = form.querySelector('[data-analysis-regex-error]');
                states.at(-1).invalid = search.getAttribute('aria-invalid') === 'true' &&
                    search.parentElement.classList.contains('cdx-text-input--status-error') &&
                    search.getAttribute('aria-describedby') === error.id && !error.hidden && document.activeElement === search;
                regex.checked = false; regex.dispatchEvent(new Event('change'));
                states.at(-1).cleared = !search.hasAttribute('aria-invalid') && !search.hasAttribute('aria-describedby') &&
                    !search.parentElement.classList.contains('cdx-text-input--status-error') && error.hidden;
                search.value = ''; search.dispatchEvent(new Event('input'));
                await apply();
                const oldImportance = host.analysisRows.map(row => row.dataset.importance);
                const trigger = document.querySelector('[data-chart-group="importance"][data-chart-value="High"]');
                const dialog = document.getElementById('analysis-chart-articles');
                const open = () => trigger.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true}));
                const chartPager = dialog.querySelector('[data-table-pager="chart"]');
                const chartSize = chartPager.querySelector('select'); chartSize.value = '20';
                host.analysisRows.forEach((row, index) => row.dataset.importance = index < 4 ? 'High' : 'Low'); open();
                record('sector four rows', chartPager, 1, 4, 4); dialog.close();
                host.analysisRows.forEach(row => row.dataset.importance = 'High'); open();
                record('sector first', chartPager, 1, 20, 48);
                const chartTable = dialog.querySelector('table');
                const chartTitle = longerTitle(chartTable);
                const chartNext = chartPager.querySelector('[data-page-action="next"]');
                chartNext.scrollIntoView({block: 'center'});
                chartNext.focus({preventScroll: true});
                const chartViewport = dialog.querySelector('.ui-dialog__body');
                const chartInView = [];
                const chartLayout = () => {
                    const pagerTop = chartPager.getBoundingClientRect().top;
                    const viewport = chartViewport.getBoundingClientRect();
                    chartInView.push([...chartPager.querySelectorAll('[data-page-action]')].every(control => {
                        const bounds = control.getBoundingClientRect();
                        const center = bounds.top + bounds.height / 2;
                        return center >= viewport.top && center <= viewport.bottom;
                    }));
                    // When the whole table fits, the centered dialog may shrink around its footer.
                    return boxes(chartPager).map(([x, y, width, height]) => [x, y - pagerTop, width, height]);
                };
                await frame();
                const chartBoxes = [chartLayout()];
                chartNext.click(); record('sector next', chartPager, 21, 40, 48);
                await frame(); chartBoxes.push(chartLayout());
                chartTitle.restore();
                chartPager.querySelector('[data-page-action="last"]').click(); record('sector last', chartPager, 41, 48, 48);
                await frame(); chartBoxes.push(chartLayout());
                chartPager.querySelector('[data-page-action="previous"]').click();
                await frame(); chartBoxes.push(chartLayout());
                chartSize.value = '50'; chartSize.dispatchEvent(new Event('change'));
                record('sector larger page', chartPager, 1, 48, 48);
                chartSize.value = '20'; chartSize.dispatchEvent(new Event('change')); chartPager.querySelector('[data-page-action="next"]').click();
                dialog.querySelector('thead th:nth-child(2) button').click(); record('sector sort resets page', chartPager, 1, 20, 48); dialog.close();
                host.analysisRows.forEach(row => row.dataset.importance = 'Low'); open();
                record('sector empty', chartPager, 0, 0, 0); dialog.close();
                host.analysisRows.forEach((row, index) => row.dataset.importance = oldImportance[index]);
                cells.forEach((input, index) => input.checked = checked[index]); cells[0].dispatchEvent(new Event('change')); await apply();
                return {states, geometry:[{kind:'article list', boxes:mainBoxes, readable:mainTitle.readable},
                    {kind:'chart dialog', boxes:chartBoxes, readable:chartTitle.readable, inView:chartInView.every(Boolean)}]};
            })()`);
            assert.ok(states.length === 16 && states.every(state => state.actual === state.expected && state.rows === state.expectedRows), 'localized article ranges must report matching rows across paging, page size, sort and empty states: ' + JSON.stringify(states));
            assert.equal(states.find(state => state.name === 'main empty').footer, true);
            assert.equal(states.find(state => state.name === 'invalid regex').invalid, true);
            assert.equal(states.find(state => state.name === 'invalid regex').cleared, true);
            for (const sample of geometry) {
                assert.equal(sample.readable, true, `${sample.kind} must show the full long linked title in the table`);
                if (sample.inView !== undefined) assert.equal(sample.inView, true, 'chart footer controls remain on screen after changing pages');
                assertStablePager(sample.boxes[0], sample.boxes.slice(1), sample.kind);
            }
        };
        const checkQualityAuthorPagers = async locale => {
            const states = await evaluate(`(() => {
                const template = ${JSON.stringify(interfaceMessages['reports.page_status'][locale])}, states = [];
                for (const host of document.querySelectorAll('[data-quality-authorship-table]')) {
                    if (!host.getBoundingClientRect().width || !host.querySelector('.ui-table-pager')) continue;
                    const status = host.querySelector('.ui-table-pager__center'), size = host.querySelector('.ui-table-pager select');
                    const record = () => {
                        const rows = [...host.querySelectorAll('tbody tr')].filter(row => row.dataset.cohort !== '0'), visible = rows.filter(row => !row.hidden);
                        const start = visible.length ? visible[0].cells[0].textContent.trim() : '0', end = visible.length ? visible.at(-1).cells[0].textContent.trim() : '0';
                        states.push({actual: status.textContent, expected: template.replace('{start}', start).replace('{end}', end).replace('{total}', String(rows.length))});
                    };
                    record(); const previous = size.value; size.value = '20'; size.dispatchEvent(new Event('change')); record();
                    size.value = previous; size.dispatchEvent(new Event('change'));
                }
                return states;
            })()`);
            assert.ok(states.every(state => state.actual === state.expected), 'author detail ranges must match visible ordinals and eligible totals: ' + JSON.stringify(states));
        };
        const checkDistributionLayout = async (locale, chineseDirectory = true) => {
            assert.equal(await evaluate(`document.querySelectorAll('#analysis-distribution [data-column-settings], #analysis-years [data-column-settings]').length`),
                0, 'distribution legends and year charts keep a fixed layout without table settings');
            assert.ok(await evaluate(`[...document.querySelectorAll('.analysis-mini-violin')].every(svg =>
                svg.getAttribute('aria-label') && !svg.querySelector('a, [data-chart-group], [aria-haspopup], [tabindex]') &&
                !svg.matches('[data-chart-group], [aria-haspopup], [tabindex]') &&
                getComputedStyle(svg.querySelector('[data-statistic]') || svg).cursor !== 'pointer')`),
                'violin plots describe lengths without links, dialog prompts or a clickable cursor');
            const panels = await evaluate(`[...document.querySelectorAll('.analysis-pie-panel table')].map(table => {
                const headers = [...table.tHead.rows[0].cells];
                const [grade, count, plot] = headers.map(cell => cell.getBoundingClientRect().width);
                const fits = table.parentElement.scrollWidth <= table.parentElement.clientWidth + 1 &&
                    [...table.querySelectorAll('th, td.analysis-number')].every(cell => cell.scrollWidth <= cell.clientWidth + 1);
                const centered = headers.every(cell => getComputedStyle(cell).textAlign === 'center');
                return {heading: headers[2].textContent.trim(), grade, count, plot, fits, centered};
            })`);
            assert.ok(panels.length === 2 && panels.every(({heading, grade, count, plot, fits, centered}) =>
                heading === interfaceMessages['quality_analysis.length_distribution'][locale] && centered && fits && plot > grade + count),
                'The distribution tables center their headings and leave most of the width for the plot: ' + JSON.stringify(panels));
            assert.equal(await evaluate(`document.querySelectorAll('.analysis-pie-key[data-grade-share]').length`),
                chineseDirectory ? 2 : 0, 'Both Chinese distribution tables use parenthesized shares');
            if (chineseDirectory) {
                const grouped = await evaluate(`(() => {
                    const shareFormat = ${JSON.stringify(interfaceMessages['quality_analysis.grouped_grade_share'][locale])};
                    const previous = document.activeElement;
                    const hints = [...document.querySelectorAll('[data-prose-articles] .analysis-prose-heading [role="img"]')].map(help => {
                        help.focus({preventScroll: true});
                        const heading = help.parentElement, range = document.createRange();
                        range.setStart(heading, 0);
                        range.setEndBefore(help);
                        const label = range.getBoundingClientRect(), icon = help.getBoundingClientRect();
                        const box = heading.getBoundingClientRect();
                        const centered = getComputedStyle(heading).justifyContent === 'center' && label.right <= icon.left &&
                            (range.getClientRects().length > 1 || Math.abs(label.left + icon.right - box.left - box.right) <= 2);
                        return {label: help.getAttribute('aria-label'), centered,
                            focused: document.activeElement === help && getComputedStyle(help, '::after').content !== 'none'};
                    });
                    if (previous === document.body) document.activeElement.blur();
                    else previous.focus({preventScroll: true});
                    const counts = [...document.querySelectorAll('[data-grade-share] .analysis-count')];
                    const sameLine = counts.length > 0 && counts.every(count => {
                        const share = count.querySelector('small');
                        const countStyle = getComputedStyle(count), shareStyle = getComputedStyle(share);
                        const label = share.textContent.trim();
                        const percentage = label.match(/\\d+\\.\\d%/)?.[0];
                        return countStyle.whiteSpace === 'nowrap' && percentage && label === shareFormat.replace('{share}', percentage).trim() &&
                            parseFloat(shareStyle.fontSize) < parseFloat(countStyle.fontSize) && shareStyle.color !== countStyle.color;
                    });
                    return {hints, sameLine};
                })()`);
                assert.deepEqual(grouped, {
                    hints: Array(2).fill({label: interfaceMessages['quality_analysis.article_prose_hint'][locale],
                        focused: true, centered: true}), sameLine: true,
                }, 'Both Chinese length headings center their trailing help icon and show the hint on focus');
            }
        };
        const checkQualityDistributions = async (phase, renderer = 'browser') => {
            await evaluate(`(async () => {
                const deadline = performance.now() + 30000;
                while (document.querySelector('[data-quality-charts-loading="1"]')) {
                    if (performance.now() > deadline) throw new Error('Applying figure filters did not finish');
                    await new Promise(resolve => setTimeout(resolve, 20));
                }
            })()`);
            const state = await evaluate(`(() => {
                const renderer = ${JSON.stringify(renderer)};
                const form = document.querySelector('[data-quality-matrix]'), metadata = form.qualityMetadata;
                const checked = new Set([...form.querySelectorAll('[data-matrix-cell]:checked')].map(input => input.dataset.grade + '/' + input.dataset.importance));
                const violins = [...document.querySelectorAll('.analysis-mini-violin')].map(svg => {
                    const outline = svg.querySelector('.analysis-violin-density');
                    if (outline && getComputedStyle(outline).stroke === 'none') return false;
                    const [group, code] = svg.closest('[data-quality-length]').dataset.qualityLength.split(':');
                    if (code !== svg.dataset.analysisViolin) return false;
                    if (!metadata) return svg.dataset.chartRenderer === renderer && Boolean(svg.getAttribute('aria-label'));
                    const cells = metadata.cells.filter(cell => checked.has(cell.grade + '/' + cell.importance) &&
                        cell[group] === code && (metadata.grade_groups?.[cell.grade] ?? cell.grade) === cell.grade);
                    const sample = cells.flatMap(cell => cell.histogram.flatMap(item => Array(item.count).fill(item.value))).sort((a,b) => a-b);
                    const percentile = p => { const position = (sample.length - 1) * p; return sample[Math.floor(position)] + (sample[Math.ceil(position)] - sample[Math.floor(position)]) * (position % 1); };
                    const values = !sample.length ? {} : sample[0] === sample.at(-1) ? {length:sample[0]} : {
                        minimum:sample[0], maximum:sample.at(-1), mean:sample.reduce((sum,value) => sum+value,0)/sample.length,
                        ...(sample.length >= 3 ? {p50:percentile(.5)} : {}),
                        ...(sample.length >= 4 ? {p25:percentile(.25), p75:percentile(.75)} : {})};
                    const marks = [...svg.querySelectorAll('[data-statistic]')];
                    return svg.dataset.chartRenderer === renderer && Boolean(svg.getAttribute('aria-label'))
                        && marks.length === Object.keys(values).length && marks.every(mark => Math.abs(Number(mark.dataset.value) - values[mark.dataset.statistic]) < .001 && Boolean(mark.getAttribute('aria-label')));
                });
                const plots = [...document.querySelectorAll('[data-quality-chart] > svg')];
                const baseline = document.querySelector('.analysis-year-axis'), grid = document.querySelector('.analysis-year-grid');
                return {baseline:baseline && grid && getComputedStyle(baseline).stroke !== getComputedStyle(grid).stroke,
                    figures:plots.length === 3 && plots.every(svg => svg.dataset.chartRenderer === renderer),
                    violins:violins.length > 0 && violins.every(Boolean), fits:document.documentElement.scrollWidth <= innerWidth + 1};
            })()`);
            assert.deepEqual(state, {baseline:true, figures:true, violins:true, fits:true}, phase + ': figures must preserve saved statistic values and fit the page');
            await checkQualityText(phase);
        };
        const inputCapabilities = await evaluate(`({
            hover: matchMedia('(hover: hover)').matches,
            finePointer: matchMedia('(pointer: fine)').matches
        })`);
        assert.deepEqual(inputCapabilities, {hover: true, finePointer: true}, "interface checks require emulated desktop mouse input");
        const press = async (key, virtual, modifiers = 0) => {
            // Enter needs its character event for Chromium's native summary activation.
            const code = key === " " ? "Space" : key;
            await call("Input.dispatchKeyEvent", { type: "keyDown", key, code, windowsVirtualKeyCode: virtual, modifiers, ...(key === "Enter" ? { text: "\r" } : {}) }, sessionId);
            await call("Input.dispatchKeyEvent", { type: "keyUp", key, code, windowsVirtualKeyCode: virtual, modifiers }, sessionId);
        };
        const checkReaderTooltips = async (surface, mode) => {
            const scroll = await evaluate('window.scrollY');
            const touch = mode === 'touch';
            const hover = mode === 'hover';
            const controls = surface === 'home' ? ['reason', 'participants', 'time'] : ['time'];
            try {
                if (touch) await call('Emulation.setTouchEmulationEnabled', {enabled: true, maxTouchPoints: 1}, sessionId);
                for (const suffix of controls) {
                    const trigger = suffix === 'time' ? '.discussion-card time:has(a.review-timestamp) > button' :
                        `#project-activity button[popovertarget$="-${suffix}"]`;
                    const button = `document.querySelector('${trigger}')`;
                    const popup = `${button}.popoverTargetElement`;
                    const open = `${popup}.matches(':popover-open')`;
                    assert.equal(await evaluate(open), false, `${suffix} starts closed`);
                    const point = await evaluate(`(() => {
                        const button = ${button};
                        button.scrollIntoView({block: 'center', behavior: 'instant'});
                        const box = button.getBoundingClientRect();
                        return {x: box.left + box.width / 2, y: box.top + box.height / 2};
                    })()`);
                    if (touch) {
                        await call('Input.dispatchTouchEvent', {type: 'touchStart', touchPoints: [point]}, sessionId);
                        await call('Input.dispatchTouchEvent', {type: 'touchEnd', touchPoints: []}, sessionId);
                        await evaluate('new Promise(resolve => requestAnimationFrame(resolve))');
                    } else if (hover) {
                        await call('Input.dispatchMouseEvent', {type: 'mouseMoved', ...point}, sessionId);
                    } else {
                        await evaluate(`(() => {
                            const button = ${button};
                            const before = [...button.closest('li').querySelectorAll('a')].filter(link =>
                                link.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING);
                            before.at(-1).focus();
                        })()`);
                        await press('Tab', 9);
                        assert.equal(await evaluate(`${button}.matches(':focus-visible')`), true, 'the tooltip trigger has visible keyboard focus');
                        if (mode === 'native') await press('Enter', 13);
                    }
                    assert.equal(await evaluate(open), true, `${mode} opens the ${suffix} tooltip`);
                    const box = await evaluate(`(() => {
                        const {left, right, top, bottom} = ${popup}.getBoundingClientRect();
                        return {left, right, top, bottom, width: innerWidth, height: innerHeight};
                    })()`);
                    assert.ok(box.left >= 0 && box.right <= box.width && box.top >= 0 && box.bottom <= box.height,
                        `${mode} ${suffix} tooltip fits the viewport: ${JSON.stringify(box)}`);
                    if (suffix === 'reason' && (hover || touch)) {
                        const shot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
                        fs.writeFileSync(path.join(outputRoot, `activity-tooltip-${mode}.png`), Buffer.from(shot.data, 'base64'));
                    }
                    if (hover) {
                        await call('Input.dispatchMouseEvent', {
                            type: 'mouseMoved', x: (box.left + box.right) / 2, y: (box.top + box.bottom) / 2,
                        }, sessionId);
                        assert.equal(await evaluate(open), true, 'moving onto the tooltip keeps it open');
                        await call('Input.dispatchMouseEvent', {type: 'mouseMoved', x: 0, y: 0}, sessionId);
                    } else {
                        await press('Escape', 27);
                    }
                    assert.equal(await evaluate(open), false, `${mode} can dismiss the ${suffix} tooltip`);
                    if (suffix === 'time' && hover) {
                        const link = `${button}.parentElement.querySelector('a')`;
                        const point = await evaluate(`(() => {
                            const box = ${link}.getBoundingClientRect();
                            return {x: box.left + box.width / 2, y: box.top + box.height / 2};
                        })()`);
                        await call('Input.dispatchMouseEvent', {type: 'mouseMoved', ...point}, sessionId);
                        assert.equal(await evaluate(open), false, 'hovering the comment link leaves its own wiki title in charge');
                        assert.equal(await evaluate(`getComputedStyle(${link}).textDecorationLine`), 'underline');
                        const label = await evaluate(`(() => {
                            const time = document.querySelector('[data-review-event="started"] time');
                            time.scrollIntoView({block: 'center', behavior: 'instant'});
                            const range = document.createRange();
                            range.selectNodeContents(time.firstChild);
                            const box = range.getBoundingClientRect();
                            return {x: box.left + box.width / 2, y: box.top + box.height / 2};
                        })()`);
                        await call('Input.dispatchMouseEvent', {type: 'mouseMoved', ...label}, sessionId);
                        assert.equal(await evaluate(`Boolean(document.querySelector('[data-review-event="started"] :popover-open'))`), false,
                            'hovering the plain opening label leaves the popover closed');
                        await call('Input.dispatchMouseEvent', {type: 'mouseMoved', x: 0, y: 0}, sessionId);
                    }
                }
            } finally {
                if (touch) await call('Emulation.setTouchEmulationEnabled', {enabled: false}, sessionId);
                await evaluate(`(() => {
                    document.querySelectorAll('.reader-layout :popover-open').forEach(popup => popup.hidePopover());
                    document.activeElement.blur();
                    window.scrollTo({top: ${scroll}, behavior: 'instant'});
                })()`);
            }
        };
        const maintenanceSection = 'section[aria-labelledby="template-correspondence"]';
        const waitForMaintenancePage = async page => {
            const ready = await evaluate(`(async () => {
                const deadline = performance.now() + 5000;
                while (performance.now() < deadline) {
                    const pager = document.querySelector('${maintenanceSection} .ui-table-pager');
                    if (pager?.querySelector('.ui-table-pager__range')?.textContent.trim() &&
                        pager.querySelector('input[type="number"]')?.value === '${page}') return true;
                    await new Promise(resolve => requestAnimationFrame(resolve));
                }
                return false;
            })()`);
            assert.equal(ready, true, `template correspondence must finish displaying page ${page}`);
        };
        const checkMaintenanceCorrespondence = async paged => {
            const expected = maintenanceCategories.map((row, index) => [String(index + 1), ...row]);
            const readVisible = `(() => {
                const visible = node => node.checkVisibility({visibilityProperty: true});
                return [...document.querySelectorAll('${maintenanceSection} table tbody tr')].filter(visible).map(row => [
                    row.cells[0].textContent.trim(),
                    row.cells[1].textContent.trim(),
                    [...row.cells[2].querySelectorAll('a')].filter(visible).map(link => [link.textContent.trim(), link.href]),
                ]);
            })()`;
            if (!paged) {
                assert.deepEqual(await evaluate(readVisible), expected,
                    'the full task and category correspondence is readable without JavaScript');
                return;
            }
            const next = `${maintenanceSection} [data-page-action="next"]`;
            let page = 1;
            let offset = 0;
            while (offset < maintenanceCategories.length) {
                const rows = await evaluate(readVisible);
                assert.ok(rows.length, `template correspondence must show rows after row ${offset}`);
                assert.deepEqual(rows, expected.slice(offset, offset + rows.length),
                    `template correspondence must link the configured categories after row ${offset}`);
                offset += rows.length;
                if (offset < maintenanceCategories.length) {
                    assert.equal(await evaluate(`(() => {
                        const button = document.querySelector('${next}');
                        button?.focus();
                        return document.activeElement === button;
                    })()`), true, 'the keyboard can reach the next page of template correspondence');
                    await press('Enter', 13);
                    page++;
                    await waitForMaintenancePage(page);
                }
            }
            assert.equal(await evaluate(`document.querySelector('${next}')?.disabled`), true,
                'the pager stops after the last configured task');
            await evaluate(`document.querySelector('${maintenanceSection} [data-page-action="first"]').click();
                document.activeElement.blur();`);
            await waitForMaintenancePage(1);
        };
        let accordionForcedColorsChecked = false;
        const checkAccordionChevron = async () => {
            const visible = "[...document.querySelectorAll('details.cdx-accordion')].find(node => node.querySelector('summary').checkVisibility())";
            const icon = await evaluate(`(() => {
                const accordion = ${visible};
                if (!accordion) return null;
                const summary = accordion.querySelector('summary');
                const opened = accordion.open;
                const initial = getComputedStyle(summary, '::before').transform;
                accordion.open = !opened;
                getComputedStyle(summary, '::before').transform;
                for (const animation of summary.getAnimations({subtree: true})) animation.finish();
                const style = getComputedStyle(summary, '::before');
                const value = {asset: style.maskImage !== 'none' ? style.maskImage : style.backgroundImage,
                    visible: parseFloat(style.width) > 0 && parseFloat(style.height) > 0,
                    rotates: style.transform !== initial};
                accordion.open = opened;
                getComputedStyle(summary, '::before').transform;
                for (const animation of summary.getAnimations({subtree: true})) animation.finish();
                return value;
            })()`);
            if (!icon) return;
            assert.match(icon.asset, /\/codex-select\.svg["')]/, 'Accordion chevron must use the local SVG');
            assert.equal(icon.asset.includes('data:'), false, 'Accordion chevron must obey image CSP');
            assert.ok(icon.visible && icon.rotates, 'Accordion chevron must remain visible and rotate on expansion');
            if (!accordionForcedColorsChecked) {
                await call('Emulation.setEmulatedMedia', {features: [{name: 'forced-colors', value: 'active'}]}, sessionId);
                try {
                    const forced = await evaluate(`(() => {
                        const style = getComputedStyle(${visible}.querySelector('summary'), '::before');
                        return {asset: style.maskImage, color: style.backgroundColor, adjustment: style.forcedColorAdjust};
                    })()`);
                    assert.match(forced.asset, /\/codex-select\.svg["')]/);
                    assert.notEqual(forced.color, 'rgba(0, 0, 0, 0)', 'Forced-color chevron must retain its system foreground');
                    assert.equal(forced.adjustment, 'none');
                    accordionForcedColorsChecked = true;
                } finally {
                    await call('Emulation.setEmulatedMedia', {features: []}, sessionId);
                }
            }
        };
        const checkSemantics = async () => {
            assert.deepEqual(await evaluate('window.aranamiCspViolations || []'), [], 'page violated its content security policy');
            if (await evaluate("Boolean(document.querySelector('details.cdx-accordion'))")) await checkAccordionChevron();
            const document = await evaluate(`(() => ({
                main: document.querySelectorAll('main#main').length,
                titles: document.querySelectorAll('h1').length,
                mainTitle: Boolean(document.querySelector('main h1')),
                skipTarget: document.querySelector('a.skip')?.getAttribute('href'),
                unnamedNavigation: [...document.querySelectorAll('nav')].filter(nav => !nav.getAttribute('aria-label') && !nav.getAttribute('aria-labelledby')).length,
                brokenContents: [...document.querySelectorAll('.page-toc a[href^="#"]')].filter(link => !document.getElementById(link.hash.slice(1))).map(link => link.hash),
                unlabelledControls: [...document.querySelectorAll('input:not([type=hidden]), select')].filter(control => !control.labels?.length && !control.getAttribute('aria-label') && !control.getAttribute('aria-labelledby')).map(control => control.outerHTML),
                forms: [...document.forms].map(form => ({method: form.method, action: form.getAttribute('action'), submit: Boolean(form.querySelector('button[type=submit], input[type=submit]')), issueSelection: form.hasAttribute('data-newsletter-issue-form'), dateSelection: form.matches('.newsletter-date-controls'), pageSize: form.matches('.page-size[data-auto-submit]'), qualityFilter: form.hasAttribute('data-quality-matrix') || form.hasAttribute('data-authorship-basis')}))
            }))()`);
            assert.equal(document.main, 1, "missing or duplicate main landmark");
            assert.equal(document.titles, 1, "missing or duplicate page heading");
            assert.equal(document.mainTitle, true, "page heading outside main landmark");
            assert.equal(document.skipTarget, "#main", "skip link does not reach main");
            assert.equal(document.unnamedNavigation, 0, "unnamed navigation landmark");
            assert.deepEqual(document.brokenContents, [], "contents links missing sections");
            assert.deepEqual(document.unlabelledControls, [], "form controls lack accessible labels");
            assert.deepEqual(await evaluate(`(${formSpacingProblems})()`), [], "form layout must follow Codex spacing");
            const numberProblems = await evaluate(`(() => {
                const problems = [];
                for (const table of document.querySelectorAll('table.numbered-table')) {
                    if (!table.checkVisibility()) continue;
                    const header = table.tHead?.rows[0]?.cells[0];
                    const name = table.caption?.textContent.trim() || table.className;
                    if (!header?.classList.contains('row-number') || header.textContent.trim() !== '#') {
                        problems.push(name + ' is missing its index heading');
                    }
                    let previous = null;
                    for (const body of table.tBodies) for (const row of body.rows) {
                        if (row.hidden || row.cells.length <= 1) continue;
                        const index = row.cells[0];
                        const number = Number(index.textContent.replace(/\\s/g, ''));
                        const title = row.querySelector('th[scope="row"]:not(.row-number)');
                        if (!index.classList.contains('row-number') || getComputedStyle(index).fontWeight !== '700' ||
                            number < 1 || !Number.isInteger(number) || (previous !== null && number !== previous + 1) ||
                            (title && getComputedStyle(title).fontWeight !== '400')) {
                            problems.push(name + ' has an invalid index or row title');
                            break;
                        }
                        previous = number;
                    }
                }
                return problems;
            })()`);
            assert.deepEqual(numberProblems, [], 'Paginated row indexes are bold and sequential and row titles use regular weight');
            for (const form of document.forms) {
                assert.equal(form.method, "get", "read-only controls require native GET forms");
                assert.ok(form.action?.startsWith("/"), "form needs a local action");
                assert.ok(form.submit || form.issueSelection || form.dateSelection || form.pageSize || form.qualityFilter, "form needs a native submit control or enhanced selection navigation");
            }
        };
        const checkHomeIntroduction = async () => {
            const intro = await evaluate(`(() => {
                const excerpt = document.querySelector('.ranking-list .article-extract');
                return {visible: excerpt.checkVisibility({contentVisibilityAuto: true}),
                    unclipped: excerpt.scrollHeight <= excerpt.clientHeight + 1,
                    fitsPanel: !matchMedia('(width < 900px)').matches ||
                        Math.abs(excerpt.getBoundingClientRect().width - excerpt.parentElement.clientWidth) <= 1,
                    disclosure: Boolean(excerpt.closest('details')), length: excerpt.textContent.trim().length};
            })()`);
            assert.ok(intro.visible && intro.unclipped && !intro.disclosure && intro.length > 240, 'long saved introductions appear in full on the page');
            assert.ok(intro.fitsPanel, 'stacked panels use the available width for article excerpts');
        };
        const checkReviewTimeTreatment = async (locale, scripting = true) => {
            const indicators = await evaluate(`Array.from(document.querySelectorAll('.reader-metadata [data-review-event]'), item => {
                const time = item.querySelector(':scope > time.review-date');
                const link = time?.querySelector(':scope > a.review-timestamp');
                const button = time.querySelector(':scope > button');
                const popup = button.popoverTargetElement;
                return {event: item.dataset.reviewEvent, text: time.textContent.trim(), value: time.dateTime, title: popup.textContent,
                    wrapped: item.contains(popup) && !time.title && !button.title && !button.querySelector('a') &&
                        button.getAttribute('aria-describedby') === popup.id && popup.getAttribute('role') === 'tooltip',
                    elapsed: button.textContent,
                    dotted: getComputedStyle(time).textDecorationLine === 'none' &&
                        getComputedStyle(button).textDecorationLine === 'underline' &&
                        getComputedStyle(button).textDecorationStyle === 'dotted',
                    links: item.querySelectorAll('a').length,
                    link: link && {text: link.textContent, href: link.href, title: link.title, cursor: getComputedStyle(link).cursor,
                        hint: link.getAttribute('aria-describedby')}};
            })`);
            assert.ok(indicators.some(item => item.event === 'started') && indicators.some(item => item.link),
                'the fixture covers a start time and at least one linked latest comment');
            for (const item of indicators) {
                const label = interfaceMessages['reviews.' + item.event + '_label'][locale];
                assert.ok(item.wrapped && item.dotted && item.elapsed, 'only the elapsed time has a dotted underline');
                assert.equal(item.text, label + interfaceMessages['reviews.time_separator'][locale] + item.elapsed);
                assert.ok(item.title.includes(item.value.slice(0, 16).replace('T', ' ')), 'the time tooltip retains the absolute source time');
                assert.equal(item.links, Number(Boolean(item.link)), 'at most the comment action is linked');
                if (item.link) {
                    assert.equal(item.event, 'replied');
                    assert.ok(item.link.href.includes('#c-'), 'the comment action links to the recorded comment');
                    assert.equal(item.link.text, label);
                    if (scripting) assert.match(item.link.title, /^w:zh:[^\n]+$/, 'the comment link has an ordinary wiki title');
                    else assert.equal(item.link.title, '');
                    assert.equal(item.link.cursor, 'pointer');
                    assert.equal(item.link.hint, null, 'the time popover only describes the elapsed time');
                }
            }
        };
        const checkAboutCredits = async locale => {
            const credits = await evaluate(`(() => {
                const list = document.querySelector('.about-credits');
                const artwork = list.querySelector(':scope > li > a[href$="Tsunami_by_hokusai_19th_century.jpg"]');
                const alerts = list.querySelector(':scope > li > a[href="https://github.com/shizhao/alertlive"]');
                const paper = list.querySelector(':scope > li > a[href="https://doi.org/10.1145/2566486.2568026"]');
                const petScan = list.querySelector(':scope > li > a[href="https://petscan.toolforge.org/"]');
                return {tag: list.tagName, items: list.querySelectorAll(':scope > li').length,
                    cards: list.querySelectorAll('.ui-card').length, alerts: alerts?.textContent,
                    method: paper?.parentElement.textContent.trim(),
                    design: petScan?.parentElement.textContent.trim(),
                    artwork: artwork?.textContent,
                    publicDomain: artwork?.parentElement.textContent.includes(${JSON.stringify(interfaceMessages['about.public_domain'][locale])})};
            })()`);
            assert.deepEqual(credits, {tag: 'UL', items: 11, cards: 0, alerts: 'Alertlivebot',
                method: interfaceMessages['about.authorship_method'][locale] + ' · WikiWho · Fabian Flöck & Maribel Acosta (2014)',
                design: interfaceMessages['about.advanced_condition_design'][locale] + ' · PetScan · Magnus Manske',
                artwork: interfaceMessages['about.logo_artwork_title'][locale], publicDomain: true},
                'the credits identify the artwork, Alertlivebot, WikiWho method and PetScan interface');
        };
        const checkServerSummary = async locale => {
            const status = await evaluate(`(() => {
                const panel = document.getElementById('live-server-status');
                const summary = panel.querySelector('#server-runtime');
                const version = summary.querySelector('a');
                return {
                    tags: [...panel.children].map(node => node.tagName),
                    version: version.href,
                    text: summary.textContent,
                    started: summary.querySelector('[data-clock="uptime"]').dataset.startedAt,
                    labels: [...panel.querySelectorAll('ul a')].map(link => link.textContent),
                    retired: Boolean(document.querySelector('#dataset-updates-current, #dataset-updates-previous')),
                };
            })()`);
            assert.deepEqual(status.tags, ['H2', 'P', 'UL']);
            assert.equal(status.version, 'https://github.com/For-Each-Next/wp-aranami/releases/tag/v2026.1130.0');
            assert.match(status.text, /2026-10-16 08:56/);
            assert.equal(status.started, '2026-10-16T08:56:00Z');
            assert.deepEqual(status.labels, ['account', 'maintainers', 'kubernetes', 'grafana', 'sal', 'toolviews'].map(
                key => interfaceMessages['server.links.' + key][locale],
            ));
            assert.equal(status.retired, false);
        };
        const checkContents = async (surface, locale) => {
            const checkVertical = async selector => {
                const lists = await evaluate(`(() => [...document.querySelectorAll('${selector} ul')].map(list => {
                    const items = [...list.children].filter(item => item.tagName === 'LI');
                    const boxes = items.map(item => item.getBoundingClientRect());
                    const leftEdges = [...list.querySelectorAll(':scope > li > a')].map(link => link.getBoundingClientRect().left);
                    const parentEdge = list.parentElement.querySelector(':scope > a')?.getBoundingClientRect().left;
                    return {display: getComputedStyle(list).display, items: items.every(item => getComputedStyle(item).display === 'block'), vertical: boxes.every((box, index) => index === 0 || box.top >= boxes[index - 1].bottom - 1),
                        aligned: leftEdges.every(left => Math.abs(left - leftEdges[0]) < 1),
                        indented: parentEdge === undefined || leftEdges.every(left => left > parentEdge + 1)};
                }))()`);
                assert.ok(lists.length > 0 && lists.every(list => list.display === 'block' && list.items && list.vertical), "contents entries must flow vertically at every width");
                assert.ok(lists.every(list => list.aligned && list.indented), "contents entries must align with their peers and indent below parent sections");
            };
            const navigation = await evaluate(`(() => {
                const desktop = document.querySelector('.contents-desktop');
                const mobile = document.querySelector('.contents-mobile');
                const summary = mobile.querySelector('summary');
                const brand = document.querySelector('.masthead .brand');
                const icon = summary.getBoundingClientRect();
                const logo = brand.getBoundingClientRect();
                const visible = element => element.getBoundingClientRect().height > 0;
                const outlines = [desktop, mobile.querySelector('.page-toc')].map(nav => ({
                    rootLists: nav.querySelectorAll(':scope > ul').length,
                    topLabel: nav.querySelector(':scope > ul > li:first-child > a[href="#page-top"]')?.textContent.trim(),
                    entries: [...nav.querySelectorAll('li > a')].map(link => [link.hash,
                        link.closest('li').parentElement.parentElement.closest('li')?.querySelector(':scope > a')?.hash ?? null]),
                }));
                return {desktop: visible(desktop), mobile: visible(mobile), open: mobile.open, outlines,
                    contentsLabel: summary.getAttribute('aria-label'),
                    iconOnly: Boolean(summary.querySelector('svg[aria-hidden="true"]')) && !summary.textContent.trim() &&
                        getComputedStyle(summary, '::after').display === 'none',
                    besideLogo: mobile.parentElement === brand.parentElement && icon.right <= logo.left &&
                        Math.abs(icon.top + icon.bottom - logo.top - logo.bottom) < 2,
                    topTarget: Boolean(document.getElementById('page-top'))};
            })()`);
            assert.equal(navigation.topTarget, true, "the page-top entry must have a destination");
            assert.equal(navigation.outlines.length, 2, "desktop and mobile must each have a contents menu");
            const [outline, mobileOutline] = navigation.outlines;
            assert.deepEqual(outline, mobileOutline, "desktop and mobile must share the same contents hierarchy");
            assert.equal(outline.rootLists, 1, "contents must have one root list");
            assert.equal(outline.topLabel, interfaceMessages['nav.page_top'][locale], "the localized page-top entry must be first at root level");
            if (surface === 'quality-analysis') {
                assert.deepEqual(outline.entries.filter(([, parent]) => parent === '#analysis-overview'), [
                    ['#analysis-distribution', '#analysis-overview'], ['#analysis-years', '#analysis-overview'],
                ], 'the Article List charts must nest under the overview');
                const intro = await evaluate(`(() => {
                    const paragraph = document.querySelector('main .page-content > p.page-description:first-child');
                    const heading = document.querySelector('main h1');
                    const filters = document.querySelector('[data-quality-matrix]');
                    const overview = document.querySelector('#analysis-overview');
                    const cards = overview?.querySelector('[data-quality-coverage]');
                    const distribution = overview?.querySelector('#analysis-distribution');
                    const ordered = [heading, paragraph, filters, overview, cards, distribution].every((element, index, elements) =>
                        element && (!index || (elements[index - 1].compareDocumentPosition(element) & Node.DOCUMENT_POSITION_FOLLOWING)));
                    const yearIntro = overview?.querySelector('#analysis-years .context')?.textContent.trim();
                    const yearTitle = overview?.querySelector('#analysis-years-heading');
                    const yearHeading = yearTitle?.getAttribute('aria-label') ?? yearTitle?.textContent.trim();
                    return {text: paragraph?.textContent.trim(),
                        badgeLink: [...document.querySelectorAll('main a[href]')].some(link => link.pathname === '/badges/'),
                        outline: Boolean(filters?.closest('details.cdx-accordion.cdx-accordion--separation-outline')),
                        guideRemoved: !document.querySelector('.article-list-guide'), ordered, yearIntro, yearHeading};
                })()`);
                assert.equal(intro.text, interfaceMessages['quality_analysis.intro'][locale]);
                assert.equal(intro.badgeLink, false, 'the Article List should offer cross-language badges only in global navigation');
                assert.ok(intro.outline, 'The Article List filter uses Codex Accordion outline separation');
                assert.ok(intro.guideRemoved && intro.ordered, 'The Article List overview leads from the cards to the distribution');
                assert.equal(intro.yearHeading, interfaceMessages['quality_analysis.creation_year'][locale]);
                assert.ok(intro.yearIntro.startsWith(interfaceMessages['quality_analysis.creation_years_intro'][locale]));
            }
            if (historySurfaces.includes(surface)) {
                assert.deepEqual(outline.entries, [
                    ['#page-top', null], ['#quality-history-overview', null],
                    ['#quality-history-recognitions', '#quality-history-overview'],
                    ['#quality-history-annual', '#quality-history-overview'],
                    ['#quality-history-articles', null], ['#quality-history-events', null],
                ], 'the history charts belong to Overview and the tables have distinct destinations');
            }
            if (surface === 'newsletter') {
                assert.deepEqual(outline.entries, [
                    ['#page-top', null], ['#newsletter-page-1', null], ['#newsletter-page-2', null],
                    ['#newsletter-page-3', null], ['#newsletter-page-4', null],
                ], 'newsletter contents must list draft headings');
                assert.equal(await evaluate("document.querySelectorAll('.newsletter-draft summary :is(h1, h2, h3, h4, h5, h6, [role=heading])').length"),
                    0, 'newsletter disclosure labels must stay outside the heading outline');
            }
            assert.notEqual(navigation.desktop, navigation.mobile, "exactly one contents navigation should be visible");
            if (navigation.desktop) await checkVertical('.contents-desktop');
            if (navigation.mobile) {
                assert.equal(navigation.contentsLabel, interfaceMessages['nav.contents'][locale]);
                assert.equal(navigation.iconOnly, true, 'mobile contents must show a single icon');
                assert.equal(navigation.besideLogo, true, 'mobile contents must sit to the left of the wordmark');
                assert.equal(navigation.open, false, "mobile contents should start collapsed");
                const opened = await evaluate(`(() => {
                    const disclosure = document.querySelector('.contents-mobile');
                    disclosure.querySelector('summary').click();
                    const summary = disclosure.querySelector('summary').getBoundingClientRect();
                    const menu = disclosure.querySelector('nav').getBoundingClientRect();
                    return {
                        visible: disclosure.open && [...disclosure.querySelectorAll('a')].every(link => link.getBoundingClientRect().height > 0),
                        anchored: menu.top >= summary.bottom && menu.top <= summary.bottom + 16,
                        onScreen: menu.top < innerHeight && menu.left >= 0 && menu.right <= innerWidth
                    };
                })()`);
                assert.equal(opened.visible, true, "native mobile contents did not reveal links");
                assert.equal(opened.anchored, true, "mobile contents menu must stay below its button");
                assert.equal(opened.onScreen, true, "mobile contents menu must stay within the viewport");
                await checkVertical('.contents-mobile');
                if (surface === 'home' && [320, 639, 641].includes(await evaluate('innerWidth'))) {
                    const width = await evaluate('innerWidth');
                    const locale = await evaluate('document.documentElement.lang.toLowerCase()');
                    await evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))');
                    const shot = await call("Page.captureScreenshot", {format: "png", captureBeyondViewport: false}, sessionId);
                    fs.writeFileSync(path.join(outputRoot, `${locale}-contents-${width}.png`), Buffer.from(shot.data, 'base64'));
                }
                const closed = await evaluate(`(() => {
                    const disclosure = document.querySelector('.contents-mobile');
                    disclosure.querySelector('summary').click();
                    return !disclosure.open;
                })()`);
                assert.equal(closed, true, "native mobile contents did not close");
            }
        };
        const checkStickyMasthead = async () => {
            const state = await evaluate(`(async () => {
                const originalURL = location.href;
                const masthead = document.querySelector('.masthead');
                const sidebar = document.querySelector('.contents-panel');
                const mobile = masthead.querySelector('.contents-mobile');
                const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
                const follow = async hash => {
                    if (mobile.checkVisibility()) mobile.querySelector('summary').click();
                    const contents = mobile.open ? mobile : sidebar;
                    contents.querySelector('a[href="' + hash + '"]').click();
                    await frame();
                };
                scrollTo(0, 500);
                await frame();
                const box = masthead.getBoundingClientRect();
                const brand = masthead.querySelector('.brand');
                const logo = brand.getBoundingClientRect();
                const staysVisible = scrollY > 100 && Math.abs(box.top) <= 1 &&
                    brand.contains(document.elementFromPoint(logo.x + logo.width / 2, logo.y + logo.height / 2));
                const sidebarClear = !sidebar.checkVisibility() || sidebar.getBoundingClientRect().top >= box.bottom;
                await follow('#project-activity');
                const headingClear = document.querySelector('#project-activity').getBoundingClientRect().top >= box.bottom - 1;
                await follow('#page-top');
                const atTop = scrollY <= 1;
                history.replaceState(history.state, '', originalURL);
                return {staysVisible, sidebarClear, headingClear, atTop};
            })()`);
            assert.deepEqual(state, {staysVisible: true, sidebarClear: true, headingClear: true, atTop: true},
                'the masthead remains usable while scrolling and leaves room for contents and fragment targets');
        };
        const navigationMenus = '.global-navigation details.navigation-tools';
        const articleListsMenu = `${navigationMenus}:has(a[href="/article-list/"])`;
        const toolsMenu = `${navigationMenus}:has(a[href="/checks/"])`;
        const historyLink = `${articleListsMenu} a[href="/quality-history/"]`;
        const checkNavigation = async (surface, locale) => {
            const navigation = await evaluate(`(() => {
                const nav = document.querySelector('nav.global-navigation');
                const [articles, tools] = [...nav.querySelectorAll('summary')].map(control => control.getBoundingClientRect());
                return {
                    label: nav.getAttribute('aria-label'),
                    adjacent: articles.right <= tools.left && articles.top === tools.top,
                    controls: [...nav.querySelectorAll(':scope > a, details')].map(control => control.matches('details') ? {
                        summary: control.querySelector(':scope > summary')?.textContent.trim(),
                        links: [...control.querySelectorAll('ul > li > a[href]')].map(link => [link.pathname, link.textContent.trim()]),
                    } : control.pathname),
                    current: [...nav.querySelectorAll('[aria-current]')].map(control => [control.pathname, control.getAttribute('aria-current')]),
                };
            })()`);
            assert.equal(navigation.label, interfaceMessages['nav.global'][locale]);
            assert.ok(navigation.adjacent, 'Article lists and Tools must stay beside each other when the header wraps');
            assert.deepEqual(navigation.controls, ['/', '/discussions/', {
                summary: interfaceMessages['nav.article_lists'][locale],
                links: [
                    ['/article-list/', interfaceMessages['quality_analysis.heading'][locale]],
                    ['/article-list-enwiki/', interfaceMessages['nav.enwiki_articles'][locale]],
                    ['/quality-history/', interfaceMessages['quality_analysis.guide_quality'][locale]],
                    ['/quality-history-enwiki/', interfaceMessages['quality_history.enwiki_heading'][locale]],
                    ['/badges/', interfaceMessages['quality_analysis.badges'][locale]],
                ],
            }, {
                summary: interfaceMessages['nav.tools'][locale],
                links: [
                    ['/checks/', interfaceMessages['nav.checks'][locale]],
                    ['/newsletter/', interfaceMessages['nav.newsletter'][locale]],
                    ['/newsletter-enwiki/', interfaceMessages['nav.enwiki_newsletter'][locale]],
                ],
            }], 'Article lists must precede Tools with the localized links in each native disclosure');
            const currentPath = {'enwiki-articles': '/article-list-enwiki/', 'quality-history': '/quality-history/',
                'quality-history-enwiki': '/quality-history-enwiki/', 'article-badges': '/badges/'}[surface];
            if (currentPath) assert.deepEqual(navigation.current, [[currentPath, 'page']], 'only the current destination link should be marked');
        };
        const checkNavigationMenu = async (selector, name) => {
            const isOpen = () => evaluate(`document.querySelector('${selector}').open`);
            const move = async (target, edge = 'center') => {
                const point = await evaluate(`(() => {
                    const box = document.querySelector(${JSON.stringify(target)}).getBoundingClientRect();
                    return {x: box.left + box.width / 2, y: ${edge === 'gap' ? 'box.top - 2' : 'box.top + box.height / 2'}};
                })()`);
                await call('Input.dispatchMouseEvent', {type: 'mouseMoved', ...point}, sessionId);
                return point;
            };
            const click = async point => {
                await call('Input.dispatchMouseEvent', {type: 'mousePressed', button: 'left', clickCount: 1, ...point}, sessionId);
                await call('Input.dispatchMouseEvent', {type: 'mouseReleased', button: 'left', clickCount: 1, ...point}, sessionId);
            };
            // An open popup can cover the heading as its number of links grows.
            // Move to a verified outside hit target before testing pointer exit.
            const leaveMenu = async () => {
                const point = await evaluate(`(() => {
                    const points = [{x: 1, y: innerHeight - 2}, {x: innerWidth - 2, y: innerHeight - 2}];
                    return points.find(point => {
                        const target = document.elementFromPoint(point.x, point.y);
                        return target && !target.closest('.navigation-tools, a, button, input, select, summary');
                    });
                })()`);
                assert.ok(point, `${name} exit needs an outside noninteractive hit target`);
                await call('Input.dispatchMouseEvent', {type: 'mouseMoved', ...point}, sessionId);
                return point;
            };
            await evaluate("scrollTo(0, 0); document.activeElement.blur()");
            await leaveMenu();
            assert.equal(await isOpen(), false, `${name} should start collapsed`);
            await move(`${selector} summary`);
            assert.equal(await isOpen(), true, `mouse hover did not open ${name}`);
            const onScreen = await evaluate(`(() => {
                const disclosure = document.querySelector('${selector}');
                const summary = disclosure.querySelector('summary').getBoundingClientRect();
                const menu = disclosure.querySelector('ul').getBoundingClientRect();
                return menu.left >= 0 && menu.right <= innerWidth && menu.bottom <= innerHeight
                    && menu.top >= summary.bottom && menu.top <= summary.bottom + 8
                    && [...disclosure.querySelectorAll('a')].every(link => {
                        const box = link.getBoundingClientRect();
                        return link.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
                    });
            })()`);
            assert.ok(onScreen, `${name} must open below its trigger and stay on screen`);
            await move(`${selector} ul`, 'gap');
            assert.equal(await isOpen(), true, `${name} closed while crossing its popup gap`);
            await move(`${selector} a`);
            assert.equal(await isOpen(), true, `${name} links cannot be reached by pointer`);
            const links = await evaluate(`(() => [...document.querySelectorAll('.masthead nav a')].map(link => {
                const style = getComputedStyle(link);
                return {color: style.color, decoration: style.textDecorationLine};
            }))()`);
            assert.ok(links.every(link => link.color === 'rgb(32, 33, 34)' && link.decoration === 'none'), 'header links must use the Codex base color without underlines');
            await leaveMenu();
            assert.equal(await isOpen(), false, `hover-only ${name} stayed open after leaving`);
            await evaluate("document.querySelector('.brand').focus()");
            await move(`${selector} summary`);
            await press('Escape', 27);
            assert.equal(await evaluate(`!document.querySelector('${selector}').open && document.activeElement === document.querySelector('.brand')`), true, 'Escape did not dismiss hover preview while preserving outside focus');
            await leaveMenu();
            const summary = await move(`${selector} summary`);
            await click(summary);
            assert.equal(await isOpen(), true, `clicking a hover-open ${name} menu should keep it open`);
            await leaveMenu();
            assert.equal(await isOpen(), true, `clicked ${name} closed on pointer exit`);
            await click(await move(`${selector} summary`));
            assert.equal(await isOpen(), false, `second summary click did not close ${name}`);
            await leaveMenu();
            await move(`${selector} summary`);
            await evaluate(`document.querySelector('${selector} summary').focus()`);
            await press('ArrowDown', 40);
            await leaveMenu();
            assert.equal(await evaluate(`document.querySelector('${selector}').open && document.activeElement === document.querySelector('${selector} a')`), true, `pointer exit hid keyboard-focused ${name} links`);
            await press('Escape', 27);
            assert.equal(await evaluate(`!document.querySelector('${selector}').open && document.activeElement === document.querySelector('${selector} summary')`), true, `Escape did not dismiss ${name} and restore summary focus`);
            await press('Enter', 13);
            assert.equal(await isOpen(), true, `keyboard activation did not open ${name}`);
            await press('Tab', 9);
            assert.equal(await evaluate(`document.activeElement === document.querySelector('${selector} a')`), true, `Tab did not reach ${name} links`);
            assert.equal(await evaluate("getComputedStyle(document.activeElement).outlineStyle !== 'none'"), true, 'keyboard focus outline missing');
            const linkCount = await evaluate(`document.querySelectorAll('${selector} a').length`);
            for (let index = 1; index < linkCount; index++) {
                await press('Tab', 9);
                assert.equal(await evaluate(`document.querySelector('${selector}').open && document.activeElement === document.querySelectorAll('${selector} a')[${index}]`), true, `Tab did not reach every ${name} link`);
            }
            await press('Tab', 9);
            assert.equal(await isOpen(), false, `focus leaving ${name} did not close it`);
            await evaluate(`document.querySelector('${selector} summary').click()`);
            assert.equal(await isOpen(), true, `native click no longer opens ${name}`);
            await click(await leaveMenu());
            assert.equal(await isOpen(), false, `outside click did not close ${name}`);
            await move('.language-menu summary');
            assert.equal(await evaluate("document.querySelector('.language-menu').open"), false, 'hover behavior leaked into language menu');
            await leaveMenu();
        };
        const checkTouchNavigation = async locale => {
            const tap = async selector => {
                const point = await evaluate(`(() => {
                    const control = document.querySelector(${JSON.stringify(selector)});
                    const box = control.getBoundingClientRect();
                    const x = box.left + box.width / 2, y = box.top + box.height / 2;
                    return control.contains(document.elementFromPoint(x, y)) && {x, y};
                })()`);
                assert.ok(point, `touch must reach ${selector}`);
                await call('Input.dispatchTouchEvent', {type: 'touchStart', touchPoints: [point]}, sessionId);
                await call('Input.dispatchTouchEvent', {type: 'touchEnd', touchPoints: []}, sessionId);
            };
            await evaluate('scrollTo(0, 0)');
            await call('Emulation.setTouchEmulationEnabled', {enabled: true, maxTouchPoints: 1}, sessionId);
            try {
                for (const [selector, key] of [[toolsMenu, 'nav.tools'], [articleListsMenu, 'nav.article_lists']]) {
                    await tap(`${selector} > summary`);
                    const open = await evaluate(`new Promise(resolve => requestAnimationFrame(() =>
                        resolve([...document.querySelectorAll('${navigationMenus}[open] > summary')].map(summary => summary.textContent.trim()))))`);
                    assert.deepEqual(open, [interfaceMessages[key][locale]], 'tapping a summary must open its menu and close its peer');
                }
                await Promise.all([wait('Page.loadEventFired', sessionId), tap(`${articleListsMenu} a[href="/badges/"]`)]);
                assert.equal(await evaluate('location.pathname'), '/badges/');
                assert.equal(await waitForApp(), undefined, 'the badges link must open the native report from either reader renderer');
                await checkNavigation('article-badges', locale);
            } finally {
                await call('Emulation.setTouchEmulationEnabled', {enabled: false}, sessionId);
            }
        };
        const checkNativeNavigation = async () => {
            for (const selector of [articleListsMenu, toolsMenu]) {
                const summary = `document.querySelector('${selector} > summary')`;
                await evaluate(`${summary}.focus()`);
                await press('Enter', 13);
                await press('Tab', 9);
                const reachable = await evaluate(`(() => {
                    const menu = document.querySelector('${selector}');
                    const links = [...menu.querySelectorAll('a')];
                    return menu.open && document.activeElement === links[0] && links.every(link => link.getBoundingClientRect().height > 0);
                })()`);
                assert.ok(reachable, `native keyboard input must reach the links in ${selector}`);
                await evaluate(`${summary}.focus()`);
                await press('Enter', 13);
                assert.equal(await evaluate(`document.querySelector('${selector}').open`), false, 'native keyboard input must close the disclosure');
            }
        };
        const checkColumnHeaders = async () => {
            assert.ok(await evaluate(`[...document.querySelectorAll('thead th')].every(cell => {
                const style = getComputedStyle(cell);
                const link = cell.querySelector('a.ui-table__table__sort-button');
                return style.textAlign === 'center' && (!link ||
                    (getComputedStyle(link).color === style.color && getComputedStyle(link).justifyContent === 'center'));
            })`), 'column headings remain centered and sort links inherit their color');
        };
        const checkAdvancedGroups = async (locale, surface, width) => {
            const otherSite = surface === 'enwiki-articles' ? 'zh' : 'en';
            const groups = await evaluate(`(() => {
                const trigger = document.querySelector('[data-article-query-open]');
                trigger.click();
                const dialog = document.querySelector('#article-query-dialog');
                const list = dialog.querySelector('.article-query-blocks');
                const code = dialog.querySelector('.article-query-code');
                const group = n => list.querySelectorAll('details.cdx-accordion--separation-outline')[n];
                const add = (index, filter) => {
                    const select = group(index).querySelector('[data-add-filter]');
                    select.value = filter;
                    select.dispatchEvent(new Event('change'));
                };
                add(0, 'cat');
                const names = group(0).querySelector('textarea');
                dialog.querySelector('.form-actions button:last-child').click();
                const required = dialog.open && names.getAttribute('aria-invalid') === 'true'
                    && names.getAttribute('aria-errormessage') === group(0).querySelector('[role=alert]').id;
                const focused = document.activeElement === names;
                names.value = '  Sports  \\n\\nArcade';
                names.dispatchEvent(new Event('input'));
                add(0, 'has_wiki');
                group(0).querySelectorAll('input[type=checkbox]')[1].click();
                const first = code.value;
                list.querySelector('[data-add-condition]').click();
                const empty = code.value;
                add(1, 'tl');
                const templates = group(1).querySelector('textarea');
                templates.value = 'Infobox video game';
                templates.dispatchEvent(new Event('input'));
                const titles = [...list.querySelectorAll('summary')].map(summary => summary.textContent);
                const body = dialog.querySelector('.ui-dialog__body');
                const fits = body.scrollWidth <= body.clientWidth + 1;
                group(0).querySelector('summary').click();
                const result = {focused, first, empty, titles, fits, required, expression: code.value,
                    collapsed: !group(0).open && group(1).open && !code.closest('details').open};
                body.scrollTop = 0;
                return result;
            })()`);
            const first = `(cat({"Sports", "Arcade"}) & ~has_wiki("${otherSite}"))`;
            assert.deepEqual(groups, {focused: true, required: true, first, empty: first,
                titles: ['1', '2'].map(n => interfaceMessages['article_query.group'][locale].replace('{number}', n)),
                fits: true, expression: `(${first} | tl("Infobox video game"))`, collapsed: true});
            const capture = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
            fs.writeFileSync(path.join(outputRoot, `${locale}-${surface}-conditions-${width}.png`), Buffer.from(capture.data, 'base64'));
            assert.equal(await evaluate(`(() => {
                const dialog = document.querySelector('#article-query-dialog');
                dialog.querySelectorAll('.article-query-group > .article-query-actions button')[1].click();
                return dialog.querySelector('.article-query-code').value;
            })()`), first, 'remove only the selected alternative');
            await press('Escape', 27);
            await evaluate('new Promise(resolve => requestAnimationFrame(resolve))');
        };
        const checkContributionLabels = async locale => {
            const labels = await evaluate(`(() => {
                const form = document.querySelector('form[data-contribution-period]');
                return [':scope > p.context', 'legend', 'button[type=submit]', 'button[type=reset]']
                    .map(selector => form.querySelector(selector).textContent.trim());
            })()`);
            assert.deepEqual(labels, ['filter_scope', 'period', 'filter', 'reset_form'].map(key =>
                interfaceMessages['quality_authorship.' + key][locale]), 'localized contribution period and actions');
        };
        const checkEnglishDirectory = async (locale, width, scripting = true) => {
            if (scripting) await waitForQuality();
            await checkDistributionLayout(locale, false);
            const table = `document.querySelector('#enwiki-directory table.quality-article-directory')`;
            const form = `document.querySelector('[data-quality-matrix]')`;
            const until = expression => bounded(evaluate(`new Promise(resolve => {
                const check = () => (${expression}) ? resolve() : setTimeout(check, 10);
                check();
            })`), `${locale}/English article directory`);
            const layout = await evaluate(`(() => {
                const rows = Array.from(${table}.tBodies[0].rows);
                const lead = rows.find(row => row.dataset.pageId === '1');
                const counterpart = lead.querySelector('.enwiki-counterpart');
                const leadLink = counterpart.querySelector('a');
                const gradeInputs = [...${form}.querySelectorAll('thead [data-matrix-grade]')];
                const titleFilters = ${form}.querySelector('[data-analysis-search]').closest('.form-fields');
                return {
                    route: new URL(${form}.action).pathname,
                    filters: ${form}.closest('details').open && Boolean(${form}.querySelector('.analysis-matrix')),
                    matrixRows: ${form}.querySelectorAll('.analysis-matrix thead tr').length,
                    grades: gradeInputs.map(input => input.dataset.matrixGrade),
                    gradeLabels: gradeInputs.map(input => input.labels[0].textContent.trim()),
                    titleOptions: [...titleFilters.querySelectorAll('input[type="checkbox"]')].map(input => input.name),
                    importance: [...${form}.querySelectorAll('tbody [data-matrix-importance]')].map(input => input.dataset.matrixImportance),
                    charts: [...document.querySelectorAll('[data-quality-chart]')].map(chart => chart.dataset.qualityChart),
                    coverage: Boolean(document.querySelector('[data-quality-coverage]')),
                    lengths: document.querySelectorAll('.analysis-mini-violin').length,
                    authors: Boolean(document.querySelector('#quality-authors')),
                    columns: ${table}.tHead.rows[0].cells.length,
                    heading: ${table}.tHead.rows[0].cells[8].textContent.trim(),
                    lead: [lead.cells[1].querySelector('a').hostname,
                        (lead.querySelector('[data-column-index="6"]') || lead.cells[6]).dataset.sort,
                        leadLink.hostname, leadLink.textContent, Boolean(counterpart.querySelector('.analysis-swatch'))],
                    empty: rows.some(row => !row.querySelector('.enwiki-counterpart').textContent.trim()),
                };
            })()`);
            const {lengths, ...structure} = layout;
            const grades = ['FA', 'FL', 'GA', 'B', 'C', 'Start', 'Stub', 'List', 'Unassessed'];
            assert.ok(lengths > 0, 'the English overview includes word-count distributions');
            assert.deepEqual(structure, {
                route: '/article-list-enwiki/', filters: true, matrixRows: 1,
                grades,
                gradeLabels: grades.map(grade => locale === 'en' ? grade :
                    interfaceMessages[grade === 'List' ? 'assessment.class.List' : 'assessment.short_class.' + grade][locale]),
                titleOptions: ['case_sensitive', 'regex'],
                importance: ['Top', 'High', 'Mid', 'Low', 'Unknown'],
                charts: ['grades', 'importance', 'years'],
                coverage: true, authors: true, columns: 13, heading: interfaceMessages['enwiki_articles.zh_article'][locale],
                lead: ['en.wikipedia.org', '521', 'zh.wikipedia.org', locale === 'zh-hant' ? '街機系列' : '街机系列', true],
                empty: true,
            });
            if (scripting) {
                const tableStructure = await evaluate(`(() => {
                    const table = ${table};
                    const frame = table.closest('.ui-table');
                    const header = frame.querySelector('.ui-table__header');
                    return {
                        columns: [...table.tHead.rows[0].cells].filter(cell => !cell.hidden)
                            .map(cell => Number(cell.dataset.columnIndex)),
                        caption: header.querySelector('.ui-table__header__caption').textContent.trim() === table.caption.textContent.trim(),
                        adjust: Boolean(header.querySelector('[data-column-adjust]')),
                        footer: Boolean(frame.querySelector('.ui-table__footer > [data-table-pager="articles"]')),
                        ordinal: [...table.tBodies[0].rows].every(row => row.cells[0].matches('th[scope="row"]')),
                    };
                })()`);
                assert.deepEqual(tableStructure, {columns: [0, 1, 2, 6, 5, 8], caption: true, adjust: true, footer: true, ordinal: true},
                    'The English article table defaults to its counterpart last and keeps a caption, header action and footer pager');
            }
            if ([320, 1440].includes(width)) {
                assert.ok(await evaluate(`(() => {
                    const label = ${table}.querySelector('.enwiki-counterpart .analysis-assessment-label').cloneNode(true);
                    const line = document.createElement('div');
                    line.style.cssText = 'position:absolute; inset-inline-start:0; inline-size:54px; font:16px/24px sans-serif; overflow-wrap:anywhere';
                    line.append('前前', label);
                    document.body.append(line);
                    const swatch = label.querySelector('.analysis-swatch').getBoundingClientRect();
                    const title = label.querySelector('a');
                    const first = new Range();
                    first.setStart(title.firstChild, 0);
                    first.setEnd(title.firstChild, 1);
                    const glyph = first.getBoundingClientRect();
                    const joined = getComputedStyle(label).display === 'inline' && swatch.bottom > glyph.top &&
                        glyph.bottom > swatch.top && title.getClientRects().length > 1;
                    line.remove();
                    return joined;
                })()`), 'the inline swatch stays with the first Chinese character when the rest of the title wraps');
                await evaluate("document.querySelector('#enwiki-directory').scrollIntoView()");
                const shot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
                fs.writeFileSync(path.join(outputRoot, `${locale}-enwiki-directory-${width}.png`), Buffer.from(shot.data, 'base64'));
            }
            const opener = `${table}.querySelector('[data-page-id="1"] .analysis-authorship-info')`;
            await evaluate(`${opener}.focus()`);
            if (!scripting) {
                assert.ok(await evaluate(`!${form}.querySelector('[data-matrix-apply]').disabled`), 'the English filters have a native submit button');
                const loaded = wait('Page.loadEventFired', sessionId);
                await Promise.all([press('Enter', 13), loaded]);
                const detail = new URL(await evaluate('location.href'));
                assert.equal(detail.pathname, `/article-list-enwiki/directory/${locale}`);
                assert.ok(await evaluate(`document.querySelector('a[href="https://en.wikipedia.org/wiki/Arcade_series_01"]').checkVisibility()`));
                return;
            }
            const dialog = `document.getElementById(${JSON.stringify(await evaluate(`${opener}.getAttribute('aria-controls')`))})`;
            await press('Enter', 13);
            await until(`${dialog}?.matches(':modal')`);
            assert.ok(await evaluate(`${dialog}.querySelector('a[href="https://en.wikipedia.org/wiki/Arcade_series_01"]').checkVisibility()`));
            assert.ok(await evaluate(`${opener}.closest('tr').hasAttribute('data-article-popup') &&
                performance.getEntriesByName(${opener}.href.split('#')[0]).length === 0`),
                "English article details open from the saved row without fetching a separate document");
            await until(`${dialog}.querySelector('svg[data-revision-prose-chart]')`);
            const prose = await evaluate(`(() => {
                const chart = ${dialog}.querySelector('svg[data-revision-prose-chart]');
                return [chart?.querySelector('.analysis-activity-prose-label')?.textContent,
                    chart?.querySelector('[data-revision-prose="521"] title')?.textContent];
            })()`);
            assert.deepEqual(prose, [interfaceMessages['enwiki_articles.prose_axis'][locale],
                interfaceMessages['quality_analysis.prose_tooltip'][locale].replace('{year}', '2026')
                    .replace('{value}', `521 ${interfaceMessages['enwiki_articles.prose_unit'][locale]}`)]);
            assert.equal(await evaluate(`${dialog}.querySelector('.analysis-activity :is(details, table)')`), null);
            await press('Escape', 27);
            await until(`document.activeElement === ${opener}`);
            await checkContributionLabels(locale);

            const row = `${table}.tBodies[0].rows[0]`;
            const heading = `${table}.tHead.querySelector('[data-column-index="8"]')`;
            await evaluate(`window.englishDocument = document;
                document.querySelector('#enwiki-directory [data-page-action="next"]').click()`);
            await until(`${row}.cells[0].textContent.trim() === '11'`);
            assert.ok(await evaluate('window.englishDocument === document'));
            await evaluate(`${heading}.querySelector('button').focus()`);
            await press('Enter', 13);
            await until(`${heading}.getAttribute('aria-sort') === 'ascending' && ${row}.querySelector('.enwiki-counterpart').textContent.trim() === '.gg'`);
            assert.ok(await evaluate(`document.activeElement === ${heading}.querySelector('button')`));

            await evaluate(`(() => {
                const form = ${form};
                form.elements.q.value = 'Arcade series 01';
                for (const cell of form.querySelectorAll('[data-matrix-cell]')) {
                    if (cell.checked !== (cell.value === 'B:Low')) cell.click();
                }
                form.querySelector('[data-matrix-apply]').focus();
            })()`);
            await press('Enter', 13);
            await until(`document.querySelector('[data-matrix-total]').textContent.trim() === '1' &&
                ${table}.tBodies[0].rows.length === 1 && ${row}.dataset.pageId === '1'`);
            assert.ok(await evaluate(`window.englishDocument === document &&
                ${row}.querySelector('.enwiki-counterpart a').hostname === 'zh.wikipedia.org' &&
                document.querySelector('[data-author-total] tbody tr').dataset.matrixAuthor === 'Arcade Lead'`));
            const period = "document.querySelector('form[data-contribution-period]')";
            const author = "document.querySelector('[data-author-total] [data-matrix-author]')";
            const hasTotals = (words, bytes) => `${author}?.dataset.matrixAuthor === 'Arcade Lead' &&
                ${author}.cells[3].dataset.sort === '${words}' && ${author}.cells[4].dataset.sort === '${bytes}'`;
            assert.ok(await evaluate(hasTotals(348, 3400)));
            const main = await evaluate(`(() => {
                const link = ${author}.querySelector('td.analysis-number [data-quality-detail]');
                link.click();
                return link.dataset.qualityDetail;
            })()`);
            await until(`document.getElementById(${JSON.stringify(main)})?.matches(':modal')`);
            await checkAuthorArticleColumnHelp(main, locale, 'enwiki', width);
            await press('Escape', 27);
            await until(`!document.getElementById(${JSON.stringify(main)})?.open`);
            assert.ok(await evaluate(`(() => {
                const period = ${period}, details = period.closest('details');
                if (details.open || !details.checkVisibility()) return false;
                details.querySelector('summary').click();
                for (const input of period.querySelectorAll('input[type=date]')) {
                    input.value = '2026-11-17';
                    input.dispatchEvent(new Event('input', {bubbles: true}));
                    input.dispatchEvent(new Event('change', {bubbles: true}));
                }
                period.querySelector('[type=submit]').focus();
                return [...period.querySelectorAll('input,button')].every(control => {
                    const box = control.getBoundingClientRect();
                    return box.width > 0 && box.left >= -1 && box.right <= innerWidth + 1;
                });
            })()`), 'the English contributor filter opens and fits the viewport');
            await press('Enter', 13);
            await until(hasTotals(48, 400));
            assert.deepEqual(await evaluate(`[3, 4].map(index => ${author}.cells[index].textContent.trim())`),
                [`${locale === 'en' ? '0.0' : '0.00'}${interfaceMessages['enwiki_articles.contribution_unit'][locale]}`, '1 kB'],
                'filtered totals use localized word units and whole kB');
            assert.ok(await evaluate(`!document.querySelector('[data-contribution-applied]') &&
                ${table}.tBodies[0].rows.length === 1 && ${row}.dataset.pageId === '1' &&
                document.querySelector('[data-matrix-total]').textContent.trim() === '1'`),
                'the English contribution period narrows only the contributor measurements');
            await evaluate(`${period}.scrollIntoView({block:'center'})`);
            const shot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
            fs.writeFileSync(path.join(outputRoot, `${locale}-enwiki-contribution-period-${width}.png`), Buffer.from(shot.data, 'base64'));
            await evaluate(`${period}.querySelector('[type=reset]').focus()`);
            await press('Enter', 13);
            assert.ok(await evaluate(hasTotals(48, 400)), 'resetting the form preserves the applied contributor totals');
            assert.ok(await evaluate(`window.englishDocument === document && ${form}.elements.q.value === 'Arcade series 01' &&
                !${period}.elements.contribution_from.value && !${period}.elements.contribution_to.value &&
                ${table}.tBodies[0].rows.length === 1 && ${row}.dataset.pageId === '1'`),
                'resetting the English contributor form preserves the selected article');
            await evaluate(`${period}.querySelector('[type=submit]').focus()`);
            await press('Enter', 13);
            await until(hasTotals(348, 3400));
            const chart = `document.querySelector('.analysis-pie-key a[data-chart-group="grade"][data-chart-value="B"]')`;
            await evaluate(`${chart}.focus()`);
            await press('Enter', 13);
            await until(`document.querySelector('#analysis-chart-articles:modal [data-chart-article]')`);
            assert.equal(await evaluate(`document.querySelectorAll('#analysis-chart-articles [data-chart-article]').length`), 1);
            await press('Escape', 27);
        };
        const checkBadgeRules = async (locale, width, scripting) => {
            const link = 'document.getElementById("badge-rules-link")';
            const dialog = 'document.getElementById("badge-rules")';
            await evaluate(`${link}.focus()`);
            await press('Enter', 13);
            assert.ok(await evaluate(`${dialog}.matches('${scripting ? ':modal' : ':target'}') && ${dialog}.checkVisibility()`));
            assert.ok(await evaluate(`(() => {
                const classes = ${dialog}.querySelector('.badge-scope-classes');
                const links = [...classes.querySelectorAll('li a')];
                return !classes.closest('details') && links.length === 14 && links.every(link => link.checkVisibility());
            })()`));
            if (scripting) {
                if (locale === 'zh-hant') {
                    const shot = await call('Page.captureScreenshot', {format: 'png'}, sessionId);
                    fs.writeFileSync(path.join(outputRoot, `${locale}-badge-rules-${width}.png`), Buffer.from(shot.data, 'base64'));
                }
                // Acknowledge listener registration before sending keyboard input.
                await evaluate(`(() => {
                    const rules = ${dialog};
                    rules.aranamiCloseObserved = new Promise(resolve => {
                        rules.addEventListener('close', () => resolve(true), {once: true});
                    });
                })()`);
                await press('Escape', 27);
                assert.ok(await evaluate(`Promise.race([
                    ${dialog}.aranamiCloseObserved,
                    new Promise(resolve => setTimeout(() => resolve(false), 3000)),
                ])`), 'Escape must dispatch the badge rules dialog close event');
            } else {
                await evaluate(`${dialog}.querySelector('a[href="#badge-rules-link"]').focus()`);
                await press('Enter', 13);
            }
            assert.equal(await evaluate(`${dialog}.checkVisibility()`), false);
            assert.ok(await evaluate(`document.activeElement === ${link}`));
        };
        const checkPagedColumns = async (selector, expected) => {
            const orders = await evaluate(`(() => {
                const table = document.querySelector(${JSON.stringify(selector)});
                return [...table.rows].map(row => [...row.cells].filter(cell => cell.checkVisibility())
                    .map(cell => Number(cell.dataset.columnIndex ?? cell.cellIndex)));
            })()`);
            assert.ok(orders.length > 1, selector + ' needs a header and data');
            for (const order of orders) assert.deepEqual(order, expected, selector + ' keeps displayed headers and cells aligned');
        };
        const checkDataTableLayout = async (selector, scripting = true) => {
            const layout = await evaluate(`(() => {
                const table = document.querySelector(${JSON.stringify(selector)});
                const wrapper = table.closest('.table-scroll, .ui-table__table-wrapper');
                const header = wrapper.parentElement.querySelector('.ui-table__header');
                const host = table.closest('[data-worklist-page], [data-consistency-history]') || wrapper.parentElement;
                const pager = host.querySelector('.ui-table__footer > .ui-table-pager');
                const caption = header.querySelector('.ui-table__header__caption');
                const controls = [...pager.querySelectorAll('.ui-table-pager__end .ui-button--icon-only')];
                return {
                    caption: caption.checkVisibility() && caption.textContent.trim() === table.caption.textContent.trim(),
                    ordinal: [...table.tBodies[0].rows].every(row => row.cells[0].matches('th[scope="row"].row-number')),
                    footer: Boolean(wrapper.compareDocumentPosition(pager) & Node.DOCUMENT_POSITION_FOLLOWING),
                    adjust: Boolean(header.querySelector('[data-column-adjust]')),
                    compact: controls.length === 4 && controls.every(control => control.classList.contains('ui-button--icon-only') &&
                        control.getAttribute('aria-label') && control.title && control.querySelector('.ui-icon[aria-hidden="true"] use') &&
                        !control.textContent.trim()),
                };
            })()`);
            assert.deepEqual(layout, {caption: true, ordinal: true, footer: true, adjust: scripting, compact: true}, selector + ' follows the paged data table layout');
        };
        const checkBadgeEditions = async (locale, width, scripting = true) => {
            await checkPagedColumns('.article-badges-table', scripting ? [0, 1, 3, 4] : [0, 1, 2, 3, 4]);
            await checkDataTableLayout('.article-badges-table', scripting);
            const form = 'document.querySelector(".badge-filters").closest("form")';
            const panel = `${form}.closest('details.cdx-accordion--separation-outline')`;
            assert.ok(await evaluate(`${panel}.open && ${panel}.querySelector('summary').textContent.trim() ===
                ${JSON.stringify(interfaceMessages['quality_analysis.filters'][locale])}`));
            await evaluate(`${panel}.querySelector('summary').focus()`);
            await press('Enter', 13);
            assert.ok(await evaluate(`!${panel}.open && document.querySelector('.article-badges-table').checkVisibility()`));
            await press('Enter', 13);
            assert.ok(await evaluate(`${panel}.open`));
            const choices = await evaluate(`(() => {
                const form = ${form};
                const boxes = [...form.querySelectorAll('input[type=checkbox]')];
                const groups = [...form.querySelectorAll('fieldset')];
                const above = (a, b) => a.getBoundingClientRect().bottom <= b.getBoundingClientRect().top;
                return {
                    visible: boxes.every(box => box.closest('label').checkVisibility()),
                    allChecked: boxes.every(box => box.checked),
                    stacked: groups.every(group => {
                        const options = group.querySelector('.form-options');
                        const actions = group.querySelector('[data-choice-actions]');
                        return above(group.querySelector('legend'), options) && actions.checkVisibility() === ${scripting}
                            && (!actions.checkVisibility() || above(options, actions));
                    }),
                    codes: boxes.filter(box => box.name === 'edition').map(box => box.value),
                    assessments: boxes.filter(box => box.name === 'zh_status').map(box => box.value),
                    legends: [...form.querySelectorAll('legend')].map(item => item.textContent),
                    allLink: Boolean(form.querySelector('.form-options a')),
                };
            })()`);
            assert.deepEqual(choices, {visible: true, allChecked: true, stacked: true, codes: ['en', 'ja', 'ko', 'de', 'ar', 'fa'], allLink: false,
                assessments: ['FA', 'FL', 'A', 'AL', 'GA', 'Bplus', 'B', 'BL', 'C', 'CL', 'Start', 'List', 'Stub', 'SL', 'Other', 'NoBanner', 'Missing'],
                legends: ['badge', 'project_assessment', 'limit_language'].map(key => interfaceMessages['article_badges.' + key][locale])});
            if (scripting) {
                assert.ok(await evaluate(`(() => {
                    const form = ${form};
                    for (const group of form.querySelectorAll('fieldset')) {
                        const boxes = [...group.querySelectorAll('input[type=checkbox]')];
                        const name = boxes[0].name;
                        if (new FormData(form).has(name)) return false;
                        group.querySelector('button[value=clear]').click();
                        if (boxes.some(box => box.checked) || new FormData(form).get(name) !== 'none') return false;
                        boxes[0].click();
                        group.querySelector('button[value=invert]').click();
                        if (boxes[0].checked || boxes.slice(1).some(box => !box.checked)) return false;
                        group.querySelector('button[value=all]').click();
                        if (form.querySelector('input[type=checkbox]:not(:checked)')) return false;
                    }
                    return !document.querySelector('[data-paged-search-progress]').checkVisibility();
                })()`));
            }
            for (const [name, value] of [['edition', 'en'], ['edition', 'ja'], ['zh_status', 'FL']]) {
                await evaluate(`${form}.querySelector('input[name="${name}"][value="${value}"]').focus()`);
                await press(' ', 32);
            }
            const marker = scripting ? [] : ['none'];
            assert.deepEqual(await evaluate(`new FormData(${form}).getAll("edition")`), [...marker, 'ko', 'de', 'ar', 'fa']);
            assert.deepEqual(await evaluate(`new FormData(${form}).getAll("zh_status")`), [...marker, ...choices.assessments.filter(code => code !== 'FL')]);
            if (scripting && locale === 'zh-hant' && width === 1440) {
                await evaluate('document.activeElement.blur(); scrollTo(0, 0)');
                const shot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
                fs.writeFileSync(path.join(outputRoot, `${locale}-badge-editions-${width}.png`), Buffer.from(shot.data, 'base64'));
            }
        };
        const checkHistoryDirectory = async (locale, surface, scripting) => {
            const english = surface === 'quality-history-enwiki';
            const columns = [0, 1, 2, 3, 4, 5];
            await checkPagedColumns('.quality-history-table', columns);
            await checkDataTableLayout('.quality-history-table', scripting);
            if (!scripting) columns.push(6);
            if (english) columns.push(7);
            await checkPagedColumns('.quality-history-article-table', columns);
            await checkDataTableLayout('.quality-history-article-table', scripting);
            const {geometry, ...directory} = await evaluate(`(() => {
                const overview = document.querySelector('[aria-labelledby="quality-history-overview"]');
                const section = document.querySelector('[aria-labelledby="quality-history-articles"]');
                const form = section.querySelector('form.quality-history-article-controls');
                const title = form.elements.title;
                const above = (label, control) => label.getBoundingClientRect().bottom <= control.getBoundingClientRect().top;
                const table = section.querySelector('table');
                const row = table.tBodies[0].rows[0];
                const center = element => {
                    const box = element.getBoundingClientRect();
                    return [box.left, (box.top + box.bottom) / 2];
                };
                const dateFields = range => [...range.querySelectorAll('legend, .quality-history-date-fields > span, input')];
                const events = document.querySelector('details.quality-history-filter');
                const wasOpen = events.open;
                events.open = true;
                const eventRange = events.querySelector('[data-history-date-range]');
                const eventDates = dateFields(eventRange).map(center);
                const eventLabelAbove = above(eventRange.querySelector('legend'), eventRange.querySelector('.quality-history-date-fields'));
                const dateWidths = [...document.querySelectorAll('[data-history-date-range] input[type=date]')].map(input =>
                    input.getBoundingClientRect().width / parseFloat(getComputedStyle(input).fontSize));
                const eventLabels = [...eventRange.querySelectorAll('input')].map(input => [
                    input.labels[0].textContent.trim(), input.labels[0].firstElementChild.getBoundingClientRect().width,
                ]);
                const eventSeparator = eventRange.querySelector('.quality-history-date-fields > span').textContent.trim();
                events.open = wasOpen;
                const sizes = table => {
                    const scroll = table.closest('.table-scroll');
                    return {
                        header: table.tHead.getBoundingClientRect().height,
                        firstRow: table.tBodies[0].rows[0].getBoundingClientRect().height,
                        scrollable: scroll.scrollWidth > scroll.clientWidth,
                    };
                };
                return {
                    counts: [...overview.querySelectorAll('dl dd')].map(node => node.textContent.trim()),
                    controls: ['title', 'case_sensitive', 'script_sensitive', 'regex', 'listed_from', 'listed_to'].map(name =>
                        [name, form.elements[name]?.type ?? null, Boolean(form.elements[name]?.labels.length)]),
                    grades: [...form.querySelectorAll('input[name=article_grade]')].map(input => input.value),
                    groups: [...form.querySelectorAll('input[name=workgroup]')].map(input => input.value),
                    destination: new URL(form.action).hash,
                    sized: [...section.querySelector('select[name=article_size]').options].map(option => option.value),
                    columns: table.tHead.rows[0].cells.length,
                    title: row.cells[1].querySelector('a').hostname,
                    date: row.querySelector('time').dateTime,
                    fits: section.getBoundingClientRect().right <= innerWidth + 1,
                    geometry: {
                        viewport: innerWidth,
                        documentFits: document.documentElement.scrollWidth <= innerWidth + 1,
                        stackedTitle: above(title.labels[0], title) &&
                            ['case_sensitive', 'script_sensitive', 'regex'].every(name =>
                                !form.elements[name] || above(title, form.elements[name].labels[0])),
                        stackedFilters: [...form.querySelectorAll('fieldset')].every(group =>
                            above(group.querySelector('legend'), group.querySelector('.form-options, .quality-history-date-fields'))),
                        listingDates: dateFields(form.querySelector('[data-history-date-range]')).slice(1).map(center),
                        dateWidths, eventLabelAbove,
                        eventDates, eventLabels, eventSeparator,
                        tables: {
                            'Article list': sizes(table),
                            'Event records': sizes(document.querySelector('.quality-history-table')),
                        },
                    },
                };
            })()`);
            assert.deepEqual(directory, {
                counts: english ? ['3', '1', '1', '1'] : ['13', '1', '1', '10', '0', '1', '0'],
                controls: [['title', 'search', true], ['case_sensitive', 'checkbox', true],
                    ['script_sensitive', english ? null : 'checkbox', !english],
                    ['regex', 'checkbox', true], ['listed_from', 'date', true], ['listed_to', 'date', true]],
                grades: english ? ['FA', 'FL', 'GA'] : ['FA', 'FL', 'A', 'AL', 'GA', 'Bplus'],
                groups: english ? ['esports', 'indie', 'nintendo', 'sega', 'characters', 'visual-novels'] :
                    ['pokemon', 'minecraft', 'square-enix', 'sega', 'nintendo', 'mihoyo'],
                destination: '#quality-history-articles', sized: ['10', '20', '50', '100'],
                columns: english ? 8 : 7, title: english ? 'en.wikipedia.org' : 'zh.wikipedia.org',
                date: english ? '2026-02-14' : '2026-09-04', fits: true,
            }, `${locale} ${surface} has localized controls and a bounded results table`);
            const inOneRow = positions => {
                const heights = positions.map(([, top]) => top);
                return Math.max(...heights) - Math.min(...heights) < 4 &&
                    positions.every(([left], index) => index === 0 || left > positions[index - 1][0]);
            };
            assert.ok(inOneRow(geometry.listingDates), `${locale} ${surface} puts the listing range on one line`);
            assert.equal(geometry.dateWidths.length, 4);
            assert.ok(geometry.dateWidths.every(em => em >= 8),
                `${locale} ${surface} leaves room for all four year digits and the calendar icon: ${geometry.dateWidths}`);
            const narrow = geometry.viewport < 480;
            if (narrow) assert.ok(geometry.eventLabelAbove, 'the event label must leave the full row for dates');
            assert.ok(inOneRow(geometry.eventDates.slice(narrow ? 1 : 0)), `${locale} ${surface} puts the event date range on one line`);
            assert.equal(geometry.eventSeparator, interfaceMessages['quality_history.date_separator'][locale]);
            assert.deepEqual(geometry.eventLabels.map(([name]) => name),
                ['date_from', 'date_to'].map(name => interfaceMessages['quality_history.' + name][locale]));
            assert.ok(geometry.eventLabels.every(([, width]) => width <= 1), 'only assistive technology reads the individual date labels');
            assert.ok(geometry.stackedTitle, `${locale} ${surface} puts title options below the input`);
            assert.ok(geometry.stackedFilters, `${locale} ${surface} puts article filter labels above their controls`);
            const quarters = await evaluate(`(() => {
                const svg = document.querySelector('[data-quality-history-chart]');
                const lines = [...svg.querySelectorAll('polyline.quality-history-line')];
                const dots = [...svg.querySelectorAll('circle.quality-history-dot')];
                const years = [...svg.querySelectorAll('text.analysis-axis-label:not(.analysis-year-count-label)')];
                const aligned = dots.every(dot => {
                    const year = years.findIndex(label => label.textContent === dot.dataset.historyYear);
                    const line = lines.find(node => node.parentElement.dataset.historyGrade === dot.dataset.historyGrade);
                    const point = line.points[4 * year + 3];
                    return point && point.x === dot.cx.baseVal.value && point.y === dot.cy.baseVal.value
                        && point.x === years[year].x.baseVal[0].value;
                });
                return {through: svg.dataset.historyThrough, aligned, marked: [...new Set(dots.map(dot => dot.dataset.historyYear))],
                    vertices: [...new Set(lines.map(line => line.points.length))], years: years.length};
            })()`);
            assert.deepEqual(quarters, surface === 'quality-history'
                ? {through: '2026-12-31', aligned: true, marked: ['2025', '2026'], vertices: [8], years: 2}
                : {through: '2026-03-01', aligned: true, marked: ['2020', '2021', '2022', '2023', '2024', '2025'], vertices: [25], years: 7},
            'Use quarter samples with dots aligned to completed year ends only');
            if (locale === 'zh-hans' && geometry.viewport === 1440) {
                await evaluate('document.getElementById("quality-history-annual").scrollIntoView({block: "start", behavior: "instant"})');
                const shot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
                fs.writeFileSync(path.join(outputRoot, `${locale}-${surface}-quarters-${geometry.viewport}.png`), Buffer.from(shot.data, 'base64'));
            }
            if (geometry.viewport === 320) {
                assert.ok(geometry.documentFits, `${locale} ${surface} fits the page at 320px`);
                for (const [table, {header, firstRow, scrollable}] of Object.entries(geometry.tables)) {
                    assert.ok(scrollable, `${locale} ${surface} ${table} keeps wider columns inside its scroller`);
                    assert.ok(header <= 96 && firstRow <= 128,
                        `${locale} ${surface} ${table} keeps fixture text readable at 320px (header ${header}px, row ${firstRow}px)`);
                }
            }
        };
        const checkEnglishHistory = async (locale, width, scripting = true) => {
            await checkColumnHeaders();
            await checkHistoryDirectory(locale, 'quality-history-enwiki', scripting);
            const details = await evaluate(`(() => {
                const directory = document.querySelector('.quality-history-article-table');
                const counterpart = directory.tBodies[0].rows[0].lastElementChild.querySelector('a');
                const swatch = counterpart.previousElementSibling;
                const ungraded = directory.tBodies[0].rows[2].lastElementChild;
                const events = document.querySelector('[aria-labelledby="quality-history-events"]');
                const heading = document.querySelector('h1');
                return {
                    heading: heading.getAttribute('aria-label') ?? heading.textContent.trim(),
                    counterpartHeading: directory.tHead.rows[0].lastElementChild.textContent.trim(),
                    link: [counterpart.hostname, decodeURIComponent(counterpart.pathname), counterpart.textContent.trim()],
                    grade: [swatch.getAttribute('aria-label'), swatch.title, swatch.querySelector('rect').getAttribute('fill')],
                    plainLink: Boolean(ungraded.querySelector(':scope > a[lang="zh"]')) && !ungraded.querySelector('.analysis-swatch'),
                    noCounterpart: !directory.tBodies[0].rows[1].lastElementChild.textContent.trim(),
                    charts: [...document.querySelectorAll('[data-quality-recognition-chart], [data-quality-history-chart]')].length,
                    eventGrades: [...events.querySelectorAll('input[name=grade]')].map(input => input.value),
                    eventSources: [...new Set([...events.querySelectorAll('tbody td:nth-child(4) a')].map(link => link.hostname))],
                    catalog: document.querySelector('main a[href^="/article-list-enwiki/"]').pathname,
                };
            })()`);
            const label = interfaceMessages['assessment.short_class.BL'][locale];
            assert.deepEqual(details, {
                heading: interfaceMessages['quality_history.enwiki_heading'][locale],
                counterpartHeading: interfaceMessages['enwiki_articles.zh_article'][locale],
                link: ['zh.wikipedia.org', '/wiki/街機冒險', locale === 'zh-hans' ? '街机冒险' : '街機冒險'],
                grade: [label, label, '#B2FF66'], plainLink: true,
                noCounterpart: true, charts: 2, eventGrades: ['FA', 'FL', 'GA'],
                eventSources: ['en.wikipedia.org'], catalog: '/article-list-enwiki/',
            }, 'the English history shares the charts and directory with English evidence and optional Chinese counterparts');
            if (scripting && locale === 'en' && [320, 1440].includes(width)) {
                await evaluate('document.querySelector(".quality-history-article-table").scrollIntoView({block: "start", behavior: "instant"})');
                const shot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
                fs.writeFileSync(path.join(outputRoot, `${locale}-quality-history-enwiki-articles-${width}.png`), Buffer.from(shot.data, 'base64'));
            }
            if (scripting && locale === 'zh-hans' && [390, 1440].includes(width)) {
                for (const name of ['quality-history-article-filter', 'quality-history-filter']) {
                    await evaluate(`(() => {
                        const panel = document.querySelector('details.${name}');
                        panel.open = true;
                        panel.scrollIntoView({block: 'start', behavior: 'instant'});
                    })()`);
                    const shot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
                    fs.writeFileSync(path.join(outputRoot, `${locale}-enwiki-${name}-${width}.png`), Buffer.from(shot.data, 'base64'));
                    await evaluate('document.querySelector("details.quality-history-filter").open = false');
                }
            }
        };
        const checkQualityHistory = async (locale, width, scripting = true) => {
            await checkColumnHeaders();
            const gaTooltip = {
                en: '2026 · GA · 5',
                'zh-hans': '2026 · 优良 · 5',
                'zh-hant': '2026 · 優良 · 5',
            }[locale];
            const history = await evaluate(`(() => {
                const chart = document.querySelector('[aria-labelledby="quality-history-annual"] [data-quality-history-chart]');
                const recognitions = document.querySelector('[aria-labelledby="quality-history-recognitions"] [data-quality-recognition-chart]');
                const lines = [...chart.querySelectorAll('.quality-history-line')].map(line => {
                    const {historyGrade} = line.parentElement.dataset;
                    const legend = chart.closest('section').querySelector('.quality-history-legend [data-history-grade="' + historyGrade + '"] .quality-history-line');
                    const style = getComputedStyle(line);
                    const legendStyle = getComputedStyle(legend);
                    return [historyGrade, style.stroke, style.strokeDasharray, style.stroke === legendStyle.stroke,
                        style.strokeWidth, legendStyle.strokeWidth, line.parentElement.querySelectorAll('polyline').length,
                        legend.parentElement.querySelectorAll('line').length];
                });
                const bars = [...recognitions.querySelectorAll('rect[data-history-year="2026"]')];
                const boxes = bars.map(bar => bar.getBBox());
                const stacked = boxes.slice(1).every((upper, index) => {
                    const lower = boxes[index];
                    return lower.x === upper.x && Math.abs(upper.y + upper.height - lower.y) < 0.02;
                });
                const barColors = bars.map(bar => {
                    const {historyGrade} = bar.dataset;
                    const fill = getComputedStyle(bar).fill;
                    const legend = recognitions.closest('section').querySelector('.quality-history-legend [data-history-grade="' + historyGrade + '"]');
                    return [historyGrade, fill, fill === getComputedStyle(legend).fill];
                });
                const tooltips = [chart, recognitions].map(svg => {
                    const mark = svg.querySelector('[data-history-grade="GA"][data-history-year="2026"]');
                    const label = mark.getAttribute('aria-label');
                    return mark.querySelector('title')?.textContent === label && label;
                });
                const events = document.querySelector('[aria-labelledby="quality-history-events"]');
                const date = events.querySelector('tbody time[datetime="2026-08-13"]');
                const row = date?.closest('tr');
                const source = row.cells[3].querySelector('a');
                const form = events.querySelector('form[data-paged-search]');
                const disclosure = form.closest('details.cdx-accordion');
                const checkboxes = name => [...form.querySelectorAll('input[type=checkbox][name=' + name + ']')]
                    .map(box => [box.value, box.checked, box.labels[0]?.textContent.trim()]);
                const dates = [...form.querySelectorAll('input[type=date]')]
                    .map(date => [date.name, date.value, date.labels[0]?.textContent.trim()]);
                const active = document.querySelector(${JSON.stringify(historyLink)});
                return {heading: document.querySelector('h1').getAttribute('aria-label') ?? document.querySelector('h1').textContent,
                    current: active.getAttribute('aria-current'), chart: Boolean(chart?.getBoundingClientRect().width),
                    lines, barColors, stacked, tooltips,
                    tables: document.querySelectorAll('main table').length,
                    eventCount: events.querySelectorAll('tbody tr').length,
                    headingEvents: events.querySelector('h2').getAttribute('aria-label') ?? events.querySelector('h2').textContent,
                    columnCount: row.cells.length,
                    note: events.querySelector('tbody time[datetime="2026-01-03"]').closest('tr').lastElementChild.textContent,
                    articleLinks: row.querySelectorAll('th[scope="row"] a').length,
                    catalog: document.querySelector('main a[href^="/article-list/"]').pathname,
                    article: row?.querySelector('th a')?.textContent,
                    source: decodeURIComponent(source.pathname).endsWith('/Special:PermanentLink/95405188'),
                    disclosure: [disclosure.open, disclosure.querySelector('summary').textContent.trim(), form.method, new URL(form.action).hash],
                    groups: [...form.querySelectorAll('legend')].map(label => label.textContent),
                    grades: checkboxes('grade'), results: checkboxes('view'), dates,
                    sizes: [...events.querySelector('select[name=size]').options].map(option => option.value),
                    columns: [...events.querySelectorAll('thead th a')].map(link => new URL(link.href).searchParams.get('sort')),
                    order: events.querySelector('thead th[aria-sort]').getAttribute('aria-sort')};
            })()`);
            assert.deepEqual(history, {heading: interfaceMessages['quality_analysis.guide_quality'][locale], current: 'page',
                chart: true, lines: [
                    ['FA', 'rgb(156, 189, 255)', 'none', true, '2.5px', '2.5px', 1, 1],
                    ['FL', 'rgb(156, 189, 255)', '0px, 6px', true, '2.5px', '2.5px', 1, 1],
                    ['AL', 'rgb(102, 255, 255)', '0px, 6px', true, '2.5px', '2.5px', 1, 1],
                    ['GA', 'rgb(102, 255, 102)', 'none', true, '2.5px', '2.5px', 1, 1],
                ], barColors: [
                    ['FA', 'rgb(156, 189, 255)', true], ['FL', 'rgb(156, 189, 255)', true],
                    ['AL', 'rgb(102, 255, 255)', true], ['GA', 'rgb(102, 255, 102)', true],
                ], stacked: true, tooltips: [gaTooltip, gaTooltip],
                headingEvents: interfaceMessages['quality_history.events'][locale], tables: 2, eventCount: 3, columnCount: 6, articleLinks: 1,
                note: {en: 'Promoted from good article status', 'zh-hans': '从优良条目晋级', 'zh-hant': '從優良條目升格'}[locale],
                catalog: '/article-list/', article: 'Withdrawn game', source: true,
                disclosure: [false, interfaceMessages['quality_analysis.filters'][locale], 'get', '#quality-history-events'],
                groups: ['filter_grade', 'filter_result', 'year'].map(key => interfaceMessages['quality_history.' + key][locale]),
                grades: ['FA', 'FL', 'A', 'AL', 'GA', 'Bplus'].map(grade => [grade, false,
                    interfaceMessages['quality_history.grade_name.' + grade][locale].replace(/^[a-z]/, char => char.toUpperCase())]),
                results: ['added', 'removed'].map(result => [result, false, interfaceMessages['quality_history.' + result][locale]]),
                dates: ['date_from', 'date_to'].map(name => [name, '', interfaceMessages['quality_history.' + name][locale]]),
                sizes: ['10', '20', '50', '100'],
                columns: ['article', 'grade', 'action', 'date'], order: 'descending'},
            'Quality history must show both charts and a sortable, filterable list of events');
            await checkHistoryDirectory(locale, 'quality-history', scripting);
            if (!scripting || locale !== 'zh-hant' || ![320, 1440].includes(width)) return;
            const articleDisclosure = 'document.querySelector("details.quality-history-article-filter")';
            await evaluate(`${articleDisclosure}.querySelector('summary').focus()`);
            await press('Enter', 13);
            assert.ok(await evaluate(`!${articleDisclosure}.open`), 'The article list filter must close with the keyboard');
            await press('Enter', 13);
            assert.ok(await evaluate(`${articleDisclosure}.open && ${articleDisclosure}.querySelector('input[name=title]').checkVisibility()`),
                'The article list filter must open with the keyboard');
            assert.deepEqual(await evaluate(`(${formSpacingProblems})()`), [], 'The article list filter uses Codex field spacing');
            assert.ok(await evaluate(`document.documentElement.scrollWidth <= innerWidth + 1`), 'The open article list filter fits the viewport');
            await evaluate(`${articleDisclosure}.scrollIntoView({block: 'start', behavior: 'instant'})`);
            const articleShot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
            fs.writeFileSync(path.join(outputRoot, `${locale}-quality-history-article-filters-${width}.png`), Buffer.from(articleShot.data, 'base64'));
            await press('Enter', 13);
            const settings = 'document.querySelector("[data-column-settings=history-articles]")';
            await evaluate(`${settings}.querySelector('[data-column-adjust]').focus()`);
            await press('Enter', 13);
            assert.ok(await evaluate(`${settings}.querySelector('[data-column-dialog]').matches(':modal') &&
                document.documentElement.scrollWidth <= innerWidth + 1`),
                'The column controls open with the keyboard and fit the viewport');
            const columnShot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
            fs.writeFileSync(path.join(outputRoot, `${locale}-history-columns-${width}.png`), Buffer.from(columnShot.data, 'base64'));
            await press('Escape', 27);
            const disclosure = 'document.querySelector("details.quality-history-filter")';
            await evaluate(`${disclosure}.querySelector('summary').focus()`);
            await press('Enter', 13);
            assert.ok(await evaluate(`${disclosure}.open && ${disclosure}.querySelector('form').checkVisibility()`),
                'The events filter must open with the keyboard');
            assert.deepEqual(await evaluate(`(${formSpacingProblems})()`), [], 'The open events filter uses Codex field spacing');
            assert.ok(await evaluate(`document.documentElement.scrollWidth <= innerWidth + 1`), 'The open events filter fits the viewport');
            await evaluate(`${disclosure}.scrollIntoView({block: 'center', behavior: 'instant'})`);
            const shot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
            fs.writeFileSync(path.join(outputRoot, `${locale}-quality-history-filters-${width}.png`), Buffer.from(shot.data, 'base64'));
            await press('Enter', 13);
            for (const chart of ['[data-quality-recognition-chart]', '[data-quality-history-chart]']) {
                const ga = `${chart} [data-history-grade="GA"][data-history-year="2026"]`;
                const hint = `document.querySelector('${chart}').closest('.quality-history-figure').querySelector('.quality-history-tooltip')`;
                const targetPoint = () => evaluate(`(() => {
                    const mark = document.querySelector('${ga}');
                    mark.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
                    const box = mark.getBoundingClientRect();
                    return {x: box.x + box.width / 2, y: box.y + box.height / 2};
                })()`);
                const assertHint = async caption => {
                    const placement = await evaluate(`(() => {
                        const hint = ${hint};
                        const mark = document.activeElement.getBoundingClientRect();
                        const box = hint.getBoundingClientRect();
                        const x = mark.left + mark.width / 2;
                        const gap = Math.max(mark.top - box.bottom, box.top - mark.bottom);
                        return {caption: hint.textContent, visible: !hint.hidden,
                            besideMark: box.left <= x && x <= box.right && gap >= 0 && gap <= 8,
                            inViewport: box.left >= 0 && box.right <= document.documentElement.clientWidth &&
                                box.top >= 0 && box.bottom <= document.documentElement.clientHeight};
                    })()`);
                    assert.deepEqual(placement, {caption, visible: true, besideMark: true, inViewport: true});
                };
                await call('Input.dispatchMouseEvent', {type: 'mouseMoved', ...await targetPoint()}, sessionId);
                assert.ok(await evaluate(`document.querySelector('${ga}').matches(':hover') && ${hint}.hidden`),
                    'Mouse hover must use the mark’s native tooltip');
                await evaluate(`document.querySelector('${chart}').closest('.table-scroll').focus({preventScroll: true})`);
                await press('Tab', 9);
                await press('End', 35);
                await assertHint(gaTooltip);
                await press('ArrowLeft', 37);
                await assertHint('2026 · 甲表 · 1');
                await press('Escape', 27);
                assert.ok(await evaluate(`${hint}.hidden && document.activeElement.matches('${chart} [data-history-year]')`),
                    'Escape must dismiss the hint and keep focus on the chart mark');
                await evaluate('document.activeElement.blur()');

                if (width === 320) {
                    await call('Emulation.setTouchEmulationEnabled', {enabled: true, maxTouchPoints: 1}, sessionId);
                    try {
                        const point = await targetPoint();
                        await call('Input.dispatchTouchEvent', {type: 'touchStart', touchPoints: [point]}, sessionId);
                        await call('Input.dispatchTouchEvent', {type: 'touchEnd', touchPoints: []}, sessionId);
                        await assertHint(gaTooltip);
                    } finally {
                        await call('Emulation.setTouchEmulationEnabled', {enabled: false}, sessionId);
                    }
                    await evaluate('document.activeElement.blur()');
                }
                await evaluate(`document.querySelector('${chart}').closest('.table-scroll').scrollLeft = 0`);
            }
            await evaluate('scrollTo(0, 0)');
        };
        const checkLanguageMenu = async (keyboard = true) => {
            const trigger = await evaluate(`(() => {
                scrollTo(0, 0);
                const menu = document.querySelector('.language-menu');
                menu.open = false;
                const summary = menu.querySelector('summary');
                const box = summary.getBoundingClientRect();
                return {x: box.left + box.width / 2, y: box.top + box.height / 2,
                    width: box.width, height: box.height, narrow: innerWidth < 640,
                    name: summary.getAttribute('aria-label'),
                    expectedName: menu.closest('nav').getAttribute('aria-label'),
                    labelHidden: getComputedStyle(summary.querySelector('.language-label')).display === 'none',
                    chevronHidden: getComputedStyle(summary, '::after').display === 'none'};
            })()`);
            assert.ok(trigger.name && trigger.name === trigger.expectedName, 'language trigger lost its accessible name');
            assert.equal(trigger.labelHidden, trigger.narrow, 'language text must be hidden only on narrow headers');
            assert.equal(trigger.chevronHidden, trigger.narrow, 'narrow language trigger must show only its icon');
            assert.ok(trigger.width >= 44 && trigger.height >= 44, 'language trigger needs a usable touch target');
            const activate = async () => {
                const {x, y} = trigger;
                await call('Input.dispatchMouseEvent', {type: 'mousePressed', x, y, button: 'left', clickCount: 1}, sessionId);
                await call('Input.dispatchMouseEvent', {type: 'mouseReleased', x, y, button: 'left', clickCount: 1}, sessionId);
            };
            await activate();
            const language = await evaluate(`(() => {
                const menu = document.querySelector('.language-menu');
                const panel = menu.querySelector('ul').getBoundingClientRect();
                const summary = menu.querySelector('summary').getBoundingClientRect();
                const links = [...menu.querySelectorAll('a[href]')];
                return {open: menu.open, count: links.length,
                    belowTrigger: panel.top >= summary.bottom,
                    withinViewport: panel.left >= 0 && panel.right <= innerWidth + 1 && panel.top >= 0 && panel.bottom <= innerHeight,
                    reachable: links.every(link => {
                        const box = link.getBoundingClientRect();
                        return box.width >= 120 && box.height >= 44 && link.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2));
                    })};
            })()`);
            assert.ok(language.open && language.count === 3, 'pointer click must open all language choices');
            assert.ok(language.belowTrigger && language.withinViewport, 'language choices must open below the trigger inside the viewport');
            assert.ok(language.reachable, 'language choices are clipped, too narrow, or covered');
            if (keyboard) {
                const size = await evaluate('({width: innerWidth, locale: document.documentElement.lang})');
                const shot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
                fs.writeFileSync(path.join(outputRoot, `${size.locale}-language-${size.width}.png`), Buffer.from(shot.data, 'base64'));
            }
            await activate();
            assert.equal(await evaluate("document.querySelector('.language-menu').open"), false, 'second click must close language choices');
            if (!keyboard) return;
            await evaluate("document.querySelector('.language-menu summary').focus()");
            await press('ArrowUp', 38);
            assert.equal(await evaluate(`(() => {
                const menu = document.querySelector('.language-menu');
                return menu.open && document.activeElement === [...menu.querySelectorAll('a[href]')].at(-1);
            })()`), true, 'ArrowUp should open the last language choice');
            await press('Escape', 27);
            assert.equal(await evaluate("!document.querySelector('.language-menu').open && document.activeElement === document.querySelector('.language-menu summary')"), true, 'Escape must close language choices and restore focus');
            await activate();
            await evaluate("document.querySelector('h1').click()");
            assert.equal(await evaluate("document.querySelector('.language-menu').open"), false, 'outside click must close language choices');
        };
        const checkNewsletterQuery = async locale => {
            const query = await evaluate(`(() => {
                const panel = document.querySelector('details.newsletter-query.cdx-accordion');
                const summary = panel.querySelector('summary');
                const legend = panel.querySelector('#newsletter-issue > legend');
                const options = panel.querySelectorAll('.cdx-radio--inline input[type=radio]');
                const selected = panel.querySelector('input[type=radio]:checked');
                const date = panel.querySelector('#newsletter-data-date');
                const dateLabel = date.labels[0];
                const box = element => element.getBoundingClientRect();
                const initial = date.value;
                const expanded = panel.open;
                summary.click();
                const collapsed = !panel.open;
                summary.click();
                return {
                    heading: summary.querySelector('.cdx-accordion__header__title').textContent.trim(),
                    legend: legend.textContent.trim(),
                    choice: selected.labels[0].textContent.trim(),
                    date: dateLabel.textContent.trim(),
                    toggle: expanded && collapsed && panel.open && selected.checked && date.value === initial,
                    stacked: box(legend).bottom < box(options[0]).top &&
                        box(legend.parentElement).bottom < box(dateLabel).top && box(dateLabel).bottom < box(date).top,
                    inline: innerWidth < 640 || box(options[0]).top === box(options[1]).top,
                };
            })()`);
            assert.deepEqual(query, {
                heading: interfaceMessages['newsletter.query'][locale],
                legend: interfaceMessages['newsletter.issue'][locale],
                choice: '2027-01 (' + interfaceMessages['newsletter.choice.current'][locale] + ')',
                date: interfaceMessages['newsletter.history.date'][locale],
                toggle: true, stacked: true, inline: true,
            }, "the newsletter query must keep separate labelled rows and preserve both choices when toggled");
        };
        const checkNewsletterControlHeights = async () => {
            const controls = await evaluate(`(() => {
                const selectors = '.newsletter-controls button, .newsletter-date-selection input, .newsletter-date-selection button, .newsletter-copy-controls .ui-button';
                const expected = 2 * parseFloat(getComputedStyle(document.documentElement).fontSize);
                return {expected, heights: [...document.querySelectorAll(selectors)].filter(control => control.getBoundingClientRect().height > 0).map(control => ({tag: control.tagName, height: control.getBoundingClientRect().height}))};
            })()`);
            assert.ok(controls.heights.length >= 4 && controls.heights.every(control => Math.abs(control.height - controls.expected) < 1), `newsletter controls must share the standard height: ${JSON.stringify(controls)}`);
        };
        const checkNewsletterActions = async locale => {
            const drafts = await evaluate(`[...document.querySelectorAll('.newsletter-draft')].map(section => ({
                title: section.querySelector('.newsletter-code summary').textContent.trim(),
                copy: section.querySelector('[data-newsletter-copy]').textContent.trim(),
                figures: Boolean(section.querySelector('[data-newsletter-figures], .newsletter-figures, [download], a[href^="/newsletter/charts/"]')),
                packet: section.querySelector('a[data-newsletter-open]')?.dataset.newsletterPacket,
                editor: section.querySelector('a[data-newsletter-open]')?.dataset.newsletterOpen,
                wikitext: section.querySelector('[data-newsletter-wikitext]').value,
            }))`);
            assert.deepEqual(drafts.map(({title, copy, figures}) => ({title, copy, figures})), ['', '/宣告', '/特優內容', '/專題'].map(suffix => ({
                title: 'WikiProject:電子遊戲/簡訊/2027-01' + suffix,
                copy: interfaceMessages['newsletter.copy'][locale],
                figures: false,
            })), 'each draft should have its plain page title and localized copy action without separate figures');
            assert.equal(await evaluate(`document.querySelector('a[href="/aranami-helper.user.js"]')?.textContent.trim()`), 'aranami-helper');
            for (const {title, packet, editor, wikitext} of drafts) {
                const {action} = JSON.parse(gunzipSync(Buffer.from(packet, 'base64')).toString());
                const target = new URL(editor);
                assert.equal(target.origin, 'https://zh.wikipedia.org');
                assert.equal(target.searchParams.get('title'), title);
                assert.equal(target.searchParams.get('aranami-action-id'), action.id);
                assert.equal(action.title, title);
                assert.equal(action.text, wikitext);
                assert.match(action.edit_summary, /2026年10月30日资料.*🌀/);
            }
        };
        const checkNewsletterKeyboardActions = async () => {
            await evaluate("document.querySelector('.newsletter-code').open = true; (document.querySelector('.newsletter-code .wikitext-preview') || document.querySelector('[data-newsletter-wikitext]')).focus()");
            await press("Tab", 9);
            assert.equal(await evaluate("document.activeElement.matches('[data-newsletter-copy]:focus-visible')"), true, "Copy code must be reachable with visible keyboard focus");
            await press("Tab", 9);
            assert.equal(await evaluate("document.activeElement.matches('.newsletter-copy-controls a:first-of-type:focus-visible')"), true, "View newsletter page must be reachable with visible keyboard focus");
            await press("Tab", 9);
            assert.equal(await evaluate("document.activeElement.matches('.newsletter-copy-controls a:nth-of-type(2):focus-visible')"), true, "Edit newsletter page must be reachable with visible keyboard focus");
        };
        const checkNewsletterDateChange = async () => {
            await call("Fetch.enable", {patterns: [{urlPattern: `${base}/newsletter/*`, resourceType: "Document", requestStage: "Request"}]}, sessionId);
            try {
                const navigation = wait("Fetch.requestPaused", sessionId);
                const selection = await evaluate(`(async () => {
                    const input = document.querySelector('#newsletter-data-date');
                    const form = input.form;
                    let submissions = 0;
                    form.addEventListener('submit', () => { submissions++; });
                    const invalid = [];
                    for (const value of ['2025-12-31', '2027-01-01']) {
                        input.value = value;
                        input.dispatchEvent(new Event('change', {bubbles: true}));
                        await new Promise(resolve => requestAnimationFrame(resolve));
                        invalid.push({valid: input.validity.valid, submissions});
                    }
                    input.value = input.value === input.min ? input.max : input.min;
                    const values = Object.fromEntries(new FormData(form));
                    input.dispatchEvent(new Event('change', {bubbles: true}));
                    return {invalid, submissions, values, noApplyButtons: [...document.querySelectorAll('.newsletter-controls button[type=submit], .newsletter-date-controls button[type=submit]')].every(button => button.getBoundingClientRect().height === 0)};
                })()`);
                const request = await navigation;
                // Keep the issue replacement in place while exercising native GET navigation.
                await call("Fetch.fulfillRequest", {requestId: request.requestId, responseCode: 204}, sessionId);
                assert.ok(selection.invalid.every(change => !change.valid && change.submissions === 0), "out-of-range date changes must not submit requests");
                assert.equal(selection.submissions, 1, "a valid date change must submit once automatically");
                assert.equal(selection.noApplyButtons, true, "newsletter changes should not require apply buttons");
                assert.equal(request.request.method, "GET", "date selection must remain read-only");
                const requested = new URL(request.request.url);
                assert.equal(requested.pathname, "/newsletter/");
                assert.deepEqual(Object.fromEntries(requested.searchParams), selection.values, "date navigation lost the current issue, date, or language");
                assert.equal(await evaluate("document.querySelector('[data-newsletter-wikitext]').value.startsWith('Fetched issue ')"), true, "intercepted date selection replaced the current document");
            } finally {
                await call("Fetch.disable", {}, sessionId);
            }
        };
        const checkNewsletterAccordion = async (enhanced = true) => {
            const result = await evaluate(`(async () => {
                const draft = document.querySelector('[data-newsletter-wikitext]');
                const accordion = draft.closest('details');
                const expected = '\\n{{模板|標題}}\\n' + '長條目名稱'.repeat(100) + '\\n</textarea><script>literal</script>\\n';
                const closed = !accordion.open;
                const toggled = new Promise(resolve => accordion.addEventListener('toggle', resolve, {once: true}));
                accordion.querySelector('summary').click();
                if (${enhanced}) await toggled;
                const preview = accordion.querySelector('.wikitext-preview');
                const view = preview || draft;
                const identifiers = [...document.querySelectorAll('[id]')].map(element => element.id);
                const borderless = [...document.querySelectorAll('.newsletter-draft details')].every(detail => {
                    const style = getComputedStyle(detail);
                    return ['Top', 'Right', 'Bottom', 'Left'].every(edge =>
                        style['border' + edge + 'Width'] === '0px' || style['border' + edge + 'Color'] === 'rgba(0, 0, 0, 0)');
                });
                return {closed, opened: accordion.open, literal: draft.value === expected,
                    readonly: draft.readOnly, native: draft.tagName === 'TEXTAREA',
                    visible: view.getBoundingClientRect().height > 0,
                    fits: view.scrollHeight <= view.clientHeight + 1,
                    highlighted: preview?.textContent === draft.value && Boolean(preview.querySelector('.wikitext-template')),
                    safe: draft.children.length === 0 && ![...document.scripts].some(script => script.textContent === 'literal'),
                    unique: new Set(identifiers).size === identifiers.length, borderless};
            })()`);
            assert.ok(result.closed && result.opened && result.visible, `native newsletter disclosure failed: ${JSON.stringify(result)}`);
            assert.ok(result.literal && result.readonly && result.native && result.safe && result.unique, `newsletter source semantics failed: ${JSON.stringify(result)}`);
            assert.equal(result.fits, true, 'expanded newsletter source should fit its wrapped text');
            assert.equal(result.highlighted, enhanced, 'syntax highlighting preserves the complete source');
            assert.equal(result.borderless, true, 'newsletter source accordions use their native borderless frame');
        };
        const checkWikitextPalette = async () => {
            const sample = "== Example ==\n{{Template|key=[[Article#Anchor|caption]]}} <!-- comment -->\n<ref>[https://example.org reference]</ref> ''italic'' '''strong'''\n<nowiki>{{literal}}</nowiki> <script>text</script>";
            try {
                await evaluate(`(async () => {
                    const detail = document.createElement('details');
                    detail.id = 'wikitext-palette-fixture';
                    const source = document.createElement('pre');
                    source.className = 'wikitext-preview';
                    source.setAttribute('data-wikitext', '');
                    source.textContent = ${JSON.stringify(sample)};
                    detail.append(source);
                    document.querySelector('main').append(detail);
                    const toggled = new Promise(resolve => detail.addEventListener('toggle', resolve, {once: true}));
                    detail.open = true;
                    await toggled;
                })()`);
                for (const [scheme, background, name, comment, heading, label] of [
                    ['light', 'rgb(248, 248, 248)', 'rgb(0, 128, 0)', 'rgb(61, 123, 123)', 'rgb(128, 0, 128)', 'rgb(118, 118, 0)'],
                    ['dark', 'rgb(39, 40, 34)', 'rgb(255, 70, 137)', 'rgb(149, 144, 119)', 'rgb(149, 144, 119)', 'rgb(248, 248, 242)'],
                ]) {
                    await call('Emulation.setEmulatedMedia', {features: [{name: 'prefers-color-scheme', value: scheme}]}, sessionId);
                    const palette = await evaluate(`(() => {
                        const source = document.querySelector('#wikitext-palette-fixture pre');
                        const span = name => source.querySelector('.wikitext-' + name);
                        const color = name => getComputedStyle(span(name)).color;
                        return {background: getComputedStyle(source).backgroundColor,
                            heading: color('subheading'), template: color('template'), link: color('link'), tag: color('tag'),
                            comment: color('comment'), label: color('label'), italic: getComputedStyle(span('emphasis')).fontStyle,
                            strong: getComputedStyle(span('strong')).fontWeight,
                            code: source.textContent, names: [...source.querySelectorAll('.wikitext-template')].map(node => node.textContent),
                            safe: !source.querySelector('script'), pageTheme: getComputedStyle(document.documentElement).colorScheme};
                    })()`);
                    assert.deepEqual(palette, {background, heading, template: name, link: name, tag: name, comment, label,
                        italic: 'italic', strong: '700', code: sample, names: ['Template'], safe: true, pageTheme: 'light'},
                    `Wikimedia ${scheme} colors preserve literal text and the page theme`);
                }
            } finally {
                await evaluate("document.querySelector('#wikitext-palette-fixture')?.remove()");
                await call('Emulation.setEmulatedMedia', {features: []}, sessionId);
            }
        };
        const initialControls = `(() => [...document.querySelectorAll('button, input:not([type=hidden]), select, summary, a.ui-button, .brand img, main h1, .newsletter-text')].filter(element => !element.closest('[data-execution-history], [data-quality-results], [data-quality-matrix], [data-authorship-basis], [data-column-settings], .ui-table-pager, dialog:not([open])') && !element.matches('.heading-copy')).map(element => {
            const style = getComputedStyle(element);
            const box = element.getBoundingClientRect();
            // Applying discussion limits or visible article columns can move the next section.
            const sectionTop = element.closest('.project-activity, section[aria-labelledby="quality-history-events"]')?.getBoundingClientRect().top ?? 0;
            return {tag: element.tagName, id: element.id, hidden: element.hidden,
                background: style.backgroundColor, color: style.color,
                border: style.borderColor, font: style.font,
                display: style.display, visibility: style.visibility,
                geometry: [box.x, box.y - sectionTop, box.width, box.height].map(value => Math.round(value * 100) / 100)};
        }))()`;
        const headingGeometry = `(() => [...document.querySelectorAll('main .page-heading h1, main h2[id], main h3[id][data-heading-link]')].filter(heading => !heading.closest('dialog, .ui-card, .article-card')).map(heading => {
            const box = heading.getBoundingClientRect();
            // Earlier sections can grow when a table receives its pager.
            const followsPagedContent = heading.id === 'log-archive'
                || heading.id === 'analysis-articles-heading'
                || heading.id === 'quality-history-events'
                || heading.id === 'project-activity-heading'
                || (heading.id === 'quality-authors' && document.getElementById('analysis-articles'));
            const sectionTop = followsPagedContent ? heading.parentElement.getBoundingClientRect().top : 0;
            const walker = document.createTreeWalker(heading, NodeFilter.SHOW_TEXT);
            let textLeft = null;
            let text;
            while ((text = walker.nextNode())) {
                const start = text.textContent.search(/\\S/);
                if (start < 0 || text.parentElement.closest('.heading-copy')) continue;
                const range = document.createRange();
                range.setStart(text, start);
                range.setEnd(text, start + 1);
                textLeft = Math.round(range.getBoundingClientRect().left * 100) / 100;
                break;
            }
            return {id: heading.id, geometry: [box.x, box.y - sectionTop, box.width, box.height].map(value => Math.round(value * 100) / 100), textLeft};
        }))()`;
        const assertHeadingAlignment = async surface => {
            assert.ok(await evaluate(`(() => {
                const box = document.querySelector('main').getBoundingClientRect();
                return matchMedia('(min-width: 1120px)').matches ||
                    Math.abs(box.left - (document.documentElement.clientWidth - box.right)) < 1;
            })()`), 'single-column content reserves equal margins on both sides');
            const headings = await evaluate(headingGeometry);
            assert.ok(headings.every(heading => heading.textLeft !== null && Math.abs(heading.textLeft - heading.geometry[0]) < 1), 'section text must remain at its original content left edge: ' + JSON.stringify(headings));
            if (['quality-analysis', 'enwiki-articles', ...historySurfaces, 'article-badges'].includes(surface)) {
                const filters = await evaluate(`(() => [...document.querySelectorAll('[data-filter-disclosure] > summary')]
                    .map(summary => !summary.querySelector('.heading-copy, .has-heading-link')))()`);
                assert.ok(filters.length > 0 && filters.every(Boolean), 'filter summaries leave their headings free of copy and permalink controls');
                assert.ok(await evaluate(`Boolean(document.querySelector('main .page-heading h1 > .heading-copy'))`),
                    'the rest of the page still offers heading links');
            }
            const targets = await evaluate(`(() => [...document.querySelectorAll('a.heading-copy')].map(button => {
                const heading = button.parentElement;
                const box = button.getBoundingClientRect();
                const title = heading.getBoundingClientRect();
                const style = getComputedStyle(button), parent = getComputedStyle(heading);
                const glyph = document.createRange();
                glyph.selectNodeContents(button);
                const offset = title.left - glyph.getBoundingClientRect().left;
                const expected = Math.min(title.left - 2, .87 * parseFloat(parent.fontSize));
                return {id: heading.id, left: box.left, gap: title.left - box.right, offset, expected,
                    top: box.top - title.top, width: box.width, height: box.height,
                    typography: style.fontSize === parent.fontSize && style.lineHeight === parent.lineHeight && style.fontWeight === '500'};
            }))()`);
            const misplaced = targets.filter(control => control.left < -0.5 || Math.abs(control.gap) > .5 ||
                Math.abs(control.offset - control.expected) > .5 || Math.abs(control.top) > .5 ||
                control.width < 24 || control.height < 24 || !control.typography);
            assert.deepEqual(misplaced, [], 'heading links must fit in the leading gutter, aligned with the first line');
        };
        const checkLeadingHeading = async id => {
            const selector = `#${id} > .heading-copy`;
            const outside = {type: 'mouseMoved', x: 0, y: 0};
            await call('Input.dispatchMouseEvent', outside, sessionId);
            const point = await evaluate(`(() => {
                document.activeElement.blur();
                const heading = document.getElementById(${JSON.stringify(id)});
                heading.scrollIntoView({block: 'center', behavior: 'instant'});
                const box = heading.getBoundingClientRect();
                return {x: box.left + 4, y: box.top + 4};
            })()`);
            const geometry = () => evaluate(`(() => {
                const heading = ${headingGeometry}.find(heading => heading.id === ${JSON.stringify(id)});
                heading.geometry[1] += scrollY;
                return heading;
            })()`);
            const initial = await geometry();
            const opacity = () => evaluate(`(async () => {
                const control = document.querySelector('${selector}');
                await Promise.allSettled(control.getAnimations().map(animation => animation.finished));
                return getComputedStyle(control).opacity;
            })()`);
            assert.equal(await opacity(), '0', 'the heading control must stay hidden at rest');
            await call('Input.dispatchMouseEvent', {type: 'mouseMoved', ...point}, sessionId);
            assert.equal(await opacity(), '1', 'hovering a heading must reveal its leading #');
            await call('Input.dispatchMouseEvent', {type: 'mouseMoved', x: point.x - 8, y: point.y}, sessionId);
            assert.ok(await evaluate(`(() => {
                const control = document.querySelector('${selector}');
                const style = getComputedStyle(control);
                return control.matches(':hover') && style.opacity === '1' && style.textDecorationLine === 'underline'
                    && style.backgroundColor === 'rgba(0, 0, 0, 0)';
            })()`), 'the gap before the heading must behave as part of the link');
            assert.deepEqual(await geometry(), initial, 'hovering the # must keep the title in place');
            await call('Input.dispatchMouseEvent', outside, sessionId);
            await evaluate(`document.querySelector('${selector}').focus({preventScroll: true})`);
            await press('Tab', 9, 8);
            await press('Tab', 9);
            assert.ok(await evaluate(`document.activeElement.matches('${selector}:focus-visible')`), 'Tab must reach the leading # with visible keyboard focus');
            assert.equal(await opacity(), '1');
            assert.deepEqual(await geometry(), initial, 'focusing the # must keep the title in place');
            await evaluate('document.activeElement.blur()');
            assert.equal(await opacity(), '0', 'the link hides again after leaving the heading');
            await call('Emulation.setTouchEmulationEnabled', {enabled: true, maxTouchPoints: 1}, sessionId);
            try {
                assert.equal(await opacity(), '1', 'touch users can find the link without hovering');
            } finally {
                await call('Emulation.setTouchEmulationEnabled', {enabled: false}, sessionId);
            }
            // A headless host can restore its native non-hover input after touch emulation.
            await call('Input.dispatchMouseEvent', outside, sessionId);
            const hover = await evaluate(`(async () => {
                await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                return matchMedia('(hover: hover) and (pointer: fine)').matches;
            })()`);
            assert.equal(await opacity(), hover ? '0' : '1', 'resting visibility must match the restored input capabilities');
        };
        const clickHeadingControl = async selector => {
            const target = await evaluate(`(async () => {
                const control = document.querySelector(${JSON.stringify(selector)});
                control.focus();
                control.scrollIntoView({block: 'center', behavior: 'instant'});
                await Promise.allSettled(control.getAnimations().map(animation => animation.finished));
                const box = control.getBoundingClientRect();
                const x = box.left + box.width / 2, y = box.top + box.height / 2;
                const style = getComputedStyle(control);
                return {x, y, hittable: document.elementFromPoint(x, y) === control,
                    visible: style.opacity === '1', unselectable: style.userSelect === 'none',
                    native: control.tagName === 'A' && Boolean(control.getAttribute('href'))};
            })()`);
            assert.ok(target.hittable && target.visible && target.unselectable && target.native,
                'heading copy must remain pointer-accessible and excluded from text selection: ' + JSON.stringify(target));
            await call('Input.dispatchMouseEvent', {type: 'mouseMoved', x: target.x, y: target.y}, sessionId);
            await call('Input.dispatchMouseEvent', {type: 'mousePressed', x: target.x, y: target.y, button: 'left', clickCount: 1}, sessionId);
            await call('Input.dispatchMouseEvent', {type: 'mouseReleased', x: target.x, y: target.y, button: 'left', clickCount: 1}, sessionId);
            await evaluate('new Promise(resolve => requestAnimationFrame(resolve))');
        };
        const checkHeadingCopy = async (selector, fragment, route) => {
            const destination = route + '?view=recent';
            const setup = await evaluate(`(async () => {
                const original = location.href;
                history.replaceState(null, '', ${JSON.stringify(destination)} + '&lang=' + document.documentElement.lang.toLowerCase());
                const heading = document.querySelector(${JSON.stringify(selector)});
                const label = heading.getAttribute('aria-label');
                heading.textContent = label;
                await new Promise(resolve => requestAnimationFrame(resolve));
                window.headingCopyValues = [];
                Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: async value => window.headingCopyValues.push(value)}});
                return {original, expected: '[[toolforge:aranami' + ${JSON.stringify(destination + (fragment ? `#${fragment}` : ''))} + '|' + label + ']]'};
            })()`);
            const control = selector + ' > a.heading-copy';
            await clickHeadingControl(control);
            const copied = await evaluate(`(() => {
                const control = document.querySelector(${JSON.stringify(control)});
                const before = window.headingCopyValues.length;
                let nativeModifiedClick = false;
                document.addEventListener('click', event => {
                    nativeModifiedClick = !event.defaultPrevented;
                    event.preventDefault();
                }, {once: true});
                control.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, ctrlKey: true}));
                return {values: [...window.headingCopyValues], busy: control.hasAttribute('aria-busy'),
                    fragment: location.hash,
                    feedback: control.title === document.body.dataset.headingCopySuccess && control.textContent === '✓',
                    nativeModifiedClick: nativeModifiedClick && window.headingCopyValues.length === before,
                    nativeHref: control.getAttribute('href')};
            })()`);
            assert.deepEqual(copied.values, [setup.expected], 'heading control copied a localized or unsafe target');
            assert.equal(copied.fragment, fragment ? '#' + fragment : '', 'section clicks must navigate to the original fragment');
            assert.ok(copied.feedback, 'successful copy must show localized feedback');
            assert.ok(!copied.busy && copied.nativeModifiedClick, 'copying must keep native modified-click behavior and release busy state');
            assert.equal(copied.nativeHref, fragment ? '#' + fragment : destination);
            if (fragment && await evaluate("document.documentElement.lang === 'en' && innerWidth === 1440")) {
                await call('Input.dispatchMouseEvent', {type: 'mouseMoved', x: 0, y: 0}, sessionId);
                const restored = await evaluate(`(async () => {
                    const control = document.querySelector(${JSON.stringify(control)});
                    control.blur();
                    const deadline = performance.now() + 3000;
                    while (getComputedStyle(control).opacity !== '0' && performance.now() < deadline)
                        await new Promise(resolve => requestAnimationFrame(resolve));
                    return control.textContent === '#' && control.title === control.getAttribute('aria-label')
                        && control.parentElement.matches(':target') && getComputedStyle(control).opacity === '0';
                })()`);
                assert.ok(restored, 'copy feedback must give way to the hidden # even at the targeted heading');
            }
            await evaluate(`Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: async () => { throw new Error('Denied'); }}})`);
            await clickHeadingControl(control);
            const fallback = await evaluate(`(() => {
                const dialog = document.querySelector('.heading-copy-dialog');
                const input = dialog.querySelector('input');
                return {open: dialog.open, selected: input.readOnly && input.value === ${JSON.stringify(setup.expected)} && input.selectionStart === 0 && input.selectionEnd === input.value.length,
                    nativeHref: dialog.querySelector('a').getAttribute('href'),
                    noCardControls: !document.querySelector('dialog h2 .heading-copy, .ui-card .heading-copy')};
            })()`);
            assert.ok(fallback.open && fallback.selected && fallback.noCardControls, 'heading manual fallback must retain selected source and omit dialog/card controls: ' + JSON.stringify(fallback));
            assert.equal(fallback.nativeHref, copied.nativeHref);
            await press('Escape', 27);
            await evaluate('new Promise(resolve => requestAnimationFrame(resolve))');
            assert.equal(await evaluate(`document.activeElement === document.querySelector(${JSON.stringify(control)})`), true, 'manual copy dialog must restore focus to its native link');
            await evaluate(`history.replaceState(null, '', ${JSON.stringify(setup.original)})`);
        };
        let stableInitializations = 0;
        for (const locale of locales) for (const width of [320, 1440]) for (const surface of surfaces) {
            const label = `${locale}/${surface}/${width}/initial-paint`;
            const articleList = ['quality-analysis', 'enwiki-articles'].includes(surface);
            try {
                await call("Emulation.setDeviceMetricsOverride", {width, height: 936, deviceScaleFactor: 1, mobile: false}, sessionId);
                pendingStartupScripts = [];
                const loaded = wait("Page.loadEventFired", sessionId);
                await call("Page.navigate", {url: `${base}/${locale}/${surface}.html`}, sessionId);
                await evaluate(`new Promise(resolve => {
                    const ready = () => {
                        if (document.readyState !== 'loading' && document.querySelector('main') && [...document.querySelectorAll('link[rel=stylesheet]')].every(link => link.sheet)) resolve();
                        else setTimeout(ready, 10);
                    };
                    ready();
                })`);
                const beforeHeadings = await evaluate(headingGeometry);
                assert.ok(beforeHeadings.every(heading => heading.textLeft !== null && Math.abs(heading.textLeft - heading.geometry[0]) < 1), 'native headings must remain aligned with their content before JavaScript');
                const before = await evaluate(initialControls);
                if (articleList) {
                    const firstRender = await evaluate(`new Promise(resolve => {
                        const check = () => {
                            const form = document.querySelector('[data-quality-matrix]');
                            if (!form) return setTimeout(check, 10);
                            const loading = document.querySelector('[data-quality-results-loading]');
                            const staged = document.querySelector('template[data-quality-results-template]')?.content;
                            const mixed = [...form.querySelectorAll('[data-matrix-importance][data-matrix-mixed]')];
                            window.qualityStagedResults = staged?.querySelector('[data-quality-results]');
                            resolve({
                                mixed: form.querySelectorAll('[data-matrix-importance]:indeterminate').length,
                                staticMixed: mixed.filter(input => getComputedStyle(input.nextElementSibling, '::before').height === '2px').length,
                                rows: form.querySelectorAll('[data-matrix-importance]').length,
                                selectedCells: form.querySelectorAll('[data-matrix-cell]:checked').length,
                                cells: form.querySelectorAll('[data-matrix-cell]').length,
                                scriptOption: Boolean(form.querySelector('[data-analysis-script-sensitive]')),
                                guideRemoved: !document.querySelector('.article-list-guide') && !staged?.querySelector('.article-list-guide'),
                                charts: document.querySelectorAll('[data-quality-chart] > svg').length,
                                liveTables: document.querySelectorAll('[data-quality-results] table').length,
                                stagedCharts: staged?.querySelectorAll('[data-quality-chart] > svg').length,
                                stagedTables: staged?.querySelectorAll('[data-quality-results] table').length,
                                status: loading?.querySelector('[role=status]').textContent,
                                progress: loading?.querySelector('.cdx-progress-bar').getBoundingClientRect().height > 0,
                                baselines: (staged || document).querySelectorAll('.analysis-violin-track').length
                            });
                        };
                        check();
                    })`);
                    assert.ok(firstRender.rows > 0, 'the prepared overview keeps its filter controls');
                    assert.ok(firstRender.guideRemoved, 'the retired guide must be absent from the first frame and prepared overview');
                    assert.equal(firstRender.scriptOption, surface === 'quality-analysis');
                    if (surface === 'enwiki-articles') assert.equal(firstRender.selectedCells, firstRender.cells);
                    if (usesVue(surface)) {
                        assert.equal(firstRender.mixed, firstRender.rows, 'the compatibility view must initialize mixed checkboxes before painting');
                        assert.equal(firstRender.charts, 3, 'the compatibility overview renders its charts on startup');
                    } else {
                        assert.equal(firstRender.staticMixed, surface === 'quality-analysis' ? firstRender.rows : 0, 'prepared assessment selection must be visible in the first frame');
                        assert.equal(firstRender.charts + firstRender.liveTables, 0, 'saved charts and tables must stay inert during first paint');
                        assert.equal(firstRender.stagedCharts, 3, 'the initial response must retain the prepared charts');
                        assert.ok(firstRender.stagedTables > 2, 'the initial response must retain the prepared tables');
                        assert.equal(firstRender.status, interfaceMessages['quality_analysis.loading_catalog'][locale]);
                        assert.ok(firstRender.progress, 'pending results must show a visible progress bar');
                        const shot = await call('Page.captureScreenshot', {format:'png', captureBeyondViewport:false}, sessionId);
                        const name = surface === 'enwiki-articles' ? 'enwiki' : 'quality';
                        fs.writeFileSync(path.join(outputRoot, `${locale}-${name}-initial-${width}.png`), Buffer.from(shot.data, 'base64'));
                    }
                    assert.equal(firstRender.baselines, 0, 'violin charts must omit the grey baseline');
                }
                const scripts = pendingStartupScripts;
                pendingStartupScripts = undefined;
                for (const send of scripts) send();
                await loaded;
                assert.equal(await waitForApp(), usesVue(surface) ? 'vue' : undefined, 'unexpected document renderer');
                if (articleList) {
                    await waitForQuality();
                    await checkColumnHelp(locale, surface === 'enwiki-articles');
                    const settings = await evaluate(`['articles', 'contributors', 'chart-articles'].map(key => {
                        const panel = document.querySelector('[data-column-settings="' + key + '"]');
                        return [panel.querySelector('[data-column-adjust]').textContent.trim(),
                            panel.querySelector('[data-column-dialog] .ui-dialog__header__title').textContent.trim()];
                    })`);
                    assert.deepEqual(settings, Array(3).fill(
                        ['adjust', 'title'].map(key => interfaceMessages['table_settings.' + key][locale])),
                        'article, contributor and chart result lists have localized column controls');
                }
                const progressive = articleList && !usesVue(surface);
                if (progressive) {
                    const stage = await evaluate(`(() => ({
                        moved: window.qualityStagedResults === document.querySelector('[data-quality-results]'),
                        pending: Boolean(document.querySelector('[data-quality-results-loading], [data-quality-results-template]')),
                        mixed: [...document.querySelectorAll('[data-matrix-importance]')].every(input => input.indeterminate === ${surface === 'quality-analysis'} && !input.hasAttribute('data-matrix-mixed'))
                    }))()`);
                    assert.deepEqual(stage, {moved: true, pending: false, mixed: true}, 'enhancement must move the single saved fragment and preserve the mixed state');
                }
                const after = await evaluate(initialControls);
                assert.deepEqual(after, before, "initialization changed control visibility, colors, typography, or layout");
                if (historySurfaces.includes(surface) || surface === 'article-badges') {
                    const panels = await evaluate(`[...document.querySelectorAll('[data-paged-table]')].map(root => {
                        const opener = root.querySelector('[data-column-adjust]');
                        const dialog = root.querySelector('[data-column-dialog]');
                        return !dialog.open && opener.checkVisibility() && opener.textContent.trim();
                    })`);
                    assert.deepEqual(panels, Array(surface === 'article-badges' ? 1 : 2).fill(interfaceMessages['table_settings.adjust'][locale]),
                        'Each native results table has a header action in the interface language');
                }
                const afterHeadings = await evaluate(headingGeometry);
                assert.deepEqual(progressive ? afterHeadings.filter(heading => beforeHeadings.some(before => before.id === heading.id)) : afterHeadings,
                    beforeHeadings, 'section-copy controls changed heading layout');
                await assertHeadingAlignment(surface);
                assert.deepEqual(await evaluate("window.aranamiStartupErrors"), [], "page initialization raised an error");
                stableInitializations++;
            } catch (error) {
                const scripts = pendingStartupScripts || [];
                pendingStartupScripts = undefined;
                for (const send of scripts) send();
                failures.push({label, error: error.message});
                console.error(`${label}: ${error.message}`);
            }
        }
        let checked = 0;
        matrix: for (const locale of locales) for (const width of widths) for (const surface of surfaces) {
            const label = `${locale}/${surface}/${width}`;
            try {
                await call("Emulation.setDeviceMetricsOverride", { width, height: 936, deviceScaleFactor: 1, mobile: false }, sessionId);
                const loaded = wait("Page.loadEventFired", sessionId);
                const [navigation] = await Promise.all([
                    call("Page.navigate", { url: `${base}/${locale}/${surface}.html` }, sessionId),
                    loaded,
                ]);
                assert.ok(!navigation.errorText, `navigation failed: ${navigation.errorText}`);
                assert.equal(await waitForApp(), usesVue(surface) ? 'vue' : undefined, 'unexpected document renderer');
                if (['quality-analysis', 'enwiki-articles'].includes(surface)) await waitForQuality();
                if (surface === 'maintenancecredits') await waitForMaintenancePage(1);
                assert.deepEqual(await evaluate("window.aranamiStartupErrors"), [], "page initialization raised an error");
                await checkSemantics();
                if (surface === 'article-badges' && [320, 1440].includes(width)) {
                    await checkBadgeRules(locale, width, true);
                    await checkBadgeEditions(locale, width);
                }
                await assertHeadingAlignment(surface);
                const dialogShells = await evaluate(`(() => [...document.querySelectorAll('dialog.page-updates')].map(dialog => ({
                    id: dialog.id,
                    codex: dialog.classList.contains('ui-dialog')
                        && Boolean(dialog.querySelector(':scope > .ui-dialog__header .ui-dialog__header__title'))
                        && Boolean(dialog.querySelector(':scope > .ui-dialog__body')),
                    hidden: !dialog.open && getComputedStyle(dialog).display === 'none'
                        && dialog.getBoundingClientRect().width === 0,
                })))()`);
                assert.ok(dialogShells.every(dialog => dialog.codex), `popup is missing its native dialog shell: ${JSON.stringify(dialogShells)}`);
                assert.ok(dialogShells.every(dialog => dialog.hidden), `closed popup is visible: ${JSON.stringify(dialogShells)}`);
                assert.equal(await evaluate("document.querySelectorAll('[data-v-app]').length"), Number(usesVue(surface)), "unexpected Vue roots");
                await checkContents(surface, locale);
                await checkNavigation(surface, locale);
                if (surface === 'home' && [320, 640, 1440].includes(width)) await checkStickyMasthead();
                const pages = await evaluate(`(async () => {
                    // The optional pager module can initialize after the document's load event.
                    const unmeasured = '.ui-table-pager:not([data-pager-rows]):has(> .ui-table-pager__start):has(> .ui-table-pager__center):has(> .ui-table-pager__end)';
                    const visible = () => [...document.querySelectorAll(unmeasured)].filter(pager => pager.getBoundingClientRect().width);
                    const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
                    const deadline = performance.now() + 3000;
                    let pending;
                    while ((pending = visible()).length) {
                        if (performance.now() > deadline) throw new Error('Visible pagers did not measure their groups: ' + pending.map(pager => pager.getAttribute('aria-label')).join(', '));
                        await frame();
                    }
                    await frame(); await frame();
                    return (${pagerProblems.toString()})();
                })()`);
                assert.deepEqual(pages, [], 'visible table pagers must align their groups to available space');
                if (locale === 'en' && width === 1440 && Object.hasOwn(enhancementAssets, surface)) {
                    const assets = enhancementAssets[surface];
                    assert.deepEqual(await evaluate(`(${enhancementRequests.toString()})()`), assets,
                        'startup requests only the table and source enhancements used by this document');
                    assert.equal(await evaluate("document.body.hasAttribute('data-table-pagers-ready')"),
                        assets.includes('/table_pager.js'), 'table observation starts only on applicable documents');
                }
                const layout = await evaluate(`(() => {
                    const visible = element => { const box = element.getBoundingClientRect(); return box.width > 0 && box.height > 0 && getComputedStyle(element).display !== 'none'; };
                    return { viewport: innerWidth, page: document.documentElement.scrollWidth,
                        archives: [...document.querySelectorAll('.log-download a.filename')].map(link => ({
                            visible: visible(link),
                            inline: !link.hasAttribute('download') && !new URL(link.href).searchParams.has('download')
                                && new URL(link.href).searchParams.has('file'),
                        })),
                        columns: [...document.querySelectorAll('table.operations-table')].map(table => ({ headers: table.querySelectorAll('thead th').length, cells: table.querySelector('tbody tr:not([hidden])')?.children.length })),
                        overflow: [...document.querySelectorAll('main *')].filter(element => visible(element) && element.getBoundingClientRect().right > innerWidth + 1).slice(0, 8).map(element => ({ tag: element.tagName, class: element.className, right: element.getBoundingClientRect().right })) };
                })()`);
                assert.ok(layout.page <= layout.viewport + 1, JSON.stringify(layout));
                if (["checks", "consistency", "quarterly"].includes(surface)) {
                    assert.ok(await evaluate(`(() => {
                        const headings = [...document.querySelectorAll('.consistency-section h2:not(dialog *)')];
                        const menus = document.querySelectorAll('.page-toc');
                        return headings.length > 0 && menus.length === 2 && [...menus].every(menu => {
                            const links = menu.querySelectorAll('a:not([href="#page-top"])');
                            return links.length === headings.length && headings.every((heading, index) =>
                                links[index].hash === '#' + heading.id &&
                                links[index].textContent === heading.getAttribute('aria-label') &&
                                heading.querySelector('a.heading-copy')?.hash === links[index].hash);
                        });
                    })()`), 'both Checks menus and copy links must target every visible check');
                }
                if (surface === "consistency" || surface === "quarterly") {
                    await checkDataTableLayout('[data-worklist-page] .consistency-table');
                    const worklist = await evaluate(`(() => {
                        const table = document.querySelector('.consistency-table');
                        const rows = [...table.tBodies[0].rows];
                        return {
                            labels: [...table.querySelectorAll('thead th')].map(th => th.textContent),
                            titles: rows.every(row => row.querySelector('th[scope=row] a[href^="https://zh.wikipedia.org/"]')),
                            ordinals: rows.map(row => row.cells[0].textContent),
                            details: rows.every(row => {
                                const link = row.querySelector('[data-consistency-detail]');
                                const dialog = document.getElementById(link.getAttribute('aria-controls'));
                                return link.hash === '#' + dialog.id && !dialog.open &&
                                    Boolean(dialog.querySelector('.consistency-talk a[href^="https://zh.wikipedia.org/"]')) &&
                                    Boolean(dialog.querySelector('a[href*="oldid="]'));
                            }),
                            native: [...document.querySelectorAll('.consistency-worklist form')].every(form => form.method === 'get'),
                            banner: Boolean(document.querySelector('.cdx-message--block.cdx-message--notice #consistency-userscript a')),
                        };
                    })()`);
                    const rowCount = surface === "quarterly" ? 1 : 10;
                    assert.deepEqual(worklist, {
                        labels: ["#", ...["quality_authorship.article", "consistency.repair.summary", "consistency.repair.action"].map(key => interfaceMessages[key][locale])],
                        titles: true, ordinals: Array.from({length: rowCount}, (_, index) => String(index + 1)),
                        details: true, native: true, banner: true,
                    });
                    if (surface === "consistency") {
                        assert.ok(await evaluate(`(() => {
                            const links = document.querySelectorAll('.consistency-action-cell .consistency-manual-link');
                            return links.length && [...links].every(link => {
                                const text = document.createRange();
                                text.selectNodeContents(link.firstChild);
                                return link.matches('.cdx-button--action-default.cdx-button--weight-normal') &&
                                    link.scrollWidth <= link.clientWidth + 1 && text.getClientRects().length <= 2;
                            });
                        })()`), 'manual edit buttons fit their cells without splitting words');
                        const repair = await evaluate(`(() => {
                            const actions = [...document.querySelectorAll('.consistency-review-action')];
                            const button = actions[0];
                            const url = new URL(button.dataset.consistencyOpen);
                            return {actions: actions.length, button: button.matches('button[type=button]'),
                                origin: url.origin, title: url.searchParams.get('title'), skin: url.searchParams.get('useskin'),
                                section: url.searchParams.get('section'), packet: button.dataset.consistencyPacket.length > 0,
                                label: button.textContent, trigger: button.closest('tr').querySelector('[data-consistency-detail]').getAttribute('aria-controls')};
                        })()`);
                        assert.deepEqual({...repair, trigger: Boolean(repair.trigger)}, {
                            actions: 1, button: true, origin: 'https://zh.wikipedia.org', title: 'Talk:Game_01',
                            skin: 'monobook', section: '0', packet: true, label: interfaceMessages['consistency.review_diff'][locale],
                            trigger: true,
                        });
                        const trigger = `[aria-controls="${repair.trigger}"]`;
                        await evaluate(`document.querySelector('${trigger}').focus()`);
                        await press('Enter', 13);
                        const dialog = await evaluate(`(() => {
                            const dialog = document.querySelector('dialog[open]');
                            const code = dialog?.querySelector('pre[data-wikitext]');
                            const manual = dialog?.querySelector('.consistency-repair-actions a[href*="section=0"][target="_blank"][rel="noopener"]');
                            const permalink = dialog?.querySelector('h3 .heading-copy');
                            return {id: dialog?.id, modal: dialog?.matches(':modal'),
                                permalink: permalink?.hash === '#' + dialog.id &&
                                    permalink.getBoundingClientRect().left > dialog.getBoundingClientRect().left,
                                code: code?.textContent,
                                manual: Boolean(manual?.querySelector('svg use[href$="#link-external"]')?.getBBox().width),
                                neutral: manual?.matches('.cdx-button.cdx-button--action-default.cdx-button--weight-normal') &&
                                    getComputedStyle(manual).backgroundColor === 'rgb(255, 255, 255)',
                                hint: manual?.querySelector('.visually-hidden')?.textContent.trim(),
                                appearance: Boolean(dialog?.querySelector('.consistency-appearance-list time[datetime]')),
                                comparisonOpen: dialog?.querySelector('.consistency-repair-diff').open,
                                fits: dialog?.getBoundingClientRect().right <= innerWidth};
                        })()`);
                        assert.deepEqual(dialog, {id: repair.trigger, modal: true, permalink: true, code: ' | maindateGA = 2026-10-30',
                            manual: true, neutral: true, hint: interfaceMessages['nav.opens_new_tab'][locale],
                            appearance: true, comparisonOpen: false, fits: true});
                        await evaluate("document.querySelector('dialog[open] .consistency-repair-diff > summary').focus()");
                        await press('Enter', 13);
                        assert.ok(await evaluate(`document.querySelector('dialog[open] details.consistency-repair-diff[open] .consistency-repair-value').getBoundingClientRect().height > 0`));
                        const copied = await evaluate(`(async () => {
                            let value;
                            Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: async text => {value = text;}}});
                            const dialog = document.querySelector('dialog[open]');
                            const button = dialog.querySelector('[data-copy-target]');
                            const code = document.getElementById(button.dataset.copyTarget);
                            button.click();
                            await Promise.resolve();
                            Object.defineProperty(navigator, 'clipboard', {configurable: true, value: undefined});
                            button.click();
                            const result = {literal: value === code.textContent,
                                highlighted: code.querySelector('.wikitext-label')?.textContent.trim() === 'maindateGA',
                                selected: getSelection().toString() === code.textContent};
                            getSelection().removeAllRanges();
                            return result;
                        })()`);
                        assert.deepEqual(copied, {literal: true, highlighted: true, selected: true});
                        await press('Escape', 27);
                        await evaluate('new Promise(resolve => requestAnimationFrame(resolve))');
                        assert.ok(await evaluate(`!document.querySelector('dialog[open]') && document.activeElement.matches('${trigger}')`),
                            'Escape returns focus to the repair summary');
                        await evaluate("document.querySelector('.consistency-review-action').click()");
                        assert.ok(await evaluate(`Boolean(document.querySelector('.consistency-action-status a[href="/aranami-helper.user.js"]'))`),
                            'without the helper, the action offers the install link beside the button');
                        if (width === 390 && locale === 'zh-hans') {
                            const script = fs.readFileSync(path.join(assetRoot, 'aranami-helper.user.js'), 'utf8');
                            await evaluate(`(() => {
                                const storage = new Map();
                                const start = new Function('location', 'GM', 'GM_openInTab', ${JSON.stringify(script)});
                                start({href: 'https://aranami.toolforge.org/checks/'}, {
                                    listValues: async () => [],
                                    setValue: async (key, value) => storage.set(key, value),
                                }, (url, options) => {
                                    const target = new URL(url);
                                    const packet = storage.get('repair:' + target.hash.split('=')[1]);
                                    window.repairHandoff = {skin: target.searchParams.get('useskin'), active: options.active,
                                        plan: packet.action.title, source: packet.action.text.includes('maindateGA=2026-10-30'),
                                        summary: packet.action.edit_summary.endsWith(' [[toolforge:aranami|🌀]]')};
                                    return {};
                                });
                                document.querySelector('.consistency-review-action').focus();
                            })()`);
                            await press('Enter', 13);
                            const handoff = await evaluate(`new Promise(resolve => {
                                const timer = setInterval(() => {
                                    if (!window.repairHandoff) return;
                                    clearInterval(timer);
                                    resolve(window.repairHandoff);
                                }, 10);
                                setTimeout(() => {clearInterval(timer); resolve(null);}, 500);
                            })`);
                            assert.deepEqual(handoff, {skin: 'monobook', active: true, plan: 'Talk:Game 01', source: true, summary: true});
                        }
                    }
                }
                if (surface === "about") {
                    await checkAboutCredits(locale);
                    assert.equal(await evaluate(
                        'document.querySelector(\'.about-credits a[href$="Tsunami_by_hokusai_19th_century.jpg"]\').title',
                    ), 'c:File:Tsunami by hokusai 19th century.jpg');
                    assert.equal(await evaluate(`document.querySelector('footer a[href="/monitor/"]').textContent`), interfaceMessages['nav.monitor'][locale]);
                    assert.equal(await evaluate("document.querySelector('#live-server-status, #tool-status')"), null);
                    if ([320, 1440].includes(width)) await checkHeadingCopy('main .page-heading h1', '', '/about/');
                }
                if (surface === "monitor") {
                    await checkServerSummary(locale);
                    if ([320, 1440].includes(width)) {
                        await checkHeadingCopy('#server-status-heading', 'server-status-heading', '/monitor/');
                    }
                }
                if (surface === "contentcredits") {
                    const medals = await evaluate(`[...document.querySelectorAll('.attribution-card a[href^="/assets/icons/medal-"]')].map(link => link.textContent)`);
                    assert.deepEqual(medals, Array.from({length: 6}, (_, index) => 'Rank ' + (index + 1) + ' medal'));
                }
                if (surface === "contentcredits" || surface === "maintenancecredits") {
                    const attribution = await evaluate(`(() => ({
                        cards: document.querySelectorAll('.attribution-card').length,
                        thumbnails: document.querySelectorAll('.attribution-thumbnail').length,
                        loaded: [...document.querySelectorAll('.attribution-thumbnail img')].every(img => img.complete && img.naturalWidth > 0),
                        authors: document.querySelectorAll('.attribution-details dt').length,
                    }))()`);
                    const expected = surface === "maintenancecredits" ? 23 : 16;
                    assert.equal(attribution.cards, expected);
                    assert.equal(attribution.thumbnails, expected);
                    assert.equal(attribution.authors, expected * 3);
                    assert.ok(attribution.loaded, 'credit thumbnails must load');
                    if (surface === "maintenancecredits") await checkMaintenanceCorrespondence(true);
                    if ([320, 1440].includes(width)) {
                        for (const id of surface === "maintenancecredits" ? ['attribution-images', 'template-correspondence'] : ['attribution-images']) {
                            await evaluate(`document.getElementById(${JSON.stringify(id)}).scrollIntoView()`);
                            const shot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
                            fs.writeFileSync(path.join(outputRoot, `${locale}-${surface}-${id}-${width}.png`), Buffer.from(shot.data, 'base64'));
                        }
                        await evaluate('window.scrollTo(0, 0)');
                    }
                }
                if (surface === "quarterly") {
                    const metrics = await evaluate(`(() => ({
                        count: document.querySelectorAll('.consistency-metrics dd').length,
                        unknown: document.querySelectorAll('.consistency-metrics .consistency-unknown').length,
                        zero: [...document.querySelectorAll('.consistency-metrics dd')].some(value => value.textContent === '0'),
                    }))()`);
                    assert.equal(metrics.count, 12, 'quarterly suggestions expose every expected metric');
                    assert.equal(metrics.unknown, 1, 'unknown evidence stays explicitly unknown');
                    assert.ok(metrics.zero, 'observed zero must remain a numeric zero');
                }
                if (surface === "logs") {
                    assert.ok(layout.archives.length >= 1, "segment reading links missing");
                    assert.ok(layout.archives.every(link => link.visible && link.inline), "archive filenames must open inline without forced downloads");
                    const caption = await evaluate(`(() => {
                        const caption = document.querySelector('section[aria-labelledby="log-archive"] caption');
                        const style = getComputedStyle(caption);
                        return {hidden: caption.classList.contains('visually-hidden') && style.position === 'absolute' && style.clipPath !== 'none',
                            headings: document.querySelectorAll('h2#log-archive').length};
                    })()`);
                    assert.ok(caption.hidden && caption.headings === 1, "archive needs one visible heading and an accessible hidden caption");
                    for (const columns of layout.columns) assert.equal(columns.headers, columns.cells);
                    const activity = await evaluate(`(() => {
                        const table = document.querySelector('.activity-table');
                        const filter = document.querySelector('.log-run-filter');
                        const link = table.querySelector('a[href*="run_id="]');
                        const download = document.querySelector('.log-files a[href*="download=1"]');
                        return {
                            rows: table.querySelectorAll('tbody tr').length,
                            rawFields: table.querySelectorAll('details, .log-fields').length,
                            runLink: new URL(link.href).searchParams.get('run_id').length,
                            download: new URL(download.href).searchParams.get('download'),
                            filterOpen: filter.open,
                            wide: table.scrollWidth > table.parentElement.clientWidth + 1,
                        };
                    })()`);
                    assert.deepEqual(activity, {rows: 2, rawFields: 0, runLink: 32, download: '1', filterOpen: false, wide: false});
                    if (width === 320) {
                        await evaluate("document.querySelector('.log-run-filter summary').focus()");
                        await press("Enter", 13);
                        assert.ok(await evaluate("document.querySelector('.log-run-filter').open"), "keyboard opens the run filter");
                        await press("Enter", 13);
                        assert.ok(await evaluate("!document.querySelector('.log-run-filter').open"), "keyboard closes the run filter");
                    }
                }
                if (surface === "discussions") {
                    const structure = await evaluate(`(() => {
                        const archive = document.querySelector('.discussion-archive');
                        const sections = [...archive.querySelectorAll('section > section')].map(section => section.getBoundingClientRect());
                        const plain = node => {
                            const style = getComputedStyle(node);
                            return style.backgroundColor === 'rgba(0, 0, 0, 0)' && style.borderWidth === '0px';
                        };
                        return {
                            plain: [archive, ...archive.querySelectorAll('section, h2, h3, .article-card')].every(plain),
                            headings: [...archive.querySelectorAll(':scope > section > h2')].map(node => node.id),
                            titles: [...archive.querySelectorAll('.discussion-topic')].every(node => node.tagName === 'H4'),
                            timestamps: document.querySelectorAll('.discussion-archive .source-updated').length,
                            fullWidth: [...archive.querySelectorAll('.discussion-opening')].every(opening =>
                                Math.abs(opening.getBoundingClientRect().width - archive.getBoundingClientRect().width) < 1),
                            contents: [...document.querySelectorAll('.contents-desktop > ul > li > a[href^="#discussion-"]')].map(link =>
                                [link.hash.slice(1), [...link.nextElementSibling.querySelectorAll('a')].map(child => child.hash.slice(1))]),
                            stacked: sections.every((box, index) => box.left === sections[0].left &&
                                box.right === sections[0].right && (!index || box.top > sections[index - 1].bottom)),
                        };
                    })()`);
                    const headings = [
                        'discussion-week-1', 'discussion-week-2', 'discussion-week-3', 'discussion-week-4',
                        'discussion-projects', 'discussion-drafts',
                        'discussion-categories-templates', 'discussion-other',
                    ];
                    assert.deepEqual(structure.contents, [
                        ['discussion-articles', headings.slice(0, 4)], ['discussion-nonarticles', headings.slice(4)],
                    ]);
                    assert.deepEqual(structure.headings, ['discussion-articles-heading', 'discussion-nonarticles-heading']);
                    assert.ok(structure.titles, 'discussion topics follow both section levels');
                    assert.equal(structure.timestamps, 0);
                    assert.ok(structure.plain, 'the archive uses unboxed sections, headings and entries');
                    assert.ok(structure.stacked, 'all discussion groups share one column');
                    assert.ok(structure.fullWidth, 'openings use the full width of the archive column');
                    const groups = await evaluate(`(() => [...document.querySelectorAll('.discussion-archive section > section')].map(section => {
                        const heading = section.querySelector(':scope > h3[data-heading-link]');
                        return {id: section.id, title: heading.getAttribute('aria-label'), level: heading.tagName, parent: section.parentElement.id,
                            subjects: [...section.querySelectorAll('.discussion-card .discussion-subject a')].map(link => link.textContent),
                            latest: [...section.querySelectorAll('.discussion-card')].map(card => [...card.querySelectorAll('time')].at(-1)?.dateTime)};
                    }))()`);
                    assert.deepEqual(groups.map(group => group.id), headings, 'monthly discussions need the eight ordered groups');
                    assert.ok(groups.every(group => group.level === 'H3'));
                    assert.ok(groups.slice(0, 4).every(group => group.parent === 'discussion-articles'));
                    assert.ok(groups.slice(4).every(group => group.parent === 'discussion-nonarticles'));
                    assert.ok(groups.every(group => group.title && group.subjects.length), 'each synthetic group must display its heading and saved discussions');
                    for (const group of groups) {
                        const instants = group.latest.map(value => Date.parse(value));
                        assert.ok(instants.every((value, index) => Number.isFinite(value) && (!index || instants[index - 1] >= value)), 'each discussion group must order latest comments from new to old');
                    }
                    assert.deepEqual(groups[0].subjects, ['Newer stub article', 'Older featured article'], 'latest comment time must order article cards independently of assessment grade');
                    assert.deepEqual(groups[3].subjects, ['Fourth-week article'], 'the final article group must include the exact twenty-eight-day boundary');
                    assert.equal(await evaluate("document.querySelectorAll('.discussion-card .assessment-chips').length"), 0, 'discussion cards must omit assessment chips on the dedicated page');
                    if ([320, 1440].includes(width)) await checkLeadingHeading('discussion-week-1-heading');
                }
                if (surface === 'home' || surface === 'discussions') await checkReviewTimeTreatment(locale);
                if (surface === "quality-history") await checkQualityHistory(locale, width);
                if (surface === "quality-history-enwiki") await checkEnglishHistory(locale, width);
                if (surface === "article-badges" && [320, 1440].includes(width)) {
                    const topic = await evaluate(`(() => {
                        const row = document.querySelector('.article-badges-table tbody tr');
                        const subject = row.querySelector('th[scope="row"]:not(.row-number)');
                        const swatch = subject.querySelector('.badge-assessment');
                        const title = subject.querySelector('a');
                        const item = row.querySelector('a[href^="https://www.wikidata.org/wiki/Q"]');
                        const selector = 'input[type="checkbox"][name="badge"]';
                        const choices = [...document.querySelectorAll(selector)];
                        const cleared = choices[0].form.cloneNode(true);
                        for (const box of cleared.querySelectorAll(selector)) box.checked = false;
                        return {
                            number: row.cells[0].textContent.trim(),
                            count: row.cells[3].textContent.trim(),
                            codes: [...row.cells[4].querySelectorAll('a')].map(link => link.textContent),
                            title: subject.innerText.trim(), itemReference: item.pathname === '/wiki/' + item.textContent.trim(),
                            leadingSwatch: swatch.nextElementSibling === title &&
                                swatch.querySelector('.analysis-swatch rect').getAttribute('fill') === '#B2FF66',
                            grade: swatch.getAttribute('aria-label'),
                            imageCount: subject.querySelectorAll('img').length,
                            titleWeight: getComputedStyle(title).fontWeight,
                            checked: choices.filter(box => box.checked).map(box => box.value).sort(),
                            cleared: new FormData(cleared).getAll('badge'),
                        };
                    })()`);
                    const grade = interfaceMessages['assessment.description.class.B'][locale];
                    assert.deepEqual(topic, {
                        number: '1', count: '2', codes: ['en', 'ja'], title: '第一款遊戲', itemReference: true,
                        leadingSwatch: true, imageCount: 0, titleWeight: '400',
                        grade: interfaceMessages['article_badges.assessment'][locale].replace('{grade}', grade),
                        checked: ['Q17437796', 'Q17437798', 'Q17506997', 'Q17559452', 'Q51759403'],
                        cleared: ['none'],
                    });
                }
                if (surface === "home") {
                    await checkHomeIntroduction();
                    const rankingLayout = await evaluate(`(() => {
                        const list = document.querySelector('.ranking-list .reader-metadata');
                        const [day, month] = list.children;
                        const original = list.style.cssText;
                        try {
                            list.style.inlineSize = 'max-content';
                            const together = day.offsetTop === month.offsetTop;
                            list.style.inlineSize = Math.ceil(Math.max(
                                day.getBoundingClientRect().width, month.getBoundingClientRect().width
                            )) + 'px';
                            return {together, separate: month.offsetTop > day.offsetTop,
                                intact: [day, month].every(row =>
                                    row.querySelector('time').offsetTop === row.querySelector('.site-rank').offsetTop),
                            };
                        } finally {
                            list.style.cssText = original;
                        }
                    })()`);
                    assert.deepEqual(rankingLayout, {together: true, separate: true, intact: true});
                    const metadata = await evaluate(`(() => ({
                        reviewAges: [...document.querySelectorAll('.reader-metadata [data-review-event] time')].map(time => ({
                            text: time.querySelector('button').textContent, value: time.dateTime,
                        })),
                        rankings: [...document.querySelectorAll('.ranking-list > li:first-child .reader-metadata > li')].map(row => ({
                            period: row.querySelector('time').dateTime,
                            dates: ['start', 'end'].map(key => new URL(row.querySelector('.pageviews-number').href).searchParams.get(key)),
                            rank: new URL(row.querySelector('.site-rank').href).searchParams.get('date'),
                            labelOutside: !row.querySelector('a time, time a, time[title]'),
                        })),
                        updates: [...document.querySelectorAll('.section-updated')].map(update => ({
                            heading: update.parentElement.querySelector('h2').id, label: update.textContent.trim(),
                            time: update.querySelector('time').dateTime,
                        })),
                        showcaseDates: [...document.querySelectorAll('[aria-labelledby=homepage-recognized] .reader-metadata time')].map(time => ({
                            text: time.textContent, title: time.title,
                        })),
                        participants: [...document.querySelectorAll('.review-participants')].map(item => item.textContent.trim()),
                        comments: [...document.querySelectorAll('.review-comments')].map(item => item.textContent.trim()),
                    }))()`);
                    await call('Input.dispatchMouseEvent', {type: 'mouseMoved', x: 0, y: 0}, sessionId);
                    const discussion = await evaluate(`(() => {
                        const card = [...document.querySelectorAll('#discussions .discussion-card')].find(card => card.querySelector('.discussion-topic').textContent.includes('LongUnbrokenDiscussionTopicIdentifier'));
                        const heading = card.querySelector('.discussion-topic');
                        const subject = heading.querySelector('.discussion-subject a');
                        const topic = heading.querySelector('[id^="discussion-topic-"] a');
                        const summary = card.querySelector('.discussion-opening');
                        const footer = card.querySelector('.reader-metadata');
                        const chip = card.querySelector('[data-discussion-activity]');
                        const reference = document.createElement('a');
                        reference.hidden = true;
                        document.body.append(reference);
                        const progressive = getComputedStyle(reference).color;
                        reference.remove();
                        return {
                            tag: card.tagName, namedByTopic: card.getAttribute('aria-labelledby') === heading.id,
                            joined: heading.textContent === subject.textContent + ' — ' + topic.textContent,
                            linkCount: card.querySelectorAll('a[href]').length, nestedLinks: card.querySelectorAll('a a').length,
                            subjectUrl: subject.href, topicUrl: topic.href,
                            title: subject.textContent, topic: topic.textContent,
                            topicSize: parseFloat(getComputedStyle(topic).fontSize),
                            chipBelow: chip.getBoundingClientRect().top >= topic.closest('h3').getBoundingClientRect().bottom,
                            blueSubject: getComputedStyle(subject).color === progressive, blueTopic: getComputedStyle(topic).color === progressive,
                            ordered: [heading, footer, summary].every((element, index, elements) => !index || elements[index - 1].compareDocumentPosition(element) & Node.DOCUMENT_POSITION_FOLLOWING),
                            assessments: card.querySelectorAll('[data-assessment]').length,
                            lastFact: footer.lastElementChild.className,
                            latestUrl: footer.querySelector('[data-review-event="replied"] a').href,
                            latestLabel: footer.querySelector('[data-review-event="replied"] a').textContent,
                        };
                    })()`);
                    assert.equal(discussion.tag, 'ARTICLE', 'discussion must use a semantic article');
                    assert.ok(discussion.namedByTopic && discussion.joined && discussion.ordered, 'the joined heading leads metadata and then the opening excerpt');
                    assert.ok(discussion.linkCount === 3 && discussion.nestedLinks === 0, 'discussion must contain separate subject, topic and newest-comment links');
                    assert.ok(discussion.subjectUrl.endsWith('/WikiProject:%E7%94%B5%E5%AD%90%E6%B8%B8%E6%88%8F'), 'discussion subject must link to its article');
                    assert.ok(discussion.topicUrl.endsWith('#Sources'), 'discussion topic must link to its exact talk section');
                    assert.ok(discussion.latestUrl.includes('#c-'), 'the latest comment links to the observed anchor');
                    assert.equal(discussion.latestLabel, interfaceMessages['reviews.replied_label'][locale],
                        'only the last-comment label links to the comment');
                    assert.equal(discussion.title, locale === 'zh-hant' ? 'WikiProject:電子遊戲' : 'WikiProject:电子游戏');
                    assert.ok(discussion.topic.includes('LongUnbrokenDiscussionTopicIdentifier'), 'discussion topic needs its own linked row');
                    assert.ok(discussion.blueSubject && discussion.blueTopic, 'discussion subject and topic must use the normal link color');
                    if (width < 640) {
                        assert.ok(discussion.topicSize >= 14 && discussion.topicSize < 16, 'long topics wrap using readable compact text');
                        assert.ok(discussion.chipBelow, 'the chip must leave the full line available to a long narrow topic');
                    }
                    assert.equal(discussion.assessments, 0, 'homepage discussions omit assessment chips');
                    assert.equal(discussion.lastFact, 'review-comments', 'discussion metadata ends with the comment count');

                    const activity = await evaluate(`(() => [...document.querySelectorAll('#discussions .discussion-card')].map(card => {
                        const chip = card.querySelector('[data-discussion-activity]');
                        return {state: chip?.dataset.discussionActivity ?? 'ordinary',
                            text: chip?.querySelector('.cdx-info-chip__text').textContent ?? '',
                            chipStyle: chip ? getComputedStyle(chip).display.endsWith('flex') : true};
                    }))()`);
                    assert.deepEqual(activity.slice(0, 4).map(item => item.state), ['recent', 'recent-hot', 'hot', 'ordinary'], 'discussion statuses reflect saved start and latest comment times');
                    for (const item of activity) {
                        const label = item.state === 'ordinary' ? '' : interfaceMessages['reviews.activity_' + item.state.replace('-', '_')][locale];
                        assert.ok(item.chipStyle, 'the status uses the shipped CSS-only InfoChip');
                        assert.equal(item.text, label, 'the activity state is conveyed in localized visible text');
                    }

                    const ageUnits = new Set();
                    const expectedAgeUnits = {
                        en: ['m', 'h', 'd', 'mo', 'yr'],
                        'zh-hans': ['分钟', '小时', '日', '个月', '年'],
                        'zh-hant': ['分鐘', '小時', '日', '個月', '年'],
                    }[locale];
                    const agePattern = {
                        en: /^\d+(mo|yr|m|h|d) ago$/,
                        'zh-hans': /^\d+(分钟|小时|日|个月|年)前$/,
                        'zh-hant': /^\d+(分鐘|小時|日|個月|年)前$/,
                    }[locale];
                    for (const age of metadata.reviewAges) {
                        const match = age.text.match(agePattern);
                        assert.ok(match, 'card ages must use English abbreviations or the selected Chinese units');
                        ageUnits.add(match[1]);
                        assert.match(age.value, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/);
                    }
                    assert.deepEqual([...ageUnits].sort(), [...expectedAgeUnits].sort(), 'review fixtures must cover the five localized age units');
                    const soloReview = await evaluate(`(() => {
                        const card = document.querySelector('#reviews .article-card-body');
                        const times = [...card.querySelectorAll('time')];
                        const article = card.querySelector('h3 a');
                        const review = card.querySelector('.reader-metadata > li:first-child a');
                        const latest = times.at(-1).querySelector('a');
                        return {times: times.map(time => time.dateTime), latest: times.at(-1).querySelector('button').popoverTargetElement.textContent,
                            linkTitle: latest.title,
                            latestUrl: latest.href, latestLabel: latest.textContent,
                            articleUrl: article.href, reviewUrl: review.href, reviewLabel: review.textContent,
                            status: card.querySelector('.cdx-info-chip__text')?.textContent ?? null,
                            participants: card.querySelector('.review-participants').textContent.trim(),
                            comments: card.querySelector('.review-comments').textContent.trim(),
                            lastFact: card.querySelector('.reader-metadata').lastElementChild.className};
                    })()`);
                    assert.equal(soloReview.times.length, 2, 'one-comment reviews retain both start and latest times');
                    assert.ok(soloReview.articleUrl.endsWith('/wiki/Game'));
                    assert.ok(soloReview.reviewUrl.endsWith('#Review_fac'));
                    assert.equal(soloReview.reviewLabel, interfaceMessages['reviews.fac'][locale]);
                    assert.equal(soloReview.status, null);
                    assert.equal(soloReview.times[0], soloReview.times[1], 'one observed comment can supply both timestamps');
                    assert.ok(soloReview.latest.includes('OpeningEditor') && soloReview.latest.includes(interfaceMessages['reviews.replied_action'][locale]), 'latest comment tooltip must identify the actual author and action');
                    assert.equal(soloReview.linkTitle, 'w:zh:Talk:Game#c-Solo');
                    assert.ok(soloReview.latestUrl.endsWith('#c-Solo'), 'latest comment needs its independently observed anchor');
                    assert.equal(soloReview.latestLabel, interfaceMessages['reviews.replied_label'][locale]);
                    assert.equal(soloReview.participants, interfaceMessages['reviews.participant_count'][locale].replace('{count}', '1'));
                    assert.equal(soloReview.comments, interfaceMessages['reviews.comments'][locale].replace('{count}', '1'));
                    assert.equal(soloReview.lastFact, 'review-comments', 'review metadata ends with the comment count');
                    const showcaseTypes = await evaluate("[...document.querySelectorAll('section[aria-labelledby=homepage-recognized] .homepage-type')].map(type => ({tag: type.tagName, text: type.textContent, title: type.closest('.article-card-body').querySelector('h3 a').textContent}))");
                    const actualTypeLabels = Object.entries(interfaceMessages).filter(([key]) => key.startsWith('homepage.type.')).map(([, labels]) => labels[locale]);
                    assert.ok(showcaseTypes.length && showcaseTypes.every(type => type.tag === 'LI' && actualTypeLabels.includes(type.text)), 'showcase types identify actual homepage appearances');
                    assert.ok(!showcaseTypes.some(type => type.title === 'Scheduled game'));
                    assert.equal(showcaseTypes.find(type => type.title === 'Good game')?.text, interfaceMessages['homepage.type.tga'][locale]);
                    assert.deepEqual(metadata.rankings, [
                        {period: '2026-10-17', dates: ['2026-09-18', '2026-10-17'], rank: '2026-10-17', labelOutside: true},
                        {period: '2026-09', dates: ['2025-10', '2026-09'], rank: '2026-09', labelOutside: true},
                        {period: '2025', dates: ['2015-03', '2026-09'], rank: '2025', labelOutside: true},
                    ]);
                    assert.deepEqual(metadata.updates,
                        ['reviews-heading', 'discussions-heading', 'homepage-recognized', 'homepage-pageviews', 'project-activity-heading'].map(heading => ({
                            heading, label: interfaceMessages['page.updated'][locale] + ' 2026-10-18 12:00',
                            time: '2026-10-18T12:00:00Z',
                        })));
                    assert.ok(metadata.showcaseDates.length >= 4 && metadata.showcaseDates.every(date =>
                        !date.title && /[（(][^）)]+[）)]$/.test(date.text)));
                    assert.ok(metadata.participants.every(count => (locale === 'en' ? /^Participants: [\d\s]+$/ : /^[参參][与與]者：[\d\s]+人$/u).test(count)));
                    assert.ok(metadata.comments.every(count => (locale === 'en' ? /^Comments: [\d\s]+$/ : /^留言[数數]：[\d\s]+[条條]$/u).test(count)));

                    const structure = await evaluate(`(() => {
                        const activityPanel = document.querySelector('.dashboard-activity');
                        const activity = activityPanel.getBoundingClientRect();
                        const highlights = document.querySelector('.dashboard-highlights').getBoundingClientRect();
                        const topics = [...document.querySelectorAll('#discussions .reader-list > li')];
                        const sideBySide = highlights.left > activity.left && highlights.top === activity.top;
                        const popularity = document.querySelector('.ranking-list');
                        const popularityStyle = getComputedStyle(popularity);
                        return {sideBySide,
                            stacked: highlights.top >= activity.bottom,
                            aligned: highlights.bottom === activity.bottom,
                            sameExcerptSize: getComputedStyle(activityPanel.querySelector('.article-extract')).fontSize ===
                                getComputedStyle(popularity.querySelector('.article-extract')).fontSize,
                            archive: document.querySelector('.global-navigation a[href="/discussions/"]').pathname,
                            intro: Boolean(document.querySelector('#discussions .reader-section-intro')),
                            topicCount: topics.length,
                            hiddenCards: [...document.querySelectorAll('.dashboard-grid .article-card')].filter(card => !card.checkVisibility()).length,
                            popularity: [...popularity.children].map(card => card.value),
                            images: document.querySelectorAll('.dashboard-grid img').length,
                            ranking: {marker: popularityStyle.listStyleType, indent: popularityStyle.paddingInlineStart},
                            panels: [...document.querySelectorAll('.dashboard-grid .reader-panel')].map(panel => ({
                                color: getComputedStyle(panel).backgroundColor,
                                bordered: getComputedStyle(panel).borderTopWidth === '1px',
                                divided: [...panel.querySelectorAll('.reader-list > li + li')].every(item => getComputedStyle(item).borderTopWidth === '1px'),
                            })),
                            lists: [...document.querySelectorAll('.reader-list')].map(list => ({
                                role: list.getAttribute('role'),
                                entries: [...list.children].map(item => {
                                    const article = item.querySelector('article');
                                    const heading = article?.querySelector('h3');
                                    return {tag: item.tagName, key: item.dataset.observationKey, linked: !!heading?.querySelector('a[href]'),
                                        named: heading?.id === article?.getAttribute('aria-labelledby'), graded: !!article?.querySelector('[data-assessment]')};
                                }),
                            })),
                        };
                    })()`);
                    assert.equal(structure.sideBySide, width >= 900, 'wide dashboards place highlights next to activity');
                    assert.equal(structure.stacked, width < 900, 'narrow dashboards place highlights below the activity');
                    if (width >= 900) assert.ok(structure.aligned, 'wide dashboard columns end at the same height');
                    assert.ok(structure.sameExcerptSize, 'excerpts use the same size in both columns');
                    assert.equal(structure.archive, '/discussions/');
                    assert.equal(structure.intro, false);
                    assert.equal(structure.topicCount, 12, 'all seven-day discussions remain on the dashboard');
                    assert.equal(structure.hiddenCards, 0, 'all cards chosen at render time are visible');
                    assert.ok(structure.popularity.length >= 4 && showcaseTypes.length >= 4);
                    assert.deepEqual(structure.popularity, [1, 3, 4, 5, 6].slice(0, structure.popularity.length),
                        'the showcase takes precedence over the second ranked article');
                    assert.equal(structure.images, 0, 'activity and highlights use text rather than per-row images');
                    assert.deepEqual(structure.ranking, {marker: 'none', indent: '0px'},
                        'popular articles share the unnumbered dashboard row layout');
                    assert.ok(structure.panels.length === 2 && structure.panels.every(panel => panel.bordered && panel.divided));
                    assert.equal(new Set(structure.panels.map(panel => panel.color)).size, structure.panels.length, 'each dashboard panel has a distinct tint');
                    assert.ok(structure.lists.length && structure.lists.every(list => list.role === 'list' && list.entries.every(item =>
                        item.tag === 'LI' && item.key && item.linked && item.named && !item.graded)), 'entries retain semantic lists, linked headings and stable identities');
                    const welcome = await evaluate(`(() => {
                        const welcome = document.querySelector('.dashboard-welcome');
                        const grid = document.querySelector('.dashboard-grid');
                        const activity = document.getElementById('project-activity');
                        const counts = welcome.querySelector('.dashboard-article-counts');
                        const groups = Array.from(activity.querySelectorAll(':scope > h3 + ul'), list => ({
                            heading: list.previousElementSibling, list,
                        }));
                        const quickLinks = activity.querySelector(':scope > header + nav');
                        const links = [...quickLinks.querySelectorAll('a')];
                        const emptyLabels = [...quickLinks.querySelectorAll(':scope > abbr')];
                        const swatch = document.createElement('span');
                        swatch.style.color = 'var(--color-option-red)';
                        activity.append(swatch);
                        const closedColor = getComputedStyle(swatch).color;
                        swatch.style.color = 'var(--color-subtle)';
                        const subtleColor = getComputedStyle(swatch).color;
                        swatch.remove();
                        const nomination = groups.find(({heading}) => heading.textContent ===
                            ${JSON.stringify(interfaceMessages['reviews.dykc'][locale])}).list.querySelector('li');
                        const groupBounds = groups.flatMap(({heading, list}) => [heading.getBoundingClientRect(), list.getBoundingClientRect()]);
                        const activityBounds = activity.querySelector(':scope > header').getBoundingClientRect();
                        return {ordered: welcome.getBoundingClientRect().bottom <= grid.getBoundingClientRect().top && grid.getBoundingClientRect().bottom <= activity.getBoundingClientRect().top,
                            welcome: welcome.querySelector('strong').textContent,
                            tagline: welcome.querySelector('span').textContent,
                            project: welcome.querySelector('span a').href,
                            projectName: welcome.querySelector('span a').textContent,
                            projectReference: welcome.querySelector('span a').title,
                            counts: counts.textContent,
                            countLinks: [...counts.querySelectorAll('a')].map(link => ({
                                number: link.textContent, path: link.pathname,
                                language: new URL(link.href).searchParams.get('lang'),
                            })),
                            reviewDate: nomination.querySelector('time')?.dateTime,
                            groups: groups.map(({heading}) => heading.textContent),
                            closedColor,
                            quickLinks: links.map(link => link.textContent),
                            emptyLabels: emptyLabels.map(label => label.textContent),
                            plainLabels: emptyLabels.every(label => label.tabIndex === -1 && label.title &&
                                getComputedStyle(label).color === subtleColor && getComputedStyle(label).textDecorationLine === 'none'),
                            destinations: links.every((link, index) => {
                                const heading = groups[index]?.heading;
                                return heading && document.getElementById(link.hash.slice(1)) === heading &&
                                    link.title === heading.textContent && link.getAttribute('aria-label')?.includes(heading.textContent);
                            }),
                            linksFit: quickLinks.scrollWidth <= quickLinks.clientWidth + 1,
                            fullWidthGroups: groupBounds.every((bounds, index) =>
                                bounds.left === activityBounds.left && bounds.width === activityBounds.width &&
                                (index === 0 || bounds.top >= groupBounds[index - 1].bottom)),
                            headingsStyled: groups.every(({heading, list}) => {
                                const style = getComputedStyle(heading);
                                return style.fontSize === getComputedStyle(list.querySelector('li')).fontSize && Number(style.fontWeight) >= 700;
                            }),
                            nominationWraps: nomination.getBoundingClientRect().height > parseFloat(getComputedStyle(nomination).lineHeight) &&
                                nomination.scrollWidth <= nomination.clientWidth + 1,
                            nomination: nomination.textContent,
                            nominationLinks: [...nomination.querySelectorAll('a')].map(link => {
                                const url = new URL(link.href);
                                return decodeURIComponent(url.pathname + url.search + url.hash);
                            }),
                            alerts: Object.fromEntries(groups.map(({heading, list}) => [
                                heading.textContent,
                                [...list.querySelectorAll('li')].map(item => {
                                    const time = item.querySelector('time');
                                    const participants = item.querySelector('button[popovertarget$="-participants"]');
                                    const reason = item.querySelector('button[popovertarget$="-reason"]');
                                    const subject = item.querySelector('.project-activity-subject > a');
                                    const triggers = [reason, participants].filter(Boolean);
                                    return {
                                        date: time?.dateTime,
                                        dateLabel: time?.textContent,
                                        dateColor: time && getComputedStyle(time).color,
                                        closed: item.classList.contains('project-activity-closed'),
                                        text: item.innerText,
                                        linkedSubject: subject && decodeURIComponent(subject.pathname + subject.hash),
                                        boldSubject: subject && Number(getComputedStyle(subject).fontWeight) >= 700,
                                        shortcuts: [...item.querySelectorAll('small.project-activity-shortcuts')].map(group => group.querySelectorAll('a').length),
                                        links: [...item.querySelectorAll('a')].map(link => {
                                            const url = new URL(link.href);
                                            return decodeURIComponent(url.pathname + url.search + url.hash);
                                        }),
                                        participants: participants?.textContent.trim(),
                                        breakdown: participants?.popoverTargetElement?.textContent,
                                        reason: reason?.popoverTargetElement?.textContent,
                                        tooltipTriggers: triggers.every(trigger => {
                                            const popup = trigger.popoverTargetElement;
                                            const style = getComputedStyle(trigger);
                                            return popup?.id === trigger.getAttribute('aria-describedby') && popup.getAttribute('role') === 'tooltip' &&
                                                !popup.matches(':popover-open') && !popup.children.length &&
                                                style.textDecorationLine === 'underline' && style.textDecorationStyle === 'dotted' &&
                                                getComputedStyle(trigger, '::after').content === 'none';
                                        }),
                                        discussionLinks: [...item.querySelectorAll('a')].filter(link =>
                                            link.textContent === ${JSON.stringify(interfaceMessages['activity.discussion'][locale])})
                                            .map(link => decodeURIComponent(link.pathname + link.hash)),
                                    };
                                }),
                            ]))};
                    })()`);
                    assert.ok(welcome.ordered, 'the welcome precedes the reading columns and project activity follows them');
                    assert.equal(welcome.welcome, interfaceMessages['page.welcome'][locale]);
                    assert.equal(welcome.tagline, interfaceMessages['page.tagline'][locale].replace('{project}', welcome.projectName));
                    assert.equal(welcome.projectName, interfaceMessages['page.project_name'][locale]);
                    assert.equal(decodeURI(welcome.project.replace('%3A', ':')), 'https://zh.wikipedia.org/wiki/WikiProject:电子游戏');
                    assert.equal(welcome.projectReference, 'w:zh:WikiProject:电子游戏');
                    assert.equal(welcome.counts, interfaceMessages['page.article_counts'][locale].replace('{total}', '17\u2009820').replace('{high_quality}', '1\u2009093'));
                    assert.deepEqual(welcome.countLinks, [
                        {number: '17\u2009820', path: '/article-list/', language: locale},
                        {number: '1\u2009093', path: '/quality-history/', language: locale},
                    ]);
                    assert.equal(welcome.reviewDate, '2026-10-07', 'project activity includes the review opening date');
                    const groupKeys = ['activity.afd', 'activity.mfd', 'activity.notability', 'activity.substub', 'activity.rfc',
                        'activity.split', 'activity.merge', 'reviews.fac', 'reviews.flc', 'reviews.acc', 'reviews.gan',
                        'reviews.bpan', 'reviews.pr', 'reviews.ppr', 'reviews.reassess', 'reviews.dykc', 'activity.itnc'];
                    assert.deepEqual(welcome.groups, groupKeys.map(key => interfaceMessages[key][locale]), 'groups follow the Chinese project workflow');
                    assert.deepEqual(welcome.quickLinks, ['AfD', 'XfD', 'N', 'SUB', 'RfC', 'SPL', 'MRG',
                        'FAC', 'FLC', 'ACR', 'GAN', 'BPAN', 'PR', 'PPR', 'ASSESS', 'DYKN', 'ITNC']);
                    assert.deepEqual(welcome.emptyLabels, ['CV', 'LLM', 'CSD', 'ER', 'RM', 'AFC',
                        'FAR', 'FLRC', 'GAR', 'MP']);
                    assert.ok(welcome.plainLabels, 'empty workflows use gray text outside the tab order');
                    assert.ok(welcome.destinations && welcome.linksFit, 'quick links wrap and name their matching workflow headings');
                    assert.ok(welcome.fullWidthGroups, 'workflow headings and lists stack at full content width');
                    assert.ok(welcome.headingsStyled, 'workflow headings use bold body-sized text');
                    if (width === 320) assert.ok(welcome.nominationWraps, 'the nomination wraps inside the narrow activity list');
                    assert.ok(welcome.nomination.startsWith({
                        en: '07 Oct 2026 – Review DYKC game (talk · edit · hist) was nominated for DYK by NominationEditor (t · c); see discussion',
                        'zh-hans': '2026年10月7日 — Review DYKC game（议·纂·志） 由NominationEditor（议·勋）提名DYK；见讨论',
                        'zh-hant': '2026年10月7日 — Review DYKC game（議·纂·誌） 由NominationEditor（議·勛）提名DYK；見討論',
                    }[locale]), 'review activity identifies the nomination and its discussion');
                    const pluralParticipants = {
                        en: '3 participants', 'zh-hans': '3人参与', 'zh-hant': '3人參與',
                    }[locale];
                    assert.ok(welcome.nomination.endsWith({en: '; see discussion', 'zh-hans': '；见讨论', 'zh-hant': '；見討論'}[locale]),
                        'DYK activity ends with the original discussion');
                    assert.deepEqual(welcome.nominationLinks, [
                        '/wiki/Game', '/wiki/Special:TalkPage/Review_DYKC_game',
                        '/w/index.php?title=Review+DYKC+game&action=edit', '/w/index.php?title=Review+DYKC+game&action=history',
                        '/wiki/User:NominationEditor', '/wiki/User_talk:NominationEditor', '/wiki/Special:Contributions/NominationEditor',
                        '/wiki/Talk:Game#Review_dykc',
                    ]);
                    const alertsFor = key => welcome.alerts[interfaceMessages[key][locale]];
                    const [candidate] = alertsFor('activity.itnc');
                    assert.equal(candidate.date, '2026-10-08', 'the nomination date stays with the candidate');
                    assert.ok(candidate.closed && candidate.text.includes(interfaceMessages['activity.action.itnc_recent_death'][locale]));
                    assert.ok(candidate.text.includes(interfaceMessages['activity.outcome.posted'][locale]));
                    assert.deepEqual(candidate.discussionLinks, ['/wiki/Special:PermanentLink/46#RD:_Game_composer']);
                    assert.deepEqual(alertsFor('activity.mfd').map(item => item.discussionLinks[0]), [
                        '/wiki/Wikipedia:頁面存廢討論/記錄/2026/10/16#Category:Games',
                        '/wiki/Wikipedia:頁面存廢討論/記錄/2026/10/08#Template:Game_list',
                    ], 'page deletion entries keep their individual source discussions');
                    const [featuredReview] = alertsFor('reviews.fac');
                    assert.ok(featuredReview.text.endsWith({en: '; see discussion', 'zh-hans': '；见讨论', 'zh-hant': '；見討論'}[locale]),
                        'featured article reviews end with the original discussion');
                    const deletions = alertsFor('activity.afd');
                    assert.deepEqual(deletions.map(item => item.date), ['2026-10-16', '2026-10-08', '2026-10-08'],
                        'open and closed AfD entries display their original opening dates');
                    const [nominationOnly, withReplies, closed] = deletions;
                    assert.deepEqual(deletions.map(item => item.closed), [false, false, true]);
                    assert.equal(closed.dateColor, welcome.closedColor, 'closed dates use the red Codex token');
                    assert.notEqual(closed.dateColor, withReplies.dateColor);
                    assert.deepEqual(deletions.map(item => item.text.includes(interfaceMessages['activity.relisted'][locale])),
                        [false, true, true], 'open and closed relisted discussions keep the relist notice');
                    assert.ok(closed.text.includes(interfaceMessages['activity.outcome.kept'][locale]));
                    assert.ok(closed.links.includes('/w/index.php?oldid=45#Platform_game'));
                    assert.equal(nominationOnly.linkedSubject, '/wiki/Game', 'the subject links to the article');
                    assert.deepEqual(deletions.map(item => item.boldSubject), [true, false, false], 'only the recent open AfD title is bold');
                    assert.deepEqual(nominationOnly.shortcuts, [3, 2], 'subject and byline shortcuts each form one group');
                    assert.ok(nominationOnly.text.includes({
                        en: 'was nominated for deletion by DeletionNominator',
                        'zh-hans': '由DeletionNominator（议·勋）提出存废讨论',
                        'zh-hant': '由DeletionNominator（議·勛）提出存廢討論',
                    }[locale]), 'the sentence describes who nominated the subject');
                    assert.ok(nominationOnly.links.includes('/wiki/Wikipedia:頁面存廢討論/記錄/2026/10/16#Game'),
                        'AfD must link to the precise daily-log discussion');
                    assert.ok(!nominationOnly.links.includes('/w/index.php?oldid=42'), 'AfD ends with its discussion and participation');
                    assert.deepEqual(nominationOnly.links.filter(link => link.includes('DeletionNominator')), [
                        '/wiki/User:DeletionNominator', '/wiki/User_talk:DeletionNominator', '/wiki/Special:Contributions/DeletionNominator',
                    ], 'the AfD byline links its nominator, their talk, and their contributions');
                    assert.equal(nominationOnly.participants, {en: '0 participants', 'zh-hans': '0人参与', 'zh-hant': '0人參與'}[locale]);
                    assert.equal(withReplies.participants, pluralParticipants);
                    assert.equal(nominationOnly.breakdown, {
                        en: '0 for deletion · 0 for retention', 'zh-hans': '0人主张删除·0人主张保留', 'zh-hant': '0人主張刪除·0人主張保留',
                    }[locale], 'zero responses and positions are observed facts');
                    assert.equal(withReplies.breakdown, {
                        en: '1 for deletion · 2 for retention', 'zh-hans': '1人主张删除·2人主张保留', 'zh-hant': '1人主張刪除·2人主張保留',
                    }[locale], 'hover text describes the separate deletion and retention counts');
                    assert.ok(nominationOnly.reason.includes('<draft> & 原文') && nominationOnly.reason.endsWith('再提請審閱。'),
                        'the nomination tooltip contains the complete escaped saved reason');
                    assert.ok(!nominationOnly.text.includes(nominationOnly.reason) && withReplies.reason === undefined,
                        'the reason only appears in the tooltip and only when saved');
                    assert.ok(deletions.every(item => item.tooltipTriggers), 'deletion tooltip triggers have dotted underlines and accessible descriptions without an arrow');
                    const [request] = alertsFor('activity.rfc');
                    assert.equal(request.date, '2026-10-17');
                    assert.equal(request.boldSubject, false, 'a recent check date does not make the title bold');
                    assert.equal(request.dateLabel, {
                        en: 'Checked 17 Oct 2026', 'zh-hans': '2026年10月17日查阅', 'zh-hant': '2026年10月17日查閱',
                    }[locale], 'a legacy tag uses the separately labelled check date');
                    assert.ok(request.text.includes(interfaceMessages['activity.action.rfc'][locale]) && request.links.includes('/wiki/Talk:Game'));
                    assert.ok(request.text.endsWith({en: '; see discussion', 'zh-hans': '；见讨论', 'zh-hant': '；見討論'}[locale]));
                    assert.deepEqual(request.discussionLinks, ['/wiki/Talk:Game']);
                    const [merge, tagged] = alertsFor('activity.merge');
                    assert.equal(merge.date, '2026-10-14');
                    assert.ok(merge.links.includes('/wiki/Music_game') && merge.links.includes('/wiki/Talk:Music_game#合併建議'),
                        'the merge proposal links the destination and discussion');
                    assert.ok(merge.text.includes({
                        en: 'is proposed for merging into Music game by MergeEditor',
                        'zh-hans': '由MergeEditor（议·勋）提议并至Music game',
                        'zh-hant': '由MergeEditor（議·勛）提議併至Music game',
                    }[locale]), 'the merge proposal conveys the direction relative to its subject');
                    assert.equal(merge.reason, '無法滿足收錄標準。');
                    assert.ok(merge.tooltipTriggers && !merge.text.includes(merge.reason), 'a merge reason is available from the proposal verb');
                    assert.equal(tagged.date, '2026-08-11');
                    assert.ok(tagged.text.includes({
                        en: 'Draft:阿神 (talk · edit · hist) is proposed for merging into 阿神 by 張阿瓜',
                        'zh-hans': 'Draft:阿神（议·纂·志） 由張阿瓜（议·勋）提议并至阿神',
                        'zh-hant': 'Draft:阿神（議·纂·誌） 由張阿瓜（議·勛）提議併至阿神',
                    }[locale]), 'the tagged merge uses the localized proposal sentence');
                    assert.ok(tagged.links.includes('/wiki/阿神') && tagged.links.includes('/wiki/User:張阿瓜'));
                    assert.ok(tagged.text.endsWith({en: '; no discussion', 'zh-hans': '；无讨论', 'zh-hant': '；無討論'}[locale]),
                        'a tag placement with a talk-page fallback has no discussion');
                    assert.deepEqual(tagged.discussionLinks, ['/wiki/Draft_talk:阿神']);
                    const [split, taggedSplit] = alertsFor('activity.split');
                    assert.equal(split.date, '2026-09');
                    assert.equal(split.dateLabel, {en: 'September 2026', 'zh-hans': '2026年9月', 'zh-hant': '2026年9月'}[locale],
                        'the split date keeps its recorded month precision');
                    assert.ok(split.links.includes('/wiki/Game_character_list') && split.links.includes('/wiki/Talk:Game#拆分建議'),
                        'the split proposal links the proposed page and talk section');
                    assert.equal(taggedSplit.date, '2023-12-10');
                    assert.equal(taggedSplit.linkedSubject, '/wiki/我的世界#基岩版');
                    assert.ok(taggedSplit.links.includes('/wiki/我的世界：基岩版'));
                    assert.ok(taggedSplit.text.includes({
                        en: 'is proposed for splitting into 我的世界：基岩版 by Kunjinkao',
                        'zh-hans': '由Kunjinkao（议·勋）提议拆分至我的世界：基岩版',
                        'zh-hant': '由Kunjinkao（議·勛）提議拆分至我的世界：基岩版',
                    }[locale]), 'the split tag placement credits its proposer');
                    assert.ok(taggedSplit.text.endsWith({en: '; no discussion', 'zh-hans': '；无讨论', 'zh-hant': '；無討論'}[locale]));
                    assert.deepEqual(taggedSplit.discussionLinks, ['/wiki/Talk:我的世界']);
                    assert.equal(await evaluate("document.querySelectorAll('#tool-status, #backlog').length"), 0, 'dashboard keeps operational status in its own view');
                    if ([320, 390, 640, 1440].includes(width)) {
                        await checkNavigationMenu(articleListsMenu, 'Article lists');
                        await checkNavigationMenu(toolsMenu, 'Tools');
                        await checkLanguageMenu();
                    }
                }
                if (surface === "newsletter") {
                    await checkNewsletterQuery(locale);
                    await checkNewsletterActions(locale);
                    await checkNewsletterControlHeights();
                    await checkNewsletterAccordion();
                    if (locale === 'en' && width === 390) await checkWikitextPalette();
                    const calendar = await evaluate(`(() => {
                        const input = document.querySelector('#newsletter-data-date');
                        const box = input.getBoundingClientRect();
                        return {type: input.type, visible: !input.hidden,
                            metadataAbsent: !document.querySelector('[data-newsletter-metadata]'),
                            noApplyButtons: [...document.querySelectorAll('.newsletter-controls button[type=submit], .newsletter-date-controls button[type=submit]')].every(button => button.getBoundingClientRect().height === 0),
                            count: document.querySelectorAll('input[name="date"]').length,
                            duplicate: !!document.querySelector('[name="feature_date"]'),
                            minimum: input.min, maximum: input.max,
                            withinViewport: box.left >= 0 && box.right <= innerWidth + 1};
                    })()`);
                    assert.equal(calendar.type, "date");
                    assert.equal(calendar.visible, true);
                    assert.equal(calendar.metadataAbsent, true, "removed draft metadata is still displayed");
                    assert.equal(calendar.noApplyButtons, true, "automatic issue and date selection should not show apply buttons");
                    assert.equal(calendar.count, 1);
                    assert.equal(calendar.duplicate, false);
                    assert.equal(calendar.minimum, "2026-01-01");
                    assert.equal(calendar.maximum, "2026-12-31");
                    assert.equal(calendar.withinViewport, true);
                    if ([320, 640, 1440].includes(width)) {
                        const nextIssue = await evaluate(`document.querySelector('#newsletter-issue input[name="issue"]:not(:checked)').value`);
                        const nextDraft = {
                            id: '8'.repeat(64), type: 'edit_newsletter', title: 'WikiProject:電子遊戲/簡訊/' + nextIssue,
                            text: 'Fetched issue ' + nextIssue + ' {{literal|<source>}}', edit_summary: '[[toolforge:aranami|🌀]]',
                        };
                        const nextHandoff = 'https://zh.wikipedia.org/w/index.php?' + new URLSearchParams({
                            title: nextDraft.title, 'aranami-action-id': nextDraft.id, useskin: 'monobook', safemode: '1', action: 'edit',
                        });
                        const nextPacket = gzipSync(JSON.stringify({schema: 2, action: nextDraft})).toString('base64');
                        const switched = await evaluate(`(async () => {
                            const group = document.getElementById('newsletter-issue');
                            const other = [...group.querySelectorAll('input[type=radio][name=issue]')].find(input => !input.checked);
                            const page = document.documentElement;
                            const originalFetch = window.fetch;
                            const source = await (await originalFetch(location.href)).text();
                            let request;
                            let copied;
                            let writes = 0;
                            const clipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
                            Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: async text => { copied = text; writes++; }}});
                            window.fetch = async (url, options) => {
                                request = {url: String(url), method: options?.method || 'GET'};
                                const response = new DOMParser().parseFromString(source, 'text/html');
                                for (const input of response.querySelectorAll('#newsletter-issue input[name=issue]')) input.toggleAttribute('checked', input.value === other.value);
                                response.querySelector('.newsletter-date-controls input[name=issue]').value = other.value;
                                response.querySelector('[data-newsletter-wikitext]').textContent = ${JSON.stringify(nextDraft.text)};
                                const nextEdit = response.querySelector('a[data-newsletter-open]');
                                nextEdit.dataset.newsletterOpen = ${JSON.stringify(nextHandoff)};
                                nextEdit.dataset.newsletterPacket = ${JSON.stringify(nextPacket)};
                                return new Response(response.documentElement.outerHTML, {headers: {'Content-Type': 'text/html'}});
                            };
                            try {
                                other.focus();
                                other.click();
                                const deadline = performance.now() + 5000;
                                while (!document.querySelector('[data-newsletter-wikitext]')?.value.startsWith('Fetched issue ')) {
                                    if (performance.now() > deadline) throw new Error('Issue selection did not replace draft content');
                                    await new Promise(resolve => requestAnimationFrame(resolve));
                                }
                                const draft = document.querySelector('[data-newsletter-wikitext]');
                                const accordion = draft.closest('details');
                                accordion.open = true;
                                await new Promise(resolve => requestAnimationFrame(resolve));
                                const copy = document.querySelector('[data-newsletter-copy]');
                                const [view, edit] = document.querySelector('.newsletter-copy-controls').querySelectorAll('a');
                                copy.click();
                                await Promise.resolve();
                                const requested = new URL(request.url, location.href);
                                return {sameDocument: document.documentElement === page,
                                    stableSelection: document.getElementById('newsletter-issue') === group &&
                                        document.activeElement === group.querySelector('input[name=issue]:checked') &&
                                        document.activeElement.value === other.value,
                                    requestedIssue: requested.searchParams.get('issue'), selectedIssue: other.value,
                                    readOnly: request.method === 'GET', noDate: !requested.searchParams.has('date'),
                                    noApplyButtons: [...document.querySelectorAll('.newsletter-controls button[type=submit], .newsletter-date-controls button[type=submit]')].every(button => button.getBoundingClientRect().height === 0),
                                    calendarReady: document.querySelector('#newsletter-data-date').type === 'date' && !document.querySelector('#newsletter-data-date').hidden,
                                    copyReady: !copy.hidden && copied === draft.value && writes === 1,
                                    autosized: draft.scrollHeight <= draft.clientHeight + 1,
                                    wikiReady: [view, edit].every(link => link && !link.hidden && !link.hasAttribute('data-newsletter-copy') && new URL(link.href).origin === 'https://zh.wikipedia.org') && !new URL(view.href).search && new URL(edit.href).searchParams.get('action') === 'edit' && new URL(edit.href).searchParams.get('summary').startsWith('[[toolforge:aranami/newsletter/|'),
                                    editor: edit.dataset.newsletterOpen, packet: edit.dataset.newsletterPacket, wikitext: draft.value,
                                    buttonWeights: copy.classList.contains('ui-button--weight-normal') && view?.classList.contains('ui-button--weight-normal') && edit?.classList.contains('ui-button--weight-primary'),
                                    noDestination: !document.querySelector('.newsletter-destination'),
                                    plainText: draft.children.length === 0};
                            } finally {
                                window.fetch = originalFetch;
                                if (clipboard) Object.defineProperty(navigator, 'clipboard', clipboard);
                                else delete navigator.clipboard;
                            }
                        })()`);
                        assert.equal(switched.sameDocument, true, "issue selection reloaded the page");
                        assert.equal(switched.stableSelection, true, "issue update lost the native radio group or keyboard focus");
                        assert.equal(switched.requestedIssue, switched.selectedIssue, "wrong issue requested");
                        assert.ok(switched.readOnly && switched.noDate, "issue selection needs a fresh read-only date scope");
                        assert.equal(switched.noApplyButtons, true, "issue update restored redundant apply buttons");
                        assert.ok(switched.calendarReady && switched.copyReady, "replacement draft controls were not initialized");
                        assert.equal(switched.autosized, true, "replacement draft should autosize after expansion");
                        assert.ok(switched.wikiReady && switched.buttonWeights, "replacement drafts need independent Copy code, View page, and Edit page actions");
                        assert.deepEqual([switched.editor, switched.packet, switched.wikitext], [nextHandoff, nextPacket, nextDraft.text], 'issue replacement should keep its selected draft and matching editor handoff');
                        assert.equal(switched.noDestination, true, "standalone newsletter destination should be removed");
                        assert.equal(switched.plainText, true, "draft text should not contain syntax highlighting spans");
                        await checkNewsletterControlHeights();
                        await checkNewsletterKeyboardActions(true);
                        await checkNewsletterDateChange();
                        await call("Fetch.enable", {patterns: [{urlPattern: "https://zh.wikipedia.org/*", resourceType: "Document", requestStage: "Request"}]}, sessionId);
                        try {
                            const navigation = wait("Fetch.requestPaused", sessionId);
                            const target = await evaluate(`(() => {
                                window.newsletterNavigationProbe = {writes: 0, clipboard: Object.getOwnPropertyDescriptor(navigator, 'clipboard')};
                                Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: async () => { window.newsletterNavigationProbe.writes++; }}});
                                const link = document.querySelector('.newsletter-copy-controls a');
                                link.click();
                                return link.href;
                            })()`);
                            const request = await navigation;
                            // A 204 response retains the fixture document and avoids an external request.
                            await call("Fetch.fulfillRequest", {requestId: request.requestId, responseCode: 204}, sessionId);
                            assert.equal(request.request.url, target, "Go to wiki page did not navigate to its native link destination");
                            assert.equal(request.request.method, "GET", "wiki navigation must remain read-only");
                            const writes = await evaluate(`(() => {
                                const probe = window.newsletterNavigationProbe;
                                if (probe.clipboard) Object.defineProperty(navigator, 'clipboard', probe.clipboard);
                                else delete navigator.clipboard;
                                delete window.newsletterNavigationProbe;
                                return probe.writes;
                            })()`);
                            assert.equal(writes, 0, "Go to wiki page must not write to the clipboard");
                        } finally {
                            await call("Fetch.disable", {}, sessionId);
                        }
                        await evaluate("document.querySelector('.newsletter-copy-controls').scrollIntoView({block: 'center'})");
                        await evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))');
                        const actions = await call("Page.captureScreenshot", {format: "png", captureBeyondViewport: false}, sessionId);
                        fs.writeFileSync(path.join(outputRoot, `${locale}-newsletter-actions-${width}.png`), Buffer.from(actions.data, "base64"));
                    }
                }
                if (surface === "dataset") {
                    await checkDataTableLayout('.dataset-preview-table table');
                    const dataset = await evaluate(`(() => ({
                        sections: document.querySelectorAll('.section-flat').length,
                        previewRows: document.querySelectorAll('[aria-labelledby="dataset-preview"] tbody tr').length,
                        schemaRows: document.querySelectorAll('[aria-labelledby="dataset-schema"] tbody tr').length,
                        source: document.body.textContent.includes('20261102.parquet') && document.body.textContent.includes('2026-11-03 00:01:00'),
                        forms: [...document.querySelectorAll('form')].map(form => [form.classList.contains('page-size'), form.method]),
                        scrollRegions: [...document.querySelectorAll('.table-scroll')].every(region => region.tabIndex === 0 && region.getAttribute('role') === 'region')
                    }))()`);
                    assert.equal(dataset.sections, 3, 'dataset details need metadata, schema and bounded preview sections');
                    assert.equal(dataset.previewRows, 3, 'dataset preview must retain the supplied bounded rows');
                    assert.equal(dataset.schemaRows, 13, 'dataset schema must describe every saved column');
                    assert.ok(dataset.source && dataset.scrollRegions, 'dataset tables must retain source identity and keyboard scrolling');
                    assert.deepEqual(dataset.forms, [[true, 'get'], [false, 'get']], 'dataset viewing may only submit read-only paging');
                    if ([390, 1440].includes(width)) {
                        const lazy = await evaluate(`(async () => {
                            const boxes = ${pagerControlBoxes.toString()};
                            const settle = async predicate => {
                                const until = performance.now() + 5000;
                                while (!predicate() && performance.now() < until) await new Promise(resolve => setTimeout(resolve, 20));
                                if (!predicate()) throw new Error('Dataset pagination did not settle');
                            };
                            const datasetReads = () => window.aranamiPagingReads.filter(request => request.path === '/data/');
                            await settle(() => datasetReads().some(request => request.page === '2' && request.priority === 'low' && request.status === 200));
                            const preview = () => document.querySelector('#dataset-viewer .dataset-preview-table');
                            const choose = () => preview().querySelector('[data-column-adjust]').click();
                            const settings = () => preview().querySelector('[data-column-dialog]');
                            const firstField = () => preview().querySelector('thead [data-column-index="1"]');
                            choose();
                            settings().querySelector('[data-column-reset]').click();
                            settings().querySelector('[data-column-remove="1"]').click();
                            settings().close();
                            await settle(() => firstField()?.hidden);
                            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                            const initialReads = datasetReads().length;
                            document.querySelector('#dataset-viewer .dataset-pagination a[rel="next"]').click();
                            await settle(() => document.querySelector('#dataset-viewer')?.dataset.page === '2' && firstField()?.hidden);
                            document.querySelector('#dataset-viewer .dataset-pagination a[rel="prev"]').click();
                            await settle(() => document.querySelector('#dataset-viewer')?.dataset.page === '1' && firstField()?.hidden);
                            choose();
                            settings().querySelector('[data-column-reset]').click();
                            settings().close();
                            const nativeCache = datasetReads().length === initialReads;
                            const before = location.href;
                            const originalFetch = window.fetch;
                            const requests = [];
                            window.fetch = (url, options) => {
                                if (new URL(url, location.href).pathname === '/data/') {
                                    const request = {url: String(url), priority: options.priority};
                                    requests.push(request);
                                    return originalFetch(url, options).then(response => {
                                        request.status = response.status;
                                        return response;
                                    });
                                }
                                return originalFetch(url, options);
                            };
                            const opener = document.createElement('a');
                            opener.href = document.querySelector('[data-dataset-page]').href.replace('page=2', 'page=1');
                            opener.textContent = '20261102.parquet';
                            opener.setAttribute('data-dataset-link', '');
                            opener.setAttribute('aria-haspopup', 'dialog');
                            document.body.append(opener);
                            const beforeOpen = requests.length;
                            opener.click();
                            await settle(() => document.querySelector('#dataset-dialog[open] [data-page="1"]'));
                            const dialog = document.getElementById('dataset-dialog');
                            await settle(() => requests.some(request => request.priority === 'low' && request.status === 200));
                            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                            const warmed = requests.length;
                            const firstRows = dialog.querySelectorAll('section:last-of-type tbody tr').length;
                            const scroll = dialog.querySelector('.ui-dialog__body');
                            scroll.scrollTop = 120;
                            const entry = dialog.querySelector('input[name="page"]');
                            entry.scrollIntoView({block: 'center'});
                            const initialScroll = scroll.scrollTop;
                            const initialBoxes = boxes(dialog.querySelector('.dataset-pagination'));
                            entry.value = '2'; entry.form.requestSubmit();
                            await settle(() => dialog.querySelector('[data-page="2"]'));
                            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                            const finalBoxes = boxes(dialog.querySelector('.dataset-pagination'));
                            const dialogCache = requests.length === warmed;
                            const scrollPreserved = scroll.scrollTop === initialScroll;
                            const secondRows = dialog.querySelectorAll('section:last-of-type tbody tr').length;
                            const constrained = dialog.getBoundingClientRect().width <= innerWidth;
                            let aborted = false;
                            window.fetch = (url, options) => {
                                if (new URL(url, location.href).pathname !== '/data/') return originalFetch(url, options);
                                requests.push(String(url));
                                return new Promise((resolve, reject) => options.signal.addEventListener('abort', () => {
                                    aborted = true;
                                    reject(new DOMException('Closed', 'AbortError'));
                                }, {once: true}));
                            };
                            const size = dialog.querySelector('.page-size select');
                            size.value = '20'; size.dispatchEvent(new Event('change'));
                            dialog.close();
                            await settle(() => document.activeElement === opener);
                            const released = !document.getElementById('dataset-dialog') && !dialog.isConnected;
                            window.fetch = originalFetch;
                            opener.remove();
                            return {initialBoxes, finalBoxes, nativeCache, dialogCache, beforeOpen, requests: requests.length, firstRows, secondRows, scrollPreserved, constrained, aborted, released, unchangedURL: location.href === before};
                        })()`);
                        const {initialBoxes, finalBoxes, ...state} = lazy;
                        assertStablePager(initialBoxes, [finalBoxes], 'dataset preview dialog');
                        assert.deepEqual(state, {nativeCache: true, dialogCache: true, beforeOpen: 0, requests: 3, firstRows: 3, secondRows: 3, scrollPreserved: true, constrained: true, aborted: true, released: true, unchangedURL: true}, 'Parquet previews warm adjacent rows, release pending requests and the dialog on close, and restore focus');
                    }

                }
                if (surface === "checks") {
                    assert.equal(await evaluate("new URL(document.querySelector('#consistency-userscript a').href).pathname"), '/aranami-helper.user.js', 'checks offer the Tampermonkey install link');
                    const checks = await evaluate(`(() => ({groups: document.querySelectorAll('.consistency-group').length, findings: document.querySelectorAll('.consistency-table tbody tr').length, tables: document.querySelectorAll('.consistency-table').length, timestamp: Boolean(document.querySelector('.consistency-section > .source-updated time[datetime]')), navigation: Boolean(document.querySelector('.global-navigation .navigation-tools a[href="/checks/"]'))}))()`);
                    assert.deepEqual(checks, {groups: 2, findings: 2, tables: 2, timestamp: true, navigation: true}, 'the separate check tool groups issue lists and retains its own update time');
                }
                if (surface === "quality-analysis") {
                    assert.equal(await evaluate(`document.querySelectorAll('#analysis-articles a[href="/checks/#consistency_history"]').length`), 0);
                    const presetChanges = `Array.from(document.querySelectorAll('[data-coverage-cycle-change]'), node => node.textContent.trim())`;
                    const expectedChanges = ['+3', '+12', '0', '-2'].map(change =>
                        interfaceMessages['quality_coverage.cycle_change'][locale].replace('{change}', change));
                    assert.deepEqual(await evaluate(presetChanges), expectedChanges, 'all four coverage cards show the localized preset change');
                    if (width === 320 && locale === 'en' && !renderVue) {
                        await evaluate("document.querySelector('[data-analysis-filters] > summary').focus()");
                        await press('Enter', 13);
                        assert.equal(await evaluate("document.querySelector('[data-analysis-filters]').open"), false);
                        await press('Enter', 13);
                        assert.equal(await evaluate("document.querySelector('[data-analysis-filters]').open"), true);
                    }
                    if ([320, 1440].includes(width)) {
                        const groups = await evaluate(`(() => {
                            const form = document.querySelector('[data-quality-matrix]');
                            if (!form.closest('.cdx-accordion')) throw Error('The filter form must be in a Codex accordion');
                            return [...form.querySelectorAll(':scope > .form-fields')].map(group =>
                                [...group.querySelectorAll('.form-label, input[type="search"], .cdx-checkbox, .cdx-radio')].map(node =>
                                    node.getBoundingClientRect().toJSON()));
                        })()`);
                        assert.deepEqual(groups.map(group => group.length), [5, 6]);
                        assert.ok(Math.max(...groups[0].map(box => box.bottom)) <= groups[1][0].top, 'contributor controls must follow all title options');
                        for (const group of groups) {
                            assert.ok(group.every(box => box.width > 0 && box.left >= 0 && box.right <= width));
                            assert.ok(group[0].bottom <= group[1].top && group[1].bottom <= group[2].top, 'each label, field and option group must follow in order');
                        }
                        const filterHeading = await evaluate(`(() => {
                            const title = document.querySelector('[data-quality-matrix]').closest('details').querySelector('summary h2');
                            return title.getAttribute('aria-label') ?? title.textContent.trim();
                        })()`);
                        assert.equal(filterHeading, interfaceMessages['quality_analysis.filters'][locale]);
                        const roles = await evaluate(`(() => [...document.querySelectorAll('[data-analysis-author-role]')].map(radio => {
                            const help = document.getElementById(radio.getAttribute('aria-describedby'));
                            const label = radio.labels[0];
                            help.focus({preventScroll: true});
                            const content = () => getComputedStyle(help, '::after').content;
                            const definition = help.getAttribute('aria-label');
                            const showsOnFocus = document.activeElement === help && content().includes(definition);
                            help.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true}));
                            const dismisses = content() === 'none' && document.activeElement === help;
                            help.blur();
                            help.focus({preventScroll: true});
                            const reopens = content().includes(definition);
                            help.blur();
                            const svg = help.querySelector('svg');
                            return {value: radio.value, label: label.textContent.trim(), definition, checked: radio.checked,
                                group: radio.type === 'radio' && radio.name === 'contribution-role' && Boolean(radio.closest('fieldset').querySelector('legend')),
                                icon: svg.querySelector('use').getAttribute('href').endsWith('#help-notice') && svg.getBBox().width > 0 && label.nextElementSibling === help,
                                tooltip: showsOnFocus && dismisses && reopens};
                        }))()`);
                        assert.deepEqual(roles, [['main', 'main'], ['significant', 'significant'], ['all', 'participated']].map(([value, key]) => ({
                            value, label: interfaceMessages[`quality_analysis.contribution_${key}`][locale],
                            definition: interfaceMessages[`quality_analysis.contribution_${key}_help`][locale],
                            checked: value === 'main', group: true, icon: true, tooltip: true,
                        })), 'the three contribution radios have localized labels and focusable, dismissible help');
                        const creatorControl = await evaluate(`(() => {
                            const checkbox = document.querySelector('[data-analysis-creator-only]');
                            const role = document.querySelector('[data-analysis-author-role][value="all"]');
                            return {label: checkbox.labels[0]?.textContent.trim(), checked: checkbox.checked,
                                separate: checkbox.type === 'checkbox' && checkbox.name !== role.name,
                                followsRoles: checkbox.closest('fieldset') === role.closest('fieldset') &&
                                    Boolean(role.compareDocumentPosition(checkbox) & Node.DOCUMENT_POSITION_FOLLOWING)};
                        })()`);
                        assert.deepEqual(creatorControl, {label: interfaceMessages['quality_analysis.contribution_creator_only'][locale],
                            checked: false, separate: true, followsRoles: true}, 'the creator checkbox follows the independent contribution role group');
                        await evaluate(`document.querySelector('[data-analysis-author-role][value="main"]').focus({preventScroll: true})`);
                        await press('ArrowRight', 39);
                        assert.equal(await evaluate(`document.querySelector('[data-analysis-author-role]:checked').value`), 'significant');
                        await press('ArrowLeft', 37);
                        assert.equal(await evaluate(`document.querySelector('[data-analysis-author-role]:checked').value`), 'main');
                        await evaluate(`document.querySelector('[data-analysis-creator-only]').focus({preventScroll: true})`);
                        await press(' ', 32);
                        assert.ok(await evaluate(`document.querySelector('[data-analysis-creator-only]').checked &&
                            document.querySelector('[data-analysis-author-role]:checked').value === 'main'`),
                            'Space toggles the creator checkbox independently of the selected contribution role');
                        await press(' ', 32);
                        if (locale === 'zh-hant') {
                            await evaluate("document.querySelector('[data-quality-matrix]').scrollIntoView({block:'start'})");
                            const shot = await call('Page.captureScreenshot', {format: 'png'}, sessionId);
                            fs.writeFileSync(path.join(outputRoot, `${locale}-article-filters-${width}.png`), Buffer.from(shot.data, 'base64'));
                        }
                    }
                    const metrics = await evaluate(`(() => {
                        const host = document.querySelector('[data-quality-analysis]');
                        const table = host.querySelector('table');
                        const matrix = document.querySelector('[data-quality-matrix]');
                        const reset = matrix.querySelector('[data-analysis-reset]');
                        return {rows: host.querySelectorAll('[data-analysis-row]').length,
                            records: host.analysisRows.length, enhanced: host.hasAttribute('data-analysis-enhanced'),
                            retiredControlsRemoved: !document.querySelector('[data-authorship-basis], [data-matrix-from], [data-matrix-to], [data-matrix-unknown]'),
                            countsHidden: !document.querySelector('[data-matrix-count], [data-matrix-grade-count], [data-analysis-result-count], [data-result-count]'),
                            fixedTables: !document.querySelector('[data-quality-matrix] .ui-table-pager, .analysis-pie-panel .ui-table-pager'),
                            chartDataRemoved: !document.querySelector('.analysis-chart-data, .analysis-year-data'),
                            pies: document.querySelectorAll('[data-analysis-pie]').length,
                            footer: Boolean(host.querySelector('.ui-table__footer > [data-table-pager="articles"] .ui-table-pager__end')) &&
                                (table.compareDocumentPosition(host.querySelector('.ui-table__footer')) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0,
                            caption: host.querySelector('.ui-table__header__caption').textContent.trim() === table.caption.textContent.trim(),
                            importanceAfterQuality: [...table.tHead.rows[0].cells].filter(cell => !cell.hidden)[3].dataset.columnIndex === '3',
                            sizesUnlinked: !host.querySelector('tbody [data-column-index="7"] a'),
                            neutralReset: reset.getBoundingClientRect().width > 0 &&
                                reset.matches('button.cdx-button[type=reset]') &&
                                !reset.matches('.cdx-button--action-destructive, .cdx-button--weight-primary, .cdx-button--action-progressive') &&
                                reset.previousElementSibling.matches('button.cdx-button--weight-primary[type=submit]'),
                            fits: document.documentElement.scrollWidth <= innerWidth + 1};
                    })()`);
                    assert.deepEqual(metrics, {rows: 10, records: 48, enhanced: true, retiredControlsRemoved: true, countsHidden: true, fixedTables: true, chartDataRemoved: true, pies: 2, footer: true, caption: true, importanceAfterQuality: true, sizesUnlinked: true, neutralReset: true, fits: true});
                    if ([320, 1440].includes(width)) await checkArticleColumns(locale, width);
                    const directorySort = await evaluate(`(() => {
                        const table = document.querySelector('[data-quality-analysis] table');
                        const rows = () => [...table.tBodies[0].rows];
                        const ids = rows().map(row => Number(row.dataset.pageId));
                        const panel = document.querySelector('[data-column-settings="articles"]');
                        panel.querySelector('[data-column-adjust]').click();
                        panel.querySelector('button[data-column-add="4"]').click();
                        panel.querySelector('[data-column-dialog]').close();
                        const heading = table.tHead.querySelector('[data-column-index="4"]');
                        const initial = heading.getAttribute('aria-sort');
                        heading.querySelector('button').click();
                        const dates = rows().map(row => row.querySelector('[data-column-index="4"]').dataset.sort);
                        return {ids, initial, order: heading.getAttribute('aria-sort'), dates};
                    })()`);
                    assert.deepEqual(directorySort.ids, [...directorySort.ids].sort((a, b) => b - a));
                    assert.equal(directorySort.initial, 'none');
                    assert.equal(directorySort.order, 'descending');
                    assert.deepEqual(directorySort.dates, [...directorySort.dates].sort().reverse());
                    const dateLayout = await evaluate(`(() => {
                        const marker = document.querySelector('[data-quality-analysis] tbody .analysis-date-source');
                        const cell = marker?.closest('td'), date = cell?.querySelector('time');
                        if (!date) return null;
                        const timeBox = date.getBoundingClientRect(), markerBox = marker.getBoundingClientRect();
                        const cellBox = cell.getBoundingClientRect();
                        return {width: cellBox.width, minimum: parseFloat(getComputedStyle(document.documentElement).fontSize) * 8.75,
                            inline: markerBox.left >= timeBox.right - 1 && markerBox.top < timeBox.bottom && markerBox.right <= cellBox.right + 1,
                            date: timeBox.toJSON(), marker: markerBox.toJSON()};
                    })()`);
                    assert.ok(dateLayout?.inline && dateLayout.width >= dateLayout.minimum - 1,
                        'the assessment date column reserves room for the milestone hint beside the date: ' + JSON.stringify(dateLayout));
                    await evaluate(`(() => {
                        const panel = document.querySelector('[data-column-settings="articles"]');
                        panel.querySelector('[data-column-adjust]').click();
                        panel.querySelector('[data-column-reset]').click();
                        panel.querySelector('[data-column-dialog]').close();
                    })()`);
                    if (width === 390) {
                        const matrixLabels = await evaluate(`(() => {
                            const labels = ['[data-matrix-group="FA"]', '[data-matrix-grade="FA"]', '[data-matrix-grade="FL"]',
                                '[data-matrix-group="Unassessed"]', '[data-matrix-importance="Unknown"]'];
                            const previous = document.activeElement;
                            const result = labels.map(selector => {
                                const input = document.querySelector(selector), label = input.closest('label');
                                const caption = label.querySelector('.cdx-checkbox__label');
                                const text = caption.getBoundingClientRect(), icon = label.querySelector('.cdx-checkbox__icon').getBoundingClientRect();
                                input.focus({preventScroll: true});
                                return {label: caption.textContent, focused: document.activeElement === input,
                                    stacked: text.top >= icon.bottom && Math.abs(text.left + text.width / 2 - icon.left - icon.width / 2) <= 1};
                            });
                            if (previous === document.body) document.activeElement.blur();
                            else previous.focus({preventScroll: true});
                            return result;
                        })()`);
                        assert.ok(matrixLabels.every(item => item.focused), 'matrix checkboxes remain focusable on narrow displays');
                        assert.ok(matrixLabels.slice(0, 4).every(item => item.stacked), 'matrix header captions sit below their checkboxes on narrow displays');
                        if (locale === 'en') {
                            assert.deepEqual(matrixLabels.map(item => item.label), ['FC', 'Prose', 'List', '???', '???']);
                        }
                    }
                    await checkQualityOrdinals();
                    await checkQualityTableLayout(locale);
                    if (width === 320 && locale === 'en') {
                        await evaluate(`document.querySelector('button[data-coverage-open="total"]').focus()`);
                        for (const [key, code] of [[' ', 32], ['Enter', 13]]) {
                            await press(key, code);
                            assert.ok(await evaluate(`document.getElementById('analysis-coverage-dialog').open`), 'Space and Enter open coverage details');
                            await press('Escape', 27);
                            assert.ok(await evaluate(`document.activeElement.matches('button[data-coverage-open="total"]')`), 'Escape returns focus to the coverage button');
                        }
                    }
                    const coverage = await evaluate(`(async () => {
                        const dialog = document.getElementById('analysis-coverage-dialog');
                        const states = [];
                        for (const opener of document.querySelectorAll('[data-coverage-open]')) {
                            opener.click();
                            const table = dialog.querySelector('table'), heading = table.tHead.rows[0].cells[0];
                            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                            const font = parseFloat(getComputedStyle(heading).fontSize);
                            const state = {kind:opener.dataset.coverageOpen, open:dialog.open, empty:table.closest('.table-scroll').hidden,
                                button: opener.matches('button[type="button"][aria-haspopup="dialog"]') &&
                                    opener.getAttribute('aria-controls') === dialog.id &&
                                    Boolean(opener.getAttribute('aria-label')?.trim()) &&
                                    opener.title === dialog.querySelector('.ui-dialog__header__title').textContent &&
                                    opener.getBoundingClientRect().width >= 32 && opener.getBoundingClientRect().height >= 32,
                                pagerProblems: (${pagerProblems.toString()})(dialog),
                                footer: Boolean(dialog.querySelector('.ui-table__footer > [data-table-pager="coverage"]')),
                                ordinal:heading.getBoundingClientRect().width, target:font * 5,
                                lookupStatus: !table.querySelector('[data-coverage-status-column]').hidden,
                                populated: table.tBodies[0].rows.length > 0 &&
                                    [...table.tBodies[0].rows].every(row => row.cells.length === 3 &&
                                        row.cells[0].matches('th[scope="row"]') && row.cells[2].textContent.trim()),
                                fits:dialog.scrollWidth <= dialog.clientWidth + 1};
                            const adjust = dialog.querySelector('.ui-table__header [data-column-adjust]');
                            state.caption = dialog.querySelector('.ui-table__header__caption').textContent === opener.title &&
                                table.caption.textContent === opener.title;
                            if (adjust?.checkVisibility()) {
                                adjust.click();
                                const settings = document.getElementById(adjust.getAttribute('aria-controls'));
                                state.modal = settings.matches(':modal') && dialog.open;
                                const closed = new Promise(resolve => settings.addEventListener('close', resolve, {once:true}));
                                settings.close();
                                await closed;
                                state.modal &&= document.activeElement === adjust;
                            }
                            if (state.kind === 'total') {
                                const row = table.tBodies[0].rows[0], link = row.cells[1].querySelector('[aria-haspopup="dialog"]');
                                link.click();
                                const detail = document.getElementById(link.getAttribute('aria-controls'));
                                for (let attempt = 0; attempt < 50 && !detail.open; attempt++) {
                                    await new Promise(resolve => setTimeout(resolve, 10));
                                }
                                const values = [...detail.querySelectorAll('.analysis-source-comparison dd')];
                                state.detail = dialog.open && detail.open &&
                                    values.slice(0, 3).every((value, index) => value.textContent === row.cells[index + 2].textContent) &&
                                    values.length === 5 && Boolean(detail.querySelector('[data-yearly-edits-chart]')) &&
                                    Boolean(detail.querySelector('.analysis-article-contributors .analysis-editor-total'));
                                detail.close();
                                state.returned = document.activeElement === link && dialog.open;
                            }
                            states.push(state);
                            const closed = new Promise(resolve => dialog.addEventListener('close', resolve, {once: true}));
                            dialog.close();
                            await closed;
                            state.focusRestored = document.activeElement === opener;
                        }
                        return states;
                    })()`);
                    assert.ok(coverage.every(state => state.button && state.focusRestored), 'named coverage buttons regain focus after each dialog');
                    assert.ok(coverage.length === 4 && coverage.every(state => state.open && state.fits && state.caption && state.footer &&
                        (state.empty || state.modal && Math.abs(state.ordinal - state.target) <= 1)),
                        'coverage dialogs keep labeled tables, a footer pager and nested column controls: ' + JSON.stringify(coverage));
                    assert.deepEqual(coverage.flatMap(state => state.pagerProblems), [], 'coverage dialogs use the shared pager without a second separator');
                    assert.ok(coverage.every(state => state.kind === 'total'
                        ? !state.lookupStatus && state.detail && state.returned
                        : state.lookupStatus && state.populated), 'missing evidence shows lookup status and assessment differences open article details: ' + JSON.stringify(coverage));
                    const weighted = await evaluate(`(() => {
                        const table = document.querySelector('.quality-author-directory');
                        const scores = [...table.querySelectorAll('tbody tr:not([hidden]) [data-weighted-contribution]')];
                        const totals = scores.map(cell => cell.dataset.sort === '' ? -Infinity : Number(cell.dataset.sort));
                        const heading = table.querySelector('thead [data-column-index="6"]');
                        const button = heading.querySelector('button');
                        return [document.querySelector('#quality-authors + .section-description').textContent.trim(),
                            button.textContent.trim(), button.getAttribute('aria-description'),
                            ['4','6','7','8','9'].every(index => table.querySelector('thead [data-column-index="' + index + '"]').hidden),
                            heading.getAttribute('aria-sort') === 'descending' &&
                                totals.length > 0 && totals.every((value, index) => !index || totals[index - 1] >= value)];
                    })()`);
                    assert.deepEqual(weighted, [...['description', 'weighted_contribution', 'weighted_hint'].map(key =>
                        interfaceMessages['quality_authorship.' + key][locale]), true, true],
                    'the hidden weighted field orders the author directory while size and additional metrics start hidden');
                    assert.deepEqual(await evaluate(`(async () => {
                        const table = document.querySelector('.quality-author-directory');
                        const heading = table.querySelector('thead [data-column-index="6"]');
                        const panel = document.querySelector('[data-column-settings="contributors"]');
                        const modal = panel.querySelector('[data-column-dialog]');
                        panel.querySelector('[data-column-adjust]').click();
                        panel.querySelector('[data-column-add="6"]').click();
                        modal.close();
                        const directions = [];
                        for (const [direction, sign] of [['ascending', 1], ['descending', -1]]) {
                            heading.querySelector('button').click();
                            for (let attempt = 0; attempt < 100 && heading.getAttribute('aria-sort') !== direction; attempt++)
                                await new Promise(resolve => setTimeout(resolve, 10));
                            const scores = [...table.querySelectorAll('tbody tr:not([hidden]) [data-weighted-contribution]:not([hidden])')]
                                .filter(cell => cell.dataset.sort !== '');
                            const totals = scores.map(cell => Number(cell.dataset.sort));
                            const ordered = totals.every((n, i) => !i || (n - totals[i - 1]) * sign >= 0);
                            const labels = scores.every((cell, i) =>
                                cell.textContent.trim().replaceAll('\\u2009', '') === String(Math.floor(totals[i] / 1000)));
                            directions.push([heading.getAttribute('aria-sort'), scores.length > 0 && ordered && labels]);
                        }
                        panel.querySelector('[data-column-adjust]').click();
                        panel.querySelector('[data-column-add="4"]').click();
                        panel.querySelector('[data-column-reset]').click();
                        if (!table.querySelector('thead [data-column-index="4"]').hidden || !heading.hidden)
                            throw new Error('Contributor defaults must hide Size and Weighted contribution');
                        modal.close();
                        return directions;
                    })()`), [['ascending', true], ['descending', true]], 'weighted scores show grouped whole points and sort by exact totals');
                    await checkDistributionLayout(locale);
                    await checkQualityDistributions('initial', renderVue ? 'browser' : 'prepared');
                    const chartControls = await evaluate(`(() => [...document.querySelectorAll('[data-quality-chart]')].map(host => {
                        const svg = host.querySelector('svg'), original = svg.getAttribute('viewBox');
                        svg.focus(); svg.dispatchEvent(new KeyboardEvent('keydown', {key:'+', bubbles:true}));
                        const zoomed = Number(svg.getAttribute('viewBox').split(' ')[2]) < Number(original.split(' ')[2]);
                        const before = svg.getAttribute('viewBox');
                        svg.focus(); svg.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowRight', bubbles:true}));
                        const panned = svg.getAttribute('viewBox') !== before;
                        svg.dispatchEvent(new KeyboardEvent('keydown', {key:'Home', bubbles:true}));
                        return zoomed && panned && svg.getAttribute('viewBox') === original && !host.querySelector('button');
                    }))()`);
                    assert.ok(chartControls.length === 3 && chartControls.every(Boolean), 'Figures must support keyboard navigation and retain unobstructed charts');
                    assert.equal(await evaluate(`(() => {
                        const plot = [...document.querySelectorAll('svg[data-length-maximum]')].find(svg => svg.querySelector('[data-statistic]'));
                        const box = plot.getBoundingClientRect();
                        plot.dispatchEvent(new PointerEvent('pointermove', {clientX: box.left + box.width / 2, clientY: box.top + box.height / 2, pointerType: 'mouse'}));
                        const guide = plot.querySelector('.analysis-violin-guide');
                        const label = document.querySelector('.analysis-violin-length-label');
                        const shown = guide && guide.getAttribute('x1') === guide.getAttribute('x2') &&
                            label && !label.hidden && label.dataset.unit === plot.dataset.lengthUnit && /[0-9]+\\.[0-9]$/.test(label.textContent);
                        const mark = [...document.querySelectorAll('[data-marker-label]')].find(node => node.dataset.markerLabel);
                        mark.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true}));
                        if (document.getElementById('analysis-chart-articles').open) return false;
                        const bounds = mark.getBoundingClientRect();
                        mark.dispatchEvent(new PointerEvent('pointermove', {bubbles: true, clientX: (bounds.left + bounds.right) / 2, clientY: (bounds.top + bounds.bottom) / 2, pointerType: 'mouse'}));
                        const named = label.textContent === mark.dataset.markerLabel && !label.dataset.unit;
                        mark.closest('svg').dispatchEvent(new PointerEvent('pointerleave'));
                        plot.dispatchEvent(new PointerEvent('pointerleave'));
                        return Boolean(shown && named && !plot.querySelector('.analysis-violin-guide') && label.hidden);
                    })()`), true, 'violin marks show readings and a guide without opening the article list');

                    const initialYears = await evaluate(`(() => {
                        const data = document.querySelector('[data-quality-matrix]').qualityMetadata;
                        const plotted = new Set([...document.querySelectorAll('.analysis-year-columns [data-chart-value]')].map(link => link.dataset.chartValue));
                        const legend = [...document.querySelectorAll('.analysis-legend li')];
                        const actual = (data.distribution_grades ?? data.grades).filter(grade => plotted.has(grade.value));
                        return {selected: [...plotted].every(code => data.grades.some(grade => (data.grade_groups?.[grade.value] ?? grade.value) === code && grade.checked)),
                            legend: legend.length === actual.length && legend.every((item, index) => item.textContent.trim() === actual[index].label && item.querySelector('rect').getAttribute('fill') === actual[index].color),
                            noScrollHint: !document.querySelector('.analysis-year-scroll + p.context')};
                    })()`);
                    assert.deepEqual(initialYears, {selected: true, legend: true, noScrollHint: true}, 'initial annual chart and legend must match the prepared cohort without a scroll hint');
                    if ([320, 1440].includes(width)) {
                        const interaction = await evaluate(`(async () => {
                            const host = document.querySelector('[data-quality-analysis]'), form = document.querySelector('[data-quality-matrix]');
                            const original = window.fetch; let requests = 0, historyRequests = 0;
                            window.fetch = (...args) => {
                                const path = new URL(args[0], location.href).pathname;
                                if (path.startsWith('/article-list/assessment-history/')) historyRequests++;
                                else if (path.startsWith('/article-list/')) requests++;
                                return original(...args);
                            };
                            const waitForApply = async () => {
                                while (form.dataset.qualityChartsLoading) await new Promise(resolve => setTimeout(resolve, 10));
                            };
                            const apply = async () => {
                                form.querySelector('[data-matrix-apply]').click();
                                const busy = !form.querySelector('[data-matrix-spinner]').hidden;
                                await waitForApply();
                                return busy;
                            };
                            const rowStyles = row => [...row.cells].map(cell => {
                                const style = getComputedStyle(cell);
                                return [style.fontFamily, style.fontSize, style.lineHeight, style.textAlign, style.paddingInlineStart, style.paddingInlineEnd];
                            });
                            const initialStyles = rowStyles(host.querySelector('[data-analysis-row]'));
                            const articleRow = host.querySelector('[data-page-id="1"]');
                            const infoLink = articleRow.cells[1].querySelector('.analysis-authorship-info');
                            infoLink.click();
                            const info = document.getElementById(infoLink.getAttribute('aria-controls'));
                            for (let attempt = 0; attempt < 50 && !info.querySelector('[data-assessment-grade]'); attempt++) {
                                await new Promise(resolve => setTimeout(resolve, 10));
                            }
                            await new Promise(resolve => requestAnimationFrame(resolve));
                            const activity = info.querySelector('[data-quality-edit-activity]');
                            const combined = activity.querySelector('svg[data-yearly-edits-chart][data-revision-prose-chart]');
                            const history = [...(combined?.querySelectorAll('rect[data-assessment-grade]') ?? [])];
                            const coloredHistory = history.map(mark => mark.dataset.assessmentGrade).join() === 'not-listed,Unassessed,GA,FA' &&
                                history.map(mark => mark.getAttribute('fill')).join() === 'transparent,#72989c,#66FF66,#9CBDFF' &&
                                history.every(mark => mark.height.baseVal.value > 8) &&
                                history[2].x.baseVal.value + history[2].width.baseVal.value < history[3].x.baseVal.value &&
                                history.every(mark => mark.querySelector('title')?.textContent.includes(mark.dataset.assessmentStart.slice(0, 4))) &&
                                !activity.querySelector('[data-assessment-history]');
                            const proseMarkers = [...(combined?.querySelectorAll('[data-revision-prose]') ?? [])];
                            const bar = combined?.querySelector('[data-edit-year="2008"]');
                            const sample = proseMarkers.find(marker => marker.dataset.revisionProse === '10845');
                            const axis = combined?.querySelector('line.analysis-activity-axis');
                            const exactCounts = !activity.querySelector("details, table") &&
                                bar?.dataset.editCount === '77' && sample?.dataset.revisionProse === '10845';
                            const startYear = Date.UTC(2007, 0, 1), endYear = Date.UTC(2027, 0, 1);
                            const midyearAligned = bar && sample && axis && proseMarkers.length === 3 &&
                                Math.abs(sample.cx.baseVal.value - bar.x.baseVal.value - bar.width.baseVal.value / 2) < 0.001 &&
                                [2007, 2008, 2026].every((year, index) => {
                                    const left = axis.x1.baseVal.value, right = axis.x2.baseVal.value;
                                    const middle = left + (right - left) * (Date.UTC(year, 6, 1) - startYear) / (endYear - startYear);
                                    return Math.abs(proseMarkers[index].cx.baseVal.value - middle) < 0.001;
                                });
                            const labels = [...(combined?.querySelectorAll('text') ?? [])];
                            const years = [...(combined?.querySelectorAll('.analysis-activity-years text') ?? [])];
                            const spacedYears = years[0]?.textContent === '2007' && years.at(-1)?.textContent === '2026' &&
                                years.every((year, index) => !index ||
                                    year.getBoundingClientRect().left - years[index - 1].getBoundingClientRect().right > 6);
                            const scaleTicks = anchor => labels.filter(label => label.getAttribute('dominant-baseline') === 'middle' &&
                                label.getAttribute('text-anchor') === anchor);
                            const editTicks = scaleTicks('end'), proseTicks = scaleTicks('start');
                            const editHeading = combined?.querySelector('.analysis-activity-edits-label');
                            const proseHeading = combined?.querySelector('.analysis-activity-prose-label');
                            const chartBounds = combined?.getBoundingClientRect();
                            const view = combined?.viewBox.baseVal, ink = combined?.getBBox();
                            const compactChart = ink && [ink.x - view.x, ink.y - view.y,
                                view.x + view.width - ink.x - ink.width, view.y + view.height - ink.y - ink.height]
                                .every(padding => padding > 1 && padding < 8);
                            const spacedTicks = (heading, scale, right) => {
                                const axisLabel = heading.getBoundingClientRect();
                                const unit = chartBounds.width / combined.viewBox.baseVal.width;
                                let nearest = Infinity;
                                let previous;
                                const fits = scale.every(tick => {
                                    const bounds = tick.getBoundingClientRect();
                                    const gap = right ? axisLabel.left - bounds.right : bounds.left - axisLabel.right;
                                    nearest = Math.min(nearest, gap);
                                    const tickFits = bounds.left > chartBounds.left && bounds.right < chartBounds.right &&
                                        (!previous || bounds.top > previous.bottom + 4) && gap > 0;
                                    previous = bounds;
                                    return tickFits;
                                });
                                return fits && nearest >= 4 * unit && nearest <= 8 * unit &&
                                    axisLabel.left > chartBounds.left && axisLabel.right < chartBounds.right;
                            };
                            const verticalLabel = (heading, angle) => document.documentElement.lang.startsWith('zh')
                                ? getComputedStyle(heading).writingMode === 'vertical-rl' && getComputedStyle(heading).textOrientation === 'upright'
                                : heading.getAttribute('transform').startsWith('rotate(' + angle + ' ');
                            const chartCopy = spacedYears && compactChart && labels.every(label => getComputedStyle(label).fontSize === '12px') &&
                                editHeading?.textContent === ${JSON.stringify(interfaceMessages['quality_analysis.edit_history'][locale])} &&
                                proseHeading?.textContent === ${JSON.stringify(interfaceMessages['quality_analysis.prose_axis'][locale])} &&
                                editTicks.map(tick => tick.textContent).join() === '80,40,0' &&
                                proseTicks.map(tick => tick.textContent).join() === '40k,20k,0' &&
                                verticalLabel(editHeading, -90) && verticalLabel(proseHeading, 90) &&
                                spacedTicks(editHeading, editTicks, false) && spacedTicks(proseHeading, proseTicks, true) &&
                                bar?.querySelector('title')?.textContent === ${JSON.stringify(interfaceMessages['quality_analysis.edit_tooltip'][locale].replace('{year}', '2008').replace('{value}', '77'))} &&
                                sample?.querySelector('title')?.textContent === ${JSON.stringify(interfaceMessages['quality_analysis.prose_tooltip'][locale].replace('{year}', '2008').replace('{value}', `10\u2009845 ${interfaceMessages['quality_analysis.prose_unit'][locale]}`))};
                            const detailColumns = getComputedStyle(info.querySelector('.analysis-detail-grid')).gridTemplateColumns.split(' ').length;
                            const chartWidth = chartBounds?.width;
                            const fieldsWidth = info.querySelector('.analysis-detail-fields').getBoundingClientRect().width;
                            const articleDetails = info.open && historyRequests === 0 && exactCounts && activity.querySelectorAll('svg').length === 1 &&
                                getComputedStyle(axis).stroke !== getComputedStyle(combined.querySelector('.analysis-activity-gridline')).stroke &&
                                Boolean(combined?.querySelector('path.analysis-prose-curve')) &&
                                Math.abs(chartWidth - fieldsWidth) < 1 &&
                                (innerWidth <= 680 || chartWidth > 400) &&
                                proseMarkers.every(marker => marker.localName === 'circle') &&
                                bar?.dataset.editCount === '77' && midyearAligned && coloredHistory && chartCopy &&
                                !info.querySelector('[data-article-peak-year]') &&
                                info.querySelectorAll('.analysis-detail-fields time').length === 2 && info.textContent.includes('2008') &&
                                Boolean(info.querySelector('.analysis-detail-fields a[href$="oldid=1001"] time')) &&
                                !info.querySelector('.analysis-authorship-evidence') &&
                                !info.querySelector('a[href^="https://en.wikipedia.org/"]') &&
                                Boolean(info.querySelector('.analysis-article-contributors .analysis-editor-total')) &&
                                detailColumns === (innerWidth <= 680 ? 1 : 2);
                            info.close();
                            const contributorIcon = articleRow.querySelector('[data-column-index="5"] svg.analysis-more-authors use');
                            const hasDetailsIcon = contributorIcon.getAttribute('href').endsWith('#circle-ellipsis') && contributorIcon.getBBox().width > 0;
                            const proofLink = contributorIcon.closest('a');
                            proofLink.click();
                            const proofDialog = document.getElementById(proofLink.getAttribute('aria-controls'));
                            const anonymous = [...proofDialog.querySelectorAll('tbody th')].find(cell => cell.textContent.trim() === '192.0.2.1');
                            const totals = [...proofDialog.querySelector('.analysis-editor-total').cells];
                            const count = totals[1].querySelector('strong');
                            const boldTotal = count && Number(getComputedStyle(count).fontWeight) === 700 &&
                                totals.every(cell => Number(getComputedStyle(cell).fontWeight) >= 700);
                            const evidence = proofDialog.querySelector('.analysis-authorship-evidence');
                            const detailsLabel = ${JSON.stringify(interfaceMessages['quality_analysis.attributed_revision'][locale])};
                            const revisionLink = evidence?.querySelector('a');
                            const exactRevision = evidence?.textContent === detailsLabel && evidence.querySelectorAll('a').length === 1 &&
                                revisionLink.href === 'https://zh.wikipedia.org/w/index.php?oldid=' + (1000 + Number(articleRow.dataset.pageId));
                            const attribution = hasDetailsIcon && boldTotal && proofDialog.open && exactRevision && anonymous?.querySelector('a')?.href.includes('Contributions') && proofDialog.textContent.includes('Boundary_Editor') && proofDialog.querySelector('thead th:nth-child(2)').textContent === form.qualityMetadata.labels.author_filter;
                            proofDialog.close();
                            const total = () => Number(document.querySelector('[data-matrix-total]').textContent.replaceAll(',', ''));
                            const initial = total();
                            const unchangedPresetChanges = JSON.stringify(${presetChanges});
                            for (const code of ['B','BL','C','CL']) form.querySelector('[data-matrix-grade="'+code+'"]').click();
                            const unchangedUntilApply = total() === initial;
                            const applying = await apply();
                            const expanded = total() > initial;
                            if (JSON.stringify(${presetChanges}) !== unchangedPresetChanges)
                                throw new Error('Interactive filters must retain the preset coverage changes');
                            const includesUnknown = host.analysisRows.some(row => row.dataset.cohort === '1' && !row.dataset.year);
                            const chart = document.querySelector('[data-chart-year="2026"][data-chart-value="B"]');
                            chart.dispatchEvent(new MouseEvent('click', {bubbles:true, cancelable:true}));
                            const dialog = document.getElementById('analysis-chart-articles');
                            const expected = host.analysisRows.filter(row => row.dataset.cohort === '1' &&
                                form.qualityMetadata.grade_groups[row.dataset.grade] === 'B' && row.dataset.year === '2026').length;
                            const exact = dialog.open && dialog.querySelectorAll('[data-chart-article]').length === expected && expected > 0;
                            dialog.close();
                            form.querySelector('[data-matrix-all]').click();

                            await apply();
                            const previousRow = host.querySelector('[data-analysis-row]');
                            host.querySelector('[data-table-pager="articles"] [data-page-action="next"]').click();
                            const visible = [...host.querySelectorAll('[data-analysis-row]')];
                            const pagination = visible.length === 10 && visible.every((row,index) => Number(row.cells[0].textContent) === 11 + index);
                            const rowParity = visible.every(row => JSON.stringify(rowStyles(row)) === JSON.stringify(initialStyles) && row.querySelectorAll('.analysis-assessment-label .analysis-swatch').length === 2 && Boolean(row.cells[1].querySelector('.analysis-authorship-info')) && !row.querySelector('.analysis-talk'));
                            host.querySelector('[data-table-pager="articles"] [data-page-action="previous"]').click();
                            const freshRows = host.querySelector('[data-analysis-row]') !== previousRow;
                            host.querySelector('[data-table-pager="articles"] [data-page-action="next"]').click();
                            const headings = [6, 7, 8].map(index => host.querySelector('thead [data-column-index="' + index + '"]').textContent);
                            const shortHeaders = headings.join('/') === ${JSON.stringify([
                                'quality_analysis.prose', 'quality_analysis.source_size', 'quality_analysis.daily_views',
                            ].map(key => interfaceMessages[key][locale]).join('/'))};
                            const compactUnits = [...host.querySelectorAll('[data-analysis-row][data-measured="1"]')].every(row => {
                                const cell = row.querySelector('[data-column-index="6"]'), unit = cell.querySelector('.analysis-unit');
                                const range = document.createRange(); range.selectNodeContents(cell);
                                const selection = getSelection(); selection.removeAllRanges(); selection.addRange(range);
                                const style = getComputedStyle(unit);
                                const copied = selection.toString().endsWith(' ' + unit.dataset.unit) &&
                                    parseFloat(style.fontSize) < parseFloat(getComputedStyle(cell).fontSize) &&
                                    style.verticalAlign === 'baseline' && getComputedStyle(unit, '::after').content === 'none';
                                selection.removeAllRanges();
                                return copied;
                            });
                            const oldImportance = host.analysisRows.map(row => row.dataset.importance);
                            host.analysisRows.forEach(row => row.dataset.importance = 'High');
                            document.querySelector('[data-analysis-pie="importance"] [data-chart-value="High"]').dispatchEvent(new MouseEvent('click', {bubbles:true,cancelable:true}));
                            const firstChartPage = dialog.querySelectorAll('[data-chart-article]').length === 10;
                            dialog.querySelector('[data-table-pager="chart"] [data-page-action="next"]').click();
                            const chartPagination = firstChartPage && dialog.querySelectorAll('[data-chart-article]').length === 10 &&
                                dialog.querySelector('[data-chart-article] th[scope="row"]').textContent === '11';
                            const chartTable = dialog.querySelector('.analysis-chart-article-table');
                            const chartHeadings = [...chartTable.tHead.rows[0].cells];
                            const initialDate = host.analysisRows.filter(row => row.dataset.cohort === '1').map(row => row.cells[4].dataset.sort).filter(Boolean).sort().at(-1);
                            chartHeadings[4].querySelector('button').click();
                            const dateAscending = chartHeadings[4].getAttribute('aria-sort') === 'ascending' && chartTable.tBodies[0].rows[0].cells[0].textContent === '1';
                            chartHeadings[4].querySelector('button').click();
                            const dateDescending = chartHeadings[4].getAttribute('aria-sort') === 'descending' && chartTable.tBodies[0].rows[0].cells[4].dataset.sort === initialDate;
                            chartHeadings[5].querySelector('button').click();
                            const numbers = [...chartTable.tBodies[0].rows].map(row => Number(row.cells[5].dataset.sort));
                            const numericAscending = numbers.every((value, index) => !index || numbers[index - 1] <= value);
                            dialog.querySelector('[data-table-pager="chart"] [data-page-action="last"]').click();
                            const tail = [...chartTable.tBodies[0].rows].map(row => row.cells[5].dataset.sort || null);
                            const missingAt = tail.indexOf(null);
                            const nullsLast = missingAt >= 0 && tail.slice(missingAt).every(value => value === null);
                            const chartSorting = !chartHeadings[0].querySelector('button') && chartHeadings.slice(1).every(heading => heading.querySelector('button')) && dateAscending && dateDescending && numericAscending && nullsLast;
                            dialog.close();
                            document.querySelector('[data-analysis-pie="importance"] [data-chart-value="High"]').dispatchEvent(new MouseEvent('click', {bubbles:true,cancelable:true}));
                            const chartSortReset = chartHeadings[4].getAttribute('aria-sort') === 'descending' && chartTable.tBodies[0].rows[0].cells[0].textContent === '1';
                            const chartSize = dialog.querySelector('[data-table-pager="chart"] select');
                            chartSize.value = '100'; chartSize.dispatchEvent(new Event('change'));
                            const sharedInfo = document.querySelector('[data-article-page-dialogs] .analysis-article-dialog:has(.analysis-editor-total)');
                            const chartInfo = dialog.querySelector('a[aria-controls="' + sharedInfo.id + '"]');
                            chartInfo?.click();
                            for (let attempt = 0; attempt < 50 && !sharedInfo.open; attempt++) {
                                await new Promise(resolve => setTimeout(resolve, 10));
                            }
                            const shared = sharedInfo.open && dialog.open && Boolean(sharedInfo.querySelector('.analysis-article-contributors .analysis-editor-total'));
                            if (sharedInfo.open) {
                                const closed = new Promise(resolve => sharedInfo.addEventListener('close', resolve, {once:true}));
                                sharedInfo.close(); await closed;
                            }
                            const sharedChartDetails = shared && dialog.open && document.activeElement === chartInfo;
                            chartSize.value = '10'; chartSize.dispatchEvent(new Event('change'));
                            dialog.close(); host.analysisRows.forEach((row,index) => row.dataset.importance = oldImportance[index]);
                            const author = form.querySelector('[data-analysis-author]');
                            const title = form.querySelector('[data-analysis-search]');
                            const creatorOnly = form.querySelector('[data-analysis-creator-only]');
                            const setInput = (input, value) => {
                                input.value = value;
                                input.dispatchEvent(new Event('input', {bubbles: true}));
                            };
                            const selectRole = value => form.querySelector('[data-analysis-author-role][value="' + value + '"]').click();
                            const articleRows = () => [...host.querySelectorAll('[data-analysis-row]')];
                            const authors = () => [...document.querySelectorAll('.quality-author-directory [data-matrix-author]:not([hidden])')];
                            const oneArticle = () => total() === 1 && articleRows().map(row => row.dataset.pageId).join() === '1' &&
                                authors().length === 1 && authors()[0].cells[2].dataset.sort === '1';
                            const noArticles = () => total() === 0 && !articleRows().length && !authors().length &&
                                !document.querySelector('#analysis-overview [data-chart-group]');
                            const allArticles = total();
                            setInput(title, 'LongUnbrokenAnalysisArticleIdentifier');
                            const unchangedUntilSearch = total() === allArticles && articleRows().length === 10;
                            await apply();
                            const titleFiltersEverything = oneArticle() &&
                                authors()[0].querySelector('[data-weighted-contribution]').dataset.sort === '10000';
                            document.querySelector('.analysis-pie-key a[data-chart-group="grade"]').click();
                            const chartFilters = dialog.open && [...dialog.querySelectorAll('[data-chart-article]')].map(row => row.dataset.chartArticle).join() === articleRows()[0].dataset.title;
                            dialog.close();
                            setInput(author, 'Unmatched|Author B');
                            await apply();
                            const secondaryNotMain = noArticles();
                            selectRole('significant');
                            await apply();
                            const secondarySignificant = oneArticle();
                            setInput(author, 'Author_A|Author B');
                            selectRole('main');
                            await apply();
                            creatorOnly.click();
                            const creatorDraft = oneArticle() && form.querySelector('[data-analysis-author-role]:checked').value === 'main';
                            await apply();
                            const sameEditorRequired = noArticles() && form.qualitySelection.filters.creator_only === true;
                            selectRole('significant');
                            setInput(author, 'Author B');
                            await apply();
                            const significantCreator = creatorOnly.checked && oneArticle();
                            setInput(title, '');
                            setInput(author, 'Author_A');
                            selectRole('main');
                            await apply();
                            const mainCreator = total() === 1 && articleRows().map(row => row.dataset.pageId).join() === '2';
                            creatorOnly.click();
                            await apply();
                            const mainPages = host.analysisRows.filter(row => JSON.parse(row.dataset.mainAuthors || '[]').includes('Author_A')).length;
                            const primaryMatches = mainPages > 0 && total() === mainPages && articleRows().length > 0 &&
                                authors().length === 1 && Number(authors()[0].cells[2].dataset.sort) === mainPages;
                            setInput(author, 'Boundary_Editor');
                            selectRole('significant');
                            await apply();
                            const boundaryIncluded = total() > 0 && [...form.querySelectorAll('#analysis-author-names option')].some(option => option.value === 'Boundary_Editor');
                            setInput(author, 'Past Editor');
                            await apply();
                            const pastEditorOutsideAttribution = noArticles();
                            selectRole('all');
                            await apply();
                            const filterStatus = form.querySelector('[data-matrix-status]');
                            const filterMessage = filterStatus.querySelector('[data-matrix-message]');
                            const participated = oneArticle() && filterMessage.textContent === filterStatus.dataset.participationIncomplete;
                            creatorOnly.click();
                            form.querySelector('[data-analysis-reset]').click();
                            await waitForApply();
                            const resetFilters = !author.value && !title.value && !creatorOnly.checked && total() === allArticles &&
                                form.querySelector('[data-analysis-author-role]:checked').value === 'main' &&
                                [...form.querySelectorAll('[data-matrix-cell]')].every(input => input.checked) &&
                                filterMessage.textContent === filterStatus.dataset.applied;
                            const totalsOnly = [...document.querySelectorAll('[data-matrix-author]')].every(row => row.cells[2].querySelectorAll('a').length === 1);
                            const selectAnnualGrade = async code => {
                                for (const input of form.querySelectorAll('[data-matrix-cell]')) input.checked = input.dataset.grade === code;
                                form.querySelector('[data-matrix-cell]').dispatchEvent(new Event('change'));
                                await apply();
                                const group = form.qualityMetadata.grade_groups[code];
                                const grade = form.qualityMetadata.distribution_grades.find(grade => grade.value === group);
                                const hasBars = form.qualityMetadata.cells.some(cell => cell.grade === code && cell.year !== null && cell.pages > 0);
                                const legend = [...document.querySelectorAll('.analysis-legend li')];
                                const bars = [...document.querySelectorAll('.analysis-year-columns [data-chart-value]')];
                                const fills = link => link.querySelector('path[fill], rect[fill]')?.getAttribute('fill')?.toLowerCase() === grade.color.toLowerCase();
                                return legend.length === Number(hasBars) && legend.every(item => item.textContent.trim() === grade.label && fills(item)) && Boolean(bars.length) === hasBars && bars.every(link => link.dataset.chartValue === group && fills(link));
                            };
                            const yearSelection = await selectAnnualGrade('GA') && await selectAnnualGrade('FA');
                            const listYear = await selectAnnualGrade('FL');
                            const listLength = document.querySelector('[data-quality-length="grade:FA"]');
                            const listImportance = [...document.querySelectorAll('[data-quality-length^="importance:"]')];
                            const listOnlyDistribution = listYear && Boolean(listLength?.querySelector('.analysis-violin-placeholder')) &&
                                listImportance.length > 0 && listImportance.every(cell => cell.querySelector('.analysis-violin-placeholder')) &&
                                Number(listLength.closest('tr').querySelector('.analysis-count > span').textContent) === total() &&
                                host.analysisRows.filter(row => row.dataset.cohort === '1').every(row => row.dataset.grade === 'FL');
                            const violinMinimum = async (code, expected) => {
                                await selectAnnualGrade(code);
                                const svg = document.querySelector('[data-analysis-violin="' + code + '"]');
                                return !svg.querySelector(':scope > title, a, [data-chart-group]') && Boolean(svg.getAttribute('aria-label')) &&
                                    Number(svg.querySelector('[data-statistic="minimum"]')?.dataset.value) === expected;
                            };
                            const quantileStates = await violinMinimum('C', 0) && await violinMinimum('B', 2882);
                            for (const input of form.querySelectorAll('[data-matrix-cell]')) input.checked = false;
                            form.querySelector('[data-matrix-cell]').dispatchEvent(new Event('change'));
                            await apply();
                            const emptySelection = document.querySelectorAll('.analysis-legend li, .analysis-year-columns [data-chart-value]').length === 0 && host.querySelectorAll('[data-analysis-row]').length === 0;
                            const defaultGrades = form.qualityMetadata.grades.filter(item => item.checked).map(item => item.value);
                            for (const input of form.querySelectorAll('[data-matrix-cell]')) input.checked = defaultGrades.includes(input.dataset.grade);
                            form.querySelector('[data-matrix-cell]').dispatchEvent(new Event('change'));
                            await apply();
                            window.fetch = original;
                            return {articleDetails,attribution:Boolean(attribution),expanded,unchangedUntilApply,applying,includesUnknown,exact,pagination,rowParity,freshRows,shortHeaders,compactUnits,chartPagination,chartSorting,chartSortReset,sharedChartDetails,titleFiltersEverything,chartFilters,unchangedUntilSearch,secondaryNotMain,secondarySignificant,creatorDraft,sameEditorRequired,significantCreator,mainCreator,primaryMatches,boundaryIncluded,pastEditorOutsideAttribution,participated,resetFilters,totalsOnly,yearSelection,listOnlyDistribution,quantileStates,emptySelection,requests};
                        })()`, 60000);
                        assert.deepEqual(interaction, {articleDetails:true,attribution:true,expanded:true,unchangedUntilApply:true,applying:true,includesUnknown:true,exact:true,pagination:true,rowParity:true,freshRows:true,shortHeaders:true,compactUnits:true,chartPagination:true,chartSorting:true,chartSortReset:true,sharedChartDetails:true,titleFiltersEverything:true,chartFilters:true,unchangedUntilSearch:true,secondaryNotMain:true,secondarySignificant:true,creatorDraft:true,sameEditorRequired:true,significantCreator:true,mainCreator:true,primaryMatches:true,boundaryIncluded:true,pastEditorOutsideAttribution:true,participated:true,resetFilters:true,totalsOnly:true,yearSelection:true,listOnlyDistribution:true,quantileStates:true,emptySelection:true,requests:0});
                        await checkQualityPagination(locale);
                        await checkQualityDistributions('filtered');
                        await checkDistributionLayout(locale);
                        await evaluate("document.querySelector('[data-chart-group]').dispatchEvent(new MouseEvent('click', {bubbles:true,cancelable:true}))");
                        await checkQualityOrdinals();
                        await checkQualityTableLayout(locale);
                        await checkQualityText('sector dialog');
                        const sectorShot = await call('Page.captureScreenshot', {format:'png', captureBeyondViewport:false}, sessionId);
                        fs.writeFileSync(path.join(outputRoot, `${locale}-quality-sector-${width}.png`), Buffer.from(sectorShot.data, 'base64'));
                        await press('Escape', 27);
                        for (const section of ['distribution','years']) {
                            await evaluate(`document.getElementById('analysis-${section}').scrollIntoView()`);
                            const shot = await call('Page.captureScreenshot', {format:'png',captureBeyondViewport:false},sessionId);
                            fs.writeFileSync(path.join(outputRoot, `${locale}-quality-analysis-${section}-${width}.png`), Buffer.from(shot.data,'base64'));
                        }
                        await evaluate(`(async () => {
                            const host = document.querySelector('[data-quality-analysis]'), form = document.querySelector('[data-quality-matrix]');
                            for (const input of form.querySelectorAll('[data-matrix-cell]')) input.checked = true;
                            form.querySelector('[data-matrix-cell]').dispatchEvent(new Event('change'));
                            form.querySelector('[data-matrix-apply]').click();
                            while (form.dataset.qualityChartsLoading) await new Promise(resolve => setTimeout(resolve, 10));
                            host.querySelector('[data-table-pager="articles"] [data-page-action="next"]').click();
                            document.getElementById('analysis-articles').scrollIntoView();
                        })()`);
                        await checkQualityDistributions('all grades');
                        await checkQualityTableLayout(locale);
                        const articleShot = await call('Page.captureScreenshot', {format:'png',captureBeyondViewport:false},sessionId);
                        fs.writeFileSync(path.join(outputRoot, `${locale}-quality-analysis-articles-page2-${width}.png`), Buffer.from(articleShot.data,'base64'));
                        await evaluate(`(async () => {
                            const form = document.querySelector('[data-quality-matrix]');
                            const grades = form.qualityMetadata.grades.filter(grade => grade.checked).map(grade => grade.value);
                            for (const input of form.querySelectorAll('[data-matrix-cell]')) input.checked = grades.includes(input.dataset.grade);
                            form.querySelector('[data-matrix-cell]').dispatchEvent(new Event('change'));
                            form.querySelector('[data-matrix-apply]').click();
                            while (form.dataset.qualityChartsLoading) await new Promise(resolve => setTimeout(resolve, 10));
                        })()`);
                        await evaluate('window.scrollTo(0,0)');
                    }
                }
                if (surface === "monitor" || surface === "monitor2") {
                    const sections = await evaluate(`Array.from(document.querySelectorAll('.page-content > section'), section => ({
                        title: section.getAttribute('aria-labelledby'),
                        headings: [...section.querySelectorAll('h3[id]:not(dialog h3)')].map(heading => heading.id),
                    }))`);
                    assert.deepEqual(sections, [
                        {title: 'server-status-heading', headings: []},
                        {title: 'site-reports-heading', headings: ['tool-status-heading', 'recent-events']},
                    ], 'the monitor groups server and report subsections separately');
                    assert.equal(await evaluate("document.querySelectorAll('#tool-status .routine-row').length"), 7, "each on-wiki report needs a summary row");
                    const execution = await evaluate(`(() => {
                        const table = document.querySelector('#recent-events').parentElement.querySelector('table');
                        const row = table.querySelector('tbody tr:not([hidden])');
                        const [number, start, task, result] = row.cells;
                        return {columns: table.querySelectorAll('thead th').length,
                            index: Number(number.textContent),
                            resultLinked: Boolean(result.querySelector('a[href*="run_id="]')),
                            contentLinked: Boolean(task.querySelector('a')),
                            contentIsPlain: task.textContent === task.textContent.trim(),
                            contentWeight: getComputedStyle(task).fontWeight,
                            started: start.querySelector('time')?.textContent,
                            stages: document.querySelectorAll('.job-stages, dialog[id^=report-details-], dialog[id^=job-history-]').length};
                    })()`);
                    assert.equal(execution.columns, 4, "execution table needs an index, start time, task and result");
                    assert.equal(execution.index, surface === 'monitor2' ? 11 : 1, 'the index follows the selected page');
                    const pager = await evaluate(`(() => {
                        const host = document.querySelector('[data-execution-history]');
                        const status = host.querySelector('.history-pagination .ui-table-pager__center');
                        return {rows: host.querySelectorAll('tbody tr:not([hidden])').length, page: Number(host.dataset.page),
                            total: Number(host.dataset.total), status: status.textContent};
                    })()`);
                    assert.equal(pager.rows, 10, 'execution history must show ten records');
                    assert.equal(pager.page, surface === 'monitor2' ? 2 : 1, 'history must preserve the native selected page');
                    assert.ok(pager.total > 20 && pager.status.includes(surface === 'monitor2' ? '2' : '1'), 'history status must use the selected server offset');

                    assert.ok(execution.resultLinked && !execution.contentLinked, "only the result opens execution details");
                    if (surface === 'monitor') {
                        const completed = interfaceMessages['reports.history.completed'][locale];
                        const examples = [
                            [0, completed, interfaceMessages['reports.history.edits_one'][locale]],
                            [1, completed, interfaceMessages['reports.history.edits_none'][locale]],
                            [5, interfaceMessages['observability.execution.failed'][locale],
                                ' ' + interfaceMessages['failure.http_unavailable'][locale].replace('{status}', '503')],
                        ];
                        const runIds = examples.map(([id]) => String(id).padStart(32, '0'));
                        const results = await evaluate(`${JSON.stringify(runIds)}.map(runId => {
                            const link = document.getElementById('job-history-' + runId);
                            const note = link.nextElementSibling;
                            const bounds = link.getBoundingClientRect();
                            const boxes = [...note.getClientRects()];
                            return {label: link.textContent, note: note.textContent,
                                cell: link.parentElement.textContent.trim(),
                                linkCount: link.parentElement.querySelectorAll('a').length,
                                target: new URL(link.href).searchParams.get('run_id'),
                                inline: boxes.length > 0 && boxes.every(box => box.top < bounds.bottom && box.bottom > bounds.top)};
                        })`);
                        for (const [index, [, label, note]] of examples.entries()) {
                            const result = results[index];
                            assert.deepEqual([result.label, result.note, result.cell], [label, note, label + note]);
                            assert.deepEqual([result.linkCount, result.target], [1, runIds[index]], 'only the status label links to the run');
                            if (width >= 1120) assert.ok(result.inline, label + note + ' must share one line');
                        }
                    }
                    assert.ok(execution.contentIsPlain, "execution content must not repeat secondary metadata");
                    assert.equal(execution.contentWeight, "400", "execution content uses normal font weight");
                    assert.match(execution.started, /^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}$/, "execution start includes its date and time");
                    assert.equal(execution.stages, 0, "the monitor overview excludes stage and dialog DOM");
                    const overview = await evaluate(`(() => {
                        const routines = document.querySelector('.routine-rows');
                        const trigger = routines.querySelector('#report-details-pageviews');
                        const meta = [...routines.querySelectorAll('time')];
                        return {
                            list: routines.tagName,
                            cards: routines.querySelectorAll('.ui-card').length,
                            links: routines.querySelectorAll('a[href^="https://zh.wikipedia.org/"]').length,
                            detail: new URL(trigger.href).searchParams.get('report'),
                            noWrap: meta.every(time => getComputedStyle(time).whiteSpace === 'nowrap'),
                        };
                    })()`);
                    assert.ok(overview.list === 'UL' && overview.cards === 0 && overview.links >= 7 && overview.detail === 'pageviews' && overview.noWrap,
                        'report list keeps wiki destinations and a separate detail link with nowrap timestamps');
                }
                if (width === 320 || width === 1440) {
                    await evaluate("scrollTo(0, 0)");
                    const shot = await call("Page.captureScreenshot", { format: "png", captureBeyondViewport: false }, sessionId);
                    fs.writeFileSync(path.join(outputRoot, `${locale}-${surface}-${width}.png`), Buffer.from(shot.data, "base64"));

                    if (surface === "home") {
                        await evaluate("document.querySelector('#discussions').scrollIntoView()");
                        const discussionShot = await call("Page.captureScreenshot", { format: "png", captureBeyondViewport: false }, sessionId);
                        fs.writeFileSync(path.join(outputRoot, `${locale}-discussion-${width}.png`), Buffer.from(discussionShot.data, "base64"));
                        await evaluate("document.querySelector('#project-activity').scrollIntoView()");
                        const activityShot = await call("Page.captureScreenshot", { format: "png", captureBeyondViewport: false }, sessionId);
                        fs.writeFileSync(path.join(outputRoot, `${locale}-project-activity-${width}.png`), Buffer.from(activityShot.data, "base64"));
                    }
                }

                // Touch emulation can affect later mouse hover on the same page.
                if (['home', 'discussions'].includes(surface) && locale === 'en' && [320, 1440].includes(width)) {
                    await checkReaderTooltips(surface, width === 320 ? 'touch' : 'keyboard');
                    if (surface === 'home' && width === 320) await checkTouchNavigation(locale);
                }
                if (['home', 'discussions'].includes(surface) && locale === 'zh-hans' && width === 1440) {
                    await checkReaderTooltips(surface, 'hover');
                }
                if (surface === 'home' && locale === 'en' && width === 1440) {
                    await evaluate("document.querySelector('.project-activity-links a').focus()");
                    await press('Enter', 13);
                    assert.equal(await evaluate('location.hash'), '#project-activity-afd');
                    await evaluate(`document.querySelector('${articleListsMenu} summary').focus()`);
                    await press('ArrowDown', 40);
                    assert.ok(await evaluate(`document.activeElement.matches('${articleListsMenu} a[href="/article-list/"]')`), 'ArrowDown from Article lists must focus Project articles');
                    await press('ArrowDown', 40);
                    assert.ok(await evaluate(`document.activeElement.matches('${articleListsMenu} a[href="/article-list-enwiki/"]')`), 'ArrowDown from Project articles must focus English Wikipedia articles');
                    await press('ArrowDown', 40);
                    assert.ok(await evaluate(`document.activeElement === document.querySelector(${JSON.stringify(historyLink)})`), 'the next ArrowDown must focus the quality history link');
                    const historyLoaded = wait('Page.loadEventFired', sessionId);
                    await press('Enter', 13);
                    await historyLoaded;
                    assert.equal(await evaluate('location.pathname'), '/quality-history/');
                    assert.equal(await waitForApp(), undefined, 'Article history must open its native page from either reader renderer');
                    await checkQualityHistory(locale);
                }

                if ((surface === 'monitor' || surface === 'monitor2') && (width === 320 || width === 1440)) {
                    const initialPage = surface === 'monitor2' ? 2 : 1;
                    const selectedPage = initialPage === 1 ? 2 : 1;
                    await evaluate(`(() => {
                        const host = document.querySelector('[data-execution-history]');
                        const url = new URL('/monitor/', location.href);
                        url.searchParams.set('lang', ${JSON.stringify(locale)});
                        url.searchParams.set('page', String(host.dataset.page));
                        history.replaceState(null, '', url);
                        window.reportPaginationDocument = document;
                        window.reportPaginationStatus = document.getElementById('tool-status');
                    })()`);
                    const warmed = await evaluate(`(async () => {
                        const deadline = performance.now() + 5000;
                        let request;
                        while (!(request = window.aranamiPagingReads.find(candidate =>
                            candidate.path === '/monitor/' && candidate.page === '${selectedPage}'
                            && candidate.priority === 'low' && candidate.status === 200))) {
                            if (performance.now() > deadline) throw new Error('Adjacent execution history page did not warm');
                            await new Promise(resolve => requestAnimationFrame(resolve));
                        }
                        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                        return request;
                    })()`);
                    assert.equal(warmed.method, 'GET', 'execution pagination must remain read-only');
                    assert.equal(new URL(warmed.url).searchParams.get('lang'), locale, 'execution pagination lost language');
                    {
                        const readPager = () => evaluate(`(${pagerControlBoxes.toString()})(document.querySelector('.history-pagination'))`);
                        // Heading-copy focus can still enable smooth scrolling here.
                        const inView = await evaluate(`(() => {
                            const pager = document.querySelector('.history-pagination');
                            pager.scrollIntoView({block: 'center', behavior: 'instant'});
                            const box = pager.getBoundingClientRect();
                            return box.height > 0 && box.top >= 0 && box.bottom <= innerHeight &&
                                box.width > 0 && box.left >= 0 && box.right <= innerWidth;
                        })()`);
                        assert.ok(inView, 'measure execution history with the entire pager in view');
                        const initialBoxes = await readPager();
                        const turns = [];
                        const selectPage = async (action, expectedPage) => {
                            const fixture = fs.readFileSync(path.join(fixtureRoot, locale, expectedPage === 2 ? 'monitor2.html' : 'monitor.html'), 'utf8');
                            const expected = await evaluate(`(() => {
                                const page = new DOMParser().parseFromString(${JSON.stringify(fixture)}, 'text/html');
                                const root = page.querySelector('#report-history');
                                return {rows: root.querySelectorAll('[data-execution-history] tbody tr').length,
                                    results: [...root.querySelectorAll('[data-execution-history] a[id^=job-history-]')].map(link => link.getAttribute('href')),
                                    stages: root.querySelectorAll('.job-stages, dialog').length};
                            })()`);
                            await evaluate(action);
                            const state = await evaluate(`(async () => {
                                const deadline = performance.now() + 5000;
                                let root;
                                while (!(root = document.querySelector('#report-history'))
                                    || Number(root.querySelector('[data-execution-history]')?.dataset.page) !== ${expectedPage}
                                    || root.hasAttribute('aria-busy')) {
                                    if (performance.now() > deadline) throw new Error('Report history response did not settle');
                                    await new Promise(resolve => requestAnimationFrame(resolve));
                                }
                                return {sameDocument: window.reportPaginationDocument === document,
                                    sameStatus: window.reportPaginationStatus === document.getElementById('tool-status'),
                                    focused: document.activeElement === root || root.contains(document.activeElement),
                                    rows: root.querySelectorAll('[data-execution-history] tbody tr').length,
                                    results: [...root.querySelectorAll('[data-execution-history] a[id^=job-history-]')].map(link => link.getAttribute('href')),
                                    stages: root.querySelectorAll('.job-stages, dialog').length,
                                    enhanced: root.hasAttribute('data-history-enhanced')};
                            })()`);
                            assert.ok(state.sameDocument && state.sameStatus, 'execution pagination must preserve the document and live tool-status DOM');
                            assert.ok(state.enhanced, 'replacement history must restore native pagination');
                            if (action.startsWith('history.')) assert.ok(state.focused, 'browser history must keep focus inside the replaced execution history');
                            assert.deepEqual({rows: state.rows, results: state.results, stages: state.stages}, expected,
                                'replacement history must include the matching rows and detail links');
                            turns.push(await readPager());
                        };
                        await selectPage(`(() => {
                            const link = document.querySelector('.history-pagination a[rel="${surface === 'monitor2' ? 'prev' : 'next'}"]');
                            link.focus({preventScroll: true});
                            link.click();
                        })()`, selectedPage);
                        await selectPage('history.back()', initialPage);
                        await selectPage('history.forward()', selectedPage);
                        assertStablePager(initialBoxes, turns, 'execution history');
                        const selectedReads = await evaluate(`window.aranamiPagingReads.filter(request =>
                            request.path === '/monitor/' && ['1', '2'].includes(request.page))`);
                        assert.deepEqual(selectedReads, [warmed], 'execution history must reuse neighboring results on link and browser history navigation');
                    }
                }
                if (surface === 'enwiki-articles' && [320, 1440].includes(width)) {
                    await checkAdvancedGroups(locale, surface, width);
                    await checkEnglishDirectory(locale, width);
                }
                checked++;
                if (checked % (widths.length * surfaces.length) === 0) console.log(`Checked ${checked} page cases; completed ${locale}.`);
            } catch (error) {
                failures.push({ label, error: error.message });
                console.error(`${label}: ${error.message}`);
                if (["CHECK_TIMEOUT", "CDP_CLOSED"].includes(error.code)) break matrix;
            }
        }
        let qualityDeferredLoads = 0;
        let qualityResourceRetries = 0;
        let qualityLazyDetails = 0;
        let qualityDetailFallbacks = 0;
        let qualityPagingCaches = 0;
        for (const [surface, path, column, direction] of [
            ['quality-history', '/quality-history/', 'article', 'ascending'],
        ]) {
            if (!surfaces.includes(surface)) continue;
            const label = 'zh-hant/' + surface + '/in-place-sort';
            const table = 'document.querySelector("[data-paged-table=page] table")';
            const settings = 'document.querySelector("[data-column-settings=history-events]")';
            const heading = `${table}.querySelector('thead a[href*="sort=${column}"]')`;
            const firstRow = `${table}.tBodies[0].rows[0]`;
            const sortIcon = `[...${heading}.querySelectorAll('.ui-table__table__sort-icon use')]
                .find(symbol => getComputedStyle(symbol).display !== 'none')?.getAttribute('href').split('#')[1]`;
            const until = expression => bounded(evaluate(`new Promise(resolve => {
                const check = () => (${expression}) ? resolve() : setTimeout(check, 10);
                check();
            })`), label);
            try {
                const loaded = wait('Page.loadEventFired', sessionId);
                await Promise.all([loaded, call('Page.navigate', {url: base + path + '?lang=zh-hant'}, sessionId)]);
                await evaluate(`window.originalTable = ${table}; window.originalFilters = document.querySelector('.quality-history-controls')`);
                await evaluate(`${settings}.querySelector('[data-column-adjust]').focus()`);
                await press('Enter', 13);
                await evaluate(`${settings}.querySelector('[data-column-up="4"]').focus()`);
                await press('Enter', 13);
                await checkPagedColumns('.quality-history-table', [0, 1, 2, 4, 3, 5]);
                await checkPagedColumns('.quality-history-article-table', [0, 1, 2, 3, 4, 5]);
                await evaluate(`(() => {
                    window.historySortColumnsClosed = new Promise(resolve =>
                        ${settings}.querySelector('dialog').addEventListener('close', () => resolve(true), {once: true}));
                })()`);
                await press('Escape', 27);
                assert.equal(await evaluate('window.historySortColumnsClosed'), true);
                const original = await evaluate(`${firstRow}.textContent`);
                assert.equal(await evaluate(sortIcon), 'sort-none');
                await evaluate(`${heading}.focus()`);
                await press('Enter', 13);
                await until(`${heading}.closest('th').getAttribute('aria-sort') === '${direction}' && location.search.includes('sort=${column}')`);
                assert.ok(await evaluate(`originalFilters.isConnected && originalTable === ${table} && document.activeElement === ${heading}`));
                assert.equal(await evaluate(sortIcon), 'sort-asc');
                assert.notEqual(await evaluate(`${firstRow}.textContent`), original);
                await evaluate('history.back()');
                await until(`${firstRow}.textContent === ${JSON.stringify(original)} && !location.search.includes('sort=')`);
                assert.equal(await evaluate(sortIcon), 'sort-none');
                await evaluate('history.forward()');
                await until(`originalTable === ${table} && ${heading}.closest('th').getAttribute('aria-sort') === '${direction}'`);
                assert.equal(await evaluate(sortIcon), 'sort-asc');
                await checkPagedColumns('.quality-history-table', [0, 1, 2, 4, 3, 5]);
                assert.ok(await evaluate(`${firstRow}.cells[3].querySelector('time') && ${firstRow}.cells[4].querySelector('a') !== null`),
                    'The date still precedes the event source after sorting and navigation');
                await evaluate(`${settings}.querySelector('[data-column-reset]').click()`);
                await checkPagedColumns('.quality-history-table', [0, 1, 2, 3, 4, 5]);
            } catch (error) {
                failures.push({label, error: error.message});
                console.error(label + ': ' + error.message);
            }
        }
        if (surfaces.includes('quality-history')) {
            const label = 'zh-hant/quality-history/in-place-search';
            const until = expression => bounded(evaluate(`new Promise(resolve => {
                const check = () => (${expression}) ? resolve() : setTimeout(check, 10);
                check();
            })`), label);
            const form = 'document.querySelector("form[data-paged-search]")';
            const events = 'document.querySelector("[data-paged-table=page]")';
            const progress = 'document.querySelector("[data-paged-search-progress]")';
            const feedback = `${form}.querySelector('[data-paged-search-error]')`;
            const dateError = `${form}.querySelector('[data-history-date-error]')`;
            const selection = `new FormData(${form})`;
            const dates = `Array.from(${events}.querySelectorAll('tbody time'), time => time.dateTime)`;
            const settled = total => `${events}.dataset.total === '${total}' && ${progress}.hidden && !${events}.hasAttribute('aria-busy')`;
            try {
                const loaded = wait('Page.loadEventFired', sessionId);
                await Promise.all([loaded, call('Page.navigate', {url: base + '/quality-history/?lang=zh-hant'}, sessionId)]);
                await evaluate(`(() => {
                    window.historySearchDocument = document;
                    window.historySearchChart = document.querySelector('[data-quality-history-chart]');
                    window.historySearchForm = ${form};
                    window.historySearchTable = ${events}.querySelector('table');
                    const originalFetch = window.fetch.bind(window);
                    const hold = new Promise(resolve => { window.releaseHistorySearch = resolve; });
                    let failNextEmptySearch = true;
                    window.fetch = async (resource, options) => {
                        const url = new URL(resource, location.href);
                        const start = url.searchParams.get('date_from');
                        if (url.pathname === '/quality-history/' && start === '2026-01-03') {
                            window.historySearchRequested = true;
                            await hold;
                        }
                        if (url.pathname === '/quality-history/' && start === '2027-01-01' && failNextEmptySearch) {
                            failNextEmptySearch = false;
                            return new Response('', {status: 503});
                        }
                        return originalFetch(resource, options);
                    };
                    ${form}.closest('details').querySelector('summary').click();
                    for (const name of ['grade', 'view']) {
                        for (const choice of ${form}.querySelectorAll('[name=' + name + ']')) {
                            if (['GA', 'FL', 'added', 'removed'].includes(choice.value)) choice.click();
                        }
                    }
                    ${form}.elements.date_from.value = '2026-01-03';
                    ${form}.elements.date_to.value = '2025-12-31';
                    ${form}.requestSubmit();
                })()`);
                assert.deepEqual(await evaluate(`[${dateError}.textContent, document.activeElement === ${form}.elements.date_to,
                    document.activeElement.matches('.cdx-text-input--status-error > [aria-invalid=true]'),
                    document.activeElement.getAttribute('aria-describedby') === ${dateError}.id,
                    ${feedback}.textContent, Boolean(window.historySearchRequested)]`),
                    [interfaceMessages['quality_history.date_order']['zh-hant'], true, true, true, '', false],
                    'A reversed date range must identify the end date before looking up events');
                await evaluate(`${form}.elements.date_to.value = '2026-08-13';
                    ${form}.elements.date_to.dispatchEvent(new Event('input', {bubbles: true}));
                    ${form}.querySelector('button[type=submit]').focus()`);
                assert.ok(await evaluate(`!${dateError}.textContent && !${form}.querySelector('[aria-invalid], .cdx-text-input--status-error')`));
                await press('Enter', 13);
                await until('window.historySearchRequested');
                assert.deepEqual(await evaluate(`(() => ({
                    visible: ${progress}.getBoundingClientRect().height > 0,
                    busy: ${events}.getAttribute('aria-busy'),
                    rowCount: ${events}.querySelectorAll('tbody tr').length,
                    searching: new URL(location.href).searchParams.has('date_from'),
                }))()`), {visible: true, busy: 'true', rowCount: 3, searching: false},
                'Event search must show progress and keep the previous results while the request is pending');
                await evaluate('window.releaseHistorySearch()');
                await until(settled(2));
                const criteria = await evaluate(`(() => {
                    const address = new URL(location.href);
                    const pager = ${events}.querySelector('.ui-table-pager form');
                    const sort = ${events}.querySelector('th a');
                    const language = document.querySelector('.language-switcher a[lang="en"]');
                    const directory = document.querySelector('.quality-history-article-controls');
                    const params = [address.searchParams, new FormData(pager), new URL(sort.href).searchParams,
                        new URL(language.href).searchParams, new FormData(directory)];
                    return {sameDocument: window.historySearchDocument === document,
                        sameChart: window.historySearchChart === document.querySelector('[data-quality-history-chart]'),
                        sameForm: window.historySearchForm === ${form},
                        sameTable: window.historySearchTable === ${events}.querySelector('table'),
                        focused: document.activeElement === ${form}.querySelector('button[type=submit]'),
                        dates: ${dates}, hash: address.hash,
                        selected: params.map(query => [query.getAll('grade'), query.getAll('view'), query.get('date_from'), query.get('date_to')])};
                })()`);
                assert.deepEqual(criteria, {sameDocument: true, sameChart: true, sameForm: true, sameTable: true, focused: true,
                    dates: ['2026-08-13', '2026-01-03'], hash: '#quality-history-events',
                    selected: Array.from({length: 5}, () => [['FL', 'GA'], ['added', 'removed'], '2026-01-03', '2026-08-13'])});

                await evaluate('history.back()');
                await until(settled(3));
                assert.deepEqual(await evaluate(`[${selection}.getAll('grade'), ${selection}.get('date_from')]`), [[], '']);
                await evaluate('history.forward()');
                await until(settled(2));
                assert.deepEqual(await evaluate(`[${selection}.getAll('grade'), ${selection}.get('date_from')]`), [['FL', 'GA'], '2026-01-03']);

                await evaluate(`${form}.elements.date_from.value = '2027-01-01'; ${form}.elements.date_to.value = ''; ${form}.requestSubmit()`);
                await until(`${settled(2)} && Boolean(${feedback}.textContent)`);
                assert.deepEqual(await evaluate(`[${feedback}.textContent, ${dateError}.textContent, ${selection}.get('date_from'), new URL(location.href).searchParams.get('date_from')]`),
                    [interfaceMessages['reports.page_failed']['zh-hant'], '', '2027-01-01', '2026-01-03'],
                    'A failed search must preserve the last results and the editable date');
                await evaluate(`${form}.requestSubmit()`);
                await until(settled(0));
                assert.ok(await evaluate(`${events}.querySelector('[data-paged-results]').hidden && ${events}.querySelector('[data-paged-empty]').checkVisibility()`),
                    'An empty search must show its message and hide table navigation');
                await evaluate(`${form}.querySelector('[data-paged-search-reset]').click()`);
                await until(settled(3));
                assert.ok(await evaluate(`historySearchDocument === document && !new URL(location.href).searchParams.has('date_from') && ${form}.querySelector('[data-paged-search-reset]').hidden`));
                assert.deepEqual(await evaluate(`[${selection}.getAll('grade'), ${selection}.getAll('view'), ${selection}.get('date_from'), ${selection}.get('date_to')]`), [[], [], '', '']);
                assert.deepEqual(await evaluate(`(() => {
                    const data = new FormData(document.querySelector('.quality-history-article-controls'));
                    return [data.getAll('grade'), data.getAll('view'), data.get('date_from')];
                })()`), [[], [], null], 'Clearing events must clear the directory form’s carried event criteria');
            } catch (error) {
                failures.push({label, error: error.message});
                console.error(label + ': ' + error.message);
            }
        }
        for (const item of [
            {surface: 'logs', route: '/logs/?lang=en', host: '#log-browser', form: '.log-filters', rows: '.activity-table tbody tr'},
            {surface: 'consistency', route: '/checks/?task=consistency_history&lang=en', host: '#maintenance-browser',
                form: '.maintenance-search', rows: '[data-worklist-page] tbody tr'},
        ].filter(item => surfaces.includes(item.surface))) {
            const label = `en/${item.surface}/in-place-filter`;
            const form = `document.querySelector('${item.form}')`;
            const rows = `document.querySelectorAll('${item.rows}')`;
            const until = expression => bounded(evaluate(`new Promise(resolve => {
                const check = () => (${expression}) ? resolve() : setTimeout(check, 10);
                check();
            })`), label);
            try {
                const loaded = wait('Page.loadEventFired', sessionId);
                await Promise.all([call('Page.navigate', {url: base + item.route}, sessionId), loaded]);
                await waitForApp();
                await until(`document.querySelector('${item.host}').hasAttribute('data-history-enhanced')`);
                assert.ok(await evaluate(`(() => {
                    window.inlineFilterDocument = document;
                    ${form}.elements.q.value = 'No fixture matches';
                    ${form}.requestSubmit();
                    return Boolean(${form}.querySelector('[data-quality-page-loading]')) && ${rows}.length > 0 &&
                        !new URL(location.href).searchParams.has('q');
                })()`));
                await until(`${rows}.length === 0 && new URL(location.href).searchParams.get('q') === 'No fixture matches'`);
                await evaluate('history.back()');
                await until(`${rows}.length > 0 && !${form}.elements.q.value`);
                assert.ok(await evaluate('window.inlineFilterDocument === document'));
                if (item.surface === 'consistency') {
                    await evaluate(`location.hash = document.querySelector('a[data-consistency-detail]').hash`);
                    await until(`document.querySelector('.consistency-detail:modal h3 a.heading-copy')`);
                    assert.equal(await evaluate(`document.querySelectorAll('.page-toc a[href="#maintenance-consistency"][aria-current="location"]').length`), 2);
                    await evaluate('history.back()');
                    await until(`!document.querySelector('.consistency-detail[open]') && !location.hash`);
                }
            } catch (error) {
                failures.push({label, error: error.message});
                console.error(label + ': ' + error.message);
            }
        }
        if (surfaces.includes('quality-history-enwiki')) {
            const label = 'en/quality-history-enwiki/inline-title-search';
            const form = `document.querySelector('.quality-history-article-controls')`;
            const settings = 'document.querySelector("[data-column-settings=history-articles-en]")';
            const rows = `document.querySelectorAll('[data-paged-table=article_page] tbody tr')`;
            const until = expression => bounded(evaluate(`new Promise(resolve => {
                const check = () => (${expression}) ? resolve() : setTimeout(check, 10);
                check();
            })`), label);
            try {
                const loaded = wait('Page.loadEventFired', sessionId);
                await Promise.all([call('Page.navigate', {url: base + '/quality-history-enwiki/?lang=en'}, sessionId), loaded]);
                await waitForApp();
                await evaluate(`${settings}.querySelector('[data-column-adjust]').click();
                    ${settings}.querySelector('button[data-column-add="6"]').click();
                    ${settings}.querySelector('[data-column-dialog]').close()`);
                assert.ok(await evaluate(`(() => {
                    window.historyDirectoryDocument = document;
                    window.historyDirectoryChart = document.querySelector('[data-quality-history-chart]');
                    window.historyDirectoryEvent = document.querySelector('[data-paged-table=page] tbody tr');
                    ${form}.elements.title.value = '^Arcade Quest$';
                    ${form}.elements.case_sensitive.checked = true;
                    ${form}.elements.regex.checked = true;
                    ${form}.requestSubmit();
                    return document.querySelector('[data-paged-article-progress]').checkVisibility() && ${rows}.length > 1 &&
                        !new URL(location.href).searchParams.has('title');
                })()`), 'the pending article filter keeps the previous results and shows its progress bar');
                await until(`${rows}.length === 1 && new URL(location.href).searchParams.has('title')`);
                await checkPagedColumns('.quality-history-article-table', [0, 1, 2, 3, 4, 5, 7, 6]);
                assert.ok(await evaluate(`historyDirectoryDocument === document &&
                    historyDirectoryChart === document.querySelector('[data-quality-history-chart]') &&
                    historyDirectoryEvent === document.querySelector('[data-paged-table=page] tbody tr') &&
                    !document.querySelector('[data-paged-article-progress]').checkVisibility()`));
                await evaluate('history.back()');
                await until(`${rows}.length > 1 && !${form}.elements.title.value`);
                assert.ok(await evaluate('historyDirectoryDocument === document'));
                await evaluate(`${settings}.querySelector('[data-column-reset]').click()`);
                await checkPagedColumns('.quality-history-article-table', [0, 1, 2, 3, 4, 5, 7]);
            } catch (error) {
                failures.push({label, error: error.message});
                console.error(label + ': ' + error.message);
            }
        }
        if (surfaces.includes('quality-analysis')) for (const locale of locales) {
            const label = `${locale}/article-list/pagination-progress`;
            try {
                const width = {'zh-hant': 320, 'zh-hans': 768, en: 1440}[locale];
                await call('Emulation.setDeviceMetricsOverride', {width, height: 936, deviceScaleFactor: 1, mobile: false}, sessionId);
                pendingQualityPages = [];
                const loaded = wait('Page.loadEventFired', sessionId);
                await Promise.all([call('Page.navigate', {url: `${base}/${locale}/quality-paging.html#analysis-articles-heading`}, sessionId), loaded]);
                assert.equal(await waitForApp(), renderVue ? 'vue' : undefined, 'unexpected paging document renderer');
                await waitForQuality();
                await checkContributionLabels(locale);
                const checkedViews = new Set();
                const queuedPages = pendingQualityPages;
                for (let index = 0; index < 2; index++) {
                    const batch = await bounded(new Promise(resolve => {
                        const check = () => {
                            if (queuedPages.length) resolve(queuedPages.shift());
                            else if (pendingQualityPages === queuedPages) setTimeout(check, 10);
                        };
                        check();
                    }), 'pending directory batch', 3000);
                    const selector = batch.view === 'authors' ? '[data-author-total]' : '[data-quality-analysis]';
                    const controls = `const host = document.querySelector(${JSON.stringify(selector)});
                        const table = host.querySelector('table'), pager = host.querySelector('.ui-table-pager');
                        const first = () => table.tBodies[0].rows[0].cells[0].textContent;
                        const boxes = () => (${pagerControlBoxes.toString()})(pager);
                        const frame = () => new Promise(resolve => requestAnimationFrame(resolve));`;
                    let firstBoxes;
                    try {
                        const busy = await evaluate(`(async () => {
                            ${controls}
                            const next = pager.querySelector('[data-page-action="next"]');
                            const status = host.querySelector('.quality-page-status');
                            const range = pager.querySelector('.ui-table-pager__center');
                            table.tBodies[0].rows[0].cells[1].querySelector('a').textContent = 'UnbrokenDirectoryName'.repeat(12);
                            next.scrollIntoView({block: 'center'});
                            next.focus({preventScroll: true});
                            await frame(); await frame();
                            const controls = boxes();
                            const before = [table.getBoundingClientRect().top, next.offsetWidth, status.textContent, range.textContent];
                            next.click();
                            await frame();
                            const indicator = getComputedStyle(next, '::before');
                            const after = [table.getBoundingClientRect().top, next.offsetWidth, status.textContent, range.textContent];
                            return {controls, stable: before.every((value, index) => value === after[index]), first: first(),
                                busy: table.getAttribute('aria-busy'), progress: indicator.animationName,
                                focused: document.activeElement === next,
                                announced: Boolean(pager.querySelector('.visually-hidden[role="status"]')?.textContent)};
                        })()`);
                        const {controls: measured, ...state} = busy;
                        firstBoxes = measured;
                        assert.deepEqual(state, {stable: true, first: '1', busy: 'true', progress: 'quality-page-progress', focused: true, announced: true});
                        if (width === 320 || locale === 'en') {
                            const shot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
                            fs.writeFileSync(path.join(outputRoot, `${locale}-${batch.view}-paging-${width}.png`), Buffer.from(shot.data, 'base64'));
                        }
                    } finally {batch.send();}
                    const result = await evaluate(`(async () => {
                        ${controls}
                        const settle = async expected => {
                            const deadline = performance.now() + 3000;
                            while (first() !== expected || table.hasAttribute('aria-busy')) {
                                if (performance.now() > deadline) throw Error('Article List pagination did not settle');
                                await frame();
                            }
                        };
                        await settle('11');
                        await frame(); await frame();
                        const lastBoxes = boxes();
                        const spacer = document.body.querySelector(':scope > .table-pager-spacer');
                        const scrollSpace = spacer?.getBoundingClientRect().height ?? 0;
                        const scroll = document.scrollingElement;
                        const naturalEnd = scroll.scrollHeight - scroll.clientHeight - scrollSpace;
                        const necessarySpace = Math.max(0, scroll.scrollTop - naturalEnd);
                        const lastRows = table.tBodies[0].rows.length;
                        pager.querySelector('[data-page-action="previous"]').click();
                        await settle('1');
                        await frame(); await frame();
                        const restoredBoxes = boxes();
                        const spaceReleased = !spacer?.isConnected;
                        let userScrollReleased = true;
                        if (scrollSpace) {
                            pager.querySelector('[data-page-action="last"]').click();
                            await settle('11');
                            const newSpacer = document.body.querySelector(':scope > .table-pager-spacer');
                            scroll.scrollTop = naturalEnd - 1;
                            await frame(); await frame();
                            userScrollReleased = newSpacer && !newSpacer.isConnected;
                            pager.querySelector('[data-page-action="previous"]').click();
                            await settle('1');
                        }
                        const size = pager.querySelector('select');
                        size.value = '20'; size.dispatchEvent(new Event('change'));
                        await settle('1');
                        const reads = window.aranamiPagingReads.filter(request => request.controls?.view === ${JSON.stringify(batch.view)});
                        return {turns: [lastBoxes, restoredBoxes], lastRows,
                            scrollSpace, necessarySpace, spaceReleased, userScrollReleased,
                            reads: reads.map(({controls, priority, status, url}) =>
                            [controls.page, controls.size, priority, status, new URL(url).pathname.split('/')[3]]),
                            rows: table.tBodies[0].rows.length,
                            hiddenRows: table.tBodies[0].querySelectorAll('tr[hidden]').length,
                            smallFont: getComputedStyle(table).fontSize === getComputedStyle(pager).fontSize &&
                                [...pager.querySelectorAll('button, input, select')].every(control =>
                                    getComputedStyle(control).fontSize === getComputedStyle(pager).fontSize) &&
                                parseFloat(getComputedStyle(table).fontSize) < parseFloat(getComputedStyle(document.body).fontSize),
                            loading: Boolean(pager.querySelector('[data-quality-page-loading]'))};
                    })()`);
                    const {turns, scrollSpace, necessarySpace, lastRows, spaceReleased, userScrollReleased, ...state} = result;
                    assertStablePager(firstBoxes, turns, batch.view);
                    assert.equal(lastRows, batch.view === 'authors' ? 2 : 3, 'the last page must contain the remaining rows');
                    assert.ok(Math.abs(scrollSpace - necessarySpace) <= 1 && spaceReleased && userScrollReleased,
                        'a shorter page may preserve only the scroll space needed until the reader scrolls or changes the page');
                    assert.deepEqual(state, {reads: [[1, 100, 'low', 200, locale]], rows: batch.view === 'authors' ? 12 : 13,
                        hiddenRows: 0, smallFont: true, loading: false});
                    checkedViews.add(batch.view);
                }
                assert.deepEqual(checkedViews, new Set(['articles', 'authors']));
                // Only hold the two initial batches used by the loading assertions.
                pendingQualityPages = undefined;
                for (const batch of queuedPages) batch.send();
                if (width === 320) {
                    const authorPager = '[data-author-total] .ui-table-pager';
                    const waitForAuthorPage = (number, action) => evaluate(`(async () => {
                        const host = document.querySelector('[data-author-total]');
                        const until = performance.now() + 3000;
                        const first = () => host.querySelector('tbody tr th[scope="row"]').textContent;
                        const busy = () => host.querySelector('table').hasAttribute('aria-busy');
                        while (first() !== '${number}' || busy()) {
                            if (performance.now() > until) throw new Error('Contributor pagination did not reach row ${number} after ${action}. First row: ' + first() + ', busy: ' + busy());
                            await new Promise(resolve => requestAnimationFrame(resolve));
                        }
                    })()`);
                    await evaluate(`(() => {
                        const select = document.querySelector('${authorPager} select');
                        select.value = '10'; select.dispatchEvent(new Event('change'));
                    })()`);
                    await waitForAuthorPage(1, 'changing the page size');
                    await call('Emulation.setTouchEmulationEnabled', {enabled: true, maxTouchPoints: 1}, sessionId);
                    try {
                        for (const [action, ordinal] of [['next', 11], ['previous', 1]]) {
                            const point = await evaluate(`(async () => {
                                const button = document.querySelector('${authorPager} [data-page-action="${action}"]');
                                if (button.disabled) throw new Error('Touch pagination control is disabled: ${action}');
                                button.scrollIntoView({block: 'center'});
                                await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                                const box = button.getBoundingClientRect();
                                const x = box.left + box.width / 2, y = box.top + box.height / 2;
                                if (!button.contains(document.elementFromPoint(x, y)))
                                    throw new Error('Touch pagination control is obscured: ${action}');
                                return {x, y};
                            })()`);
                            await call('Input.dispatchTouchEvent', {type: 'touchStart', touchPoints: [point]}, sessionId);
                            await call('Input.dispatchTouchEvent', {type: 'touchEnd', touchPoints: []}, sessionId);
                            await waitForAuthorPage(ordinal, 'touching ' + action);
                        }
                    } finally {
                        await call('Emulation.setTouchEmulationEnabled', {enabled: false}, sessionId);
                    }
                }
                assert.equal(await evaluate(`document.querySelectorAll('dialog.analysis-article-dialog, dialog.analysis-authorship-dialog').length`), 0);
                for (const kind of ["details", "authorship"]) {
                    const opener = `document.querySelector('[data-quality-analysis] tbody tr:last-child [data-quality-detail$="-${kind}"]')`;
                    const opened = await evaluate(`(() => {
                        const link = ${opener};
                        link.focus();
                        link.click();
                        const modal = document.getElementById(link.getAttribute('aria-controls'));
                        const body = modal?.querySelector('.ui-dialog__body');
                        return {
                            open: Boolean(modal?.matches(':modal')),
                            saved: Boolean(body?.querySelector('.analysis-editor-table')?.textContent.includes('Paged Editor 01')),
                            fits: Boolean(body && body.scrollWidth <= body.clientWidth + 1),
                            requested: window.aranamiPagingReads.some(item => item.controls?.view === 'article'),
                        };
                    })()`);
                    assert.deepEqual(opened, {open: true, saved: true, fits: true, requested: false},
                        'Prefetched rows open both details immediately without a second directory request');
                    await press('Escape', 27);
                    await evaluate('new Promise(resolve => requestAnimationFrame(resolve))');
                    assert.ok(await evaluate(`document.activeElement === ${opener}`), 'return focus to the same article');
                }
                await checkAdvancedGroups(locale, 'quality-analysis', width);
                const advanced = await evaluate(`(() => {
                    const trigger = document.querySelector('[data-article-query-open]');
                    trigger.focus();
                    trigger.click();
                    const dialog = document.querySelector('#article-query-dialog');
                    dialog.querySelector('.form-actions button').click();
                    const metadata = (${buildArticleMetadataFilter})(dialog);
                    const body = dialog.querySelector('.ui-dialog__body');
                    const actions = dialog.querySelector('.form-actions');
                    actions.lastElementChild.scrollIntoView({block: 'nearest'});
                    return {metadata, open: dialog.open, fits: body.scrollWidth <= body.clientWidth + 1,
                        editorLabel: dialog.querySelector('.article-query-code').labels.length,
                        primaryLast: actions.lastElementChild.classList.contains('cdx-button--weight-primary'),
                        spacing: (${formSpacingProblems})()};
                })()`);
                assert.deepEqual(advanced, {open: true, fits: true, editorLabel: 1, primaryLast: true, spacing: [],
                    metadata: {openEnd: 'created("2024-01-01..")',
                        expression: '(created("2024-01-01..2024-12-31T23:59:00Z") & last_edit("2025-03-01T09:30Z") & author({"Alice", "Bob"}, role="significant"))',
                        focusedDate: true, focusedNewName: true, labeled: true, wikiOptions: 0,
                        predicateLabels: ['created', 'last_edit', 'author'].map(name => interfaceMessages['article_query.' + name][locale]),
                    }});
                const shot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
                fs.writeFileSync(path.join(outputRoot, `${locale}-advanced-filter-${width}.png`), Buffer.from(shot.data, 'base64'));
                await press('Escape', 27);
                await evaluate('new Promise(resolve => requestAnimationFrame(resolve))');
                assert.equal(await evaluate("document.activeElement.matches('[data-article-query-open]')"), true, 'closing advanced filters must return focus');
                const period = await evaluate(`(async () => {
                    const form = document.querySelector('form[data-contribution-period]');
                    const details = form.closest('details');
                    const collapsed = !details.open;
                    details.querySelector('summary').click();
                    const from = form.elements.contribution_from, to = form.elements.contribution_to;
                    const apply = form.querySelector('button[type=submit]');
                    const reset = form.querySelector('button[type=reset]');
                    const error = form.querySelector('[data-contribution-error]');
                    const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
                    await frame();
                    const labels = [from, to].map(input => input.labels[0].textContent.trim());
                    const labeled = labels.every(Boolean) && labels[0] !== labels[1];
                    const radios = [...form.querySelectorAll('input[name=activity]')];
                    const days = form.elements.active_days;
                    const inline = radios.map(radio => radio.value).join() === 'any,1,7,30,90,365,custom' &&
                        radios[0].checked && radios.every(radio => radio.closest('.cdx-radio--inline')) &&
                        radios[0].getBoundingClientRect().top === radios[1].getBoundingClientRect().top;
                    const fits = [from, to, ...radios, days, apply, reset].every(control => {
                        const box = control.getBoundingClientRect();
                        return box.width > 0 && box.left >= -1 && box.right <= innerWidth + 1;
                    });
                    const customDays = value => {
                        days.value = value;
                        days.dispatchEvent(new Event('input', {bubbles: true}));
                        return days.validity.valid;
                    };
                    const custom = !customDays('-1') && !customDays('2.5') && !customDays('') &&
                        customDays('0') && radios.at(-1).checked && days.required;
                    const articles = () => document.querySelector('[data-quality-analysis] table').innerText;
                    const before = articles();
                    const setDate = (input, value) => {
                        input.value = value;
                        for (const type of ['input', 'change']) input.dispatchEvent(new Event(type, {bubbles: true}));
                    };
                    setDate(from, '2026-01-02');
                    setDate(to, '2026-01-01');
                    apply.click();
                    await frame();
                    const invalid = document.activeElement === to && Boolean(error.getClientRects().length && error.textContent.trim());
                    const rows = () => [...document.querySelectorAll('[data-author-total] [data-matrix-author]:not([hidden])')];
                    const initial = rows().length;
                    const waitRows = async count => {
                        const until = performance.now() + 3000;
                        while (rows().length !== count || document.querySelector('[data-author-total] table[aria-busy=true]')) {
                            if (performance.now() > until) throw new Error('Expected ' + count + ' contributor rows, got ' + rows().length);
                            await frame();
                        }
                    };
                    setDate(to, from.value);
                    apply.click();
                    const progress = apply.hasAttribute('data-quality-page-loading');
                    await waitRows(1);
                    const row = rows()[0];
                    const totals = [2, 3, 4].map(index => Number(row.cells[index].dataset.sort));
                    const measurements = [3, 4].map(index => row.cells[index].textContent.trim());
                    const sameArticles = before === articles();
                    reset.click();
                    const draftOnly = rows()[0] === row && !from.value && !to.value &&
                        radios[0].checked && !days.value && !days.required &&
                        !document.querySelector('[data-contribution-applied]');
                    apply.click();
                    await waitRows(initial);
                    form.scrollIntoView({block: 'center'});
                    await frame();
                    return {collapsed, labeled, fits, inline, custom, invalid, editor: row.dataset.matrixAuthor, totals, measurements,
                        unchanged: sameArticles && before === articles(), progress, draftOnly};
                })()`);
                assert.deepEqual(period, {collapsed: true, labeled: true, fits: true, inline: true, custom: true, invalid: true,
                    editor: 'Paged Editor 01', totals: [2, 900, 2403],
                    measurements: [`${locale === 'en' ? '0.9' : '0.09'}${interfaceMessages['quality_analysis.contribution_unit'][locale]}`, '3 kB'],
                    unchanged: true, progress: true, draftOnly: true});
                const periodShot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
                fs.writeFileSync(path.join(outputRoot, `${locale}-contribution-period-${width}.png`), Buffer.from(periodShot.data, 'base64'));
                qualityPagingCaches++;
            } catch (error) {
                failures.push({label, error: error.message});
                console.error(label + ': ' + error.message);
            } finally {
                for (const batch of pendingQualityPages || []) batch.send();
                pendingQualityPages = undefined;
            }
        }
        if (surfaces.includes('quality-analysis')) for (const [view, anchor, host] of [
            ['articles', 'analysis-articles-heading', '[data-quality-analysis]'],
            ['authors', 'quality-authors', '[data-author-total]'],
        ]) {
            const label = `zh-hant/article-list/${view}/last-page-jump`;
            try {
                const {promise, resolve} = Promise.withResolvers();
                busyDirectory = {target: view, started: resolve};
                const loaded = wait('Page.loadEventFired', sessionId);
                await Promise.all([call('Page.navigate', {url: `${base}/zh-hant/quality-paging.html?last-jump=${view}#${anchor}`}, sessionId), loaded]);
                await waitForQuality();
                await bounded(promise, 'other directory table preload', 3000);
                assert.equal(await evaluate('window.aranamiPagingReads[0]?.controls?.view'), view,
                    'the table addressed in the URL is warmed first');
                const controls = `const host = document.querySelector(${JSON.stringify(host)});
                    const table = host.querySelector('table');
                    const last = host.querySelector('[data-page-action="last"]');
                    const first = () => table.tBodies[0].rows[0].cells[0].textContent;`;
                await evaluate(`(() => {${controls} last.scrollIntoView({block: 'center'}); last.focus({preventScroll: true});})()`);
                await press('Enter', 13);
                assert.deepEqual(await evaluate(`(() => {
                    ${controls}
                    return [first(), table.getAttribute('aria-busy'), document.activeElement === last, location.hash];
                })()`), ['1', 'true', true, `#${anchor}`]);
                // A disconnected browser fetch leaves the simulated server slot held.
                await new Promise(resolve => setTimeout(resolve, 700));
                busyDirectory.release();
                assert.deepEqual(await evaluate(`(async () => {
                    ${controls}
                    const deadline = performance.now() + 3000;
                    while (first() !== '11' || table.hasAttribute('aria-busy')) {
                        if (performance.now() > deadline) throw Error('Last directory jump did not settle');
                        await new Promise(resolve => requestAnimationFrame(resolve));
                    }
                    const input = last.closest('.ui-table-pager').querySelector('input[type=number]');
                    return [location.hash, document.activeElement === input, window.aranamiPagingReads.filter(read =>
                        read.controls?.view === ${JSON.stringify(view)} && read.priority === 'auto')
                        .map(read => [read.controls.page, read.status, read.cache])];
                })()`), [`#${anchor}`, true, [[2, 200, 'default'], [2, 200, 'no-store']]]);
            } catch (error) {
                failures.push({label, error: error.message});
                console.error(label + ': ' + error.message);
            } finally {
                busyDirectory?.release?.();
                busyDirectory = undefined;
            }
        }
        if (surfaces.includes('quality-analysis')) for (const locale of locales) {
            const label = `${locale}/article-list/deferred-resources`;
            try {
                await call('Emulation.setDeviceMetricsOverride', {width: 1440, height: 936, deviceScaleFactor: 1, mobile: false}, sessionId);
                pendingQualityCatalogs = [];
                qualityResourceRequests.length = 0;
                const loaded = wait('Page.loadEventFired', sessionId);
                await Promise.all([call('Page.navigate', {url: `${base}/${locale}/quality-analysis.html`}, sessionId), loaded]);
                await bounded(new Promise(resolve => {
                    const check = () => pendingQualityCatalogs?.length ? resolve() : setTimeout(check, 10);
                    check();
                }), 'deferred quality catalog request');
                const initial = await evaluate(`(() => {
                    const form = document.querySelector('[data-quality-matrix]');
                    const host = document.querySelector('[data-quality-analysis]');
                    return {rows: host.querySelectorAll('[data-analysis-row]:not([hidden])').length,
                        catalogInline: form.hasAttribute('data-metadata'),
                        searchDisabled: form.querySelector('[data-matrix-apply]').disabled,
                        filtersEnabled: [...form.querySelectorAll('input')].every(input => !input.disabled),
                        overview: document.querySelector('[data-matrix-total]').textContent,
                        authorDialogs: [...document.querySelectorAll('[data-quality-detail]')].some(link => document.getElementById(link.dataset.qualityDetail)),
                        pies: document.querySelectorAll('[data-analysis-pie]').length,
                        quartiles: [...document.querySelectorAll('.analysis-mini-violin')].map(svg => svg.getAttribute('aria-label')),
                        loading: form.dataset.qualityLoadState};
                })()`);
                assert.equal(initial.rows, 10, 'initial page must show its prepared first article page before catalog arrival');
                assert.equal(initial.pies, 2, 'initial overview must not wait for the catalog');
                assert.ok(initial.searchDisabled && initial.filtersEnabled && !initial.catalogInline && !initial.authorDialogs);
                assert.equal(initial.loading, 'loading');
                await checkQualityDistributions('before catalog', renderVue ? 'browser' : 'prepared');
                await checkQualityTableLayout(locale);
                assert.equal(qualityResourceRequests.filter(name => name.endsWith('.html')).length, 0, 'closed author details must not be requested at startup');
                const shot = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false}, sessionId);
                fs.writeFileSync(path.join(outputRoot, `${locale}-quality-analysis-before-catalog.png`), Buffer.from(shot.data, 'base64'));
                const earlyDetail = await evaluate(`(() => {
                    const link = [...document.querySelectorAll('[data-significant-detail]')].find(link => !link.closest('tr').hidden);
                    link.click(); return link.dataset.qualityDetail;
                })()`);
                await evaluate(`new Promise(resolve => {
                    const check = () => document.getElementById(${JSON.stringify(earlyDetail)})?.open ? resolve() : setTimeout(check, 10);
                    check();
                })`);
                const earlyRows = await evaluate(`(() => {
                    const form = document.querySelector('[data-quality-matrix]');
                    const selected = new Set(JSON.parse(form.dataset.selectedPageIds).map(String));
                    const dialog = document.getElementById(${JSON.stringify(earlyDetail)});
                    // High-weight grades can fill the first page. Inspect the full 33-row profile.
                    const size = dialog.querySelector('[data-quality-unfiltered] .ui-table-pager select');
                    size.value = '50';
                    size.dispatchEvent(new Event('change'));
                    const rows = [...dialog.querySelectorAll('[data-matrix-page]:not([hidden])')];
                    const scores = rows.map(row => row.querySelector('[data-weighted-contribution]').dataset.sort)
                        .map(value => value === '' ? -Infinity : Number(value));
                    return {fullProject: Boolean(dialog.querySelector('[data-quality-unfiltered]')),
                        weighted: dialog.querySelector('th[data-first-sort]')?.hidden &&
                            dialog.querySelector('th[data-first-sort]')?.getAttribute('aria-sort') === 'descending' &&
                            scores.every((score, index) => !index || score <= scores[index - 1]),
                        outsideSelection: rows.some(row => !selected.has(row.dataset.matrixPage))};
                })()`);
                assert.deepEqual(earlyRows, {fullProject: true, weighted: true, outsideSelection: true}, 'contributor profiles rank the whole project by weighted contribution before the catalog arrives');
                await checkAuthorArticleColumnHelp(earlyDetail, locale, 'zhwiki', 1440);
                await checkQualityOrdinals();
                await press('Escape', 27);
                const pendingSelection = await evaluate(`(() => {
                    const form = document.querySelector('[data-quality-matrix]');
                    const parent = form.querySelector('[data-matrix-grade]');
                    parent.checked = false; parent.dispatchEvent(new Event('change'));
                    const linked = [...form.querySelectorAll('[data-matrix-cell]')].filter(input => input.dataset.grade === parent.dataset.matrixGrade).every(input => !input.checked);
                    const all = form.querySelector('[data-matrix-all]');
                    all.checked = true; all.dispatchEvent(new Event('change'));
                    return {linked, selected: [...form.querySelectorAll('[data-matrix-cell]')].map(input => input.checked), enabled: [...form.querySelectorAll('input')].every(input => !input.disabled)};
                })()`);
                assert.ok(pendingSelection.linked && pendingSelection.enabled && pendingSelection.selected.every(Boolean), 'native matrix controls must respond while the catalog request is pending');
                const queued = pendingQualityCatalogs;
                pendingQualityCatalogs = undefined;
                for (const send of queued) send();
                await waitForQuality();
                const appliedSelection = await evaluate(`(async () => {
                    const form = document.querySelector('[data-quality-matrix]');
                    const total = document.querySelector('[data-matrix-total]');
                    const beforeApply = total.textContent;
                    form.querySelector('[data-matrix-apply]').click();
                    while (form.dataset.qualityChartsLoading) await new Promise(resolve => setTimeout(resolve, 10));
                    return {selected: [...form.querySelectorAll('[data-matrix-cell]')].map(input => input.checked), beforeApply, actual: total.textContent, expected: form.qualityMetadata.cells.reduce((sum, cell) => sum + cell.pages, 0).toLocaleString(document.documentElement.lang)};
                })()`);
                assert.deepEqual(appliedSelection.selected, pendingSelection.selected, 'catalog readiness must preserve the latest selection');
                assert.equal(appliedSelection.beforeApply, initial.overview, 'catalog readiness preserves the applied figures');
                assert.equal(appliedSelection.actual, appliedSelection.expected, 'confirmation applies the pending selection to totals');
                await checkQualityDistributions('after catalog');
                assert.equal(qualityResourceRequests.filter(name => name.endsWith('.json')).length, 1, 'catalog consumers must share one request');
                qualityDeferredLoads++;

                const fresh = wait('Page.loadEventFired', sessionId);
                qualityResourceRequests.length = 0;
                await Promise.all([call('Page.navigate', {url: `${base}/${locale}/quality-analysis.html`}, sessionId), fresh]);
                await waitForQuality();
                qualityDetailFailures = 1;
                const detail = await evaluate(`(() => {
                    const link = [...document.querySelectorAll('[data-quality-detail]')].find(link => !link.closest('tr').hidden);
                    link.focus();
                    window.qualityTestOpener = link;
                    return {id: link.dataset.qualityDetail, href: link.href};
                })()`);
                await press('Enter', 13);
                await evaluate(`new Promise(resolve => {
                    const check = () => window.qualityTestOpener.qualityDetailStatus?.textContent && !window.qualityTestOpener.hasAttribute('aria-busy') ? resolve() : setTimeout(check, 10);
                    check();
                })`);
                assert.equal(await evaluate(`Boolean(document.getElementById(${JSON.stringify(detail.id)}))`), false, 'failed detail requests must not create an empty dialog');
                assert.equal(await evaluate('window.qualityTestOpener.href'), detail.href, 'failed detail requests must preserve native navigation');
                assert.equal(await evaluate("!window.qualityTestOpener.qualityDetailStatus.querySelector('.quality-detail-loading') && window.qualityTestOpener.qualityDetailStatus.textContent.trim() === window.qualityTestOpener.dataset.loadFailed"), true, 'a failed detail request must replace its spinner with the localized error');
                await call('Emulation.setDeviceMetricsOverride', {width: 320, height: 936, deviceScaleFactor: 1, mobile: false}, sessionId);
                pendingQualityDetails = [];
                const linkText = await evaluate('window.qualityTestOpener.textContent');
                await press('Enter', 13);
                await bounded(new Promise(resolve => {
                    const check = () => pendingQualityDetails?.length ? resolve() : setTimeout(check, 10);
                    check();
                }), 'pending author detail spinner');
                const spinner = await evaluate(`(() => {
                    const link = window.qualityTestOpener, status = link.qualityDetailStatus, icon = status.querySelector('.quality-detail-loading');
                    link.scrollIntoView({block:'center', inline:'center'});
                    const box = icon.getBoundingClientRect(), cell = link.closest('td').getBoundingClientRect();
                    return {busy:link.getAttribute('aria-busy'), linkText:link.textContent,
                        accessible:status.getAttribute('role') === 'status' && icon.getAttribute('aria-hidden') === 'true' && status.querySelector('.visually-hidden')?.textContent === link.dataset.loading,
                        drawn:box.width > 0 && box.height > 0 && getComputedStyle(icon).animationName !== 'none',
                        inline:box.left >= cell.left && box.right <= cell.right,
                        fits:document.documentElement.scrollWidth <= innerWidth + 1};
                })()`);
                assert.deepEqual(spinner, {busy:'true', linkText, accessible:true, drawn:true, inline:true, fits:true}, 'pending author details need an inline spinner and accessible status without changing the count link');
                await call('Emulation.setEmulatedMedia', {features:[{name:'prefers-reduced-motion', value:'reduce'}]}, sessionId);
                assert.equal(await evaluate("getComputedStyle(document.querySelector('.quality-detail-loading')).animationName"), 'none', 'detail spinner must respect reduced motion');
                await call('Emulation.setEmulatedMedia', {features:[]}, sessionId);
                const spinnerShot = await call('Page.captureScreenshot', {format:'png', captureBeyondViewport:false}, sessionId);
                fs.writeFileSync(path.join(outputRoot, `${locale}-quality-author-loading-320.png`), Buffer.from(spinnerShot.data, 'base64'));
                const queuedDetails = pendingQualityDetails; pendingQualityDetails = undefined;
                for (const send of queuedDetails) send();
                await evaluate(`new Promise(resolve => {
                    const check = () => document.getElementById(${JSON.stringify(detail.id)})?.open ? resolve() : setTimeout(check, 10);
                    check();
                })`);
                const opened = await evaluate(`(() => {
                    const dialog = document.getElementById(${JSON.stringify(detail.id)});
                    const ids = [...document.querySelectorAll('[id]')].map(element => element.id);
                    return {focused: dialog.contains(document.activeElement),
                        enhanced: Boolean(dialog.querySelector('[data-table-enhanced]')),
                        rows: dialog.querySelectorAll('tbody tr:not([hidden])').length,
                        unique: new Set(ids).size === ids.length,
                        fits: dialog.getBoundingClientRect().width <= innerWidth};
                })()`);
                assert.ok(opened.focused && opened.enhanced && opened.rows > 0 && opened.unique && opened.fits, 'lazy details must keep native modal focus, visible rows and unique IDs');
                await checkAuthorArticleColumnHelp(detail.id, locale, 'zhwiki', 320);
                assert.equal(await evaluate("!window.qualityTestOpener.hasAttribute('aria-busy') && !window.qualityTestOpener.qualityDetailStatus.textContent && !window.qualityTestOpener.qualityDetailStatus.querySelector('.quality-detail-loading')"), true, 'successful detail loading must remove the busy indicator and status');
                await checkQualityOrdinals();
                await checkQualityAuthorPagers(locale);
                await checkQualityTableLayout(locale);
                await checkQualityText('lazy author detail');
                const detailShot = await call('Page.captureScreenshot', {format:'png',captureBeyondViewport:false},sessionId);
                fs.writeFileSync(path.join(outputRoot, `${locale}-quality-author-lazy-detail.png`), Buffer.from(detailShot.data,'base64'));
                await call('Emulation.setDeviceMetricsOverride', {width:1440, height:936, deviceScaleFactor:1, mobile:false}, sessionId);
                await checkQualityTableLayout(locale);
                const wideDetailShot = await call('Page.captureScreenshot', {format:'png',captureBeyondViewport:false},sessionId);
                fs.writeFileSync(path.join(outputRoot, `${locale}-quality-author-lazy-detail-1440.png`), Buffer.from(wideDetailShot.data,'base64'));
                assert.equal(qualityResourceRequests.filter(name => name.endsWith('.html')).length, 2, 'failed details must retry once on demand');
                await press('Escape', 27);
                await evaluate('new Promise(resolve => requestAnimationFrame(resolve))');
                assert.equal(await evaluate('document.activeElement === window.qualityTestOpener'), true, 'Escape must restore lazy detail opener focus');
                await press('Enter', 13);
                await evaluate(`new Promise(resolve => {
                    const check = () => document.getElementById(${JSON.stringify(detail.id)})?.open ? resolve() : setTimeout(check, 10);
                    check();
                })`);
                assert.equal(qualityResourceRequests.filter(name => name.endsWith('.html')).length, 2, 'reopening a loaded detail must reuse its dialog');
                await press('Escape', 27);
                qualityLazyDetails++;

                qualityCatalogFailures = 1;
                const reloaded = wait('Page.loadEventFired', sessionId);
                await Promise.all([call('Page.navigate', {url: `${base}/${locale}/quality-analysis.html`}, sessionId), reloaded]);
                await waitForQuality('error');
                const failed = await evaluate(`(() => {
                    const form = document.querySelector('[data-quality-matrix]');
                    return {rows: document.querySelectorAll('[data-quality-analysis] [data-analysis-row]:not([hidden])').length,
                        retry: !form.querySelector('[data-quality-retry]').hidden,
                        message: Boolean(form.querySelector('[data-quality-load-status]').textContent),
                        searchDisabled: form.querySelector('[data-matrix-apply]').disabled};
                })()`);
                assert.deepEqual(failed, {rows: 10, retry: true, message: true, searchDisabled: true}, 'failed catalog reads must preserve native evidence and offer retry');
                await evaluate("document.querySelector('[data-quality-retry]').click()");
                await waitForQuality();
                assert.equal(await evaluate("document.querySelector('[data-quality-analysis]').analysisRows.length"), 48, 'catalog retry must restore the complete saved selection');
                qualityResourceRetries++;
                qualityDetailScriptsUnavailable = true;
                const fallbackLoaded = wait('Page.loadEventFired', sessionId);
                await Promise.all([call('Page.navigate', {url: detail.href}, sessionId), fallbackLoaded]);
                const fallback = await evaluate(`(() => {
                    const dialog = document.getElementById(${JSON.stringify(detail.id)});
                    const back = document.querySelector('main > p > a');
                    return {visible: dialog.open && dialog.getBoundingClientRect().height > 0,
                        rows: dialog.querySelectorAll('tbody tr').length,
                        back: Boolean(back && back.getBoundingClientRect().height > 0),
                        returnUrl: back?.href};
                })()`);
                assert.ok(fallback.visible && fallback.rows > 0 && fallback.back, 'standalone details must remain readable when JavaScript cannot load');
                await checkQualityTableLayout(locale);
                await checkQualityText('standalone author detail');
                assert.equal(new URL(fallback.returnUrl).pathname, '/article-list/');
                qualityDetailFallbacks++;
            } catch (error) {
                failures.push({label, error: error.message});
                console.error(`${label}: ${error.message}`);
            } finally {
                const queued = [...pendingQualityCatalogs || [], ...pendingQualityDetails || []];
                pendingQualityCatalogs = undefined;
                pendingQualityDetails = undefined;
                for (const send of queued) send();
                qualityCatalogFailures = qualityDetailFailures = 0;
                qualityDetailScriptsUnavailable = false;
            }
        }
        let withoutJavaScript = 0;
        let reportHistoryRaces = 0;
        let reportHistoryFallbacks = 0;
        let checksHistoryPaging = 0;
        if (surfaces.includes('article-badges')) {
            const label = 'zh-hant/badges/page-jumps';
            const settings = 'document.querySelector("[data-column-settings=badges]")';
            const waitForState = expression => bounded(evaluate(`new Promise(resolve => {
                const check = () => (${expression}) ? resolve() : setTimeout(check, 10);
                check();
            })`), label);
            try {
                const loaded = wait('Page.loadEventFired', sessionId);
                await Promise.all([call('Page.navigate', {url: base + '/badges/?lang=zh-hant'}, sessionId), loaded]);
                await waitForApp();
                await waitForState(`performance.getEntriesByType('resource').some(entry =>
                    entry.initiatorType === 'fetch' && new URL(entry.name).searchParams.get('size') === '100')`);
                await evaluate(`${settings}.querySelector('[data-column-adjust]').click();
                    ${settings}.querySelector('button[data-column-add="2"]').focus()`);
                await press(' ', 32);
                await press('Escape', 27);
                await evaluate(`(() => {
                    window.badgeDocument = document;
                    window.badgeFilters = document.querySelector('.badge-filters');
                    badgeFilters.querySelector('[name=edition][value=en]').click();
                    const field = document.querySelector('.ui-table-pager input[type=number]');
                    field.value = '2';
                    field.focus();
                })()`);
                await press('Enter', 13);
                await waitForState(`location.search.includes('page=2') && document.querySelectorAll('.article-badges-table tbody tr').length === 3`);
                await checkPagedColumns('.article-badges-table', [0, 1, 3, 4, 2]);
                await checkDataTableLayout('.article-badges-table');
                assert.ok(await evaluate(`window.badgeDocument === document && badgeFilters.isConnected &&
                    document.querySelector('.article-badges-table tbody th.row-number').textContent === '11' &&
                    !badgeFilters.querySelector('[name=edition][value=en]').checked &&
                    !performance.getEntriesByType('resource').some(entry => new URL(entry.name).searchParams.get('page') === '2')`),
                    'Keep the unchecked language and use the prefetched page');
                await evaluate(`document.querySelector('.ui-table-pager [data-native-action=first]').click()`);
                await waitForState(`document.querySelectorAll('.article-badges-table tbody tr').length === 10`);
                await evaluate(`const size = document.querySelector('.ui-table-pager select'); size.value = '20'; size.dispatchEvent(new Event('change'))`);
                await waitForState(`document.querySelectorAll('.article-badges-table tbody tr').length === 13 && location.search.includes('size=20')`);
                await evaluate('history.back()');
                await waitForState(`document.querySelectorAll('.article-badges-table tbody tr').length === 10`);
                await evaluate('history.back()');
                await waitForState(`document.querySelectorAll('.article-badges-table tbody tr').length === 3`);
                await evaluate('history.forward()');
                await waitForState(`document.querySelectorAll('.article-badges-table tbody tr').length === 10`);
                assert.ok(await evaluate('window.badgeDocument === document && badgeFilters.isConnected'));
                await evaluate(`(() => {
                    const fetchPage = window.fetch;
                    window.fetch = (url, options) => {
                        if (new URL(url, location.href).searchParams.getAll('badge').join(',') !== 'none') return fetchPage(url, options);
                        return new Promise((resolve, reject) => {
                            window.releaseBadgeFilter = () => {
                                window.fetch = fetchPage;
                                fetchPage(url, options).then(resolve, reject);
                            };
                        });
                    };
                    const form = badgeFilters.closest('form');
                    for (const button of badgeFilters.querySelectorAll('button[value=clear]')) button.click();
                    form.requestSubmit();
                })()`);
                await waitForState(`window.releaseBadgeFilter && document.querySelector('[data-paged-search-progress]').checkVisibility()`);
                assert.ok(await evaluate(`window.badgeDocument === document && !location.search.includes('badge=none') &&
                    document.querySelectorAll('.article-badges-table tbody tr').length === 10`), 'Keep the current table during a search');
                await evaluate('window.releaseBadgeFilter()');
                await waitForState(`location.search.includes('badge=none') && document.querySelector('[data-paged-empty]').checkVisibility()`);
                assert.ok(await evaluate(`location.search.includes('edition=none') && location.search.includes('zh_status=none') &&
                    !badgeFilters.querySelector('input[type=checkbox]:checked')`), 'Apply all three cleared groups');
                await evaluate('history.back()');
                await waitForState(`!location.search.includes('badge=none') && document.querySelectorAll('.article-badges-table tbody tr').length === 10`);
                assert.ok(await evaluate(`window.badgeDocument === document && badgeFilters.isConnected &&
                    !badgeFilters.querySelector('input[type=checkbox]:not(:checked)')`), 'Restore all three checked groups');
                await checkPagedColumns('.article-badges-table', [0, 1, 3, 4, 2]);
                await evaluate(`${settings}.querySelector('[data-column-reset]').click()`);
                await checkPagedColumns('.article-badges-table', [0, 1, 3, 4]);
            } catch (error) {
                failures.push({label, error: error.message});
                console.error(label + ': ' + error.message);
            }
        }
        if (surfaces.includes('checks')) {
            const label = 'zh-hant/checks/history-paging';
            const section = '[data-consistency-history]';
            const readEnhancementRequests = `(${enhancementRequests.toString()})()`;
            const waitForSection = expression => bounded(evaluate(`new Promise(resolve => {
                const check = () => (${expression}) ? resolve() : setTimeout(check, 10);
                check();
            })`), label);
            try {
                checksHistoryRequests.length = 0;
                const loaded = wait('Page.loadEventFired', sessionId);
                await Promise.all([call('Page.navigate', {url: `${base}/checks/?page=1&lang=zh-hant#consistency_history`}, sessionId), loaded]);
                await waitForApp();
                await waitForSection(`document.querySelector('${section}[data-history-enhanced]')`);
                await waitForSection(`performance.getEntriesByType('resource').some(entry => entry.initiatorType === 'fetch' &&
                    new URL(entry.name).pathname === '/checks/' && new URL(entry.name).searchParams.get('page') === '2')`);
                assert.deepEqual(checksHistoryRequests, [{fixture: 'checks-history-page2', status: 200}]);
                const batch = `${section} [data-consistency-open-page]`;
                await waitForSection(`document.querySelector('${section} .ui-table__header [data-column-adjust]')`);
                assert.equal(await evaluate(`document.querySelector('${batch}').textContent`), interfaceMessages['consistency.repair.open_page']['zh-hant']);
                assert.ok(await evaluate(`(() => {
                    const button = document.querySelector('${batch}');
                    return !button.closest('form') && Boolean(button.closest('.ui-table__header')?.querySelector('[data-column-adjust]'));
                })()`), 'The page repair action belongs beside Adjust columns');
                await evaluate(`document.querySelector('${batch}').click()`);
                assert.ok(await evaluate(`Boolean(document.querySelector('${batch} + [role=status] a[href="/aranami-helper.user.js"]'))`));
                const script = fs.readFileSync(path.join(assetRoot, 'aranami-helper.user.js'), 'utf8');
                await evaluate(`(() => {
                    const storage = new Map();
                    window.pageRepairTabs = [];
                    const start = new Function('location', 'GM', 'GM_openInTab', ${JSON.stringify(script)});
                    start({href: 'https://aranami.toolforge.org/checks/'}, {
                        listValues: async () => [],
                        setValue: async (key, value) => storage.set(key, value),
                    }, (url, options) => {
                        const ticket = new URL(url).hash.split('=')[1];
                        const packet = storage.get('repair:' + ticket);
                        pageRepairTabs.push({title: packet.action.title, active: options.active});
                        return {};
                    });
                    document.querySelector('${batch}').focus();
                })()`);
                await press('Enter', 13);
                await waitForSection(`window.pageRepairTabs.length === 2 && !document.querySelector('${batch}').disabled`);
                assert.deepEqual(await evaluate(`pageRepairTabs.sort((left, right) => left.title.localeCompare(right.title))`), [
                    {title: 'Talk:Game 01', active: false}, {title: 'Talk:Game 02', active: false},
                ]);
                await evaluate(`(() => {
                    window.consistencyHistoryMarker = true;
                    const next = document.querySelector('${section} a[rel="next"]');
                    next.focus();
                    next.click();
                    next.click();
                })()`);
                await waitForSection(`document.querySelector('${section}[data-page="2"]:not([aria-busy])')`);
                await checkDataTableLayout(`${section} .consistency-table`);
                assert.deepEqual(checksHistoryRequests, [{fixture: 'checks-history-page2', status: 200}], 'only one fragment serves both activations');
                assert.deepEqual(await evaluate(`(() => ({inPlace: window.consistencyHistoryMarker, hash: location.hash, ordinal: document.querySelector('${section} .consistency-ordinal').textContent}))()`), {inPlace: true, hash: '#consistency_history', ordinal: '11'});
                assert.equal(await evaluate(`document.activeElement.matches('${section}')`), true, 'focus moves to the section when Next is unavailable');
                assert.equal(await evaluate(`document.querySelector('${batch}')`), null);
                const finding = await evaluate(`(() => {
                    window.checkLinks = [];
                    Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {writeText: async value => checkLinks.push(value)}});
                    const heading = document.querySelector('#consistency_history');
                    heading.querySelector('a.heading-copy').click();
                    const trigger = document.querySelector('${section} a[data-consistency-detail]');
                    trigger.click();
                    return {hash: trigger.hash, title: heading.getAttribute('aria-label')};
                })()`);
                await clickHeadingControl('dialog.consistency-detail[open] h3 > a.heading-copy');
                await waitForSection(`location.hash === '${finding.hash}' && document.querySelector('.language-switcher a[lang]').hash === location.hash`);
                const alias = await evaluate(`document.querySelector('dialog.consistency-detail[open] h3 bdi').textContent`);
                assert.deepEqual(await evaluate('checkLinks'), [
                    `[[toolforge:aranami/checks/?page=2#consistency_history|${finding.title}]]`,
                    `[[toolforge:aranami/checks/?page=2${finding.hash}|${alias}]]`,
                ], 'check links keep the current page and omit the interface language');
                await press('Escape', 27);
                await waitForSection(`document.activeElement.matches('a[data-consistency-detail]') &&
                    location.hash === '#' + document.activeElement.closest('tr').id`);
                await evaluate(`document.querySelector('${section} a[rel="prev"]').click()`);
                await waitForSection(`document.querySelector('${section}[data-page="1"]:not([aria-busy])')`);
                assert.equal(checksHistoryRequests.length, 1, 'previous reuses the fresh initial page');
                await evaluate(`(() => {
                    const form = document.querySelector('[data-consistency-filters]');
                    for (const checkbox of form.querySelectorAll('input[type=checkbox]')) checkbox.checked = checkbox.value === 'dyk';
                    form.requestSubmit();
                })()`);
                await waitForSection(`document.querySelector('${section}:not([aria-busy])') && new URL(location.href).searchParams.getAll('issue').includes('dyk')`);
                assert.deepEqual(await evaluate(`(() => ({inPlace: window.consistencyHistoryMarker, rows: document.querySelectorAll('${section} .consistency-table tbody tr').length, selected: document.querySelector('[data-consistency-filters] input[type=checkbox]:checked').value, hash: location.hash}))()`), {inPlace: true, rows: 1, selected: 'dyk', hash: '#consistency_history'});

                const filtered = wait('Page.loadEventFired', sessionId);
                await Promise.all([call('Page.navigate', {url: `${base}/checks/?issue=dyk&lang=zh-hant`}, sessionId), filtered]);
                await waitForApp();
                await waitForSection(`document.body.dataset.tablePagersReady === 'true' &&
                    document.querySelector('${section}[data-history-enhanced] .ui-table-pager[data-pager-rows]') &&
                    ${JSON.stringify(pagerAssets)}.every(asset => ${readEnhancementRequests}.includes(asset))`);
                assert.deepEqual(await evaluate(readEnhancementRequests), pagerAssets,
                    'a filtered page with no snippets loads its pager without highlighting');
                await evaluate(`(() => {
                    const form = document.querySelector('[data-consistency-filters]');
                    for (const checkbox of form.querySelectorAll('input[type=checkbox]')) checkbox.checked = true;
                    form.requestSubmit();
                })()`);
                await waitForSection(`document.querySelector('${section} pre[data-wikitext] .wikitext-label') &&
                    ${readEnhancementRequests}.includes('/wikitext.js')`);
                assert.deepEqual(await evaluate(readEnhancementRequests), [...pagerAssets, '/wikitext.js'],
                    'replacing the history with saved snippets loads their highlighter once');
                const detailLoaded = wait('Page.loadEventFired', sessionId);
                await Promise.all([call('Page.navigate', {url: `${base}/checks/?page=2&lang=zh-hant${finding.hash}`}, sessionId), detailLoaded]);
                await waitForApp();
                await waitForSection(`document.querySelector('${finding.hash}:modal h3 a.heading-copy')`);
                assert.ok(await evaluate(`document.querySelectorAll('.page-toc a[href="#consistency_history"][aria-current="location"]').length === 2 &&
                    [...document.querySelectorAll('.language-switcher a[lang]')].every(link => link.hash === location.hash)`),
                    'direct links identify the containing section and preserve the finding across languages');
                await press('Escape', 27);
                await waitForSection(`document.activeElement.matches('a[data-consistency-detail][href="${finding.hash}"]')`);
                checksHistoryPaging++;
            } catch (error) {
                failures.push({label, error: error.message});
                console.error(`${label}: ${error.message}`);
            }
        }
        if (surfaces.includes('about') && surfaces.includes('monitor')) {
            const label = 'zh-hans/monitor/navigation';
            try {
                const about = `${base}/about/?lang=zh-hans`;
                const loaded = wait('Page.loadEventFired', sessionId);
                await Promise.all([call('Page.navigate', {url: about}, sessionId), loaded]);
                await waitForApp();
                const opened = wait('Page.loadEventFired', sessionId);
                await evaluate("document.querySelector('footer a[href=\"/monitor/\"]').click()");
                await opened;
                await waitForApp();
                assert.equal(await evaluate("location.pathname"), '/monitor/');
                assert.ok(await evaluate("Boolean(document.getElementById('server-status-heading'))"));

                const redirected = (async () => {
                    while (true) {
                        const {frame} = await wait('Page.frameNavigated', sessionId);
                        if (new URL(frame.url).pathname === '/monitor/') return frame;
                    }
                })();
                await call('Page.navigate', {url: `${about}#server-status-heading`}, sessionId);
                const {url, urlFragment} = await redirected;
                assert.equal(url + (urlFragment ?? ''), `${base}/monitor/?lang=zh-hans#server-status-heading`);
            } catch (error) {
                failures.push({label, error: error.message});
                console.error(`${label}: ${error.message}`);
            }
        }
        try {
            const loaded = wait('Page.loadEventFired', sessionId);
            await Promise.all([call('Page.navigate', {url: `${base}/monitor/?lang=en&page=1`}, sessionId), loaded]);
            await waitForApp();
            const fixture = fs.readFileSync(path.join(fixtureRoot, 'en', 'monitor2.html'), 'utf8');
            const race = await evaluate(`(async () => {
                const originalFetch = window.fetch;
                const originalPage = document;
                const outside = document.getElementById('tool-status');
                const requests = [];
                let delayed;
                window.fetch = (url, options) => {
                    const address = new URL(url instanceof Request ? url.url : url, location.href);
                    if (address.pathname !== '/monitor/' || address.searchParams.get('size') !== '20') {
                        return originalFetch(url, options);
                    }
                    requests.push({url: address.href, signal: options.signal});
                    const response = () => new Response(${JSON.stringify(fixture)}, {headers: {'Content-Type': 'text/html'}});
                    if (requests.length === 1) return new Promise(resolve => { delayed = () => resolve(response()); });
                    return Promise.resolve(response());
                };
                const select = page => {
                    history.pushState(null, '', '/monitor/?lang=en&size=20&page=' + page);
                    dispatchEvent(new PopStateEvent('popstate'));
                };
                const settle = async condition => {
                    const deadline = performance.now() + 5000;
                    while (!condition()) {
                        if (performance.now() > deadline) throw new Error('Report history race did not settle');
                        await new Promise(resolve => requestAnimationFrame(resolve));
                    }
                };
                try {
                    select(3);
                    await settle(() => requests.length === 1);
                    select(2);
                    await settle(() => Number(document.querySelector('[data-execution-history]')?.dataset.page) === 2
                        && !document.querySelector('#report-history').hasAttribute('aria-busy'));
                    const current = document.querySelector('[data-execution-history]');
                    delayed();
                    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                    return {requests: requests.map(request => new URL(request.url).searchParams.get('page')),
                        aborted: requests[0].signal.aborted,
                        sameDocument: originalPage === document,
                        sameStatus: outside === document.getElementById('tool-status'),
                        sameSelection: current === document.querySelector('[data-execution-history]'),
                        page: Number(current.dataset.page)};
                } finally { window.fetch = originalFetch; }
            })()`);
            assert.deepEqual(race, {requests: ['3', '2'], aborted: true, sameDocument: true, sameStatus: true, sameSelection: true, page: 2},
                'a delayed execution page must not replace a newer selection');
            reportHistoryRaces++;
        } catch (error) {
            failures.push({label: 'en/monitor/asynchronous-race', error: error.message});
            console.error('en/monitor/asynchronous-race: ' + error.message);
        }
        if (surfaces.includes('monitor')) {
            for (const locale of locales) for (const [id, hasPublications] of [
                ['report-details-pageviews', true],
                ['job-history-' + '0'.repeat(32), false],
            ]) {
                const label = `${locale}/monitor/detail/${hasPublications ? 'report' : 'run'}`;
                try {
                    await call('Emulation.setDeviceMetricsOverride', {width: 320, height: 936, deviceScaleFactor: 1, mobile: false}, sessionId);
                    const loaded = wait('Page.loadEventFired', sessionId);
                    await Promise.all([call('Page.navigate', {url: `${base}/monitor/?lang=${locale}`}, sessionId), loaded]);
                    await waitForApp();
                    const opened = wait('Page.loadEventFired', sessionId);
                    await evaluate(`document.getElementById(${JSON.stringify(id)}).focus()`);
                    await press('Enter', 13);
                    await opened;
                    await waitForApp();
                    const detail = await evaluate(`(() => {
                        const detail = document.querySelector('.report-detail');
                        const stages = [...detail.querySelectorAll('.job-stages li')];
                        const timestamps = stages.map(stage => stage.querySelector('time[datetime]')?.textContent);
                        const publications = detail.querySelector('.publication-table');
                        const logs = new URL(detail.querySelector('a[href^="/logs/"]').href);
                        return {
                            id: detail.id,
                            stages: stages.length,
                            timestamps,
                            publications: Boolean(publications?.tHead?.rows[0]?.cells.length),
                            publicationPager: Boolean(publications?.closest('.ui-table').querySelector('.ui-table-pager')),
                            viewportFits: document.documentElement.scrollWidth <= innerWidth + 1,
                            run: logs.searchParams.get('run_id'),
                            lang: document.documentElement.lang.toLowerCase(),
                        };
                    })()`);
                    assert.equal(detail.id, id);
                    assert.equal(detail.publicationPager, false, 'publication tables fitting one page have direct results');
                    assert.equal(detail.lang, locale);
                    assert.equal(detail.run, '0'.repeat(32));
                    assert.equal(detail.publications, hasPublications);
                    assert.ok(detail.stages >= 2 && detail.viewportFits);
                    assert.ok(detail.timestamps.every(time => /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}$/.test(time)));
                    const returned = wait('Page.loadEventFired', sessionId);
                    await evaluate("document.querySelector('.report-detail a[href^=\"/monitor/\"]').focus()");
                    await press('Enter', 13);
                    await returned;
                    await waitForApp();
                    assert.equal(await evaluate("document.activeElement.id"), id, 'returning to reports restores focus to the detail link');
                } catch (error) {
                    failures.push({label, error: error.message});
                    console.error(label + ': ' + error.message);
                }
            }
        }
        for (const mode of ['http-error', 'malformed']) {
            const label = 'en/monitor/fallback/' + mode;
            try {
                const loaded = wait('Page.loadEventFired', sessionId);
                await Promise.all([call('Page.navigate', {url: `${base}/monitor/?lang=en&page=1`}, sessionId), loaded]);
                await waitForApp();
                await evaluate(`(() => {
                    window.reportHistoryFallbackMarker = true;
                    window.fetch = async () => new Response('<div id="report-history">invalid report history</div>', {
                        status: ${mode === 'http-error' ? 503 : 200}, headers: {'Content-Type': 'text/html'}
                    });
                })()`);
                await evaluate(`(() => {
                    const link = document.querySelector('.history-pagination a[rel="next"]');
                    const uncached = new URL(link.href);
                    uncached.searchParams.set('size', '20');
                    link.href = uncached.href;
                    link.click();
                })()`);
                const native = await evaluate(`(async () => {
                    const pager = document.querySelector('.history-pagination');
                    while (pager.closest('[aria-busy]')) await new Promise(resolve => requestAnimationFrame(resolve));
                    return {sameDocument: window.reportHistoryFallbackMarker, page: new URL(location.href).searchParams.get('page'),
                        feedback: pager.querySelector('.ui-table-pager__range').textContent};
                })()`);
                assert.deepEqual(native, {sameDocument: true, page: '1', feedback: interfaceMessages['reports.page_failed'].en});
                reportHistoryFallbacks++;
            } catch (error) {
                failures.push({label, error: error.message});
                console.error(label + ': ' + error.message);
            }
        }
        await call("Emulation.setScriptExecutionDisabled", { value: true }, sessionId);
        for (const locale of locales) for (const surface of surfaces) for (const width of surface === "newsletter" ? [320, 390, 640, 1440] : [390]) {
            const label = `${locale}/${surface}/${width}/no-javascript`;
            try {
                await call("Emulation.setDeviceMetricsOverride", {width, height: 936, deviceScaleFactor: 1, mobile: false}, sessionId);
                if (surface === 'quality-analysis' && !renderVue) {
                    const staged = wait('Page.loadEventFired', sessionId);
                    await Promise.all([call('Page.navigate', {url: `${base}/${locale}/${surface}.html`}, sessionId), staged]);
                    const fallback = await evaluate(`(() => {
                        const loading = document.querySelector('[data-quality-results-loading]');
                        return {simple: loading.querySelector('a').getBoundingClientRect().height > 0,
                            html: loading.querySelector('noscript a').getBoundingClientRect().height > 0,
                            busy: loading.querySelector('.cdx-progress-bar').getBoundingClientRect().height > 0};
                    })()`);
                    assert.deepEqual(fallback, {simple: true, html: true, busy: false}, 'the staged view must offer readable alternatives when scripting is disabled');
                    const eager = wait('Page.loadEventFired', sessionId);
                    await evaluate("document.querySelector('[data-quality-results-loading] noscript a').click()");
                    await eager;
                } else {
                    const loaded = wait('Page.loadEventFired', sessionId);
                    await Promise.all([
                        call('Page.navigate', { url: `${base}/${locale}/${surface}.html?render=html` }, sessionId),
                        loaded,
                    ]);
                }
                await checkSemantics();
                await checkContents(surface, locale);
                await checkNavigation(surface, locale);
                if (surface === 'article-badges') {
                    await checkBadgeRules(locale, width, false);
                    await checkBadgeEditions(locale, width, false);
                }
                if (historySurfaces.includes(surface)) {
                    if (surface === 'quality-history') await checkQualityHistory(locale, width, false);
                    else await checkEnglishHistory(locale, width, false);
                    await evaluate("document.querySelector('.quality-history-filter summary').click()");
                }
                const available = await evaluate(`(() => ({
                    links: [...document.querySelectorAll('.global-navigation > a')].every(link => link.getBoundingClientRect().height > 0),
                    controls: [...document.querySelectorAll('form input:not([type=hidden]), form select, form button')].filter(control => !control.closest('[hidden], [data-requires-script]')).every(control => (!control.disabled || control.closest('.ui-table-pager__end')) && control.getBoundingClientRect().height > 0),
                    content: Boolean(document.querySelector('main')?.textContent.trim())
                }))()`);
                assert.equal(available.links, true, "navigation hidden without JavaScript");
                assert.equal(available.controls, true, "native controls unavailable without JavaScript");
                assert.equal(available.content, true, "page content depends on JavaScript");
                await checkNativeNavigation();
                if (surface === 'home' || surface === 'discussions') {
                    await checkReviewTimeTreatment(locale, false);
                    if (locale === 'en' && width === 390) await checkReaderTooltips(surface, 'native');
                }
                if (surface === "consistency") {
                    const repairAvailable = await evaluate(`(() => {
                        const button = document.querySelector('.consistency-review-action');
                        const row = button.closest('tr');
                        row.querySelector('[data-consistency-detail]').click();
                        const detail = document.querySelector('dialog:target');
                        const disclosure = detail?.querySelector('.consistency-repair-diff');
                        const code = detail?.querySelector('pre[data-wikitext]');
                        const visible = !disclosure?.open && code?.getBoundingClientRect().height > 0;
                        disclosure?.querySelector('summary').click();
                        return Boolean(visible && disclosure.open && row.querySelector('noscript a[href*="section=0"]')
                            && disclosure.querySelector('.consistency-repair-value').getBoundingClientRect().height > 0);
                    })()`);
                    assert.equal(repairAvailable, true, "the summary, source comparison and manual edit work without JavaScript");
                }
                if (surface === "home") {
                    await checkLanguageMenu(false);
                    await checkHomeIntroduction();
                    assert.equal(await evaluate("document.querySelectorAll('#discussions .article-card').length"), 12);
                }
                if (surface === "about") {
                    await checkAboutCredits(locale);
                }
                if (surface === "monitor") await checkServerSummary(locale);
                if (surface === 'quality-history') {
                    const loaded = wait('Page.loadEventFired', sessionId);
                    await evaluate(`(() => {
                        const form = document.querySelector('form[data-paged-search]');
                        for (const box of form.querySelectorAll('input[type=checkbox]')) {
                            if (['FL', 'GA', 'added', 'removed'].includes(box.value)) box.click();
                        }
                        form.elements.date_from.value = '2026-01-03';
                        form.elements.date_to.value = '2026-08-13';
                        form.requestSubmit();
                    })()`);
                    await loaded;
                    const native = await evaluate(`(() => {
                        const url = new URL(location.href);
                        const form = document.querySelector('form[data-paged-search]');
                        return {route: url.pathname, hash: url.hash, language: url.searchParams.get('lang'),
                            grades: url.searchParams.getAll('grade'), results: url.searchParams.getAll('view'),
                            dates: Array.from(document.querySelectorAll('[data-paged-table=page] tbody time'), time => time.dateTime),
                            expanded: form.closest('details').open,
                            loading: document.querySelector('[data-paged-search-progress]').checkVisibility()};
                    })()`);
                    assert.deepEqual(native, {route: '/quality-history/', hash: '#quality-history-events', language: locale,
                        grades: ['FL', 'GA'], results: ['added', 'removed'], dates: ['2026-08-13', '2026-01-03'], expanded: true, loading: false},
                    'The event search must submit its checked values and dates through a native GET without scripts');

                    const directoryLoaded = wait('Page.loadEventFired', sessionId);
                    await evaluate(`(() => {
                        const form = document.querySelector('.quality-history-article-controls');
                        form.closest('details').open = true;
                        form.elements.title.value = 'Arcade';
                        form.querySelector('[name=workgroup][value=pokemon]').click();
                        form.requestSubmit();
                    })()`);
                    await directoryLoaded;
                    assert.deepEqual(await evaluate(`(() => {
                        const url = new URL(location.href);
                        const section = document.querySelector('[aria-labelledby="quality-history-articles"]');
                        return {target: url.hash, title: url.searchParams.get('title'), groups: url.searchParams.getAll('workgroup'),
                            eventGrades: url.searchParams.getAll('grade'), eventDate: url.searchParams.get('date_from'),
                            articles: section.querySelectorAll('tbody tr').length,
                            firstArticle: section.querySelector('tbody th a').textContent.trim().endsWith(' Arcade'),
                            filterOpen: section.querySelector('.quality-history-article-filter').open};
                    })()`), {target: '#quality-history-articles', title: 'Arcade', groups: ['pokemon'],
                        eventGrades: ['FL', 'GA'], eventDate: '2026-01-03', articles: 1, firstArticle: true, filterOpen: true},
                    'The article list GET works without JavaScript and keeps the event filtering');
                }
                if (surface === 'quality-history-enwiki') {
                    const loaded = wait('Page.loadEventFired', sessionId);
                    await evaluate(`(() => {
                        const form = document.querySelector('.quality-history-article-controls');
                        form.elements.title.value = '^Arcade Quest$';
                        form.elements.case_sensitive.checked = true;
                        form.elements.regex.checked = true;
                        form.requestSubmit();
                    })()`);
                    await loaded;
                    assert.deepEqual(await evaluate(`(() => {
                        const url = new URL(location.href);
                        const table = document.querySelector('.quality-history-article-table');
                        return {route: url.pathname, target: url.hash, title: url.searchParams.get('title'),
                            matching: [...table.tBodies[0].rows].map(row => row.cells[1].textContent.trim()),
                            linked: Boolean(table.tBodies[0].rows[0].lastElementChild.querySelector('a'))};
                    })()`), {route: '/quality-history-enwiki/', target: '#quality-history-articles',
                        title: '^Arcade Quest$', matching: ['Arcade Quest'], linked: true},
                    'English title search and the Chinese counterpart link work without JavaScript');
                }
                if (surface === "contentcredits") {
                    const medals = await evaluate(`[...document.querySelectorAll('.attribution-card a[href^="/assets/icons/medal-"]')].map(link => link.textContent)`);
                    assert.deepEqual(medals, Array.from({length: 6}, (_, index) => 'Rank ' + (index + 1) + ' medal'));
                }
                if (surface === "contentcredits" || surface === "maintenancecredits") {
                    const attribution = await evaluate(`(() => ({
                        cards: document.querySelectorAll('.attribution-card').length,
                        thumbnails: document.querySelectorAll('.attribution-thumbnail').length,
                        loaded: [...document.querySelectorAll('.attribution-thumbnail img')].every(img => img.complete && img.naturalWidth > 0),
                        authors: document.querySelectorAll('.attribution-details dt').length,
                    }))()`);
                    const expected = surface === "maintenancecredits" ? 23 : 16;
                    assert.equal(attribution.cards, expected);
                    assert.equal(attribution.thumbnails, expected);
                    assert.equal(attribution.authors, expected * 3);
                    assert.ok(attribution.loaded, 'credit thumbnails must load');
                    if (surface === "maintenancecredits") await checkMaintenanceCorrespondence(false);
                    if ([320, 1440].includes(width)) {
                        for (const id of surface === "maintenancecredits" ? ['attribution-images', 'template-correspondence'] : ['attribution-images']) {
                            await evaluate(`document.getElementById(${JSON.stringify(id)}).scrollIntoView()`);
                            const shot = await send('Page.captureScreenshot', {format: 'png', captureBeyondViewport: false});
                            fs.writeFileSync(path.join(outputRoot, `${locale}-${surface}-${id}-${width}.png`), Buffer.from(shot.data, 'base64'));
                        }
                        await evaluate('window.scrollTo(0, 0)');
                    }
                }
                if (surface === "quarterly") {
                    const metrics = await evaluate(`(() => ({
                        count: document.querySelectorAll('.consistency-metrics dd').length,
                        unknown: document.querySelectorAll('.consistency-metrics .consistency-unknown').length,
                        zero: [...document.querySelectorAll('.consistency-metrics dd')].some(value => value.textContent === '0'),
                    }))()`);
                    assert.equal(metrics.count, 12, 'quarterly suggestions expose every expected metric');
                    assert.equal(metrics.unknown, 1, 'unknown evidence stays explicitly unknown');
                    assert.ok(metrics.zero, 'observed zero must remain a numeric zero');
                }
                if (surface === "quality-analysis") {
                    const native = await evaluate(`(() => {
                        const host = document.querySelector('[data-quality-analysis]');
                        const authorRows = [...document.querySelector('.quality-author-directory').rows];
                        const initialColumns = authorRows.length > 1 && authorRows.every(row => row.cells[4].hidden && row.cells[6].hidden);
                        return {rows: host.querySelectorAll('[data-analysis-row]:not([hidden])').length,
                            searchDisabled: document.querySelector('[data-matrix-apply]').disabled,
                            bplus: Boolean(host.querySelector('[data-grade="Bplus"]')),
                            pies: document.querySelectorAll('[data-analysis-pie]').length,
                            noMethod: !document.getElementById('analysis-method'),
                            columns: document.querySelectorAll('[data-quality-chart="years"] svg [data-chart-year] rect').length,
                            proseGroups: document.querySelectorAll('.analysis-mini-violin').length,
                            pageFits: document.documentElement.scrollWidth <= innerWidth + 1, initialColumns};
                    })()`);
                    assert.equal(native.rows, 10);
                    assert.equal(native.pies, 2);
                    assert.ok(native.noMethod);
                    assert.ok(native.columns > 0, 'annual bars must render without JavaScript');
                    assert.ok(native.proseGroups > 0, 'length distributions must render without JavaScript');
                    assert.ok(native.initialColumns, 'Size and Weighted contribution start hidden without JavaScript');
                    await checkDistributionLayout(locale);
                    assert.ok(native.searchDisabled && native.bplus && native.pageFits);
                }
                if (surface === "quality-analysis") {
                    const fallback = await evaluate(`(() => {
                        const root = document.getElementById('report-history') ?? document;
                        const link = root.querySelector('a[aria-haspopup="dialog"][href^="#"][aria-controls]:not([data-coverage-open], [data-chart-group])');
                        const dialog = document.getElementById(link.getAttribute('aria-controls'));
                        link.click();
                        const visible = getComputedStyle(dialog).display !== 'none' && dialog.getBoundingClientRect().height > 0;
                        const close = dialog.querySelector('noscript a');
                        const closeVisible = close?.getBoundingClientRect().height > 0;
                        close?.click();
                        return visible && closeVisible && getComputedStyle(dialog).display === 'none';
                    })()`);
                    assert.equal(fallback, true, "report details need native fragment access and dismissal without JavaScript");
                }
                if (surface === 'quality-analysis') {
                    const detailLoaded = wait('Page.loadEventFired', sessionId);
                    const detail = await evaluate(`(() => {
                        const link = document.querySelector('[data-quality-detail]');
                        const id = link.dataset.qualityDetail;
                        link.click();
                        return id;
                    })()`);
                    await detailLoaded;
                    const nativeDetail = await evaluate(`(() => {
                        const dialog = document.getElementById(${JSON.stringify(detail)});
                        return {visible: getComputedStyle(dialog).display !== 'none' && dialog.getBoundingClientRect().height > 0,
                            rows: dialog.querySelectorAll('tbody tr').length,
                            locale: document.documentElement.lang,
                            returnUrl: dialog.querySelector('noscript a').href};
                    })()`);
                    assert.ok(nativeDetail.visible && nativeDetail.rows > 0, 'author evidence must remain readable through native detail navigation');
                    assert.equal(nativeDetail.locale.toLowerCase(), locale);
                    const returnUrl = new URL(nativeDetail.returnUrl);
                    assert.equal(returnUrl.pathname, '/article-list/');
                    assert.equal(returnUrl.searchParams.get('lang'), locale);
                    const returned = wait('Page.loadEventFired', sessionId);
                    await evaluate(`document.getElementById(${JSON.stringify(detail)}).querySelector('noscript a').click()`);
                    await returned;
                    const deadline = Date.now() + 5000;
                    let articlePage = false;
                    while (!articlePage && Date.now() < deadline) {
                        try {
                            articlePage = await evaluate("Boolean(document.querySelector('[data-quality-analysis]'))");
                        } catch (error) {
                            if (!/target navigated|execution context/i.test(error.message)) throw error;
                        }
                        if (!articlePage) await new Promise(resolve => setTimeout(resolve, 30));
                    }
                    assert.ok(articlePage, 'native detail dismissal must return to the article page');
                }
                if (surface === "newsletter") {
                    await checkNewsletterQuery(locale);
                    await checkNewsletterActions(locale);
                    await checkNewsletterControlHeights();
                    await checkNewsletterAccordion(false);
                    assert.equal(await evaluate("[...document.querySelectorAll('.newsletter-controls button[type=submit], .newsletter-date-controls button[type=submit]')].filter(button => button.getBoundingClientRect().height > 0).length"), 2, "issue and date forms need visible submit buttons without JavaScript");
                    if (width === 390) {
                        const selected = await evaluate(`(() => {
                            const input = document.querySelector('#newsletter-issue input[type=radio]:checked');
                            input.focus();
                            return input.value;
                        })()`);
                        await press('ArrowDown', 40);
                        const keyboard = await evaluate(`(() => {
                            const form = document.querySelector('[data-newsletter-issue-form]');
                            const input = form.querySelector('input[type=radio]:checked');
                            return {value: new FormData(form).get('issue'), focused: document.activeElement === input,
                                action: new URL(form.action).pathname, method: form.method};
                        })()`);
                        assert.ok(keyboard.focused && keyboard.value !== selected, 'native radio keyboard navigation selects another issue');
                        assert.equal(keyboard.action, '/newsletter/');
                        assert.equal(keyboard.method, 'get');
                    }
                    if ([320, 640, 1440].includes(width)) await checkNewsletterKeyboardActions(false);
                    assert.equal(await evaluate(`(() => {
                        return [...document.querySelectorAll('.newsletter-copy-controls')].every(controls => {
                            const links = [...controls.querySelectorAll('a')];
                            const [view, edit] = links.map(link => new URL(link.href));
                            return links.length === 2 && links.every(link => link.getBoundingClientRect().height > 0 && !link.hasAttribute('data-newsletter-copy') && new URL(link.href).origin === 'https://zh.wikipedia.org') && !view.search && edit.searchParams.get('action') === 'edit' && edit.searchParams.get('summary').startsWith('[[toolforge:aranami/newsletter/|');
                        });
                    })()`), true, "View and Edit must remain visible native links without JavaScript");
                }
                if (surface === 'enwiki-articles') await checkEnglishDirectory(locale, width, false);
                withoutJavaScript++;
            } catch (error) {
                failures.push({ label, error: error.message });
                console.error(`${label}: ${error.message}`);
            }
        }
        const result = { browser: browserVersion, inputCapabilities, stableInitializations, checked, qualityDeferredLoads, qualityResourceRetries, qualityLazyDetails, qualityDetailFallbacks, qualityPagingCaches, pagerGeometry, checksHistoryPaging, reportHistoryRaces, reportHistoryFallbacks, withoutJavaScript, widths, locales, surfaces, failures };
        fs.writeFileSync(path.join(outputRoot, "results.json"), JSON.stringify(result, null, 2));
        console.log(JSON.stringify(result, null, 2));
        assert.equal(failures.length, 0, "responsive interface checks failed");
    } finally {
        socket?.close();
        browser.kill("SIGTERM");
        if (browser.exitCode === null) {
            try { await bounded(once(browser, "exit"), "Chromium shutdown", 5000); }
            catch {
                browser.kill("SIGKILL");
                if (browser.exitCode === null) await bounded(once(browser, "exit"), "Chromium forced shutdown", 5000);
            }
        }
        server.closeAllConnections();
        server.close();
        await fs.promises.rm(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
    }
}
main().catch(error => { console.error(error); process.exitCode = 1; });

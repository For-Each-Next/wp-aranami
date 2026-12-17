/** Cover static delivery and the private-backend boundary of the published job. */

const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { once } = require("node:events");
const {
    mkdirSync, mkdtempSync, renameSync, rmSync, symlinkSync, unlinkSync,
    writeFileSync,
} = require("node:fs");
const { createServer, get } = require("node:http");
const { tmpdir } = require("node:os");
const { join } = require("node:path");
const { test } = require("node:test");
const { gzipSync } = require("node:zlib");
const { pages, native_pages: nativePages, attributions } = require("../../src/webservice/page_routes.json");

async function listen(server, context) {
    await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
    context.after(() => {
        server.closeAllConnections();
        server.close();
    });
    return server.address().port;
}

function navigate(url, headers = {}) {
    return new Promise((resolve, reject) => {
        get(url, { headers: { ...headers, "Sec-Fetch-Mode": "navigate" } }, (response) => {
            const chunks = [];
            response.on("data", chunk => chunks.push(chunk));
            response.on("end", () => resolve({
                statusCode: response.statusCode,
                headers: response.headers,
                text: Buffer.concat(chunks).toString(),
            }));
            response.on("error", reject);
        }).on("error", reject);
    });
}

test("forwards native navigations and serves compatibility assets and live sockets", { timeout: 5000 }, async (context) => {
    const { createFrontend } = await import("../../scripts/toolforge/frontend.mjs");
    const assets = mkdtempSync(join(tmpdir(), "aranami-frontend-"));
    context.after(() => rmSync(assets, { recursive: true }));
    const bundle = "document.title = 'Aranami';\n".repeat(200);
    const digest = createHash("sha256").update(bundle).digest("hex");
    writeFileSync(join(assets, "app.js"), bundle);
    const userscript = "// ==UserScript==\n// @name aranami-helper\n// ==/UserScript==\n";
    writeFileSync(join(assets, "aranami-helper.user.js"), userscript);
    const images = join(assets, "assets/images");
    mkdirSync(images, { recursive: true });
    const bitmapSvgs = ["aranami-wordmark.svg", "aranami.svg", "favicon.svg"];
    for (const name of [...bitmapSvgs, "other.svg"]) {
        writeFileSync(join(images, name), '<svg xmlns="http://www.w3.org/2000/svg"/>');
    }
    const requests = [];
    const backend = createServer((req, res) => {
        requests.push({ target: req.url, cookie: req.headers.cookie });
        res.writeHead(200, { "content-type": "text/plain", "set-cookie": ["a=1", "b=2"] });
        res.write("saved ");
        res.end("data");
    });
    backend.on("upgrade", (req, socket) => {
        assert.equal(req.url, "/api/live/ws?lang=zh-hant");
        const accept = createHash("sha1").update(
            req.headers["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11",
        ).digest("base64");
        socket.write(
            "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            + "Sec-WebSocket-Accept: " + accept + "\r\n\r\n",
        );
        socket.end(Buffer.from([0x81, 2, 111, 107, 0x88, 2, 3, 232]));
    });
    const port = await listen(backend, context);
    const frontend = createFrontend({ assets, hostname: "127.0.0.1", port });
    const address = "127.0.0.1:" + await listen(frontend, context);
    const base = "http://" + address;
    const page = base + "/article-list/?lang=zh-hans";
    const compatibilityPage = page + "&render=vue";
    const frame = await navigate(compatibilityPage);
    assert.equal(frame.statusCode, 200);
    assert.equal(frame.headers["cache-control"], "private, max-age=300");
    assert.match(frame.headers["content-security-policy"], /img-src 'self';/);
    assert.match(frame.text, /<header class="masthead">[\s\S]*<h1>专题条目<\/h1>/);
    const disclosure = /<details class="navigation-tools"><summary>([^<]+)<\/summary>([\s\S]*?)<\/details>/g;
    const menus = [...frame.text.matchAll(disclosure)];
    assert.deepEqual(menus.map(([, title]) => title), ["条目列表", "工具"]);
    const destinations = menus.map(([, , links]) => Array.from(links.matchAll(/href="([^"]+)"/g), match => match[1]));
    assert.deepEqual(destinations, [
        ["/article-list/", "/article-list-enwiki/", "/quality-history/", "/quality-history-enwiki/", "/badges/"],
        ["/checks/", "/newsletter/", "/newsletter-enwiki/"],
    ]);
    assert.match(menus[0][2], /<a href="\/article-list\/" aria-current="page">专题条目<\/a>/);
    assert.match(menus[0][2], /<a href="\/article-list-enwiki\/">英语维基百科条目<\/a>/);
    assert.match(frame.text, /\/assets\/images\/aranami-wordmark\.svg\?v=[0-9a-f]{64}/);
    assert.match(frame.text, /role="progressbar" aria-labelledby="page-load-message"/);
    assert.match(frame.text, /class="cdx-progress-bar__bar"/);
    assert.doesNotMatch(frame.text, /<footer>/);
    assert.match(frame.text, /id="page-load-message"[^>]*>页面加载中…<\/p>/);
    assert.match(frame.text, /<noscript><a href="\?lang=zh-hans&amp;render=html">查看 HTML 版本<\/a><\/noscript>/);
    assert.doesNotMatch(frame.text, /id="aranami-page"/);
    const cached = await navigate(compatibilityPage, { "If-None-Match": frame.headers.etag });
    assert.equal(cached.statusCode, 304);
    const otherPage = await navigate(base + "/about/?render=vue", {
        "Accept-Language": "en;q=0.5, zh-Hant;q=0.9",
    });
    assert.match(otherPage.text, /<h1>關於Aranami<\/h1>/);
    assert.match(otherPage.text, /正在載入頁面…/);
    assert.match(otherPage.text, /<noscript><a href="\?render=html">查看 HTML 版本<\/a><\/noscript>/);
    for (const path of Object.keys({ ...pages, ...attributions })) {
        const localized = path === "/article-list/"
            ? frame
            : await navigate(base + path + "?lang=zh-hans&render=vue");
        assert.match(localized.text, /id="page-load-message"[^>]*>页面加载中…<\/p>/, path);
    }
    assert.equal(requests.length, 0);
    const original = await fetch(base + "/app.js?v=" + digest);
    assert.equal(original.headers.get("cache-control"), "public, max-age=31536000, immutable");
    assert.equal(original.headers.get("content-encoding"), "gzip");
    assert.equal(await original.text(), bundle);
    const etag = original.headers.get("etag");
    const head = await fetch(base + "/app.js", { method: "HEAD" });
    assert.equal(head.headers.get("etag"), etag);
    assert.equal(await head.text(), "");
    const unchanged = await fetch(base + "/app.js", { headers: { "If-None-Match": etag } });
    assert.equal(unchanged.status, 304);
    const currentScript = await fetch(base + "/aranami-helper.user.js");
    const legacyScript = await fetch(base + "/consistency-repair.user.js");
    assert.equal(currentScript.status, 200);
    assert.equal(legacyScript.status, 200);
    assert.equal(legacyScript.headers.get("etag"), currentScript.headers.get("etag"));
    assert.equal(await legacyScript.text(), userscript);
    assert.equal(await currentScript.text(), userscript);
    for (const name of bitmapSvgs) {
        const bitmap = await fetch(base + "/assets/images/" + name);
        assert.equal(bitmap.status, 200);
        assert.equal(bitmap.headers.get("content-type"), "image/svg+xml");
        assert.equal(bitmap.headers.get("content-security-policy"),
            "default-src 'none'; img-src data:; base-uri 'none'; frame-ancestors 'none'");
        assert.equal(bitmap.headers.get("cache-control"), "public, max-age=0, must-revalidate");
    }
    const svg = await fetch(base + "/assets/images/other.svg");
    assert.match(svg.headers.get("content-security-policy"), /img-src 'self';/);
    assert.equal(requests.length, 0);

    assert.equal((await navigate(page)).text, "saved data");
    assert.equal((await navigate(page + "&render=html")).text, "saved data");
    const englishArticles = "/article-list-enwiki/?lang=zh-hant&render=vue";
    assert.equal((await navigate(base + englishArticles)).text, "saved data");
    const nativeHistory = Object.keys(nativePages).map(path => path + "?lang=zh-hant&render=vue");
    for (const path of nativeHistory) {
        assert.equal((await navigate(base + path)).text, "saved data");
    }
    const badges = "/badges/?render=vue";
    assert.equal((await navigate(base + badges)).text, "saved data");
    const dynamic = await fetch(base + "/monitor/?lang=zh%2Dhant", { headers: { Cookie: "a=1" } });
    assert.equal(await dynamic.text(), "saved data");
    assert.deepEqual(dynamic.headers.getSetCookie(), ["a=1", "b=2"]);
    const mismatch = await fetch(base + "/app.js?v=other-generation");
    assert.equal(await mismatch.text(), "saved data");
    const model = await fetch(page, { headers: { Accept: "application/vnd.aranami.page+json" } });
    assert.equal(await model.text(), "saved data");
    assert.deepEqual(requests, [
        { target: "/article-list/?lang=zh-hans", cookie: undefined },
        { target: "/article-list/?lang=zh-hans&render=html", cookie: undefined },
        { target: englishArticles, cookie: undefined },
        ...nativeHistory.map(target => ({ target, cookie: undefined })),
        { target: badges, cookie: undefined },
        { target: "/monitor/?lang=zh%2Dhant", cookie: "a=1" },
        { target: "/app.js?v=other-generation", cookie: undefined },
        { target: "/article-list/?lang=zh-hans", cookie: undefined },
    ]);

    const socket = new WebSocket("ws://" + address + "/api/live/ws?lang=zh-hant");
    const closed = once(socket, "close");
    assert.equal((await once(socket, "message"))[0].data, "ok");
    assert.equal((await closed)[0].code, 1000);

    await new Promise((resolve) => backend.close(resolve));
    const unavailable = await fetch(base + "/");
    assert.equal(unavailable.status, 503);
    assert.deepEqual(await unavailable.json(), { error: "Service Unavailable" });
});

test("serves the reviewed frontend source download as an opaque archive", async (context) => {
    const { createFrontend } = await import("../../scripts/toolforge/frontend.mjs");
    const assets = mkdtempSync(join(tmpdir(), "aranami-source-download-"));
    context.after(() => rmSync(assets, { recursive: true }));
    const name = "aranami-frontend-source.tar.gz";
    const archive = gzipSync(Buffer.from("frontend/app.jsx\n".repeat(256)), { level: 0 });
    writeFileSync(join(assets, name), archive);
    writeFileSync(join(assets, "unreviewed.tar.gz"), archive);
    const backend = createServer((_req, res) => res.writeHead(404).end());
    const port = await listen(backend, context);
    const server = createFrontend({ assets, hostname: "127.0.0.1", port });
    const origin = "http://127.0.0.1:" + await listen(server, context);

    const response = await fetch(`${origin}/${name}`, { headers: { "Accept-Encoding": "gzip" } });
    assert.equal(response.status, 200);
    assert.equal(response.headers.get("content-type"), "application/gzip");
    assert.equal(response.headers.get("content-disposition"), `attachment; filename="${name}"`);
    assert.equal(response.headers.get("content-encoding"), null);
    assert.equal(response.headers.get("cache-control"), "public, max-age=0, must-revalidate");
    assert.deepEqual(Buffer.from(await response.arrayBuffer()), archive);

    const head = await fetch(`${origin}/${name}`, { method: "HEAD" });
    assert.equal(head.headers.get("content-length"), String(archive.length));
    assert.equal(await head.text(), "");
    assert.equal((await fetch(`${origin}/unreviewed.tar.gz`)).status, 404);
});

test("retains exact supported asset versions across a source promotion", async (context) => {
    const { createFrontend } = await import("../../scripts/toolforge/frontend.mjs");
    const runtime = mkdtempSync(join(tmpdir(), "aranami-asset-versions-"));
    context.after(() => rmSync(runtime, { recursive: true }));
    const current = "a".repeat(32);
    const previous = "app-staging-" + "b".repeat(32);
    const publicAssets = "src/webservice/public_html";
    const assets = join(runtime, `app-staging-${current}`, publicAssets);
    const retained = join(runtime, previous, publicAssets);
    const backup = join(runtime, "deployment-backups", `source-${current}`);
    for (const directory of [assets, retained, backup]) {
        mkdirSync(directory, { recursive: true });
    }
    const receipt = join(backup, "app.before");
    symlinkSync(previous, receipt);
    const names = ["app.js", "codex.css", "aranami-helper.user.js"];
    const digest = content =>
        createHash("sha256").update(content).digest("hex");
    const older = new Map();
    const files = {};
    for (const name of names) {
        const body = `previous ${name}\n`.repeat(100);
        older.set(name, body);
        files[`${publicAssets}/${name}`] = digest(body);
        writeFileSync(join(assets, name), `current ${name}`);
        writeFileSync(join(retained, name), body);
    }
    writeFileSync(join(runtime, previous, "deployment.json"), JSON.stringify({
        schema: 1, version: "2026.1130.0", files,
    }));

    const backend = createServer((_req, res) => res.end("forwarded"));
    const port = await listen(backend, context);
    const frontendUrl = async () => {
        const server = createFrontend({
            assets, runtime, hostname: "127.0.0.1", port,
        });
        return `http://127.0.0.1:${await listen(server, context)}`;
    };
    const base = await frontendUrl();
    const oldUrl = name => `/${name}?v=${digest(older.get(name))}`;
    const body = async url => (await fetch(url)).text();
    for (const name of names) {
        const currentBody = `current ${name}`;
        const plain = await fetch(`${base}/${name}`);
        assert.equal(
            plain.headers.get("cache-control"),
            "public, max-age=0, must-revalidate",
        );
        assert.equal(await plain.text(), currentBody);
        assert.equal(
            await body(`${base}/${name}?v=${digest(currentBody)}`),
            currentBody,
        );
    }
    for (const name of ["app.js", "codex.css"]) {
        const old = await fetch(base + oldUrl(name));
        const content = older.get(name);
        assert.equal(
            old.headers.get("cache-control"),
            "public, max-age=31536000, immutable",
        );
        assert.equal(old.headers.get("etag"), `W/"${digest(content)}"`);
        assert.equal(await old.text(), content);
    }
    for (const path of [
        oldUrl("aranami-helper.user.js"),
        `/consistency-repair.user.js?v=${digest(older.get("aranami-helper.user.js"))}`,
        "/app.js?v=missing",
        oldUrl("app.js") + "&v=extra",
    ]) {
        assert.equal(await body(base + path), "forwarded");
    }

    const changed = "unreviewed previous bundle";
    writeFileSync(join(retained, "app.js"), changed);
    const changedBase = await frontendUrl();
    assert.equal(
        await body(`${changedBase}/app.js?v=${digest(changed)}`),
        "forwarded",
    );
    assert.equal(
        await body(changedBase + oldUrl("codex.css")),
        older.get("codex.css"),
    );

    unlinkSync(receipt);
    symlinkSync(`../${previous}`, receipt);
    const invalidBase = await frontendUrl();
    assert.equal(await body(invalidBase + oldUrl("codex.css")), "forwarded");

    unlinkSync(receipt);
    symlinkSync(previous, receipt);
    const external = join(runtime, "unreviewed-source");
    renameSync(join(runtime, previous), external);
    symlinkSync(external, join(runtime, previous));
    const linkedBase = await frontendUrl();
    assert.equal(await body(linkedBase + oldUrl("codex.css")), "forwarded");
});

test("looks past an identical preceding asset for its retained digest", async (context) => {
    const { createFrontend } = await import("../../scripts/toolforge/frontend.mjs");
    const runtime = mkdtempSync(join(tmpdir(), "aranami-asset-versions-"));
    context.after(() => rmSync(runtime, { recursive: true }));
    const publicAssets = "src/webservice/public_html";
    const names = ["app.js", "codex.css", "aranami-helper.user.js", "page.js"];
    const digest = body => createHash("sha256").update(body).digest("hex");
    const contents = label => Object.fromEntries(
        names.map(name => [name, `${label} ${name}`]),
    );
    const install = (id, files, previous) => {
        const token = id.repeat(32);
        const stage = join(runtime, `app-staging-${token}`);
        const assets = join(stage, publicAssets);
        mkdirSync(assets, { recursive: true });
        const hashes = {};
        for (const [name, body] of Object.entries(files)) {
            writeFileSync(join(assets, name), body);
            hashes[`${publicAssets}/${name}`] = digest(body);
        }
        writeFileSync(join(stage, "deployment.json"), JSON.stringify({
            schema: 1, files: hashes,
        }));
        if (previous) {
            const backup = join(runtime, "deployment-backups", `source-${token}`);
            mkdirSync(backup, { recursive: true });
            symlinkSync(`app-staging-${previous.repeat(32)}`, join(backup, "app.before"));
        }
        return assets;
    };
    const current = contents("current");
    const legacy = contents("legacy");
    const oldest = contents("oldest");
    install("d", oldest);
    install("c", legacy, "d");
    install("b", current, "c");
    const assets = install("a", current, "b");

    const backend = createServer((_req, res) => res.end("forwarded"));
    const port = await listen(backend, context);
    const requestAsset = async () => {
        const frontend = createFrontend({
            assets, runtime, hostname: "127.0.0.1", port,
        });
        const frontendPort = await listen(frontend, context);
        return async (name, body) => (
            await fetch(`http://127.0.0.1:${frontendPort}/${name}?v=${digest(body)}`)
        ).text();
    };
    const retained = await requestAsset();
    assert.equal(await retained("app.js", legacy["app.js"]), legacy["app.js"]);
    assert.equal(await retained("codex.css", legacy["codex.css"]), legacy["codex.css"]);
    for (const name of ["aranami-helper.user.js", "page.js"]) {
        assert.equal(await retained(name, legacy[name]), "forwarded");
    }

    const precedingCss = "distinct preceding stylesheet";
    install("b", { ...current, "codex.css": precedingCss });
    const mixed = await requestAsset();
    assert.equal(await mixed("app.js", legacy["app.js"]), legacy["app.js"]);
    assert.equal(await mixed("codex.css", precedingCss), precedingCss);
    assert.equal(await mixed("codex.css", legacy["codex.css"]), "forwarded");

    install("c", current);
    const bounded = await requestAsset();
    assert.equal(await bounded("app.js", oldest["app.js"]), "forwarded");

    const receipt = join(runtime, "deployment-backups", `source-${"b".repeat(32)}`, "app.before");
    unlinkSync(receipt);
    symlinkSync(`../app-staging-${"c".repeat(32)}`, receipt);
    install("c", legacy);
    const malformed = await requestAsset();
    assert.equal(await malformed("app.js", legacy["app.js"]), "forwarded");
    assert.equal(await malformed("codex.css", precedingCss), precedingCss);
});

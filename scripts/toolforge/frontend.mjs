/** Serve the published Aranami assets and forward saved-data requests. */

import { createHash } from "node:crypto";
import {
    existsSync, lstatSync, readdirSync, readFileSync, readlinkSync, realpathSync,
} from "node:fs";
import { Agent, createServer, request, STATUS_CODES } from "node:http";
import { basename, extname, join, relative, resolve } from "node:path";
import { pipeline } from "node:stream";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";

const types = new Map([
    [".html", "text/html; charset=utf-8"],
    [".css", "text/css; charset=utf-8"],
    [".js", "text/javascript; charset=utf-8"],
    [".svg", "image/svg+xml"],
    [".png", "image/png"],
    [".ico", "image/vnd.microsoft.icon"],
]);
const frontendArchive = "aranami-frontend-source.tar.gz";
const legacyUserscript = "/consistency-repair.user.js";
const userscript = "/aranami-helper.user.js";
const archiveType = "application/gzip";
const policy = {
    "cache-control": "no-store",
    "content-security-policy": "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; "
        + "connect-src 'self' wss://aranami.toolforge.org; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    "referrer-policy": "strict-origin-when-cross-origin",
    "x-content-type-options": "nosniff",
};
const bitmapSvgPaths = new Set([
    "/assets/images/aranami-wordmark.svg",
    "/assets/images/aranami.svg",
    "/assets/images/favicon.svg",
]);
const bitmapSvgPolicy = "default-src 'none'; img-src data:; base-uri 'none'; frame-ancestors 'none'";
const hopHeaders = [
    "connection", "keep-alive", "proxy-connection", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade",
];
const backendTimeout = 45_000;
const publicAssets = "src/webservice/public_html";
const stagingName = /^app-staging-([0-9a-f]{32})$/;
const unavailablePreviousSource = new Set([
    "EACCES", "EINVAL", "ELOOP", "ENOENT", "ENOTDIR", "EPERM",
]);
const routes = JSON.parse(readFileSync(
    new URL("../../src/webservice/page_routes.json", import.meta.url),
    "utf8",
));
const pageTitles = { ...routes.pages, ...routes.attributions };
const messages = JSON.parse(readFileSync(
    new URL("../../src/webservice/messages.json", import.meta.url),
    "utf8",
));
const languages = { en: "en", "zh-hans": "zh-Hans", "zh-hant": "zh-Hant" };
const navigation = [
    ["/", "nav.dashboard"],
    ["/discussions/", "discussions.heading"],
];
const menus = [
    ["nav.article_lists", [
        ["/article-list/", "quality_analysis.heading"],
        ["/article-list-enwiki/", "nav.enwiki_articles"],
        ["/quality-history/", "quality_analysis.guide_quality"],
        ["/quality-history-enwiki/", "quality_history.enwiki_heading"],
        ["/badges/", "quality_analysis.badges"],
    ]],
    ["nav.tools", [
        ["/checks/", "nav.checks"],
        ["/newsletter/", "nav.newsletter"],
        ["/newsletter-enwiki/", "nav.enwiki_newsletter"],
    ]],
];
const htmlEntities = {
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
};

function frameLocale(headers, query) {
    const cookie = (headers.cookie ?? "").match(/(?:^|;\s*)aranami-language=([^;]+)/)?.[1];
    const choices = query.getAll("lang");
    const explicit = choices.length === 1 && choices[0].toLowerCase();
    if (Object.hasOwn(languages, explicit)) return explicit;
    if (Object.hasOwn(languages, cookie)) return cookie;
    const preferences = (headers["accept-language"] ?? "").slice(0, 8192).split(",", 100)
        .map((entry) => {
            const [tag, ...params] = entry.toLowerCase().split(";").map(part => part.trim());
            const weights = params.filter(part => /^q\s*=/.test(part));
            const weight = weights.length === 0 ? 1 : weights.length === 1
                ? Number(/^q\s*=\s*(0(?:\.\d{0,3})?|1(?:\.0{0,3})?)$/.exec(weights[0])?.[1]) : 0;
            return { tag, weight };
        })
        .filter(({ weight }) => weight > 0)
        .sort((first, second) => second.weight - first.weight);
    for (const { tag } of preferences) {
        if (tag === "*" || /^en(?:-|$)/.test(tag)) return "en";
        if (!/^zh(?:-|$)/.test(tag)) continue;
        const parts = tag.split("-");
        return parts.includes("hant") || (!parts.includes("hans")
            && parts.some(part => ["tw", "hk", "mo"].includes(part))) ? "zh-hant" : "zh-hans";
    }
    return "en";
}

function escapeHtml(value) {
    return value.replace(/[&<>"']/g, character => htmlEntities[character]);
}

function assetData(content, type) {
    const digest = createHash("sha256").update(content).digest("hex");
    return {
        type, content, digest,
        compressed: type !== archiveType && content.length >= 1024 ? gzipSync(content) : null,
    };
}

function assetsIn(root) {
    const assets = new Map();
    for (const file of readdirSync(root, { recursive: true, withFileTypes: true })) {
        if (!file.isFile()) continue;
        const location = join(file.parentPath, file.name);
        const path = "/" + relative(root, location);
        const type = path === `/${frontendArchive}` ? archiveType : types.get(extname(file.name));
        if (type) assets.set(path, assetData(readFileSync(location), type));
    }
    return assets;
}

function previousSource(tool, stage, selected) {
    const backup = join(tool, "deployment-backups", `source-${stage[1]}`);
    if (realpathSync(backup) !== backup) return null;

    // Promotion saves the original app link, interpreted from tool home.
    const previous = stagingName.exec(readlinkSync(join(backup, "app.before")));
    if (!previous || previous[0] === stage[0] || previous[0] === selected[0]) {
        return null;
    }

    const root = join(tool, previous[0]);
    const directory = join(root, publicAssets);
    const manifestPath = join(root, "deployment.json");
    if (realpathSync(directory) !== directory || !lstatSync(manifestPath).isFile()) {
        return null;
    }
    const manifest = JSON.parse(readFileSync(manifestPath, "utf8"));
    return manifest?.schema === 1
        ? { stage: previous, directory, manifest } : null;
}

/** Retain one distinct verified digest per supported asset. */
function previousAssets(assets, runtime, current) {
    const files = new Map();
    const selected = stagingName.exec(basename(resolve(assets, "../../..")));
    if (!runtime || !selected) return files;

    try {
        const tool = realpathSync(runtime);
        if (realpathSync(assets) !== join(tool, selected[0], publicAssets)) {
            return files;
        }

        let stage = selected;
        let candidates = ["app.js", "codex.css"]
            .filter(name => current.has(`/${name}`));
        for (let depth = 0; depth < 2 && candidates.length; depth++) {
            const source = previousSource(tool, stage, selected);
            if (!source) break;

            const unchanged = [];
            for (const name of candidates) {
                const location = join(source.directory, name);
                if (!lstatSync(location).isFile()) continue;
                const asset = assetData(
                    readFileSync(location), types.get(extname(name)),
                );
                const digest = source.manifest.files?.[`${publicAssets}/${name}`];
                if (asset.digest !== digest) continue;
                const path = `/${name}`;
                if (asset.digest === current.get(path).digest) {
                    unchanged.push(name);
                } else {
                    files.set(path, asset);
                }
            }
            stage = source.stage;
            candidates = unchanged;
        }
    } catch (error) {
        if (!(error instanceof SyntaxError)
            && !unavailablePreviousSource.has(error.code)) throw error;
    }
    return files;
}

function acceptsGzip(value = "") {
    const qualities = new Map();
    for (const entry of value.toLowerCase().split(",")) {
        const [coding, ...parameters] = entry.trim().split(";");
        let quality = 1;
        for (const parameter of parameters) {
            const [key, raw] = parameter.trim().split("=", 2);
            if (key === "q") {
                quality = raw ? Number(raw) : 0;
            }
        }
        qualities.set(coding.trim(), quality > 0 && quality <= 1);
    }
    return qualities.get("gzip") ?? qualities.get("*") ?? false;
}

function serveAsset(req, res, asset, cacheControl, vary = "Accept-Encoding") {
    const etag = `"${asset.digest}"`;
    const validators = (req.headers["if-none-match"] ?? "").split(",")
        .map((value) => value.trim().replace(/^W\//, ""));
    const headers = {
        ...policy,
        "cache-control": cacheControl,
        etag: "W/" + etag,
        vary,
    };
    if (asset.type === "image/svg+xml" && bitmapSvgPaths.has(req.url.split("?", 1)[0])) {
        headers["content-security-policy"] = bitmapSvgPolicy;
    }
    if (asset.type === archiveType) {
        headers["content-disposition"] = `attachment; filename="${frontendArchive}"`;
    }
    if (validators.includes("*") || validators.includes(etag)) {
        res.writeHead(304, headers).end();
        return;
    }
    const compressed = asset.compressed && acceptsGzip(req.headers["accept-encoding"]);
    const content = compressed ? asset.compressed : asset.content;
    headers["content-length"] = content.length;
    headers["content-type"] = asset.type;
    if (compressed) {
        headers["content-encoding"] = "gzip";
    }
    res.writeHead(200, headers).end(req.method === "GET" ? content : undefined);
}

function pageFrame(files, path, query, locale) {
    const linkQuery = (name, value) => {
        const parameters = new URLSearchParams(query);
        parameters.set(name, value);
        return "?" + escapeHtml(parameters.toString());
    };
    const url = (path) => files.has(path) ? `${path}?v=${files.get(path).digest}` : path;
    const label = key => escapeHtml(messages[key][locale]);
    const checked = href => path === href ? ' aria-current="page"' : "";
    const link = ([href, key]) => `<a href="${href}"${checked(href)}>${label(key)}</a>`;
    const menu = ([title, links]) => `<details class="navigation-tools"><summary>${label(title)}</summary>
<ul class="navigation-tools-list">${links.map(item => `<li>${link(item)}</li>`).join("")}</ul></details>`;
    const choices = Object.entries(languages).map(([value, tag]) => (
        `<li><a href="${linkQuery("lang", value)}" lang="${tag}" hreflang="${tag}"${locale === value ? ' aria-current="true"' : ""}>${escapeHtml(messages["nav.language"][value])}</a></li>`
    )).join("");
    const heading = label(pageTitles[path]);
    const loading = label("page.loading");
    const content = Buffer.from(`<!doctype html>
<html lang="${languages[locale]}"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${heading} · Aranami</title>
<link rel="icon" href="${url("/favicon.ico")}" type="image/vnd.microsoft.icon" sizes="16x16 32x32 48x48">
<link rel="icon" href="${url("/assets/images/favicon.png")}" type="image/png" sizes="32x32">
<link rel="apple-touch-icon" href="${url("/assets/images/aranami-icon.png")}">
<link rel="stylesheet" href="${url("/codex.css")}">
<link rel="stylesheet" href="${url("/styles.css")}">
<script type="module" src="${url("/app.js")}"></script>
</head><body>
<div id="aranami-app" class="page-frame">
<a href="#main" class="skip">${label("nav.skip")}</a>
<header class="masthead"><div class="shell header-inner">
<a href="/" class="brand"><img src="${url("/assets/images/aranami-wordmark.svg")}" width="205" height="47" alt="Aranami"></a>
<nav class="global-navigation" aria-label="${label("nav.global")}">
${navigation.map(link).join("")}
<div class="navigation-menus">${menus.map(menu).join("\n")}</div>
</nav>
<nav class="language-switcher" aria-label="${label("nav.language")}">
<details class="navigation-tools language-menu">
<summary aria-label="${label("nav.language")}"><svg class="language-icon" width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
<use href="${url("/assets/icons/report-icons.svg")}#language"></use></svg><span class="language-label">${label("nav.language")}</span></summary>
<ul class="navigation-tools-list">${choices}</ul></details>
</nav></div></header>
<div class="shell page-layout"><main id="main" tabindex="-1">
<div class="page-heading"><h1>${heading}</h1></div>
<div class="page-loading" aria-busy="true" data-page-loading>
<div class="cdx-progress-bar" role="progressbar" aria-labelledby="page-load-message"><div class="cdx-progress-bar__bar"></div></div>
<p id="page-load-message" role="status" data-page-error="${label("page.load_failed")}">${loading}</p>
<noscript><a href="${linkQuery("render", "html")}">${label("nav.html_version")}</a></noscript>
</div>
</main></div>
</div>
</body></html>`);
    return assetData(content, types.get(".html"));
}

function forwardHeaders(headers) {
    const forwarded = { ...headers };
    const named = (headers.connection ?? "").toLowerCase().split(",").map((name) => name.trim());
    for (const name of [...hopHeaders, ...named]) {
        delete forwarded[name];
    }
    return forwarded;
}

function unavailable(req, res) {
    if (res.headersSent) {
        res.destroy();
        return;
    }
    const content = '{"error":"Service Unavailable"}';
    res.writeHead(503, {
        ...policy,
        "content-type": "application/json; charset=utf-8",
        "content-length": Buffer.byteLength(content),
    }).end(req.method === "HEAD" ? undefined : content);
}

function forwardHttp(req, res, backend, agent) {
    const headers = forwardHeaders(req.headers);
    if (req.headers["transfer-encoding"]) {
        headers["transfer-encoding"] = "chunked";
    }
    const upstream = request({ ...backend, agent, headers, method: req.method, path: req.url }, (reply) => {
        res.writeHead(reply.statusCode, forwardHeaders(reply.headers));
        pipeline(reply, res, () => {});
    });
    upstream.setTimeout(backendTimeout, () => upstream.destroy(new Error("Web service timed out")));
    upstream.on("error", () => unavailable(req, res));
    res.on("close", () => {
        if (!res.writableFinished) {
            upstream.destroy();
        }
    });
    req.pipe(upstream);
}

function forwardSocket(req, socket, head, backend) {
    function reject(status) {
        socket.end(`HTTP/1.1 ${status} ${STATUS_CODES[status]}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n`);
    }
    if (req.url.split("?", 1)[0] !== "/api/live/ws" || req.headers.upgrade?.toLowerCase() !== "websocket") {
        reject(404);
        return;
    }
    const headers = { ...forwardHeaders(req.headers), connection: "Upgrade", upgrade: "websocket" };
    const upstream = request({ ...backend, agent: false, headers, path: req.url }, (reply) => {
        reply.resume();
        reject(reply.statusCode);
    });
    socket.on("error", () => upstream.destroy());
    socket.on("close", () => upstream.destroy());
    upstream.on("error", () => reject(503));
    upstream.setTimeout(backendTimeout, () => upstream.destroy(new Error("Web service timed out")));
    upstream.on("upgrade", (reply, connection, pending) => {
        connection.setTimeout(0);
        const lines = [`HTTP/1.1 101 ${reply.statusMessage}`];
        for (let i = 0; i < reply.rawHeaders.length; i += 2) {
            lines.push(`${reply.rawHeaders[i]}: ${reply.rawHeaders[i + 1]}`);
        }
        socket.write(lines.join("\r\n") + "\r\n\r\n");
        socket.write(pending);
        connection.write(head);
        socket.on("close", () => connection.destroy());
        connection.on("error", () => socket.destroy());
        connection.on("close", () => socket.destroy());
        socket.pipe(connection).pipe(socket);
    });
    upstream.end();
}

export function createFrontend({
    assets, runtime, hostname = "aranami-webservice", port = 8080,
}) {
    const files = assetsIn(assets);
    const previous = previousAssets(assets, runtime, files);
    const backend = { hostname, port };
    const agent = new Agent({ keepAlive: true, maxSockets: 64, maxFreeSockets: 8 });
    const server = createServer({
        headersTimeout: 15_000,
        requestTimeout: 15_000,
        maxHeaderSize: 64 * 1024,
    }, (req, res) => {
        if (req.url === "/healthz" && (req.method === "GET" || req.method === "HEAD")) {
            const ready = '{"ready":true}';
            res.writeHead(200, {
                ...policy,
                "content-type": "application/json",
                "content-length": Buffer.byteLength(ready),
            }).end(req.method === "GET" ? ready : undefined);
            return;
        }
        const boundary = req.url.indexOf("?");
        const path = boundary < 0 ? req.url : req.url.slice(0, boundary);
        const query = boundary < 0 ? "" : req.url.slice(boundary + 1);
        const asset = files.get(path === legacyUserscript ? userscript : path);
        if ((req.method === "GET" || req.method === "HEAD")
            && query.length <= 4096 && query.split("&").length <= 12
            && !req.headers["transfer-encoding"] && Number(req.headers["content-length"] ?? 0) <= 4096) {
            const parameters = new URLSearchParams(query);
            const mode = req.headers["sec-fetch-mode"];
            const document = mode === "navigate" || (!mode && req.headers.accept?.includes("text/html"));
            const render = parameters.getAll("render");
            if (document && Object.hasOwn(pageTitles, path) && render.length === 1 && render[0] === "vue") {
                const locale = frameLocale(req.headers, parameters);
                const frame = pageFrame(files, path, query, locale);
                serveAsset(req, res, frame, "private, max-age=300",
                    "Accept, Sec-Fetch-Mode, Accept-Encoding, Accept-Language, Cookie");
                return;
            }
            if (asset) {
                const versions = parameters.getAll("v");
                const retainedVersion = versions.length === 1
                    && versions[0] !== asset.digest;
                const selected = retainedVersion ? previous.get(path) : asset;
                if (selected && (!versions.length
                    || versions.length === 1 && versions[0] === selected.digest)) {
                    serveAsset(req, res, selected, versions.length
                        ? "public, max-age=31536000, immutable" : "public, max-age=0, must-revalidate");
                    return;
                }
            }
        }
        forwardHttp(req, res, backend, agent);
    });
    server.maxConnections = 128;
    server.on("upgrade", (req, socket, head) => forwardSocket(req, socket, head, backend));
    server.on("close", () => agent.destroy());
    return server;
}

const entry = process.argv[1];
if (entry && existsSync(entry) && realpathSync(entry) === fileURLToPath(import.meta.url)) {
    const assets = fileURLToPath(new URL(`../../${publicAssets}`, import.meta.url));
    const runtime = process.argv[2];
    const server = createFrontend({ assets, runtime });
    server.listen(8000, "0.0.0.0");
}

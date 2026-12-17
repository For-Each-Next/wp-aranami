/** Build the browser views, shared Codex components and userscript metadata. */
import { execFileSync } from "node:child_process";
import { readFile, rm, writeFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";

import { build } from "vite";
import {
    parseCalVer,
    readPackageReleaseVersion,
} from "@for-each-next/wp/release";
import {
    renderUserscript,
    validateUserscript,
} from "@for-each-next/wp/userscripts";

const root = new URL("../", import.meta.url);
const assets = new URL("src/webservice/public_html/", root);
const userscriptName = "aranami-helper.user.js";
const {
    values: { check, "sync-version": syncVersion },
    positionals: [requestedVersion, ...extraArgs],
} = parseArgs({
    options: {
        check: { type: "boolean" },
        "sync-version": { type: "boolean" },
    },
    allowPositionals: true,
});
if (extraArgs.length || (syncVersion ? !requestedVersion || check : requestedVersion)) {
    throw new Error("Supply a WP release version with npm run version:sync -- <rev>.");
}
const pyproject = new URL("pyproject.toml", root);
const [manifest, userscript] = await Promise.all([
    readFile(pyproject, "utf8"),
    readFile(new URL("frontend/aranami-helper.js", root), "utf8"),
]);
const sections = manifest.split(/(?=^[ \t]*\[)/m);
const projectIndex = sections.findIndex(section =>
    /^[ \t]*\[project\][ \t]*(?:#[^\r\n]*)?\r?\n/.test(section));
const project = sections[projectIndex];
const versionField = /^([ \t]*version[ \t]*=[ \t]*")([^\s"]+)("[ \t]*(?:#[^\r\n]*)?\r?)$/m;
const projectVersion = project?.match(versionField)?.[2];
if (!projectVersion) {
    throw new Error("Set the product version in pyproject.toml.");
}
const version = parseCalVer(requestedVersion ?? projectVersion);
const npmManifestPath = new URL("package.json", root);
const npmLockPath = new URL("package-lock.json", root);

/** Verify that the npm package and root lock record the source version. */
async function checkVersion() {
    const [npmManifest, npmLock] = await Promise.all(
        [npmManifestPath, npmLockPath].map(async path =>
            JSON.parse(await readFile(path, "utf8"))),
    );
    if (readPackageReleaseVersion(npmManifest) !== version ||
        npmLock.version !== version || npmLock.packages?.[""]?.version !== version) {
        throw new Error("Synchronize release metadata with npm run version:sync -- <rev>.");
    }
}

if (!syncVersion) await checkVersion();

const toolOrigin = "https://aranami.toolforge.org/";
const installation = new URL(userscriptName, toolOrigin).href;
const versionedUserscript = renderUserscript([
    ["name", "aranami-helper"],
    ["namespace", toolOrigin],
    ["version", version],
    ["description", "Open the native wiki diff for a repair or newsletter draft prepared on Aranami."],
    ["match", "https://aranami.toolforge.org/checks/*"],
    ["match", "https://aranami.toolforge.org/newsletter/*"],
    ["match", "https://zh.wikipedia.org/w/index.php*"],
    ["grant", "GM.setValue"],
    ["grant", "GM.getValue"],
    ["grant", "GM.deleteValue"],
    ["grant", "GM.listValues"],
    ["grant", "GM_openInTab"],
    ["grant", "unsafeWindow"],
    ["run-at", "document-start"],
    ["noframes"],
    ["downloadURL", installation],
    ["updateURL", installation],
    ["license", "CC0-1.0"],
], userscript);
validateUserscript(versionedUserscript, { version, filename: userscriptName });

const result = await build({
    root: fileURLToPath(root),
    configFile: false,
    publicDir: false,
    define: {
        "process.env.NODE_ENV": '"production"',
        __VUE_OPTIONS_API__: false,
        __VUE_PROD_DEVTOOLS__: false,
        __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: false,
    },
    oxc: {
        jsx: { runtime: "classic", pragma: "jsx", pragmaFrag: "Fragment" },
    },
    build: {
        modulePreload: false,
        minify: "oxc",
        write: false,
        rolldownOptions: {
            input: "frontend/app.jsx",
            output: { entryFileNames: "app.js" },
        },
    },
});
const [{ output }] = Array.isArray(result) ? result : [result];
const [bundle] = output;
if (output.length !== 1 || bundle.type !== "chunk") {
    throw new Error("Expected one browser bundle.");
}
const vueLicense = await readFile(
    new URL("LICENSE", import.meta.resolve("@vue/runtime-dom/package.json")),
    "utf8",
);
const codexNotice =
    "/*! Wikimedia Codex (GPL-2.0-or-later). See /codex-license.html. */\n";
const appJs = `${codexNotice}/*! Vue runtime\n${vueLicense.trim()}\n*/\n${bundle.code}\n`;

const components = ["Accordion", "Button", "Card", "Checkbox", "InfoChip", "Message", "ProgressBar", "Radio", "Select", "TextArea", "TextInput"];
const [tokens, ...styles] = await Promise.all([
    "@wikimedia/codex-design-tokens/theme-wikimedia-ui-root.css",
    ...components.map(name => `@wikimedia/codex/dist/modules/Cdx${name}.css`),
].map(path => readFile(new URL(import.meta.resolve(path)), "utf8")));

// Keep compatible classes in existing templates and previously saved pages.
const sharedClasses = /\.cdx-(button|card|select|text-area|text-input)((?:--|__)[\w-]+)?(?![\w-])/g;
const iconFiles = [
    "codex-select.svg", "codex-select-disabled.svg",
    ...["error", "notice", "notice-ar", "success", "warning"].map(name => `codex-status-${name}.svg`),
];
const icons = new Map(await Promise.all(
    iconFiles.map(async name => [
        (await readFile(new URL(`assets/icons/${name}`, assets), "utf8")).trim(),
        `/assets/icons/${name}`,
    ]),
));
const componentCss = styles.join("\n")
    .replace(sharedClasses, (selector, component, suffix = "") =>
        `:is(${selector}, .ui-${component}${suffix})`)
    // Serve the same icons locally under the site's image policy.
    .replace(/url\('data:image\/svg\+xml;utf8,([^']+)'\)/g, (_, encoded) => {
        const svg = decodeURIComponent(encoded);
        // Select and Accordion use the same chevron with different source fills.
        const path = icons.get(svg) ?? icons.get(svg.replace('fill="#000"', 'fill="#202122"'));
        if (!path) throw new Error("Codex CSS uses an unrecognized SVG icon.");
        return `url("${path}")`;
    });
const codexCss = codexNotice + tokens + "\n" + componentCss;

const outputs = [
    ["app.js", appJs],
    ["codex.css", codexCss],
    [userscriptName, versionedUserscript],
];
const synchronizedPaths = syncVersion
    ? [pyproject, new URL("uv.lock", root), npmManifestPath, npmLockPath,
        ...outputs.map(([name]) => new URL(name, assets))]
    : [];
const originals = await Promise.all(synchronizedPaths.map(async path => {
    try {
        return [path, await readFile(path)];
    } catch (error) {
        if (error.code !== "ENOENT") throw error;
        return [path, null];
    }
}));
try {
    if (syncVersion) {
        sections[projectIndex] = project.replace(
            versionField,
            (_, prefix, _currentVersion, suffix) => `${prefix}${version}${suffix}`,
        );
        await writeFile(pyproject, sections.join(""));
        execFileSync("uv", ["lock"], { cwd: root, stdio: "inherit" });
        execFileSync("npm", [
            "version", version, "--no-git-tag-version", "--allow-same-version",
            "--ignore-scripts",
        ], { cwd: root, stdio: "inherit" });
        await checkVersion();
    }

    for (const [name, content] of outputs) {
        const destination = new URL(name, assets);
        if (check) {
            if ((await readFile(destination, "utf8")) !== content) {
                throw new Error(`Refresh ${name} with npm run build:web.`);
            }
        } else {
            await writeFile(destination, content);
        }
    }
} catch (error) {
    for (const [path, original] of originals) {
        if (original === null) await rm(path, { force: true });
        else await writeFile(path, original);
    }
    throw error;
}

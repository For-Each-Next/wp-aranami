/** Write the verified Toolforge archive and the standalone repair script. */
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { buildDistributions } from "@for-each-next/wp/build";
import { readPackageReleaseVersion } from "@for-each-next/wp/release";

const [archive, source] = process.argv.slice(2);
if (!archive || !source) {
    throw new Error("Provide a verified Aranami source archive.");
}

const root = new URL("../", import.meta.url);
const userscript = "consistency-repair.user.js";
const [project, deployment, payload, script] = await Promise.all([
    readFile(new URL("package.json", root), "utf8").then(JSON.parse),
    readFile(join(source, "deployment.json"), "utf8").then(JSON.parse),
    readFile(archive),
    readFile(join(source, "src/webservice/public_html", userscript)),
]);

const version = readPackageReleaseVersion(project);
if (deployment.version !== version) {
    throw new Error(`Source archive must declare WP release version ${version}.`);
}

await buildDistributions({
    root: fileURLToPath(root),
    version,
    targets: [userscript],
    buildArtifacts: () => new Map([["aranami-source.tar.gz", payload], [userscript, script]]),
});

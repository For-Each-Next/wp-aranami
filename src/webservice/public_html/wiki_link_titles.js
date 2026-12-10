/** Format the Wikimedia targets used by links throughout Aranami. */
const sharedWikis = new Map([
    ["commons.wikimedia.org", "c"],
    ["foundation.wikimedia.org", "foundation"],
    ["incubator.wikimedia.org", "incubator"],
    ["meta.wikimedia.org", "m"],
    ["species.wikimedia.org", "species"],
    ["www.mediawiki.org", "mw"],
    ["www.wikidata.org", "d"],
    ["www.wikifunctions.org", "wikifunctions"],
]);
const wikiFamilies = new Map([
    ["wikipedia", "w"],
    ["wikibooks", "b"],
    ["wikinews", "n"],
    ["wikiquote", "q"],
    ["wikisource", "s"],
    ["wikiversity", "v"],
    ["wikivoyage", "voy"],
    ["wiktionary", "wikt"],
]);

function decode(value) {
    try {
        return decodeURIComponent(value);
    } catch {
        return value;
    }
}

function indexTitle({ searchParams }) {
    const title = searchParams.get("title");
    if (title) return title;
    const revision = searchParams.get("oldid");
    const diff = searchParams.get("diff");
    if (diff) return "Special:Diff/" + (revision ? revision + "/" : "") + diff;
    if (revision) return "Special:PermanentLink/" + revision;
    const page = searchParams.get("curid");
    return page ? "Special:Redirect/page/" + page : "";
}

export function wikiReference(url) {
    if (url.protocol !== "https:" && url.protocol !== "http:") return "";
    const host = url.hostname.replace(".m.", ".");
    const family = /^([a-z0-9-]+)\.([a-z]+)\.org$/.exec(host);
    const prefix = sharedWikis.get(host) || (
        family && wikiFamilies.has(family[2]) &&
        wikiFamilies.get(family[2]) + ":" + family[1]
    );
    if (!prefix) return "";
    const path = /^\/(?:wiki|zh(?:-(?:cn|hans|hant|hk|mo|my|sg|tw))?)\/(.+)$/.exec(url.pathname);
    const entity = prefix === "d" && /^\/entity\/([QPL][0-9]+)$/.exec(url.pathname);
    let title;
    if (path) title = decode(path[1]);
    else if (entity) title = entity[1];
    else if (url.pathname === "/w/index.php" || url.pathname === "/") title = indexTitle(url);
    else return "";
    return prefix + ":" + title.replaceAll("_", " ") + decode(url.hash).replaceAll("_", " ");
}

export function initializeWikiLinkTitles() {
    const originalTitles = new WeakMap();
    const update = (link) => {
        if (!(link instanceof HTMLAnchorElement)) return;
        let reference = "";
        if (link.hasAttribute("href") && URL.canParse(link.href)) {
            reference = wikiReference(new URL(link.href));
        }
        if (reference) {
            if (!originalTitles.has(link)) originalTitles.set(link, link.getAttribute("title"));
            const time = link.dataset.wikiTime;
            link.title = time ? reference + "\n" + time : reference;
        } else if (originalTitles.has(link)) {
            const title = originalTitles.get(link);
            if (title === null) link.removeAttribute("title");
            else link.title = title;
            originalTitles.delete(link);
        }
    };
    const prepare = (root) => root.querySelectorAll("a[href]").forEach(update);
    prepare(document);
    new MutationObserver((changes) => {
        for (const change of changes) {
            if (change.type === "attributes") {
                update(change.target);
            } else {
                for (const node of change.addedNodes) {
                    if (!(node instanceof Element)) continue;
                    update(node);
                    prepare(node);
                }
            }
        }
    }).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["href"] });
}

/** Color common wikicode syntax while keeping the complete literal source. */
const sourceSelector = "textarea[data-newsletter-wikitext], pre[data-wikitext]";
const syntax = new RegExp([
    String.raw`(?<comment><!--[\s\S]*?(?:-->|(?![\s\S])))`,
    String.raw`<(?<nowiki>nowiki)\b[^<>\r\n]*(?<!/)>(?:[\s\S]*?</(?<nowikiEnd>nowiki)[ \t]*>|[\s\S]*)`,
    String.raw`(?<heading>^(?<equals>={1,6})(?!=)[^\r\n]+?\k<equals>)(?=[ \t]*$)`,
    String.raw`\{\{\{[ \t]*(?<variable>[^{}|<>\r\n]+)`,
    String.raw`\{\{(?!\{)[ \t\r\n]*(?:(?<function>#[\w -]+)(?=:)|(?<template>[^{}|<>\r\n]+))`,
    String.raw`\[\[(?<link>[^\[\]|#<>{}\r\n]+)(?:#(?<anchor>[^\[\]|<>{}\r\n]+))?`,
    String.raw`\[(?<external>(?:https?:)?//[^\s<>\]]+)`,
    String.raw`\|[ \t]*(?<parameter>[^|{}<>=\[\]\r\n]+)(?<operator>=)`,
    String.raw`</?(?<tag>[a-z][\w:-]*)(?=[\s/>])[^<>\r\n]*>`,
    String.raw`(?<emphasis>(?<quotes>'{5}|'{3}|'{2})(?!')(?:[^'{}\[\]<>\r\n]+\k<quotes>(?!'))?)`,
].join("|"), "dgimu");
const tokenClasses = {
    nowiki: "tag",
    nowikiEnd: "tag",
    anchor: "label",
    external: "label",
    parameter: "label",
};
const previews = new WeakMap();
const highlightedSnippets = new WeakSet();
const manualSources = new WeakSet();

/** Use text nodes so that HTML in a draft stays selectable source. */
function highlightedCode(text) {
    const code = document.createElement("code");
    let offset = 0;
    for (const match of text.matchAll(syntax)) {
        for (const [kind, range] of Object.entries(match.indices.groups)) {
            if (!range || kind === "equals" || kind === "quotes") continue;
            const [start, end] = range;
            code.append(text.slice(offset, start));
            const token = document.createElement("span");
            token.className = "wikitext-" + (tokenClasses[kind] || kind);
            if (kind === "heading" && match.groups.equals.length > 1)
                token.classList.add("wikitext-subheading");
            if (kind === "emphasis") {
                if (match.groups.quotes.length === 3)
                    token.classList.remove("wikitext-emphasis");
                if (match.groups.quotes.length >= 3)
                    token.classList.add("wikitext-strong");
            }
            token.textContent = text.slice(start, end);
            code.append(token);
            offset = end;
        }
    }
    code.append(text.slice(offset));
    return code;
}

/** Color a snippet in place or a draft in a selectable preview. */
function highlightSource(source) {
    if (manualSources.has(source) || previews.has(source) || highlightedSnippets.has(source) ||
            source.closest("details:not([open])")) return;
    if (source.matches("pre[data-wikitext]")) {
        source.replaceChildren(highlightedCode(source.textContent));
        highlightedSnippets.add(source);
        return;
    }
    const preview = document.createElement("pre");
    preview.className = "wikitext-preview";
    preview.tabIndex = 0;
    for (const attribute of ["aria-labelledby", "aria-label", "lang", "dir"]) {
        const value = source.getAttribute(attribute);
        if (value) preview.setAttribute(attribute, value);
    }
    preview.append(highlightedCode(source.value));
    source.after(preview);
    source.classList.add("wikitext-highlighted");
    previews.set(source, preview);
}

/** Show the original textarea for the clipboard fallback. */
export function showWikitextSource(source) {
    manualSources.add(source);
    const preview = previews.get(source);
    if (preview) {
        preview.remove();
        previews.delete(source);
        source.classList.remove("wikitext-highlighted");
    }
}

function highlightOpenedDetails({ target }) {
    if (target.matches?.("details[open]")) target.querySelectorAll(sourceSelector).forEach(highlightSource);
}

/** Highlight visible snippets and defer work on collapsed drafts. */
export function initializeWikitext(root = document) {
    const sources = root.querySelectorAll(sourceSelector);
    if (!sources.length) return;
    sources.forEach(highlightSource);
    document.addEventListener("toggle", highlightOpenedDetails, true);
}

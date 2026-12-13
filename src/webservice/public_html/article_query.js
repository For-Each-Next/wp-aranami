/** Edit and pre-check a saved-data Article List query. */
import { runQualityDirectoryRequest } from "./page_fragments.js";

const pagePredicates = ["cat", "tl", "link", "backlink"];
const sitePredicates = [...pagePredicates, "wp", "class", "imp"];
const datePredicates = ["created", "last_edit"];
const predicates = [...sitePredicates, "has_wiki", ...datePredicates, "author"];
const operators = ["and", "or", "not"];

function element(tag, text, className) {
    const item = document.createElement(tag);
    if (text !== undefined) item.textContent = text;
    if (className) item.className = className;
    return item;
}

function button(label, action, primary = false) {
    const item = element("button", label, primary
        ? "cdx-button cdx-button--action-progressive cdx-button--weight-primary"
        : "cdx-button");
    item.type = "button";
    item.addEventListener("click", action);
    return item;
}

function select(label, items, current, change) {
    const item = element("select", undefined, "cdx-select");
    item.setAttribute("aria-label", label);
    for (const [key, name] of items) {
        const option = element("option", name);
        option.value = key;
        item.append(option);
    }
    item.value = current;
    item.addEventListener("change", () => change(item.value));
    return item;
}

function field(label, control) {
    const wrapper = element("label", undefined, "form-field");
    wrapper.append(element("span", label), control);
    return wrapper;
}

function input(value, change, type = "text") {
    const item = element("input", undefined, "cdx-text-input__input");
    item.type = type;
    item.value = value ?? "";
    if (type === "number") {
        item.min = "0";
        item.max = "5";
        item.step = "1";
    } else if (type === "text") item.maxLength = 255;
    item.addEventListener("input", () => change(item.value));
    return item;
}

function checkbox(label) {
    const item = element("input");
    item.type = "checkbox";
    item.checked = true;
    const wrapper = element("label", undefined, "article-query-toggle");
    wrapper.append(item, document.createTextNode(label));
    return {item, wrapper};
}

function argument(value) {
    return Array.isArray(value) ? "{" + value.map(item => JSON.stringify(item)).join(", ") + "}"
        : JSON.stringify(value);
}

/** Serialize edited blocks using the server's validated expression shape. */
export function serializeArticleQuery(node) {
    if (!node) return "";
    if (node.op === "term") {
        const named = Object.entries(node.options).map(([key, value]) => key + "=" + argument(value));
        return node.name + "(" + [argument(node.value), ...named].join(", ") + ")";
    }
    const children = node.children.map(serializeArticleQuery);
    if (node.op === "not") return "~" + children[0];
    return "(" + children.join(node.op === "and" ? " & " : " | ") + ")";
}

function leaves(node) {
    if (!node) return [];
    return node.op === "term" ? [node] : node.children.flatMap(leaves);
}

function statusText(result, labels) {
    const value = result.resolved ? result.entered + " → " + result.resolved : result.entered;
    return labels[result.site] + " · " + value + " · " + labels[result.status];
}

/** Color the editable expression while preserving its literal text and offsets. */
export function queryTokens(source) {
    const tokens = [];
    let end = 0;
    for (const match of source.matchAll(/"(?:[^"\\\n]|\\[^\n])*"?|[a-z_]+|[0-9]+|[&|~=]/gu)) {
        const {index} = match;
        const [text] = match;
        if (end < index) tokens.push({text: source.slice(end, index), kind: ""});
        end = index + text.length;
        let kind = "operator";
        if (text.startsWith('"')) kind = "string";
        else if (/[0-9]/.test(text[0])) kind = "number";
        else if (predicates.includes(text) && /^\s*\(/.test(source.slice(end))) kind = "function";
        else if (/[a-z_]/.test(text[0])) kind = "name";
        tokens.push({text, kind});
    }
    if (end < source.length) tokens.push({text: source.slice(end), kind: ""});
    return tokens;
}

/** Connect the two editors to the confirmed directory selection. */
export function initializeArticleQuery(host, form, changed, initial = {}) {
    const trigger = form.querySelector("[data-article-query-open]") ?? host.querySelector("[data-article-query-open]");
    const dialog = trigger && document.getElementById(trigger.getAttribute("aria-controls"));
    const panel = (dialog ?? host).querySelector("[data-article-query]");
    if (!panel) return null;
    const summary = form.querySelector("[data-article-query-summary]");
    const summaryCode = summary?.querySelector("code");
    const summaryUnset = summary?.querySelector("span");
    const labels = JSON.parse(panel.dataset.articleQuery);
    const defaultSite = form.dataset?.querySite === "en" ? "en" : "zh";
    const otherSite = defaultSite === "en" ? "zh" : "en";
    const sites = [defaultSite, otherSite].map(site => [site, labels[site]]);
    const workspace = element("div", undefined, "article-query-workspace");
    const builder = element("fieldset", undefined, "form-fields form-fieldset");
    const footer = element("div", undefined, "article-query-footer form-fields");
    const functions = element("div", undefined, "article-query-actions article-query-functions");
    functions.setAttribute("role", "group");
    functions.setAttribute("aria-label", labels.functions || labels.add);
    for (const name of predicates) {
        const shortcut = button(labels[name], () => insertFunction(name));
        shortcut.append(" ", element("code", name + "()"));
        functions.append(shortcut);
    }
    const blocks = element("div", undefined, "article-query-blocks");
    const code = element("textarea", undefined, "cdx-text-area__textarea article-query-code");
    code.rows = 3;
    code.maxLength = 2048;
    code.spellcheck = false;
    code.dir = "ltr";
    code.autocapitalize = "off";
    const editor = element("span", undefined, "article-query-editor");
    const highlighted = element("pre", undefined, "article-query-source");
    highlighted.setAttribute("aria-hidden", "true");
    highlighted.dir = "ltr";
    const sourceCode = element("code");
    highlighted.append(sourceCode);
    editor.append(highlighted, code);
    const feedback = element("p", undefined, "context article-query-feedback");
    feedback.setAttribute("role", "status");
    const observed = element("p", undefined, "context article-query-observed");
    observed.setAttribute("role", "status");
    const checks = element("ul", undefined, "article-query-checks");
    checks.setAttribute("aria-label", labels.precheck);
    checks.setAttribute("aria-live", "polite");
    const choices = element("div", undefined, "form-options");
    const actions = element("div", undefined, "form-actions");
    const fix = checkbox(labels.fix);
    const redirects = checkbox(labels.redirects);
    let tree = null;
    let results = [];
    let applied = initial.expression ? {
        expression: initial.expression,
        query_redirects: initial.query_redirects === true,
        query_variants: initial.query_variants === true,
        ...(initial.query_generation ? {query_generation: initial.query_generation} : {}),
    } : null;
    let pending, timer, validated;
    if (applied) {
        code.value = applied.expression;
        redirects.item.checked = applied.query_redirects;
        fix.item.checked = applied.query_variants;
        builder.disabled = true;
        showSummary();
        renderSource();
    }

    const preview = button(labels.precheck, async () => {
        if (await inspect(true) && results.length && (!dialog || dialog.open)) {
            checks.scrollIntoView({block: "start"});
        }
    });
    const run = button(labels.run, () => void apply(), true);
    choices.append(fix.wrapper, redirects.wrapper);
    actions.append(button(labels.clear, () => clear()), preview, run);
    builder.append(element("legend", labels.blocks, "visually-hidden"), functions, blocks, checks);
    footer.append(field(labels.code, editor), choices, feedback, actions);
    workspace.append(builder, footer);
    panel.append(workspace);
    if (dialog && trigger) {
        host.prepend(observed);
        trigger.addEventListener("click", () => {
            if (!dialog.open) dialog.showModal();
            if (code.value && !validated && !tree) void inspect(false);
        });
        dialog.querySelector(".ui-dialog__header__close-button")?.addEventListener("click", event => {
            event.preventDefault();
            dialog.close();
        });
        dialog.addEventListener("close", () => trigger.focus());
        const fieldset = trigger.closest("[data-analysis-advanced]");
        if (fieldset) fieldset.hidden = false;
    } else {
        workspace.append(observed);
        panel.hidden = false;
    }

    function discardChecks() {
        clearTimeout(timer);
        pending?.abort();
        validated = undefined;
        results = [];
        feedback.textContent = "";
        checks.replaceChildren();
        renderSource();
        code.removeAttribute("aria-invalid");
        for (const item of blocks.querySelectorAll("[data-query-missing]")) {
            item.removeAttribute("data-query-missing");
        }
    }

    function syncSourceScroll() {
        highlighted.scrollTop = code.scrollTop;
        highlighted.scrollLeft = code.scrollLeft;
    }

    /** Keep token colors and pre-check warnings aligned with the native editor. */
    function renderSource() {
        const missing = new Set(results.filter(result => result.status === "missing").map(result => result.start));
        const literal = [...code.value];
        const output = [];
        let start = 0;
        const append = (text, warning = false) => {
            const target = warning ? element("span") : document.createDocumentFragment();
            if (warning) target.dataset.queryStatus = "missing";
            for (const {text: value, kind} of queryTokens(text)) {
                target.append(kind ? element("span", value, "query-token-" + kind) : value);
            }
            output.push(target);
        };
        for (const term of leaves(tree)) {
            if (!missing.has(term.start)) continue;
            append(literal.slice(start, term.start).join(""));
            append(literal.slice(term.start, term.end).join(""), true);
            start = term.end;
        }
        append(literal.slice(start).join(""));
        // A final empty line takes up space in the textarea.
        if (code.value.endsWith("\n")) output.push(" ");
        sourceCode.replaceChildren(...output);
        syncSourceScroll();
    }

    function edited(render = false) {
        code.value = serializeArticleQuery(tree);
        discardChecks();
        if (render) renderBlocks();
    }

    function focusValue(term, name = "value", index = 0) {
        const item = blocks.querySelectorAll(".article-query-term")[leaves(tree).indexOf(term)];
        const inputs = item?.querySelectorAll('[data-query-values="' + name + '"] input');
        (inputs?.[index] ?? item?.querySelector("select"))?.focus();
    }

    function condition(name = "cat") {
        return {op: "term", name, value: name === "has_wiki" ? otherSite : "", options: {}};
    }

    /** Add a function to the builder and update the code. */
    function insertFunction(name) {
        const term = condition(name);
        if (!tree) tree = term;
        else if (tree.op === "and") tree.children.push(term);
        else tree = {op: "and", children: [tree, term]};
        edited(true);
        focusValue(term);
    }

    function groupSelector(node, replace) {
        return select(labels.wrap, [["", labels.wrap], ...operators.map(key => [key, labels[key]])],
            "", op => {
                if (op) replace({op, children: op === "not" ? [node] : [node, condition()]});
            });
    }

    function stringField(label, value, change) {
        return field(label, input(value, text => { change(text); edited(); }));
    }

    function valueFields(term, name, label, item, set, showMissing = false) {
        const container = element("div", undefined, "article-query-values");
        const values = Array.isArray(item) ? item : [item ?? ""];
        values.forEach((current, index) => {
            const control = input(current, value => {
                values[index] = value;
                set(values.length > 1 ? values : value);
                edited();
            });
            if (showMissing && results.some(result => result.start === term.start
                && result.entered === current && result.status === "missing")) {
                control.dataset.queryMissing = "";
                control.title = labels.missing;
            }
            const row = element("div", undefined, "article-query-value-row");
            row.append(field(label, control));
            if (values.length > 1) row.append(button(labels.remove, () => {
                values.splice(index, 1);
                set(values.length > 1 ? values : values[0]);
                edited(true);
                focusValue(term, name, Math.min(index, values.length - 1));
            }));
            container.append(row);
        });
        container.append(button(labels.add_value, () => {
            set([...values, ""]);
            edited(true);
            focusValue(term, name, values.length);
        }));
        container.dataset.queryValues = name;
        return container;
    }

    /** Keep the selected UTC precision even when a native control omits zero seconds. */
    function dateBound(label, value, change) {
        const fields = element("div", undefined, "form-fields form-columns");
        const initial = value.endsWith("Z") ? (value.length === 20 ? "second" : "minute") : "day";
        const control = input("", write, "date");
        const units = ["day", "minute", "second"].map(key => [key, labels[key]]);
        const precision = select(labels.precision, units, initial, () => { configure(control.value); write(); });
        function atPrecision(value) {
            if (!value) return "";
            const [date, time = "00:00"] = value.replace(/Z$/, "").split("T");
            if (precision.value === "day") return date;
            const clock = (time + ":00").slice(0, precision.value === "minute" ? 5 : 8);
            return date + "T" + clock;
        }
        function configure(value) {
            control.type = precision.value === "day" ? "date" : "datetime-local";
            control.step = precision.value === "minute" ? "60" : "1";
            control.max = atPrecision("9999-12-31T23:59:59");
            control.value = atPrecision(value);
        }
        function write() {
            const value = atPrecision(control.value);
            change(value && precision.value !== "day" ? value + "Z" : value);
        }
        configure(value);
        fields.append(field(labels.precision, precision), field(labels.utc_value, control));
        if (!label) return fields;
        const group = element("fieldset", undefined, "form-fieldset");
        group.append(element("legend", label), fields);
        return group;
    }

    function dateFields(form, term) {
        const bounds = term.value.split("..");
        const range = bounds.length === 2;
        const mode = select(labels.period, [["single", labels.single], ["range", labels.range]],
            range ? "range" : "single", next => {
                term.value = next === "range" ? bounds[0] + ".." : bounds[0] || bounds[1] || "";
                edited(true);
            });
        const container = element("div", undefined, "article-query-values");
        container.dataset.queryValues = "value";
        if (range) container.append(element("p", labels.open_range, "context"));
        const headings = range ? [labels.from, labels.through] : [];
        bounds.forEach((bound, index) => container.append(dateBound(headings[index], bound, value => {
            bounds[index] = value;
            term.value = bounds.join("..");
            edited();
        })));
        form.append(field(labels.period, mode), container);
    }

    function termBlock(term) {
        const form = element("div", undefined, "article-query-term");
        const {name, options} = term;
        const choose = select(labels.predicate, predicates.map(key => [key, labels[key]]), name, next => {
            term.name = next;
            if (name === "has_wiki" || next === "has_wiki" || datePredicates.includes(name) !== datePredicates.includes(next)) {
                term.value = condition(next).value;
            }
            term.options = sitePredicates.includes(next) && options.site ? {site: options.site} : {};
            edited(true);
        });
        form.append(field(labels.predicate, choose));
        function optionField(key, choices) {
            const initial = choices[0][0];
            return field(labels[key], select(labels[key], choices, options[key] ?? initial, value => {
                if (value === initial) delete options[key];
                else options[key] = value;
                edited();
            }));
        }
        if (datePredicates.includes(name)) {
            dateFields(form, term);
            return form;
        }
        if (name === "author") {
            form.append(optionField("role", [["main", labels.role_main], ["significant", labels.role_significant]]),
                valueFields(term, "value", labels.author_name, term.value, value => { term.value = value; }));
            return form;
        }
        if (name === "has_wiki") {
            form.append(field(labels.site, select(labels.site, sites, term.value, value => {
                term.value = value;
                edited();
            })));
            return form;
        }
        form.append(optionField("site", sites));
        if (pagePredicates.includes(name)) {
            form.append(optionField("on", ["main", "talk"].map(page => [page, labels[page]])));
        }
        if (name === "cat") {
            form.append(field(labels.depth, input(options.depth ?? 0, depth => {
                options.depth = Number(depth);
                edited();
            }, "number")));
        }
        form.append(valueFields(term, "value", labels.value, term.value, value => { term.value = value; }, true));
        if (name === "class" || name === "imp") {
            const project = stringField(labels.wp, options.project, value => {
                if (value.trim()) options.project = value;
                else delete options.project;
            });
            if (results.some(result => result.start === term.start && result.status === "missing")) {
                project.dataset.queryMissing = "";
                project.title = labels.missing;
            }
            form.append(project);
        }
        if (name === "wp") {
            for (const [key, label] of [["class", labels.class], ["importance", labels.imp]]) {
                form.append(valueFields(term, key, label, options[key], value => {
                    if (value === "") delete options[key];
                    else options[key] = value;
                }));
            }
        }
        return form;
    }

    function block(node, replace) {
        const item = element("div", undefined, "article-query-block");
        item.dataset.queryOp = node.op;
        const toolbar = element("div", undefined, "article-query-actions");
        if (node.op !== "term") {
            toolbar.append(select(labels.edit_group, operators.map(key => [key, labels[key]]), node.op, op => {
                if (op === "not" && node.children.length > 1) {
                    replace({op, children: [node]});
                } else {
                    node.op = op;
                    if (op !== "not" && node.children.length === 1) node.children.push(condition());
                    edited(true);
                }
            }));
        }
        toolbar.append(groupSelector(node, replace), button(labels.remove, () => replace(null)));
        item.append(toolbar);
        if (node.op === "term") item.append(termBlock(node));
        else {
            for (const [index, child] of node.children.entries()) {
                item.append(block(child, value => {
                    if (value) node.children[index] = value;
                    else node.children.splice(index, 1);
                    if (node.children.length) edited(true);
                    else replace(null);
                }));
            }
            if (node.op !== "not") item.append(button(labels.add, () => {
                node.children.push(condition());
                edited(true);
            }));
        }
        return item;
    }

    function renderBlocks() {
        const interactive = "input, select, button";
        const focus = [...blocks.querySelectorAll(interactive)].indexOf(document.activeElement);
        const startsCondition = focus === 0 && blocks.firstElementChild?.tagName === "BUTTON";
        if (tree) {
            blocks.replaceChildren(block(tree, next => { tree = next; edited(true); }));
        } else {
            blocks.replaceChildren(button(labels.add, () => { tree = condition(); edited(true); }));
        }
        if (focus >= 0) {
            const controls = blocks.querySelectorAll(interactive);
            const next = (startsCondition && blocks.querySelector('input[type="text"]'))
                || controls[Math.min(focus, controls.length - 1)];
            next?.focus();
        }
    }

    function showChecks() {
        checks.replaceChildren(...results.map(result => {
            const item = element("li", statusText(result, labels));
            item.dataset.queryStatus = result.status;
            if (!result.resolved) {
                for (const candidate of result.suggestions ?? []) {
                    item.append(" ", button(candidate, () => {
                        const term = leaves(tree).find(leaf => leaf.start === result.start);
                        if (!term) return;
                        term.value = Array.isArray(term.value)
                            ? term.value.map(value => value === result.entered ? candidate : value)
                            : candidate;
                        edited(true);
                        void inspect(true);
                    }));
                }
            }
            return item;
        }));
        renderSource();
    }

    /** Use the server parser for code edits and resolve titles on explicit checks. */
    async function inspect(precheck) {
        clearTimeout(timer);
        pending?.abort();
        const request = new AbortController();
        pending = request;
        const expression = code.value;
        const params = {
            expression,
            preview: precheck ? "1" : "0",
            redirects: redirects.item.checked ? "1" : "0",
            variants: fix.item.checked ? "1" : "0",
        };
        if (precheck) feedback.textContent = labels.loading;
        try {
            const query = (form.dataset?.queryUrl || "/article-list/query/") + "?" + new URLSearchParams(params);
            const read = async () => {
                const response = await fetch(query, {
                    credentials: "same-origin", redirect: "error",
                    signal: AbortSignal.any([request.signal, AbortSignal.timeout(15000)]),
                    headers: {Accept: "application/json"},
                });
                return {response, result: await response.json()};
            };
            const {response, result} = await (precheck ? runQualityDirectoryRequest(read, request.signal) : read());
            if (request.signal.aborted || !panel.isConnected) return null;
            if (response.status === 422 && result.query_error) {
                code.setAttribute("aria-invalid", "true");
                feedback.textContent = labels.syntax.replace("{position}", String(result.offset + 1));
                if (document.documentElement.lang === "en") feedback.textContent += " " + result.query_error;
                return null;
            }
            if (!response.ok) throw new Error("Article query unavailable");
            code.removeAttribute("aria-invalid");
            tree = result.tree;
            if (precheck) results = result.checks ?? [];
            feedback.textContent = precheck && tree && !results.length ? labels.valid : "";
            builder.disabled = false;
            renderBlocks();
            showChecks();
            validated = {expression, params};
            return validated;
        } catch {
            if (!request.signal.aborted && panel.isConnected) feedback.textContent = labels.failed;
            return null;
        }
    }

    async function apply() {
        const checked = validated?.expression === code.value ? validated : await inspect(false);
        if (!checked) return;
        const {expression, params} = checked;
        applied = expression.trim() ? {
            expression,
            query_redirects: params.redirects === "1",
            query_variants: params.variants === "1",
        } : null;
        if (!applied) observed.textContent = "";
        showSummary();
        if (dialog?.open) dialog.close();
        changed();
    }

    function showSummary() {
        if (!summaryCode || !summaryUnset) return;
        summaryCode.textContent = applied?.expression ?? "";
        summaryCode.hidden = !applied;
        summaryUnset.hidden = Boolean(applied);
    }

    function clear(notify = true) {
        tree = null;
        applied = null;
        builder.disabled = false;
        observed.textContent = "";
        edited(true);
        showSummary();
        if (notify) changed();
    }

    code.addEventListener("scroll", syncSourceScroll);
    code.addEventListener("input", () => {
        // Wait for the parsed code before allowing edits to its blocks.
        builder.disabled = true;
        discardChecks();
        timer = setTimeout(() => void inspect(false), 240);
    });
    for (const toggle of [fix.item, redirects.item]) toggle.addEventListener("change", () => {
        discardChecks();
        if (builder.disabled) void inspect(false);
    });
    renderBlocks();
    return {
        options: () => applied ?? {},
        reset() {
            fix.item.checked = redirects.item.checked = false;
            clear(false);
        },
        updated(result, options) {
            if (!result) {
                observed.textContent = "";
                return;
            }
            if (result.generation && applied && applied.expression === options?.expression &&
                    applied.query_redirects === options.query_redirects && applied.query_variants === options.query_variants) {
                applied.query_generation = result.generation;
            }
            const locale = document.documentElement.lang;
            const directory = result.source === "directory";
            let message = directory ? labels.directory : labels.unavailable;
            if (!directory && result.observed_at) {
                const time = new Intl.DateTimeFormat(locale, {
                    dateStyle: "medium", timeStyle: "short", timeZone: "UTC",
                }).format(new Date(result.observed_at)) + " UTC";
                message = labels.observed.replace("{time}", time);
            }
            if (result.unknown) {
                const unknown = result.unknown === 1 ? labels.unknown_one : labels.unknown;
                message += " " + unknown.replace("{count}", new Intl.NumberFormat(locale).format(result.unknown));
            }
            observed.textContent = message;
        },
        failed() { if (applied) feedback.textContent = labels.failed; },
    };
}

/** Combine saved matrix statistics and keep every report view in one cohort. */
import { groupedNumber, kilobyteLabel } from "./number_format.js";
import { prepareQualityActivities } from "./quality_activity.js";
import { createAdjacentPageCache, fetchQualityDirectory, qualityPageURL, tablePageWindow } from "./page_fragments.js";
export { qualityPageURL } from "./page_fragments.js";
import { pageWindow } from "./table_pager.js";
import { initializeDetailColumns, originalCells } from "./table_columns.js";

const metadataRequests = new WeakMap();
const directoryViews = new WeakMap();
const directoryCacheLimit = 3;
const directoryBatchSize = 100;
const defaultProseLinearMaximum = 25000;

/** Reuse the parsed catalog for both article controls and matrix filters. */
export function qualityMetadata(form = document.querySelector("[data-quality-matrix]")) {
    if (!form) return null;
    if (!form.qualityMetadata && form.dataset.metadata) {
        form.qualityMetadata = JSON.parse(form.dataset.metadata);
        form.qualityMetadata.authorshipIcon = form.dataset.authorshipIcon;
    }
    return form.qualityMetadata || null;
}

/** Fetch a saved catalog once, allowing a fresh attempt after any failure. */
export function loadQualityMetadata(form) {
    const saved = qualityMetadata(form);
    if (saved) return Promise.resolve(saved);
    if (metadataRequests.has(form)) return metadataRequests.get(form);
    const request = (async () => {
        const url = new URL(form.dataset.metadataUrl, location.href);
        if (url.origin !== location.origin) throw new Error("Invalid quality catalog URL");
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 30000);
        try {
            const response = await fetch(url, {
                credentials: "same-origin", redirect: "error", signal: controller.signal,
                headers: {Accept: "application/json"},
            });
            if (!response.ok || (response.url && new URL(response.url).origin !== location.origin) ||
                    !response.headers.get("content-type")?.startsWith("application/json"))
                throw new Error("Quality catalog unavailable");
            const data = await response.json();
            if (!data || ![data.cells, data.grades, data.importance].every(Array.isArray) ||
                    !data.labels || typeof data.labels !== "object" ||
                    (form.dataset.directoryUrl
                        ? !Number.isInteger(data.total)
                        : !Array.isArray(data.extra) || !data.extra.every(row => Array.isArray(row) && row.length >= 13)))
                throw new Error("Invalid quality catalog");
            data.authorshipIcon = form.dataset.authorshipIcon;
            form.qualityMetadata = data;
            return data;
        } finally {
            clearTimeout(timeout);
        }
    })();
    metadataRequests.set(form, request);
    request.catch(() => metadataRequests.delete(form));
    return request;
}


/** Read an HTML page of one author's articles for an already open dialog. */
export async function requestAuthorArticles(path, options, signal, speculative) {
    const url = qualityPageURL(path, options);
    const {result} = await fetchQualityPage(url, options, true, signal, speculative);
    return result;
}

/** Extract only the expected table and its dialogs from a bounded response. */
function readQualityTable(document, view) {
    const section = document.querySelector(`[data-quality-page="${view}"]`);
    const body = section?.querySelector("table > tbody");
    if (!body) throw new Error("Invalid article directory page");
    return {
        ...JSON.parse(section.dataset.details || "{}"),
        rows: [...body.rows],
        dialogs: [...(section.querySelector("[data-quality-dialogs]")?.children || [])],
        total: Number(section.dataset.total), page: Number(section.dataset.page),
        size: Number(section.dataset.size), html: true,
    };
}

async function readQualityResponse(url, options, html, signal, speculative, cache) {
    const response = await fetchQualityDirectory(
        url, signal, speculative, html ? "text/html" : "application/json", options.view === "authors", cache,
    );
    const type = response.headers.get("content-type");
    if (response.url) {
        const destination = new URL(response.url);
        if (destination.origin !== url.origin || destination.pathname !== url.pathname)
            throw new Error("Invalid article directory response");
    }
    if (response.status === 422 && type?.startsWith("application/json")) return response.json();
    if (!response.ok) throw new Error("Article directory unavailable");
    if (html && type?.startsWith("text/html")) return response.text();
    if (html || !type?.startsWith("application/json")) throw new Error("Invalid article directory response");
    return response.json();
}

/** Keep a returned page only when its range matches the request. */
async function fetchQualityPage(url, options, html, signal, speculative = false) {
    for (const cache of speculative ? ["default"] : ["default", "no-store"]) {
        const saved = await readQualityResponse(url, options, html, signal, speculative, cache);
        const result = directoryResponse(saved, options);
        if (result?.regex_error || result?.query_error) return {saved, result};
        if (options.view === "summary") {
            if (!Array.isArray(result?.cells) || !result.lengths?.grade || !result.lengths?.importance ||
                    !result.coverage || (options.author_totals !== false && !result.author_counts))
                throw new Error("Invalid article directory summary");
            return {saved, result};
        }
        if (!Array.isArray(result?.rows) || !Number.isSafeInteger(result.total) || result.total < 0)
            throw new Error("Invalid article directory page");
        const size = options.size ?? 10;
        const range = pageWindow(options.page ?? 1, size, result.total);
        if (result.page === range.page && result.rows.length === range.end - range.start &&
                (!result.html || result.size === size)) return {saved, result};
    }
    throw new Error("Article directory returned the wrong page");
}

/** Parse cached HTML anew so each caller owns its rows and dialogs. */
function directoryResponse(saved, {view}) {
    if (typeof saved !== "string") return saved;
    const page = new DOMParser().parseFromString(saved, "text/html");
    return readQualityTable(page, view);
}

/** Reuse recent saved pages and summaries independently of live filters. */
export async function requestQualityPage(form, selection, options, signal, {
    speculative = false, path = form.dataset.directoryUrl,
} = {}) {
    options = {...directorySelection(selection), ...options};
    const url = qualityPageURL(path, options);
    const html = form.dataset.htmlPages !== undefined && options.view !== "summary";
    if (signal || options.expression)
        return (await fetchQualityPage(url, options, html, signal, speculative)).result;
    if (!directoryViews.has(form)) directoryViews.set(form, {pages: new Map(), summaries: new Map(), requests: new Map()});
    const {pages, summaries, requests} = directoryViews.get(form);
    const cache = options.view === "summary" ? summaries : pages;
    const key = url.href;
    if (cache.has(key)) {
        const saved = cache.get(key);
        cache.delete(key);
        cache.set(key, saved);
        return directoryResponse(saved, options);
    }
    if (requests.has(key)) return directoryResponse((await requests.get(key)).saved, options);
    const request = fetchQualityPage(url, options, html);
    const shared = requests.size < directoryCacheLimit;
    if (shared) requests.set(key, request);
    try {
        const {saved, result} = await request;
        if (!result.regex_error && !result.query_error) {
            cache.set(key, saved);
            if (cache.size > directoryCacheLimit) cache.delete(cache.keys().next().value);
        }
        return result;
    } finally {
        if (shared) requests.delete(key);
    }
}

function directorySelection(selection) {
    return {cells: [...(selection?.chosen || [])].sort(), ...selection?.filters};
}

/** Copy the native cells and dialogs before the renderer changes their contents. */
function copyQualityPage(response) {
    if (!response.html) return response;
    return {
        ...response,
        rows: response.rows.map(row => row.cloneNode(true)),
        dialogs: response.dialogs.map(dialog => dialog.cloneNode(true)),
    };
}

/** Use wide batches for tables whose rows do not contain article dialogs. */
function hasDirectoryBuffer({size, view}) {
    // Chart and author-detail rows can each carry a complete article dialog.
    return ["articles", "authors", "coverage"].includes(view) && directoryBatchSize % size === 0;
}

function qualityPageTarget(entry, page, size = entry.options.size) {
    return {...entry, options: {...entry.options, page, size}};
}

function directoryBatch(offset) {
    return Math.floor(offset / directoryBatchSize) + 1;
}

/** Slice an already warmed 100-row page without copying undisplayed rows. */
function bufferedDirectoryPage(entry) {
    const {page, size} = entry.options;
    if (size === directoryBatchSize || !hasDirectoryBuffer(entry.options)) return undefined;
    return {
        target: qualityPageTarget(entry, directoryBatch((page - 1) * size), directoryBatchSize),
        select(expanded) {
            const range = pageWindow(page, size, expanded.total);
            const start = range.start % directoryBatchSize;
            return {...expanded, page: range.page, rows: expanded.rows.slice(start, start + size)};
        },
    };
}

/** Keep nearby saved results for one directory table. */
export function createQualityPager(form, {detail, controls, available} = {}) {
    const target = (options, selection = form?.qualitySelection) => ({
        path: detail?.dataset.path ?? form?.dataset.directoryUrl,
        selection,
        options: detail ? {...controls, ...options} : options,
    });
    const load = (entry, signal, speculative) => detail
        ? requestAuthorArticles(entry.path, entry.options, signal, speculative)
        : requestQualityPage(form, entry.selection, entry.options, signal, {speculative, path: entry.path});
    const cache = createAdjacentPageCache(async (entry, signal, speculative) => {
        const result = await load(entry, signal, speculative);
        if (!speculative || (!result.regex_error && !result.query_error && result.page === entry.options.page))
            return result;
    }, {
        key: entry => JSON.stringify([entry.path, directorySelection(entry.selection), entry.options]),
        identity: result => JSON.stringify([result.total, result.advanced?.generation, result.advanced?.observed_at,
            result.directory_generation]),
        lifetime: 60000,
        available,
        finishPrefetch: true,
    });

    function remember(entry, result, initial = false) {
        const {page, total} = result;
        const {size} = entry.options;
        const current = qualityPageTarget(entry, page);
        const batchSize = hasDirectoryBuffer(entry.options) ? directoryBatchSize : size;
        const {neighbors, keep} = tablePageWindow(page, size, total, batchSize, initial);
        const targetPage = item => qualityPageTarget(entry, item.page, item.size);
        cache.show(current, result, neighbors.map(targetPage), keep.map(targetPage));
    }

    return {
        pause: cache.pause,
        clear: cache.clear,
        seed(options, result) {
            if (result.total > options.size) remember(target(options), copyQualityPage(result), true);
        },
        async load(options, signal, selection) {
            const entry = target(options, selection);
            const saved = await cache.read(entry, signal, bufferedDirectoryPage(entry));
            return {
                response: copyQualityPage(saved),
                shown() {
                    if (!saved.regex_error && !saved.query_error) remember(entry, saved);
                },
            };
        },
    };
}

/** Sum observed contribution counts for the selected articles. */
export function selectedAuthorTotals(contributions, ids, weights) {
    let prose = null, bytes = null, weighted = null;
    for (const [id, characters, size] of contributions) {
        const key = String(id);
        if (!ids.has(key)) continue;
        if (characters !== null) {
            prose = (prose ?? 0) + characters;
            const weight = weights.get(key);
            if (weight != null) weighted = (weighted ?? 0) + characters * weight;
        }
        if (size !== null) bytes = (bytes ?? 0) + size;
    }
    return {prose, bytes, weighted};
}

function selectedEditCounts(byPage, ids) {
    const counts = new Map();
    const articles = new Map();
    let observed = 0;
    for (const id of ids) {
        if (!Object.hasOwn(byPage, id)) continue;
        for (const [name, count] of Object.entries(byPage[id])) {
            counts.set(name, (counts.get(name) ?? 0) + count);
            articles.set(name, (articles.get(name) ?? 0) + 1);
        }
        observed++;
    }
    return {counts, articles, observed, partial: observed < ids.size};
}

function measurementUnit(label, joined = false) {
    const unit = label.trim();
    const small = node("small", joined ? unit : " " + unit, "analysis-unit");
    small.dataset.unit = unit;
    return small;
}

function displayProse(cell, count, unit) {
    cell.textContent = count == null ? "—" : groupedNumber(count / 1000, 1);
    if (count != null) cell.append(measurementUnit(unit));
}

function renderAuthorTotals(row, {prose, bytes, weighted}, labels) {
    const proseCell = row.querySelector("[data-contributed-prose]");
    const sizeCell = row.querySelector("[data-contributed-bytes]");
    if (!proseCell || !sizeCell) return;
    const chinese = document.documentElement.lang.startsWith("zh");
    const scale = chinese ? 10000 : 1000;
    function contribution(cell, raw, value, decimals, unit) {
        cell.dataset.sort = raw ?? "";
        cell.textContent = raw == null ? "—" : groupedNumber(value / scale, decimals);
        if (raw != null) cell.append(measurementUnit(unit, true));
    }
    contribution(proseCell, prose, prose, chinese ? 2 : 1, labels.contribution_unit);
    sizeCell.dataset.sort = bytes ?? "";
    sizeCell.textContent = kilobyteLabel(bytes);
    if (bytes !== null) sizeCell.append(measurementUnit("kB"));
    const weightedCell = row.querySelector("[data-weighted-contribution]");
    if (weightedCell) {
        weightedCell.dataset.sort = weighted ?? "";
        weightedCell.textContent = weighted == null ? "—" : groupedNumber(Math.floor(weighted / 1000));
    }
}

/** Use the same confirmed grade and importance in every browse view. */
export function matchesQualitySelection(selection, grade, importance) {
    return selection.chosen.has(grade + ":" + importance);
}

/** Count and measure matching articles in a retained inline catalog. */
function filteredQualityCells(rows) {
    const cells = new Map();
    for (const row of rows) {
        if (row.dataset.cohort === "0") continue;
        const {grade, importance} = row.dataset;
        const year = Number(row.dataset.year) || null;
        const key = `${grade}:${importance}:${year}`;
        if (!cells.has(key)) cells.set(key, {grade, importance, year, pages: 0, measured: 0, histogram: new Map()});
        const cell = cells.get(key);
        cell.pages++;
        if (row.dataset.measured === "1") {
            const value = Number(originalCells(row)[6].dataset.sort);
            cell.measured++;
            cell.histogram.set(value, (cell.histogram.get(value) || 0) + 1);
        }
    }
    return Array.from(cells.values(), cell => ({
        ...cell, histogram: Array.from(cell.histogram, ([value, count]) => ({value, count})),
    }));
}

/** Recover an exact linear quantile from a saved, counted length histogram. */
export function histogramQuantile(histogram, probability) {
    const values = [...histogram].sort((a, b) => a[0] - b[0]);
    const count = values.reduce((sum, pair) => sum + pair[1], 0);
    if (!count) return null;
    const position = (count - 1) * probability;
    const at = index => {
        let offset = 0;
        for (const [value, frequency] of values) {
            offset += frequency;
            if (index < offset) return value;
        }
        return null;
    };
    const low = at(Math.floor(position));
    return low + (at(Math.ceil(position)) - low) * (position % 1);
}

/** Sample the selected cohort with Scott's bandwidth and peak normalization. */
function violinDensity(histogram, minimum, maximum, count, mean) {
    if (minimum === maximum) return [];
    const variance = histogram.reduce((sum, [value, frequency]) => sum + frequency * (value - mean) ** 2, 0) / (count - 1);
    const bandwidth = Math.sqrt(variance) * count ** -.2;
    const samplePoints = 100;
    const points = Array.from({length: samplePoints}, (_, index) => {
        const position = minimum + (maximum - minimum) * (index / (samplePoints - 1));
        const density = histogram.reduce((sum, [value, frequency]) =>
            sum + frequency * Math.exp(-.5 * ((value - position) / bandwidth) ** 2), 0);
        return [position, density];
    });
    const peak = Math.max(...points.map(([, density]) => density));
    return points.map(([position, density]) => [position, density / peak]);
}

/** Add prepared cells, retaining missing length measurements separately. */
export function combineCells(cells) {
    const histogram = new Map();
    let pages = 0, measured = 0;
    for (const cell of cells) {
        pages += cell.pages;
        measured += cell.measured;
        for (const item of cell.histogram) histogram.set(item.value, (histogram.get(item.value) || 0) + item.count);
    }
    const observed = [...histogram].filter(([, count]) => count > 0);
    const lengths = observed.map(([value]) => value);
    const count = observed.reduce((sum, [, frequency]) => sum + frequency, 0);
    const mean = count ? observed.reduce((sum, [value, frequency]) => sum + value * frequency, 0) / count : null;
    const minimum = count ? Math.min(...lengths) : null;
    const maximum = count ? Math.max(...lengths) : null;
    return {
        pages, measured, mean, minimum, maximum,
        quantiles: [.025, .16, .5, .84, .975].map(p => histogramQuantile(histogram, p)),
        quartiles: [.25, .75].map(p => histogramQuantile(histogram, p)),
        density: violinDensity(observed, minimum, maximum, count, mean),
    };
}

/** Use every observed catalog length, excluding empty histogram entries. */
export function proseLengthMaximum(cells, linearMaximum = defaultProseLinearMaximum) {
    let maximum = linearMaximum;
    for (const cell of cells) {
        for (const item of cell.histogram) {
            if (item.count > 0) maximum = Math.max(maximum, item.value);
        }
    }
    return maximum;
}

/** Place the measurement on the linear body or its compressed tail. */
export function proseLengthPosition(length, maximum, linearMaximum = defaultProseLinearMaximum) {
    if (length <= linearMaximum) return Math.max(0, length / linearMaximum * 900);
    if (maximum <= linearMaximum) return 900;
    return Math.min(1000, 900 + 100 * Math.log(length / linearMaximum) / Math.log(maximum / linearMaximum));
}

/** Read a prose measurement from the shared linear and logarithmic axis. */
export function proseLengthAt(position, maximum, linearMaximum = defaultProseLinearMaximum) {
    if (position <= 900 || maximum <= linearMaximum)
        return Math.max(0, Math.min(900, position)) / 900 * linearMaximum;
    return linearMaximum * (maximum / linearMaximum) ** ((Math.min(1000, position) - 900) / 100);
}

/** Round prose measurements to two significant digits with integer labels. */
function proseLengthLabel(value) {
    if (value === null) return "—";
    const step = value > 0 ? 10 ** Math.max(0, Math.floor(Math.log10(value)) - 1) : 1;
    return groupedNumber(Math.round(value / step) * step);
}

/** Give each percentile mark its own localized native tooltip. */
export function violinMarkerTitle(kind, value, labels) {
    const names = {minimum: "Shortest length", p25: "Lower quartile length", p50: "Median length", p75: "Upper quartile length", maximum: "Longest length", mean: "Average length"};
    const template = labels[`violin_${kind}`] || `${names[kind]} ({value} {unit})`;
    return template.replaceAll("{value}", groupedNumber(value / 1000, 1))
        .replaceAll("{unit}", labels.words || "thousand characters");
}

/** Keep article counts exact while rounding length labels for display. */
export function violinSummary(statistics, template, labels = {}) {
    if (statistics.minimum !== null && statistics.minimum === statistics.maximum) {
        const singleTemplate = labels.violin_single || "{value} characters, measured for {measured} of {pages} articles and lists.";
        return singleTemplate.replace("{value}", proseLengthLabel(statistics.minimum))
            .replace("{measured}", groupedNumber(statistics.measured))
            .replace("{pages}", groupedNumber(statistics.pages));
    }
    const values = {
        pages: groupedNumber(statistics.pages), measured: groupedNumber(statistics.measured),
        minimum: proseLengthLabel(statistics.minimum), maximum: proseLengthLabel(statistics.maximum),
        p25: proseLengthLabel(statistics.quartiles[0]), p50: proseLengthLabel(statistics.quantiles[2]), p75: proseLengthLabel(statistics.quartiles[1]),
    };
    if (statistics.measured > 1 && statistics.measured < 4 && labels.violin_range) {
        const range = labels.violin_range.replace(/\{(pages|measured|minimum|maximum)\}/g, (_, key) => values[key]);
        const mean = violinMarkerTitle("mean", statistics.mean, labels);
        const median = statistics.measured === 3 ? ` ${violinMarkerTitle("p50", statistics.quantiles[2], labels)}.` : "";
        return `${range}${median} ${mean}.`;
    }
    return template.replace(/\{(pages|measured|minimum|p25|p50|p75|maximum)\}/g, (_, key) => values[key]);
}

/** Keep year-table columns selected and the legend limited to plotted categories. */
export function qualityYearSummary(selected, grades, firstYear, lastYear, gradeGroups = {}) {
    const counts = new Map();
    for (const { year, grade, pages } of selected) {
        if (year === null) continue;
        if (!counts.has(year)) counts.set(year, new Map());
        const byGrade = counts.get(year);
        const group = gradeGroups[grade] ?? grade;
        byGrade.set(group, (byGrade.get(group) ?? 0) + pages);
    }
    const years = [];
    for (let year = firstYear; year <= lastYear; year++) {
        const totals = grades.map(grade => counts.get(year)?.get(grade.value) ?? 0);
        years.push({
            year,
            pages: totals.reduce((sum, count) => sum + count, 0),
            grades: totals,
        });
    }
    return {years, legend: grades.filter((_, index) => years.some(year => year.grades[index] > 0))};
}

const svgNamespace = "http://www.w3.org/2000/svg";
function svgNode(tag, attributes = {}, text) {
    const node = document.createElementNS(svgNamespace, tag);
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, String(value));
    if (text !== undefined) node.textContent = String(text);
    return node;
}
function node(tag, text, className) {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = String(text);
    if (className) element.className = className;
    return element;
}
function chartLink(group, value, label, year, svg = false) {
    const link = svg ? svgNode("a") : node("a");
    const anchor = document.querySelector("[data-quality-matrix]")?.dataset?.directoryAnchor || "analysis-articles";
    link.setAttribute("href", "#" + anchor);
    link.setAttribute("aria-haspopup", "dialog");
    link.setAttribute("aria-controls", "analysis-chart-articles");
    if (svg) link.setAttribute("tabindex", "0");
    else link.textContent = label;
    Object.assign(link.dataset, {chartGroup: group, chartValue: value, chartLabel: label});
    if (year !== undefined) link.dataset.chartYear = String(year);
    return link;
}
const format = value => value === null ? "—" : groupedNumber(value);

/** Label an interactive mark and make it open its exact article cohort. */
function plotLink(group, option, mark, description, year) {
    const link = chartLink(group, option.value, option.label, year, true);
    link.setAttribute("aria-label", description);
    link.append(svgNode("title", {}, description), mark);
    return link;
}

/** Draw an assessment distribution, including empty and single-group selections. */
function pieFigure(entries, group, total, caption) {
    const svg = svgNode("svg", {
        viewBox: "0 0 240 240", class: "analysis-pie", role: "group",
        "aria-label": caption, "data-analysis-pie": group === "grade" ? "class" : group,
        "data-chart-renderer": "browser",
    });
    const center = {cx: 120, cy: 120, r: 112};
    if (!total) svg.append(svgNode("circle", {...center, class: "analysis-pie-empty"}));
    let angle = -Math.PI / 2;
    const point = theta => [120 + center.r * Math.cos(theta), 120 + center.r * Math.sin(theta)].join(" ");
    for (const {option, pages} of entries) {
        const share = pages / total;
        const next = angle + 2 * Math.PI * share;
        const style = {class: "analysis-pie-slice", fill: option.color};
        const mark = share === 1
            ? svgNode("circle", {...center, ...style})
            : svgNode("path", {
                ...style,
                d: `M 120 120 L ${point(angle)} A 112 112 0 ${share > .5 ? 1 : 0} 1 ${point(next)} Z`,
            });
        const description = `${option.label} · ${format(pages)} (${(share * 100).toFixed(1)}%)`;
        svg.append(plotLink(group, option, mark, description));
        angle = next;
    }
    return svg;
}

/** Interpolate the saved density at an exact observed endpoint. */
function densityAt(points, position) {
    const index = points.findIndex(([value]) => value >= position);
    if (index < 0) return points.at(-1)[1];
    if (index === 0) return points[0][1];
    const [left, low] = points[index - 1], [right, high] = points[index];
    const fraction = (position - left) / (right - left);
    return low + fraction * (high - low);
}

/** Clip to measured bounds and normalize each shape to unit peak height. */
export function violinHeightDensity({density, minimum, maximum}) {
    if (!density.length || minimum == null || maximum <= minimum) return [];
    const support = [
        [minimum, densityAt(density, minimum)],
        ...density.filter(([length]) => length > minimum && length < maximum),
        [maximum, densityAt(density, maximum)],
    ];
    const peak = Math.max(...support.map(([, height]) => height));
    return peak > 0 ? support.map(([value, height]) => [value, height / peak]) : [];
}

/** Give the largest measured group the full height, losing 10% per decade. */
export function violinHeight(measured, maximumMeasured) {
    return measured > 0 ? 1 + Math.log10(measured / maximumMeasured) / 10 : 0;
}

/** Mirror the sampled density as a closed polygon over the observed range. */
export function violinDensityPath(density, maximum, scale = 18, linearMaximum = defaultProseLinearMaximum) {
    if (density.length < 2) return "";
    const points = density.map(([value, height]) => [(10 + proseLengthPosition(value, maximum, linearMaximum)).toFixed(3), scale * height]);
    const top = points.map(([x, height]) => `${x} ${(22 - height).toFixed(3)}`);
    const bottom = points.map(([x, height]) => `${x} ${(22 + height).toFixed(3)}`).reverse();
    return `M ${top.concat(bottom).join(" L ")} Z`;
}

/** Draw measured lengths and show one bar for a single distinct value. */
function violinFigure(summary, option, labels, maximum, maximumMeasured, linearMaximum) {
    const description = violinSummary(summary, labels.violin_summary, labels);
    const caption = option.label + " · " + description;
    const svg = svgNode("svg", {
        viewBox: "0 0 1020 44", preserveAspectRatio: "none", role: "group",
        class: "analysis-mini-violin", "aria-label": caption,
        "data-analysis-violin": option.value, "data-chart-renderer": "browser",
        "data-length-start": 10, "data-length-end": 1010,
        "data-length-linear-maximum": linearMaximum,
        "data-length-maximum": maximum, "data-length-unit": labels.words,
    });
    const x = value => 10 + proseLengthPosition(value, maximum, linearMaximum);
    const height = 18 * violinHeight(summary.measured, maximumMeasured);
    const outline = violinDensityPath(summary.density, maximum, height, linearMaximum);
    const capHeight = outline ? height / 2 : 7;
    if (outline) {
        svg.append(svgNode("path", {
            d: outline,
            class: "analysis-violin-density", fill: option.color,
        }), svgNode("line", {
            x1: x(summary.minimum), x2: x(summary.maximum), y1: 22, y2: 22, class: "analysis-violin-spine",
        }));
    }
    const markers = summary.minimum !== null && summary.minimum === summary.maximum
        ? {length: summary.minimum}
        : {minimum: summary.minimum,
            ...(summary.measured >= 4 ? {p25: summary.quartiles[0]} : {}),
            ...(summary.measured >= 3 ? {p50: summary.quantiles[2]} : {}),
            ...(summary.measured >= 4 ? {p75: summary.quartiles[1]} : {}),
            maximum: summary.maximum, mean: summary.mean};
    for (const [kind, value] of Object.entries(markers)) {
        if (value === null) continue;
        const position = x(value);
        const attributes = {"data-statistic": kind, "data-value": value};
        let mark;
        if (kind === "mean") {
            mark = svgNode("g", {
                ...attributes, class: "analysis-violin-mean",
                "data-mean-x": proseLengthPosition(value, maximum, linearMaximum),
            });
            for (const direction of [-1, 1]) {
                mark.append(svgNode("line", {x1: position - 8, x2: position + 8, y1: 22 - 3 * direction, y2: 22 + 3 * direction}));
            }
        } else if (kind === "p25" || kind === "p75") {
            mark = svgNode("line", {
                ...attributes, class: "analysis-violin-quartile", "data-percentile": kind.slice(1),
                x1: position, x2: position, y1: 19, y2: 25,
            });
        } else {
            const halfHeight = kind === "p50" ? 5 : capHeight;
            mark = svgNode("line", {
                ...attributes, class: kind === "length" ? "analysis-violin-single"
                    : kind === "p50" ? "analysis-violin-median" : "analysis-violin-extreme",
                x1: position, x2: position, y1: 22 - halfHeight, y2: 22 + halfHeight,
                ...(kind === "minimum" || kind === "maximum" ? {"data-extreme": kind} : {}),
            });
        }
        const title = kind === "length" ? description : violinMarkerTitle(kind, value, labels);
        mark.setAttribute("aria-label", title);
        if (kind !== "length") mark.dataset.markerLabel = title;
        svg.append(mark);
    }
    return svg;
}

/** Place ticks at whole numbers on a rounded annual-count scale. */
export function annualCountTicks(maximum) {
    const approximate = Math.max(1, maximum / 5);
    const magnitude = 10 ** Math.floor(Math.log10(approximate));
    const interval = [1, 2, 5, 10].map(step => step * magnitude).find(step => step >= approximate);
    const count = Math.max(1, Math.ceil(maximum / interval));
    return Array.from({length: count + 1}, (_, index) => index * interval);
}

/** Draw summed annual counts and link each stacked bar to its articles. */
function annualFigure(years, grades, caption) {
    const width = Math.max(420, 54 + years.length * 44);
    const svg = svgNode("svg", {
        viewBox: `0 0 ${width} 300`, width, height: 300, class: "analysis-year-columns",
        role: "group", "aria-label": caption, "data-chart-renderer": "browser",
    });
    const base = 260, left = 48, step = (width - left - 6) / years.length;
    const ticks = annualCountTicks(Math.max(0, ...years.map(year => year.pages)));
    const height = count => 216 * count / ticks.at(-1);
    for (const count of ticks) {
        const y = base - height(count);
        svg.append(svgNode("line", {x1: left, x2: width - 6, y1: y, y2: y,
                class: count ? "analysis-year-grid" : "analysis-year-axis"}),
            svgNode("text", {x: left - 6, y, "text-anchor": "end", "dominant-baseline": "middle",
                class: "analysis-axis-label analysis-year-count-label"}, count));
    }
    for (const [index, year] of years.entries()) {
        const x = left + step * (index + .5);
        let bottom = base;
        for (const [column, count] of year.grades.entries()) {
            if (!count) continue;
            const option = grades[column], barHeight = height(count);
            bottom -= barHeight;
            const mark = svgNode("rect", {x: x - step * .36, y: bottom, width: step * .72, height: barHeight, fill: option.color});
            svg.append(plotLink("grade", option, mark, `${year.year} · ${option.label} · ${format(count)}`, year.year));
        }
        svg.append(svgNode("text", {x, y: 280, "text-anchor": "middle", class: "analysis-axis-label"}, year.year));
        if (year.pages) svg.append(svgNode("text", {
            x, y: bottom - 5, "text-anchor": "middle", class: "analysis-column-total",
        }, format(year.pages)));
    }
    return svg;
}

/** Read exact saved marks and compute the display density. */
function savedViolin(saved, pages) {
    const summary = {
        pages, measured: saved.measured,
        minimum: saved.extrema?.find(mark => mark.kind === "minimum")?.value ?? null,
        maximum: saved.extrema?.find(mark => mark.kind === "maximum")?.value ?? null,
        mean: saved.mean ?? null, quantiles: [null, null, saved.median_characters ?? null],
        quartiles: [25, 75].map(percentile =>
            saved.quartiles?.find(mark => mark.percentile === percentile)?.value ?? null),
        density: (saved.density || []).map(({position, density}) => [position, density]),
    };
    return {...summary, density: violinHeightDensity(summary)};
}

/** Draw the default figures directly from the prepared overview. */
export function initializeQualityFigures(root, analysis, labels) {
    const maximum = analysis.length_scale_maximum;
    const linearMaximum = analysis.prose_linear_maximum ?? defaultProseLinearMaximum;
    const summaries = new Map([...analysis.grades, ...analysis.importance_totals]
        .filter(row => row.length)
        .map(row => [row.length, savedViolin(row.length, row.pages)]));
    const maximumMeasured = Math.max(0, ...Array.from(summaries.values(), summary => summary.measured));
    for (const [kind, group, rows] of [
        ["grades", "grade", analysis.grades],
        ["importance", "importance", analysis.importance_totals],
    ]) {
        const host = root.querySelector('[data-quality-chart="' + kind + '"]');
        if (!host) continue;
        const entries = rows.filter(row => row.pages > 0).map(row => ({
            option: {value: row[group], color: row.color, label: row.label},
            summary: {pages: row.pages},
        }));
        const total = entries.reduce((sum, entry) => sum + entry.summary.pages, 0);
        host.replaceChildren(pieFigure(entries, group, total, host.dataset.chartCaption));
        const byValue = new Map(rows.map(row => [row[group], row]));
        for (const cell of host.closest("figure").querySelectorAll("[data-quality-length]")) {
            const value = cell.dataset.qualityLength.slice(group.length + 1);
            const row = byValue.get(value);
            if (!row?.length) continue;
            const summary = summaries.get(row.length);
            const option = {value, label: row.label, color: row.color};
            cell.replaceChildren(violinFigure(summary, option, labels, maximum, maximumMeasured, linearMaximum));
        }
    }
    const host = root.querySelector('[data-quality-chart="years"]');
    if (!host) return;
    const colors = new Map((analysis.year_legend || []).map(row => [row.grade, row.color]));
    const grades = analysis.year_chart_grades.map(grade => ({
        ...grade, color: grade.color || colors.get(grade.value),
    }));
    const years = analysis.years.map(({year, pages, grades: counts}) => ({
        year, pages, grades: grades.map(grade => counts[grade.value] ?? 0),
    }));
    host.replaceChildren(annualFigure(years, grades, host.dataset.chartCaption));
}

const catalogPreparation = new WeakMap();
const reviewedDateGrades = new Set(["FA", "FL", "A", "AL", "GA", "Bplus"]);
const catalogFields = [
    "page_id", "title", "grade", "importance", "listed_date", "listed_oldid",
    "prose_characters", "source_bytes", "authors", "title_label", "date_label",
    "authorship", "review_url", "main_contributors", "details", "assessment_date",
    "listed_date_source", "milestone_date", "milestone_date_label", "assessment_year", "creation_year", "daily_views",
];

/** Read one saved article without constructing a directory row. */
export function catalogArticle(values) {
    return Object.fromEntries(catalogFields.map((key, index) => [key, values[index]]));
}

/** Select the table date without substituting milestones for reviewed grades. */
export function tableAssessmentDate(article) {
    if (reviewedDateGrades.has(article.grade)) {
        return article.listed_date_source === "banner" ? article.assessment_date ?? null : null;
    }
    return article.assessment_date ?? article.listed_date ?? null;
}

/** Build one light sortable record without creating table elements. */
function catalogRecord(values, data, gradeOrder, importanceOrder) {
    const article = catalogArticle(values);
    const date = tableAssessmentDate(article);
    const assessmentYear = article.assessment_year === undefined
        ? article.listed_date?.slice(0, 4) : article.assessment_year;
    const year = article.creation_year === undefined ? assessmentYear : article.creation_year;
    const cells = [null, article.title_label, gradeOrder.get(article.grade) ?? null, importanceOrder.get(article.importance) ?? null, date, (article.main_contributors || []).map(author => author.label).join(", "), article.prose_characters, article.source_bytes];
    if (data.labels?.daily_views_unit) cells.push(
        article.daily_views ?? null,
        article.details?.created?.sort ?? article.details?.created?.value ?? null,
        article.details?.latest?.sort ?? article.details?.latest?.value ?? null,
        article.details?.creator?.label ?? null,
        article.details?.last_editor?.label ?? null,
    );
    return {
        article, metadata: data,
        dataset: {pageId: String(article.page_id), title: article.title, grade: article.grade, importance: article.importance, year: String(year ?? ""), assessmentYear: assessmentYear ?? "", measured: article.prose_characters === null ? "0" : "1", cohort: "0", mainAuthors: JSON.stringify(article.authorship?.available === true ? article.authors || [] : []), mainAuthorLabels: JSON.stringify(article.authorship?.available === true ? (article.main_contributors || []).map(author => author.label) : []), significantAuthors: JSON.stringify(article.authorship?.available === true ? article.authorship.editors.map(editor => editor.name) : [])},
        cells: cells.map(value => ({dataset: {sort: value === null ? "" : String(value)}, textContent: value === null ? "" : String(value)})),
    };
}

/** Reuse the assessment ordering for every row decoded from one catalog. */
function catalogDecoder(data) {
    const order = items => new Map(items.map(({value, order}, index) =>
        [value, value === "Unassessed" || value === "Unknown" ? null : -(order ?? index)]));
    const grades = order(data.grades), importance = order(data.importance);
    return values => catalogRecord(values, data, grades, importance);
}

/** Prepare catalog records in bounded batches while native controls remain responsive. */
export function prepareCatalogRows(form) {
    const data = qualityMetadata(form);
    if (!data) return Promise.resolve([]);
    if (catalogPreparation.has(data)) return catalogPreparation.get(data);
    const request = (async () => {
        const rows = [], extra = data.extra || [];
        const decode = catalogDecoder(data);
        for (let start = 0; start < extra.length; start += 256) {
            await new Promise(resolve => setTimeout(resolve, 0));
            if (form.isConnected === false) return [];
            for (const values of extra.slice(start, start + 256)) rows.push(decode(values));
        }
        return rows;
    })();
    catalogPreparation.set(data, request);
    request.then(() => {
        if (form.isConnected === false) catalogPreparation.delete(data);
    }, () => catalogPreparation.delete(data));
    return request;
}

/** Convert only the returned page into renderable article records. */
export function directoryRows(data, rows, counterparts = {}) {
    const decode = catalogDecoder(data);
    return rows.map(values => {
        const row = decode(values);
        row.counterpart = counterparts[row.article.page_id];
        row.dataset.cohort = "1";
        return row;
    });
}

function assessmentLabel(color, text) {
    const label = node("span", undefined, "analysis-assessment-label");
    const prefix = node("span", undefined, "analysis-swatch-prefix");
    const icon = svgNode("svg", {viewBox: "0 0 12 12", width: 12, height: 12, class: "analysis-swatch", "aria-hidden": "true"});
    icon.append(svgNode("rect", {width: 12, height: 12, fill: color}));
    prefix.append(icon);
    label.append(prefix, typeof text === "string" ? document.createTextNode(text) : text);
    return label;
}

/** Build a fresh visible row with the same markup as the prepared article table. */
export function articleElement(record, chart = false) {
    if (!record.article) return record.cloneNode(true);
    const article = record.article, metadata = record.metadata, row = node("tr");
    const labels = metadata.labels;
    row.setAttribute("data-analysis-row", ""); Object.assign(row.dataset, record.dataset);
    for (const [index, cell] of Array.from(record.cells).entries()) {
        const item = node(index === 0 ? "th" : "td", cell.textContent);
        if (index === 0) item.scope = "row";
        Object.assign(item.dataset, cell.dataset);
        row.append(item);
    }
    row.cells[1].replaceChildren(articleLink(article));
    for (const [column, options, value] of [[2, metadata.grades, article.grade], [3, metadata.importance, article.importance]]) {
        const assessment = options.find(item => item.value === value);
        row.cells[column].replaceChildren(assessmentLabel(
            assessment?.article_color || assessment?.color || "#72989c",
            assessment?.article_label || assessment?.label || value,
        ));
    }
    renderAssessmentDate(row.cells[4], article, metadata);
    if (!chart) renderMainContributors(row.cells[5], article, labels);
    const info = article.details || article;
    if (article.authorship?.available || info.created || info.latest || info.activity || info.history ||
            info.prose_characters != null || info.source_bytes != null)
        row.cells[1].append(document.createTextNode(" "), articleDetailLink(article, metadata, {chart}));
    if (record.counterpart) {
        const counterpart = node("a", record.counterpart.replaceAll("_", " "), "article-query-counterpart");
        counterpart.href = "https://en.wikipedia.org/wiki/" + encodeURIComponent(record.counterpart);
        counterpart.lang = "en";
        row.cells[1].append(counterpart);
    }
    if (!chart && article.authorship?.available)
        row.cells[5].append(document.createTextNode(" "), articleDetailLink(article, metadata, {more: true}));
    displayProse(row.cells[6], article.prose_characters, labels.words);
    row.cells[7].textContent = kilobyteLabel(article.source_bytes);
    for (const column of [0, 6, 7]) row.cells[column].classList.add("analysis-number");
    if (article.source_bytes !== null) row.cells[7].append(measurementUnit("kB"));
    if (!chart && labels.daily_views_unit) {
        const cell = row.cells[8];
        cell.classList.add("analysis-number");
        cell.textContent = article.daily_views == null ? "—" : groupedNumber(article.daily_views);
        if (article.daily_views != null) cell.append(measurementUnit(article.daily_views === 1
            ? labels.daily_views_unit_one : labels.daily_views_unit));
        for (const [index, date] of [[9, info.created], [10, info.latest]]) {
            if (date) {
                const time = node("time", date.table_label ?? date.label);
                time.dateTime = date.value;
                row.cells[index].replaceChildren(time);
            } else row.cells[index].textContent = "—";
        }
        for (const [index, editor] of [[11, info.creator], [12, info.last_editor]]) {
            if (editor?.url) {
                const link = node("a", editor.label);
                link.href = editor.url;
                row.cells[index].replaceChildren(link);
            } else row.cells[index].textContent = editor?.label ?? "—";
        }
    }
    return row;
}

/** Link a saved article using its report's Wikipedia edition. */
function articleLink(article) {
    const link = node("a", article.title_label);
    const wiki = article.source_wiki || document.querySelector("[data-quality-matrix]")?.dataset?.querySite;
    const language = wiki === "enwiki" || wiki === "en" ? "en" : "zh";
    link.href = `https://${language}.wikipedia.org/wiki/${encodeURIComponent(article.title.replaceAll(" ", "_"))}`;
    if (language === "en") {
        link.lang = "en";
        link.dir = "auto";
    }
    return link;
}

function articleIcon(metadata, symbol) {
    const sprite = (metadata.authorshipIcon || "/assets/icons/report-icons.svg").split("#", 1)[0];
    const icon = svgNode("svg", {width: 16, height: 16, viewBox: "0 0 20 20", "aria-hidden": "true", focusable: "false"});
    icon.append(svgNode("use", {href: `${sprite}#${symbol}`}));
    return icon;
}

/** Render the displayed date while retaining the existing cohort year. */
function renderAssessmentDate(cell, article, metadata) {
    const labels = metadata.labels;
    const date = tableAssessmentDate(article);
    if (date) {
        const time = node("time", article.date_label);
        time.dateTime = date;
        cell.replaceChildren(time);
    } else {
        cell.replaceChildren(node("span", labels.unknown_listing, "context"));
    }
    if (article.milestone_date && article.milestone_date !== date &&
            article.milestone_date_label && labels.milestone_date_source) {
        const source = node("span", undefined, "analysis-date-source");
        source.setAttribute("role", "img");
        source.setAttribute("tabindex", "0");
        source.setAttribute("aria-label", labels.milestone_date_source.replace("{date}", article.milestone_date_label));
        source.append(articleIcon(metadata, "message-notice"));
        cell.append(source);
    }
}

/** Open article metadata, contributor evidence, or a saved grade comparison. */
export function articleDetailLink(article, metadata, {more = false, chart = false, comparison} = {}) {
    const labels = metadata.labels;
    const suffix = more ? "authorship" : comparison ? "comparison-details" : chart ? "chart-details" : "details";
    const popupId = `quality-article-${article.page_id}-${suffix}`;
    const link = node("a", undefined, "analysis-authorship-info");
    const title = (more ? labels.authorship_details : labels.article_details) || "{title}";
    link.href = `#${popupId}`;
    link.title = title.replace("{title}", article.title_label);
    link.setAttribute("aria-label", link.title);
    link.setAttribute("aria-haspopup", "dialog");
    link.setAttribute("aria-controls", popupId);
    const icon = articleIcon(metadata, "circle-ellipsis");
    if (more) icon.setAttribute("class", "analysis-more-authors");
    link.append(icon);
    link.addEventListener("click", async event => {
        if (event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        const id = link.getAttribute("aria-controls");
        if (document.getElementById(id)?.matches("dialog:not([data-catalog-authorship])")) return;
        event.preventDefault();
        event.stopPropagation();
        let dialog = document.querySelector("[data-catalog-authorship]");
        if (!dialog) {
            dialog = node("dialog");
            dialog.setAttribute("data-catalog-authorship", "");
            document.body.append(dialog);
        }
        const body = fillArticleDialog(dialog, link, article, labels, more, comparison);
        if (!more) {
            const preparation = prepareQualityActivities(dialog);
            if (preparation) await preparation;
            if (!link.isConnected || dialog.lastElementChild !== body) return;
        }
        link.focus();
        dialog.showModal();
    });
    return link;
}

/** Open the exact public evidence carried by the current row, including a prefetched page. */
export function preparedArticleDialog(link) {
    const row = link.closest("tr[data-article-popup]");
    if (!row) return null;
    const {articlePopup, pageId, title} = row.dataset;
    const labels = qualityMetadata()?.labels;
    const more = link.dataset.qualityDetail === `quality-article-${pageId}-authorship`;
    if (!labels || (!more && link.dataset.qualityDetail !== `quality-article-${pageId}-details`)) return null;
    const article = {...JSON.parse(articlePopup), page_id: pageId, title, title_label: originalCells(row)[1].dataset.sort};
    const dialog = node("dialog");
    fillArticleDialog(dialog, link, article, labels, more);
    dialog.dataset.qualityDetailUrl = link.href.split("#", 1)[0];
    return dialog;
}

function fillArticleDialog(dialog, link, article, labels, more, comparison) {
    const id = link.getAttribute("aria-controls");
    const kind = more ? "analysis-authorship-dialog" : "analysis-article-dialog";
    dialog.className = `ui-dialog page-updates ${kind}`;
    dialog.id = id;
    dialog.setAttribute("aria-labelledby", `${id}-heading`);
    const header = node("header", undefined, "ui-dialog__header");
    const heading = node("h3", link.title, "ui-dialog__header__title");
    heading.id = `${id}-heading`;
    const close = node("button", "×", "ui-button ui-dialog__header__close-button");
    close.type = "button";
    close.setAttribute("aria-label", labels.close || "Close");
    close.addEventListener("click", () => dialog.close());
    header.append(heading, close);
    const body = node("div", undefined, "ui-dialog__body");
    if (!more) renderArticleDetails(body, article, labels);
    if (comparison) {
        const fields = node("dl", undefined, "analysis-detail-fields analysis-source-comparison");
        for (const [label, content] of comparison) detailField(fields, label, content);
        body.append(fields);
    }
    const proof = more ? body : node("section", undefined, "analysis-article-contributors");
    if (!more) {
        proof.append(node("h4", labels.significant_contributors));
        body.append(proof);
    }
    renderAuthorshipDetails(proof, article.authorship, labels, more);
    dialog.replaceChildren(header, body);
    return body;
}

function detailTime(stamp, unknown) {
    if (!stamp) return node("span", unknown);
    const time = node("time", stamp.label);
    time.dateTime = stamp.value;
    if (!stamp.url) return time;
    const link = node("a");
    link.href = stamp.url;
    link.append(time);
    return link;
}

function detailField(fields, label, content) {
    const value = node("dd");
    value.append(content);
    fields.append(node("dt", label), value);
}

function renderArticleDetails(body, article, labels) {
    const details = article.details || article;
    const unknown = details.unknown || labels.unknown || "—";
    const grid = node("div", undefined, "analysis-detail-grid");
    const fields = node("dl", undefined, "analysis-detail-fields");
    detailField(fields, labels.article, articleLink(article));
    detailField(fields, labels.created, detailTime(details.created, unknown));
    detailField(fields, labels.last_edited, detailTime(details.latest, unknown));
    const prose = node("span");
    displayProse(prose, details.prose_characters, labels.words);
    detailField(fields, labels.prose, prose);
    const size = node("span", kilobyteLabel(details.source_bytes));
    if (details.source_bytes != null) size.append(measurementUnit("kB"));
    detailField(fields, labels.source_size, size);
    grid.append(fields);
    const english = article.source_wiki === "enwiki" || document.querySelector("[data-quality-matrix]")?.dataset.querySite === "en";
    if (details.activity || details.history || details.history_url) {
        const activity = node("div", undefined, "analysis-activity");
        activity.setAttribute("data-quality-edit-activity", "");
        activity.qualityEditActivity = details.activity;
        activity.dataset.activityLabel = labels.edit_history;
        if (labels.edit_tooltip) activity.dataset.editTooltip = labels.edit_tooltip;
        if (details.history_url) activity.dataset.historyUrl = details.history_url;
        if (!english && article.page_id) activity.dataset.pageId = String(article.page_id);
        if (!english || details.history !== undefined)
            activity.dataset.qualityHistory = JSON.stringify(details.history ?? null);
        if (labels.assessment_history) activity.dataset.assessmentLabel = labels.assessment_history;
        if (labels.prose_axis) activity.dataset.proseLabel = labels.prose_axis;
        if (labels.prose_unit) activity.dataset.proseUnit = labels.prose_unit;
        if (labels.prose_tooltip) activity.dataset.proseTooltip = labels.prose_tooltip;
        grid.append(activity);
    }
    body.append(grid);
    if (article.talk_url) {
        const links = node("p");
        const talk = node("a", labels.talk);
        talk.href = article.talk_url;
        links.append(talk);
        body.append(links);
    }
}

/** Show qualified main contributors without turning missing evidence into none. */
export function renderMainContributors(cell, article, labels) {
    cell.replaceChildren();
    if (article.authorship?.available !== true) {
        cell.append(node("span", labels.main_unavailable, "context"));
        return;
    }
    const contributors = article.main_contributors || [];
    if (!contributors.length) {
        const label = article.authorship.main_available === false
            ? labels.main_unavailable : labels.no_main_contributors;
        cell.append(node("span", label, "context"));
        return;
    }
    for (const contributor of contributors) {
        if (cell.childNodes.length) cell.append(document.createTextNode("、"));
        if (contributor.url) {
            const link = node("a", contributor.article_label || contributor.label);
            link.href = contributor.url;
            if (contributor.article_label) link.title = contributor.label;
            cell.append(link);
        } else cell.append(node("span", contributor.label));
    }
}

/** Distinguish unavailable evidence from a saved result with no qualifying editor. */
export function renderAuthorshipDetails(body, proof, labels, showRevision = true) {
    if (proof?.available !== true) {
        body.append(node("p", labels.authorship_unavailable, "notice"));
        return;
    }
    if (showRevision && proof.range_end?.url) {
        const evidence = node("p", undefined, "analysis-authorship-evidence");
        const revision = node("a", labels.attributed_revision);
        revision.href = proof.range_end.url;
        evidence.append(revision);
        body.append(evidence);
    }
    const table = node("table", undefined, "analysis-editor-table");
    table.setAttribute("data-no-pagination", "");
    table.append(node("caption", labels.significant_contributors, "visually-hidden"));
    const head = node("thead"), headRow = node("tr"), tbody = node("tbody");
    for (const [label, hint] of [
        ["#"], [labels.author_filter || "Contributor"],
        [labels.editor_characters, labels.editor_characters_hint],
        [labels.editor_bytes, labels.editor_bytes_hint],
        [labels.editor_share],
    ]) {
        const heading = node("th", label);
        heading.scope = "col";
        if (hint) heading.title = hint;
        headRow.append(heading);
    }
    head.append(headRow);
    function editorRow(editor, index) {
        const line = node("tr"), name = node("th");
        name.scope = "row";
        if (editor.total) {
            line.className = "analysis-editor-total";
            name.append(node("strong", editor.label));
        } else if (editor.url) {
            const link = node("a", editor.name);
            link.href = editor.url;
            name.append(link);
        } else name.textContent = editor.name || editor.label;
        const source = node("td", kilobyteLabel(editor.raw_bytes), "analysis-number");
        if (editor.raw_bytes != null) source.append(measurementUnit("kB"));
        if (editor.bytes_title) source.title = editor.bytes_title;
        const prose = node("td", undefined, "analysis-number");
        displayProse(prose, editor.prose_characters, labels.words);
        line.append(node("td", index, "analysis-number"), name, prose, source,
            node("td", editor.share_label, "analysis-number"));
        return line;
    }
    proof.editors.forEach((editor, index) => tbody.append(editorRow(editor, index + 1)));
    if (!proof.editors.length) {
        const row = node("tr"), message = node("td", labels.no_top_editors);
        message.colSpan = 5;
        row.append(message);
        tbody.append(row);
    }
    for (const editor of proof.summary_rows || []) tbody.append(editorRow(editor, editor.index));
    table.append(head, tbody);
    body.append(table);
    initializeDetailColumns(table, "editors", table);
}

/** Synchronize matrix checkboxes while leaving the applied cohort in place. */
export function initializeQualitySelection(form) {
    if (!form || form.hasAttribute("data-selection-enhanced")) return;
    form.setAttribute("data-selection-enhanced", "");
    const cells = [...form.querySelectorAll("[data-matrix-cell]")];
    const parents = [
        [form.querySelector("[data-matrix-all]"), cells],
        ...[...form.querySelectorAll("[data-matrix-group]")].map(input => [
            input, cells.filter(cell => cell.dataset.gradeGroup === input.dataset.matrixGroup),
        ]),
        ...[...form.querySelectorAll("[data-matrix-grade]")].map(input => [
            input, cells.filter(cell => cell.dataset.grade === input.dataset.matrixGrade),
        ]),
        ...[...form.querySelectorAll("[data-matrix-importance]")].map(input => [
            input, cells.filter(cell => cell.dataset.importance === input.dataset.matrixImportance),
        ]),
    ].filter(([input]) => input);
    const sync = () => {
        for (const [input, children] of parents) {
            const checked = children.filter(child => child.checked).length;
            input.checked = children.length > 0 && checked === children.length;
            input.indeterminate = checked > 0 && checked < children.length;
            if (input.dataset.matrixMixed !== undefined) {
                delete input.dataset.matrixMixed;
                input.removeAttribute("aria-describedby");
            }
        }
    };
    const status = form.querySelector("[data-matrix-status]");
    const message = form.querySelector("[data-matrix-message]");
    const edited = () => {
        form.dataset.qualitySelectionChanged = "1";
        if (message && !form.dataset.qualityChartsLoading) message.textContent = status.dataset.pending;
    };
    for (const [input, children] of parents) input.addEventListener("change", () => {
        for (const child of children) child.checked = input.checked;
        sync();
        edited();
    });
    for (const input of cells) input.addEventListener("change", () => {sync(); edited();});
    form.addEventListener("input", event => {
        if (event.target.closest(".form-fields")) edited();
    });
    form.addEventListener("quality-filters-edited", edited);
    form.addEventListener("reset", event => {
        event.preventDefault();
        if (form.dataset.qualityChartsLoading) return;
        for (const input of cells) input.checked = true;
        sync();
        form.qualityArticleFilters?.reset();
        form.requestSubmit();
    });
    if (form.dataset.directorySelection === undefined) {
        form.addEventListener("submit", event => event.preventDefault());
    }
    sync();
}

/** Refresh a connected table when the applied assessment selection changes. */
export function watchQualityCohort(host, refresh) {
    function cohortChanged() {
        if (host.isConnected) refresh();
        else document.removeEventListener("quality-cohort-change", cohortChanged);
    }
    document.addEventListener("quality-cohort-change", cohortChanged);
}

/** Use one confirmed selection for every saved summary, figure and directory. */
export function initializeQualityMatrix() {
    const form = document.querySelector("[data-quality-matrix]");
    if (!form || form.hasAttribute("data-matrix-enhanced")) return;
    const data = qualityMetadata(form);
    const apply = form.querySelector("[data-matrix-apply]");
    const reset = form.querySelector("[data-analysis-reset]");
    if (!data || !apply) return;
    const remote = Boolean(form.dataset.directoryUrl);
    const inputs = [...form.querySelectorAll("[data-matrix-cell]")];
    const rows = document.querySelector("[data-quality-analysis]")?.analysisRows || [...document.querySelectorAll("[data-analysis-row]")];
    const status = form.querySelector("[data-matrix-status]");
    const message = status.querySelector("[data-matrix-message]");
    const spinner = status.querySelector("[data-matrix-spinner]");
    const results = document.querySelector("[data-quality-results]");
    const grades = data.grades;
    const gradeGroups = data.grade_groups ?? {};
    const weights = remote ? null : new Map(rows.map(row => [
        row.dataset.pageId, data.contribution_weights?.[row.dataset.grade],
    ]));
    const key = (grade, level) => grade + ":" + level;
    const yearHost = document.querySelector('[data-quality-chart="years"]');
    const gradeHost = document.querySelector('[data-quality-chart="grades"]');
    const importanceHost = document.querySelector('[data-quality-chart="importance"]');
    const linearMaximum = data.prose_linear_maximum ?? defaultProseLinearMaximum;
    const maximum = data.length_scale_maximum ?? proseLengthMaximum(data.cells, linearMaximum);
    const pagedAuthors = Boolean(document.querySelector("[data-author-total]"));
    const authorRows = (pagedAuthors ? [] : [...document.querySelectorAll("[data-matrix-author]")]).map(row => {
        const link = originalCells(row)[2].querySelector("a");
        return {
            row, link,
            unit: link.querySelector(".analysis-unit")?.dataset.unit || "",
            pages: row.dataset.pageIds ? JSON.parse(row.dataset.pageIds).map(String) : null,
            contributions: row.dataset.authorContributions ? JSON.parse(row.dataset.authorContributions) : [],
        };
    });

    function distributionEntries(group, options, selected, lengths) {
        const groups = new Map();
        for (const cell of selected) {
            const value = cell[group];
            const code = group === "grade" ? gradeGroups[value] ?? value : value;
            if (!groups.has(code)) groups.set(code, []);
            groups.get(code).push(cell);
        }
        const entries = [];
        for (const option of options) {
            const cells = groups.get(option.value);
            if (!cells) continue;
            const pages = cells.reduce((sum, cell) => sum + cell.pages, 0);
            const samples = cells.filter(cell => (gradeGroups[cell.grade] ?? cell.grade) === cell.grade);
            const summary = lengths ? {
                pages: samples.reduce((sum, cell) => sum + cell.pages, 0),
                measured: samples.reduce((sum, cell) => sum + cell.measured, 0),
                minimum: null, maximum: null, mean: null,
                quartiles: [null, null], quantiles: [null, null, null], density: [],
                ...lengths[option.value],
            } : combineCells(samples);
            entries.push({option, pages, summary: {...summary, density: violinHeightDensity(summary)}});
        }
        return entries;
    }

    function renderDistribution(host, group, entries, total, maximumMeasured) {
        if (!host) return;
        const table = host.closest("figure").querySelector("table");
        const sharePattern = table.dataset.gradeShare ?? "{share}";
        const tableRows = entries.map(({option, pages, summary}) => {
            const row = node("tr"), heading = node("th");
            heading.scope = "row";
            heading.append(assessmentLabel(option.color, chartLink(group, option.value, option.label)));
            const count = node("span", undefined, "analysis-count");
            const share = (pages / total * 100).toFixed(1) + "%";
            count.append(node("span", format(pages)), node("small", sharePattern.replace("{share}", share)));
            const countCell = node("td", undefined, "analysis-number");
            countCell.append(count);
            const length = node("td", undefined, "analysis-mini-cell");
            length.dataset.qualityLength = key(group, option.value);
            length.append(summary.measured
                ? violinFigure(summary, option, data.labels, maximum, maximumMeasured, linearMaximum)
                : node("span", "—", "analysis-violin-placeholder"));
            row.append(heading, countCell, length);
            return row;
        });
        table.tBodies[0].replaceChildren(...tableRows);
        host.replaceChildren(pieFigure(entries, group, total, chartCaption(host)));
    }

    function chartCaption(host) {
        return host.dataset.chartCaption || host.querySelector("svg")?.getAttribute("aria-label") || "";
    }

    function renderYears(selected, selectedGrades) {
        if (!yearHost) return;
        const {years, legend} = qualityYearSummary(selected, selectedGrades, data.first_year ?? 2009, data.last_year, gradeGroups);
        const legendList = document.querySelector(".analysis-legend");
        if (legendList) legendList.replaceChildren(...legend.map(grade => {
            const item = node("li");
            item.append(assessmentLabel(grade.color, grade.label));
            return item;
        }));
        yearHost.replaceChildren(annualFigure(years, selectedGrades, chartCaption(yearHost)));
    }

    const distributionGrades = data.distribution_grades ?? [...grades].sort((left, right) =>
        (left.distribution_order ?? left.order) - (right.distribution_order ?? right.order));
    function render(selection, summary, drawFigures = true) {
        const ids = new Set();
        form.qualitySelection = selection;
        const localFilter = !summary && form.qualityArticleFilters?.matcher(selection.filters);
        let incomplete = summary?.participation_incomplete === true;
        if (summary) {
            form.qualityCoverage = summary.coverage;
        } else {
            for (const row of rows) {
                const keep = matchesQualitySelection(selection, row.dataset.grade, row.dataset.importance) &&
                    (localFilter ? localFilter(row) : true);
                if (keep === null) incomplete = true;
                row.dataset.cohort = keep ? "1" : "0";
                if (keep) ids.add(row.dataset.pageId);
            }
            form.qualitySelectedIds = ids;
            for (const row of document.querySelectorAll("[data-matrix-page]:not([data-quality-unfiltered] *)")) {
                row.dataset.cohort = ids.has(row.dataset.matrixPage) ? "1" : "0";
            }
        }
        const selected = summary?.cells ?? (localFilter ? filteredQualityCells(rows) : data.cells.filter(cell =>
            matchesQualitySelection(selection, cell.grade, cell.importance)));
        const total = selected.reduce((sum, cell) => sum + cell.pages, 0);
        if (drawFigures) {
            const gradeEntries = distributionEntries("grade", distributionGrades, selected, summary?.lengths.grade);
            const importanceEntries = distributionEntries("importance", data.importance, selected, summary?.lengths.importance);
            const maximumMeasured = Math.max(0, ...[...gradeEntries, ...importanceEntries].map(({summary}) => summary.measured));
            renderDistribution(gradeHost, "grade", gradeEntries, total, maximumMeasured);
            renderDistribution(importanceHost, "importance", importanceEntries, total, maximumMeasured);
            const selectedGroups = new Set([...selection.grades].map(code => gradeGroups[code] ?? code));
            renderYears(selected, (data.distribution_grades ?? grades).filter(grade => selectedGroups.has(grade.value)));
            const undated = summary?.undated ?? selected.reduce((count, cell) =>
                count + (cell.year === null ? cell.pages : 0), 0);
            const undatedLabel = document.querySelector("[data-undated-count]");
            if (undatedLabel) {
                undatedLabel.hidden = undated === 0;
                undatedLabel.textContent = undated ? undatedLabel.dataset.label.replace("{count}", format(undated)) : "";
            }
        }

        const edits = !summary && authorRows.length && data.edit_counts
            ? selectedEditCounts(data.edit_counts, ids)
            : null;
        for (const {row, link, unit, pages, contributions} of authorRows) {
            const dialog = pages ? null : document.getElementById(link.getAttribute("aria-controls"));
            const name = row.dataset.matrixAuthor;
            const count = summary
                ? (Object.hasOwn(summary.author_counts, name) ? summary.author_counts[name] : 0)
                : (pages ? pages.filter(id => ids.has(id)).length :
                    dialog?.querySelectorAll('[data-matrix-page][data-cohort="1"]').length ?? 0);
            row.dataset.cohort = count ? "1" : "0";
            originalCells(row)[2].dataset.sort = String(count);
            const countUnit = data.labels[count === 1 ? "article_count_unit_one" : "article_count_unit"] ?? unit;
            link.replaceChildren(document.createTextNode(groupedNumber(count)), measurementUnit(countUnit));
            const significant = summary ? null : row.querySelector("[data-significant-count]");
            const significantLink = significant?.querySelector("a");
            if (significantLink) {
                const matching = new Set();
                for (const [id] of contributions) {
                    if (ids.has(String(id))) matching.add(id);
                }
                const significantUnit = data.labels[matching.size === 1 ? "article_count_unit_one" : "article_count_unit"] ?? unit;
                significant.dataset.sort = String(matching.size);
                significantLink.replaceChildren(document.createTextNode(groupedNumber(matching.size)), measurementUnit(significantUnit));
            }
            const totals = summary
                ? (Object.hasOwn(summary.author_totals || {}, name) ? summary.author_totals[name] : null)
                : selectedAuthorTotals(contributions, ids, weights);
            if (totals) renderAuthorTotals(row, totals, data.labels);
            if (edits) {
                for (const [field, counts, prefix] of [
                    ["[data-author-edit-count]", edits.counts, ""],
                    ["[data-author-edited-articles]", edits.articles, edits.partial ? "≥" : ""],
                ]) {
                    const cell = row.querySelector(field);
                    if (!cell) continue;
                    const count = edits.observed ? counts.get(name) ?? 0 : null;
                    cell.dataset.sort = count ?? "";
                    cell.textContent = count == null ? "—" : prefix + groupedNumber(count);
                }
            }
        }
        const totalNode = document.querySelector("[data-matrix-total]");
        if (totalNode) totalNode.textContent = format(total);
        document.dispatchEvent(new Event("quality-cohort-change"));
        if (drawFigures) document.dispatchEvent(new Event("quality-charts-replaced"));
        return incomplete;
    }

    function selection(checked) {
        return {
            chosen: new Set(checked.map(input => key(input.dataset.grade, input.dataset.importance))),
            grades: new Set(checked.map(input => input.dataset.grade)),
        };
    }

    async function confirm(event) {
        event.preventDefault();
        if (form.dataset.qualityChartsLoading) return;
        const controls = form.qualityArticleFilters;
        const filters = controls?.capture();
        if (controls && !filters) return;
        const chosen = selection(inputs.filter(input => input.checked));
        chosen.filters = filters;
        delete form.dataset.qualitySelectionChanged;
        const request = new AbortController();
        form.dataset.qualityChartsLoading = "1";
        form.qualitySetAuthorsLoading?.(true);
        apply.setAttribute("aria-disabled", "true");
        if (reset) reset.disabled = true;
        results?.setAttribute("aria-busy", "true");
        spinner.hidden = false;
        message.textContent = status.dataset.working;
        try {
            // Paint the progress state before combining the saved cells.
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            if (!form.isConnected) return;
            const summary = remote ? await requestQualityPage(form, chosen, {
                view: "summary", author_totals: !pagedAuthors,
            }, request.signal) : null;
            if (!form.isConnected) return;
            if (summary?.regex_error || summary?.query_error) {
                controls?.failed(summary, filters);
                message.textContent = status.dataset.failed;
                return;
            }
            if (summary?.advanced?.generation && filters) filters.query_generation = summary.advanced.generation;
            const pages = remote ? await Promise.all([
                controls?.prepare(chosen, request.signal),
                form.qualityPrepareAuthors?.(chosen, request.signal),
            ]) : [];
            if (!form.isConnected) return;
            const incomplete = render(chosen, summary);
            for (const showPage of pages) showPage?.();
            const applied = incomplete ? status.dataset.participationIncomplete || status.dataset.applied : status.dataset.applied;
            message.textContent = form.dataset.qualitySelectionChanged ? status.dataset.pending : applied;
        } catch {
            message.textContent = status.dataset.failed;
        } finally {
            request.abort();
            delete form.dataset.qualityChartsLoading;
            form.qualitySetAuthorsLoading?.(false);
            apply.removeAttribute("aria-disabled");
            if (reset) reset.disabled = false;
            results?.removeAttribute("aria-busy");
            spinner.hidden = true;
        }
    }

    const defaultGrades = new Set(grades.filter(grade => grade.checked).map(grade => grade.value));
    const defaults = selection(inputs.filter(input => defaultGrades.has(input.dataset.grade)));
    if (remote) {
        const initial = JSON.parse(form.dataset.directorySelection || "{}");
        const {cells, page, size, column, descending, ...filters} = initial;
        if (Array.isArray(cells)) {
            defaults.chosen = new Set(cells);
            defaults.grades = new Set(cells.map(cell => cell.split(":", 1)[0]));
        }
        if (Object.keys(filters).length) defaults.filters = filters;
        form.qualitySelection = defaults;
        form.qualityInitialPage = {page, size, column, descending};
    } else render(defaults, null, !gradeHost?.querySelector('svg[data-chart-renderer="prepared"]'));
    form.setAttribute("data-matrix-enhanced", "");
    form.addEventListener("submit", event => void confirm(event));
    apply.hidden = false;
    apply.disabled = false;
    if (reset) reset.disabled = false;
}

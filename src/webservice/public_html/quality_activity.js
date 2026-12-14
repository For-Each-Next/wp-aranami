/** Plot annual edits, prose lengths, and assessment history from saved observations. */
import { groupedNumber } from "./number_format.js";

const charts = new WeakMap();
const activityLayouts = new WeakMap();
const histories = new Map();
const historyLimit = 32;
const historyRetry = 8000;
const emptyHistoryRetry = 60000;
const activityWidth = 360;
const shortestYear = 365 * 24 * 60 * 60 * 1000;
const activitySelector = "[data-quality-edit-activity]";
const utcTimestamp = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)$/;
let observing = false;
let activitySizes;

function mark(tag, attributes, text) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, String(value));
    if (text !== undefined) node.textContent = text;
    return node;
}

const yearStart = year => Date.UTC(year, 0, 1);
const yearMiddle = year => Date.UTC(year, 6, 1);
const utcYear = time => new Date(time).getUTCFullYear();
const validYear = year => Number.isInteger(year) && year >= 1000 && year <= 9999;

/** Fill only gaps between the first and last saved annual observations. */
function annualActivity(chart) {
    const counts = new Map(chart.years.filter(({year, edits}) =>
        validYear(year) && Number.isSafeInteger(edits) && edits >= 0,
    ).map(({year, edits}) => [year, edits]));
    if (!counts.size) return null;
    const years = [...counts.keys()].sort((left, right) => left - right);
    const first = years[0], last = years.at(-1);
    const largest = Math.max(...counts.values());
    const peakYear = years.find(year => counts.get(year) === largest);
    const totals = Array.from({length: last - first + 1}, (_, index) => counts.get(first + index) ?? 0);
    const heights = totals.map(total => total / Math.max(1, largest));
    return {first, last, totals, heights, largest, peakYear, peakLabel: chart.peak_label || `${peakYear} · ${groupedNumber(largest)}`};
}

/** Preserve the relative edit counts in fragments prepared before annual data was available. */
function savedActivity(chart) {
    if (!chart) return null;
    if (Array.isArray(chart.years)) return annualActivity(chart);
    const {first, last, peak_year: peakYear, peak_label: peakLabel, points} = chart;
    if (![first, last, peakYear].every(validYear) || first > peakYear || last < peakYear ||
            typeof points !== "string") return null;
    const heights = points.trim().split(/\s+/).map(point => (44 - Number(point.split(",")[1])) / 40);
    if (heights.length !== last - first + 1 || heights.some(height => !Number.isFinite(height) || height < 0 || height > 1))
        return null;
    return {first, last, heights, peakYear, peakLabel};
}

function historyLocale(language) {
    if (/^zh-(hant|tw|hk)(-|$)/i.test(language)) return "zh-hant";
    return /^zh(-|$)/i.test(language) ? "zh-hans" : "en";
}

async function fetchHistory(locale, pageId) {
    const url = `/article-list/assessment-history/${locale}/${pageId}.json`;
    const response = await fetch(url, {
        credentials: "same-origin", redirect: "error", signal: AbortSignal.timeout(15000),
        headers: {Accept: "application/json"},
    });
    if (!response.ok || (response.url && new URL(response.url).origin !== location.origin) ||
            !response.headers.get("content-type")?.startsWith("application/json")) {
        throw new Error("Assessment history unavailable");
    }
    return decodeHistory(await response.json());
}

function decodeHistory(result) {
    if (!Array.isArray(result?.spans)) throw new Error("Invalid assessment history");
    const spans = result.spans.map(({start, end, grade, tooltip}) => {
        const startTime = Date.parse(start), endTime = Date.parse(end);
        if (!utcTimestamp.test(start) || !utcTimestamp.test(end) || !(startTime <= endTime) ||
                typeof grade !== "string" || !grade) throw new Error("Invalid assessment period");
        return {start, end, grade, tooltip, startTime, endTime};
    });
    spans.sort((left, right) => left.startTime - right.startTime);
    const prose = (result.prose ?? []).map(({at, count}) => {
        const time = Date.parse(at);
        if (!utcTimestamp.test(at) || !Number.isFinite(time) || !Number.isSafeInteger(count) || count < 0)
            throw new Error("Invalid revision prose length");
        return {time, count};
    }).sort((first, second) => first.time - second.time);
    const annual = Array.isArray(result.years) ? annualActivity({years: result.years}) : null;
    const created = Date.parse(result.created_at);
    return {spans, prose, annual, created, colors: result.colors, labels: result.labels};
}

/** Keep successful observations for the open page and retry temporary errors. */
function assessmentHistory(locale, pageId) {
    const key = `${locale}/${pageId}`;
    const cached = histories.get(key);
    histories.delete(key);
    if (cached && (cached.pending || Date.now() < cached.expires)) {
        histories.set(key, cached);
        return cached.request;
    }
    if (histories.size >= historyLimit) {
        const oldest = [...histories].find(([, entry]) => !entry.pending);
        if (!oldest) return null;
        histories.delete(oldest[0]);
    }
    const request = fetchHistory(locale, pageId);
    const entry = {request, pending: true};
    histories.set(key, entry);
    function settled(lifetime) {
        entry.pending = false;
        entry.expires = Date.now() + lifetime;
    }
    request.then(history => settled(hasObservations(history) ? Infinity : emptyHistoryRetry),
        () => settled(historyRetry));
    return request;
}

function hasObservations({spans, prose, annual}) {
    return spans.length || prose.length || annual;
}

/** Draw the observed talk-page banner periods at their exact UTC times. */
function assessmentTrack(svg, x, history, language, baseline) {
    const date = new Intl.DateTimeFormat(language, {
        dateStyle: "long", timeZone: "UTC",
    });
    for (const {start, end, grade, tooltip, startTime, endTime} of history.spans) {
        const label = history.labels?.[grade] || grade;
        const color = history.colors?.[grade];
        const fill = grade === "not-listed" ? "transparent" : /^#[\da-f]{6}$/i.test(color) ? color : "#72989c";
        const period = mark("rect", {
            x: x(startTime), y: baseline, width: x(endTime) - x(startTime), height: 10,
            fill,
            "data-assessment-grade": grade, "data-assessment-start": start, "data-assessment-end": end,
        });
        const title = typeof tooltip === "string" && tooltip
            ? tooltip.replace("—今（", "至今（")
            : `${label}: ${date.format(startTime)}–${date.format(endTime)}`;
        period.append(mark("title", {}, title));
        svg.append(period);
    }
}

/** Add the endpoint labels before measuring room for intermediate years. */
function axisYears(svg, first, last, x, y, yearWidth) {
    const group = mark("g", {class: "analysis-activity-years"});
    const tick = year => mark("text", {x: x(year), y, "text-anchor": "middle"}, year);
    const endpoints = first === last ? [tick(first)] : [tick(first), tick(last)];
    group.append(...endpoints);
    svg.append(group);
    return {group, first, last, endpoints, tick, yearWidth, intervals: endpoints.length - 1};
}

/** Space labels evenly across the saved years with a readable gap at the displayed width. */
function fitActivityYears(axis, unitsPerPixel) {
    const {first, last, group, endpoints, tick, labelWidth, yearWidth} = axis;
    const step = Math.max(1, Math.ceil((labelWidth + 8 * unitsPerPixel) / yearWidth));
    const intervals = Math.floor((last - first) / step);
    if (intervals === axis.intervals) return;
    const labels = [endpoints[0]];
    for (let index = 1; index < intervals; index++) {
        labels.push(tick(first + Math.round((last - first) * index / intervals)));
    }
    if (intervals) labels.push(endpoints[1]);
    group.replaceChildren(...labels);
    axis.intervals = intervals;
}

function activityTooltip(template, year, value) {
    return template.replace("{year}", year).replace("{value}", value);
}

/** Round up to an even number of nice intervals so the midpoint is whole. */
function activityMaximum(peak) {
    const approximate = Math.max(1, peak / 12);
    const magnitude = 10 ** Math.floor(Math.log10(approximate));
    const interval = [1, 2, 5, 10].map(step => step * magnitude).find(step => step >= approximate);
    const increment = 2 * interval;
    return Math.max(1, Math.ceil(peak / increment)) * increment;
}

function proseTick(count) {
    return count >= 1000 ? `${count / 1000}k` : String(count);
}

/** Center annual bars on July 1 UTC and retain zeroes within edit coverage. */
function editBars(svg, series, x, baseline, plotHeight, tooltip) {
    const {first, totals, heights, peakYear} = series;
    for (const [index, height] of heights.entries()) {
        const year = first + index;
        const left = x(yearStart(year)), right = x(yearStart(year + 1));
        const pixels = height * plotHeight, width = Math.min((right - left) * 0.7, 24);
        const bar = mark("rect", {
            x: x(yearMiddle(year)) - width / 2, y: baseline - pixels, width, height: pixels,
            "data-edit-year": year,
            ...(totals ? {"data-edit-count": totals[index]} : {}),
            class: year === peakYear ? "analysis-edit-bar is-peak" : "analysis-edit-bar",
        });
        bar.append(mark("title", {}, totals ? activityTooltip(tooltip, year, groupedNumber(totals[index])) : year));
        svg.append(bar);
    }
}

/** Smooth annual samples between their measured values without overshoot. */
function smoothPath(points) {
    const [first, ...rest] = points;
    let path = `M ${first.x},${first.y}`, previous = first;
    for (const point of rest) {
        const gap = (point.x - previous.x) / 3;
        path += ` C ${previous.x + gap},${previous.y} ${point.x - gap},${point.y} ${point.x},${point.y}`;
        previous = point;
    }
    return path;
}

/** Center one measured length per year within the saved prose history. */
function proseObservations(prose, annual, created) {
    const first = prose[0], last = prose.at(-1);
    const start = Math.max(first.time, Number.isFinite(created) ? created : first.time);
    const points = new Map([[first.time, first], [last.time, last]]);
    const markers = [];
    for (const [year, sample] of annual) {
        const midpoint = yearMiddle(year);
        const covered = start <= midpoint && midpoint <= last.time;
        points.set(covered ? midpoint : sample.time, sample);
        if (covered) markers.push({midpoint, sample});
    }
    if (points.size === 1 && !markers.length) markers.push({midpoint: first.time, sample: first});
    return {points: [...points].sort(([left], [right]) => left - right), markers};
}

/** Share the plot's exact counts with keyboard, touch and screen reader users. */
function addAnnualValues(host, series, annualProse) {
    const {annualValues, yearLabel, activityLabel, proseLabel} = host.dataset;
    const totals = series?.totals;
    if (!annualValues || !yearLabel || (!totals && !annualProse.size)) return;

    function add(parent, tag, text, className) {
        const element = document.createElement(tag);
        if (text !== undefined) element.textContent = text;
        if (className) element.className = className;
        parent.append(element);
        return element;
    }
    const details = add(host, "details", undefined, "cdx-accordion cdx-accordion--separation-minimal");
    const header = add(add(details, "summary"), "strong", undefined, "cdx-accordion__header");
    add(header, "span", annualValues, "cdx-accordion__header__title");
    const table = add(add(details, "div", undefined, "cdx-accordion__content"), "table");
    table.setAttribute("aria-label", annualValues);
    table.setAttribute("data-no-pagination", "");
    table.setAttribute("data-no-sort", "");
    const headings = add(add(table, "thead"), "tr");
    add(headings, "th", yearLabel).scope = "col";
    if (totals) add(headings, "th", activityLabel).scope = "col";
    if (annualProse.size) add(headings, "th", proseLabel).scope = "col";

    const body = add(table, "tbody");
    const years = new Set(annualProse.keys());
    if (totals) totals.forEach((_, index) => years.add(series.first + index));
    const value = count => count === undefined ? "—" : groupedNumber(count);
    for (const year of [...years].sort((a, b) => a - b)) {
        const row = add(body, "tr");
        add(row, "th", year).scope = "row";
        if (totals) add(row, "td", value(totals[year - series.first]));
        if (annualProse.size) add(row, "td", value(annualProse.get(year)?.count));
    }
}

/** Plot all available observations against one UTC year axis and independent vertical scales. */
function drawActivity(host, series, language, history = {}) {
    const {prose = [], spans = [], created} = history;
    if (!(series || prose.length || spans.length)) return null;
    const observedStart = Math.min(Number.isFinite(created) ? created : Infinity,
        prose[0]?.time ?? Infinity, spans[0]?.startTime ?? Infinity);
    const start = Math.min(observedStart, series ? yearStart(series.first) : Infinity);
    const end = Math.max(start, prose.at(-1)?.time ?? start,
        spans.length ? spans.at(-1).endTime - 1 : start, series ? yearStart(series.last) : start);
    const first = utcYear(start), last = utcYear(end);
    const from = yearStart(first), until = yearStart(last + 1);
    const left = series ? 84 : 32, right = prose.length ? 270 : 350;
    const top = 43, baseline = 147;
    const plotHeight = baseline - top;
    const x = time => left + (right - left) * (time - from) / (until - from);
    const yearX = year => x(yearMiddle(year));
    const editsLabel = host.dataset.activityLabel || "Edit count";
    const chinese = /^zh(?:-|$)/i.test(language);
    const proseUnit = host.dataset.proseUnit || (chinese ? "字" : "chars");
    const proseLabel = host.dataset.proseLabel || proseUnit;
    const assessmentLabel = host.dataset.assessmentLabel || "Assessment history";
    const range = first === last ? first : `${first}–${last}`;
    const svg = mark("svg", {
        viewBox: `0 0 ${activityWidth} ${baseline + 34}`, role: "img", "data-chart-renderer": "browser",
        "aria-label": [series && editsLabel, prose.length && proseLabel,
            spans.length && assessmentLabel, range, series?.peakLabel].filter(Boolean).join(" · "),
        ...(series ? {"data-yearly-edits-chart": ""} : {}),
        ...(prose.length ? {"data-revision-prose-chart": ""} : {}),
    });
    const scales = [];
    if (series || prose.length) {
        for (const y of [top, (top + baseline) / 2]) {
            svg.append(mark("line", {x1: left, y1: y, x2: right, y2: y, class: "analysis-activity-gridline"}));
        }
    }
    svg.append(mark("line", {x1: left, y1: baseline, x2: right, y2: baseline, class: "analysis-activity-axis"}));
    if (spans.length) assessmentTrack(svg, x, history, language, baseline);
    if (series) {
        const maximum = series.largest === undefined ? null : activityMaximum(series.largest);
        const barHeight = maximum === null ? plotHeight : plotHeight * series.largest / maximum;
        scales.push(activityScale(svg, left, top, baseline, editsLabel, maximum, groupedNumber, "edits", language));
        editBars(svg, series, x, baseline, barHeight, host.dataset.editTooltip || "Edits in {year} · {value}");
    }
    const annualProse = new Map(prose.map(sample => [utcYear(sample.time), sample]));
    if (prose.length) {
        const maximum = activityMaximum(Math.max(...prose.map(sample => sample.count)));
        scales.push(activityScale(svg, right, top, baseline, proseLabel, maximum, proseTick, "prose", language));
        const {points: observations, markers} = proseObservations(prose, annualProse, created);
        const y = count => baseline - plotHeight * count / maximum;
        const points = observations.map(([time, sample]) => ({x: x(time), y: y(sample.count)}));
        const tooltip = host.dataset.proseTooltip || (chinese ? "{year}年 {value}" : "{year} · {value}");
        if (points.length > 1) {
            const d = smoothPath(points);
            svg.append(mark("path", {d, class: "analysis-prose-underlay", "aria-hidden": "true"}),
                mark("path", {d, class: "analysis-prose-curve"}));
        }
        for (const {midpoint, sample} of markers) {
            const marker = mark("circle", {cx: x(midpoint), cy: y(sample.count), r: 2.5, "data-revision-prose": sample.count});
            const value = `${groupedNumber(sample.count)} ${proseUnit}`;
            marker.append(mark("title", {}, activityTooltip(tooltip, utcYear(sample.time), value)));
            svg.append(marker);
        }
    }
    const yearWidth = (right - left) * shortestYear / (until - from);
    const years = axisYears(svg, first, last, yearX, baseline + (spans.length ? 24 : 21), yearWidth);
    activityLayouts.set(svg, {scales, years});
    return {svg, annualProse};
}

/** Place a vertical heading outside the numeric ticks on its own side. */
function activityScale(svg, x, top, baseline, label, maximum, format, series, language) {
    const right = series === "prose";
    const labelX = right ? 348 : 12, center = (top + baseline) / 2;
    const upright = /^zh(?:-|$)/i.test(language);
    const tick = {x: x + (right ? 7 : -7), "text-anchor": right ? "start" : "end", "dominant-baseline": "middle"};
    const heading = mark("g", {transform: `translate(${labelX} 0)`});
    heading.append(mark("text", {
        x: 0, y: center, "text-anchor": "middle", "dominant-baseline": "central",
        class: `analysis-activity-${series}-label${upright ? " analysis-activity-upright" : ""}`,
        ...(upright ? {} : {transform: `rotate(${right ? 90 : -90} 0 ${center})`}),
    }, label));
    const ticks = mark("g", {});
    if (maximum !== null) {
        ticks.append(mark("text", {...tick, y: top}, format(maximum)), mark("text", {...tick, y: center}, format(maximum / 2)));
    }
    ticks.append(mark("text", {...tick, y: baseline}, format(0)));
    svg.append(heading, mark("line", {x1: x, y1: top, x2: x, y2: baseline, class: "analysis-activity-axis"}), ticks);
    return {heading, ticks, right};
}

/** Move each heading beside its widest tick once the dialog has a rendered layout. */
function positionActivityHeadings(scales) {
    const gap = 6;
    const positions = [];
    for (const {heading, ticks, right} of scales) {
        const title = heading.getBBox(), numbers = ticks.getBBox();
        if (!title.width || !numbers.width) return false;
        // The heading group includes the rotation of its text in its bounds.
        const left = right ? numbers.x + numbers.width + gap : numbers.x - gap - title.width;
        positions.push([heading, left - title.x]);
    }
    for (const [heading, x] of positions) heading.setAttribute("transform", `translate(${x} 0)`);
    return true;
}

/** Fit the viewBox to the plot and labels, then adjust year density to the available width. */
function fitActivity(host, width = host.getBoundingClientRect().width) {
    const svg = host.firstElementChild;
    const layout = activityLayouts.get(svg);
    if (!layout || !svg.isConnected || !width || width === layout.width) return;
    const {scales, years} = layout;
    if (!layout.viewWidth) {
        if (!positionActivityHeadings(scales)) return;
        const bounds = svg.getBBox();
        if (!bounds.width || !bounds.height) return;
        const padding = 4;
        const left = Math.floor(bounds.x - padding), top = Math.floor(bounds.y - padding);
        const right = Math.ceil(bounds.x + bounds.width + padding);
        const bottom = Math.ceil(bounds.y + bounds.height + padding);
        layout.viewWidth = right - left;
        svg.setAttribute("viewBox", `${left} ${top} ${layout.viewWidth} ${bottom - top}`);
        years.labelWidth = Math.max(...years.endpoints.map(label => label.getBBox().width));
    }
    fitActivityYears(years, layout.viewWidth / width);
    layout.width = width;
}

function watchActivity(host) {
    fitActivity(host);
    activitySizes?.observe(host);
}

/** Prepare the complete chart before showing the dialog. */
export function prepareQualityActivities(dialog) {
    const language = document.documentElement.lang || "en";
    const pending = [];
    for (const host of dialog.querySelectorAll(activitySelector)) {
        if (host.closest("dialog") !== dialog) continue;
        const request = prepareActivity(host, dialog, language);
        if (request) pending.push(request);
    }
    if (pending.length) return Promise.all(pending);
}

/** Reuse an assembled chart and retry unavailable inputs on a later opening. */
function prepareActivity(host, dialog, language) {
    if (charts.has(host)) {
        if (dialog.open) watchActivity(host);
        return charts.get(host);
    }
    const series = savedActivity(host.qualityEditActivity ?? JSON.parse(host.dataset.qualityEditActivity || "null"));
    function draw(history) {
        const edits = history?.annual ?? series;
        const chart = drawActivity(host, edits, language, history);
        if (!chart) return;
        host.replaceChildren(chart.svg);
        addAnnualValues(host, edits, chart.annualProse);
        if (dialog.open) watchActivity(host);
    }
    const embedded = host.dataset.qualityHistory;
    if (embedded !== undefined) {
        const saved = JSON.parse(embedded);
        draw(saved ? decodeHistory(saved) : undefined);
        charts.set(host, undefined);
        return;
    }
    const pageId = host.dataset.pageId;
    const history = /^[1-9]\d*$/.test(pageId) && assessmentHistory(historyLocale(language), pageId);
    if (!history) {
        draw();
        return;
    }
    const request = history.then(result => {
        draw(result);
        if (hasObservations(result)) charts.set(host, undefined);
        else charts.delete(host);
    }, () => {
        draw();
        charts.delete(host);
    });
    charts.set(host, request);
    return request;
}

/** Observe native, inserted and browser-created dialogs through their shared open state. */
export function initializeQualityActivities() {
    if (observing) return;
    observing = true;
    if (typeof ResizeObserver === "function") {
        activitySizes = new ResizeObserver(entries => {
            for (const {target, contentRect} of entries) {
                if (target.isConnected && target.closest("dialog")?.open) fitActivity(target, contentRect.width);
                else activitySizes.unobserve(target);
            }
        });
    }
    const observer = new MutationObserver(records => {
        for (const {target} of records) {
            if (target.nodeName === "DIALOG" && target.isConnected && target.open) prepareQualityActivities(target);
        }
    });
    observer.observe(document, {attributeFilter: ["open"], subtree: true});
    for (const dialog of document.querySelectorAll("dialog[open]")) prepareQualityActivities(dialog);
}

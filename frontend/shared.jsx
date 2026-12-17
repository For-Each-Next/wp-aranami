/** Render shared dialogs, timestamps and editor article tables. */
import { jsx, attribute, display, format, hasContent, iconHref } from "./rendering.js";
import { CdxAccordion } from "@wikimedia/codex";
import { Fragment, h } from "@vue/runtime-dom";
import { groupedNumber } from "../src/webservice/public_html/number_format.js";

/** Render the same borderless disclosures as the Jinja pages. */
export function Accordion({ label, headingLevel, separation = "none", expanded, filterPanel }, { slots }) {
    const filterDisclosure = filterPanel ? "" : undefined;
    if (!headingLevel) return (
        <details class={`cdx-accordion cdx-accordion--separation-${separation}`} open={expanded} data-filter-disclosure={filterDisclosure}>
            <summary>
                <strong class="cdx-accordion__header"><span class="cdx-accordion__header__title">{label}</span></strong>
            </summary>
            <div class="cdx-accordion__content">{slots.default()}</div>
        </details>
    );
    return h(CdxAccordion, {
        headingLevel,
        separation,
        "data-filter-disclosure": filterDisclosure,
        ...(expanded ? { open: true } : {}),
    }, {
        title: () => label,
        default: slots.default,
    });
}

/** Keep a typed page jump alongside the current page count. */
function PageNumber({ t, page = 1, total = 1, field = false }) {
    const [prefix, tail = ""] = t.quality_analysis.page_number.split("{page}");
    const [separator, suffix] = tail.split("{total}");
    const totalLabel = groupedNumber(total);
    return (
        <label class="quality-page-number">
            {prefix}<input class="cdx-text-input__input" type="number" inputmode="numeric"
                name={field ? "page" : undefined} min="1" max={total} value={page}
                required={field || undefined} aria-label={t.quality_analysis.go_to_page}
                aria-description={field ? format(t.data.page, { page, total: totalLabel }) : undefined} />
            {separator}{suffix === undefined ? null : <span data-quality-page-total="">{totalLabel}</span>}{suffix}
        </label>
    );
}

function pageActionLabels(t) {
    return [
        ["first", t.reports.first],
        ["previous", t.backlog.previous],
        ["next", t.backlog.next],
        ["last", t.reports.last],
    ];
}

export function PagerIcon({ name, assets = {} }) {
    return <span class="ui-icon" aria-hidden="true"><svg viewBox="0 0 20 20" focusable="false">
        <use href={iconHref({ assets }, "page-" + name)}></use>
    </svg></span>;
}

/** Keep the range the same width across pages of the current selection. */
function PageRange({ label, total, t }) {
    const count = total === undefined ? undefined : groupedNumber(total);
    const rangeWidth = count === undefined ? undefined : format(t.reports.page_status, {start: count, end: count, total: count});
    return (
        <span class="ui-table-pager__center" role="status" data-page-range-width={rangeWidth}>
            <span class="ui-table-pager__range">{display(label)}</span>
        </span>
    );
}

/** Render the browser-managed pager. */
export function LocalTablePager({ name, title, sizes, allLabel, hidden, t, assets }) {
    return (
        <nav class="ui-table-pager" aria-label={title} data-table-pager={name}
            data-page-status={t.reports.page_status} hidden={hidden}>
            <label class="ui-table-pager__start">
                {t.reports.page_size}{" "}
                <select>
                    {sizes.map(count => <option key={count} value={count}>{count}</option>)}
                    {allLabel && <option value="all">{display(allLabel)}</option>}
                </select>
            </label>
            <PageRange t={t} />
            <div class="ui-table-pager__end">
                {pageActionLabels(t).map(([key, label]) => (
                    <Fragment key={key}>
                        <button type="button" class="ui-button ui-button--icon-only" data-page-action={key} aria-label={label} title={label}>
                            <PagerIcon name={key} assets={assets} />
                        </button>
                        {key === "previous" ? <PageNumber t={t} /> : null}
                    </Fragment>
                ))}
            </div>
        </nav>
    );
}

/** Present bounded server pages with the same controls as local tables. */
export function TablePager({ paging, action, fields, title, css, dataset, t, assets }) {
    return (
        <nav class={`ui-table-pager ${css}`} aria-label={title} data-size={paging.size} data-failed={t.reports.page_failed}>
            <form class="page-size ui-table-pager__start" action={action} method="get">
                {HiddenFields(fields)}
                <label>
                    {t.reports.page_size}{" "}
                    <select name="size" value={paging?.size}>
                        {(paging?.size_choices ?? []).map(count => (
                            <option key={count} value={count}>{count}</option>
                        ))}
                    </select>
                </label>
            </form>
            <PageRange label={paging?.label} total={dataset ? paging?.row_count : paging?.total} t={t} />
            <div class="ui-table-pager__end">
                {pageActionLabels(t).map(([key, label]) => (
                    <Fragment key={key}>
                        {paging?.[key] ? (
                            <a href={attribute(paging[key])} aria-label={label} title={label}
                               class="ui-button ui-button--icon-only ui-button--fake-button ui-button--fake-button--enabled"
                               rel={key === "previous" ? "prev" : key === "next" ? "next" : undefined}
                               data-dataset-page={dataset ? "" : undefined}><PagerIcon name={key} assets={assets} /></a>
                        ) : (
                            <button type="button" class="ui-button ui-button--icon-only" aria-label={label} title={label} disabled>
                                <PagerIcon name={key} assets={assets} />
                            </button>
                        )}
                        {key === "previous" ? (
                            <form action={action} method="get">
                                {HiddenFields(fields)}
                                <input type="hidden" name="size" value={paging.size} />
                                <PageNumber t={t} page={paging.page} total={paging.page_count} field />
                                <button type="submit" hidden>{t.backlog.go}</button>
                            </form>
                        ) : null}
                    </Fragment>
                ))}
            </div>
        </nav>
    );
}

/** Carry the current GET selection into another form. */
export function HiddenFields(fields, excluded = []) {
    return Object.entries(fields ?? {})
        .filter(([name]) => !excluded.includes(name))
        .map(([name, value]) => (
            <input key={name} type="hidden" name={attribute(name)} value={attribute(value)} />
        ));
}

export function NewsletterDraft(context) {
    const { draft, draft_index } = context;
    const label = (
        <span id={"newsletter-code-label-" + attribute(draft_index)} lang="zh">
            {display(draft?.title)}
        </span>
    );
    return (
        <Accordion class="newsletter-code" label={label}>
            <div class="ui-text-area newsletter-text">
                <textarea
                    id={"newsletter-text-" + attribute(draft_index)}
                    class="ui-text-area__textarea"
                    aria-labelledby={
                        attribute(draft.heading_id) +
                        " newsletter-code-label-" +
                        attribute(draft_index)
                    }
                    lang="zh"
                    dir="ltr"
                    rows="8"
                    spellcheck="false"
                    data-newsletter-wikitext={""}
                    readonly
                >
                    {display(draft?.text)}
                </textarea>
            </div>
        </Accordion>
    );
}

export function popup(
    context,
    children,
    dialog_id,
    dialog_title,
    return_to,
    class_name = "",
    opened = false,
) {
    const { t } = context;
    return (
        <dialog
            id={attribute(dialog_id)}
            class={
                "ui-dialog page-updates" + (hasContent(class_name) ? " " + attribute(class_name) : "")
            }
            aria-labelledby={attribute(dialog_id) + "-heading"}
            {...(hasContent(opened) ? { open: true } : {})}
        >
            <header class="ui-dialog__header">
                <h3 id={attribute(dialog_id) + "-heading"} class="ui-dialog__header__title">
                    {display(dialog_title)}
                </h3>
                <button
                    type="button"
                    class="ui-button ui-dialog__header__close-button"
                    command="close"
                    commandfor={attribute(dialog_id)}
                    autofocus
                    aria-label={t.ops.close}
                >
                    {"×"}
                </button>
                <noscript>
                    <a href={attribute(return_to)}>{t.ops.close}</a>
                </noscript>
            </header>
            <div class="ui-dialog__body">{display(children)}</div>
        </dialog>
    );
}

export function table_labels(context) {
    return {
        "data-quality-authorship-table": "",
        "data-page-number": attribute(context.t?.quality_analysis?.page_number),
        "data-go-to-page": attribute(context.t?.quality_analysis?.go_to_page),
        "data-first": attribute(context.t?.reports?.first),
        "data-last": attribute(context.t?.reports?.last),
        "data-next": attribute(context.t?.backlog?.next),
        "data-previous": attribute(context.t?.backlog?.previous),
        "data-page-size": attribute(context.t?.reports?.page_size),
        "data-page-status": attribute(context.t?.reports?.page_status),
        "data-sort-caption": attribute(context.t?.quality_authorship?.sort_caption),
    };
}

export function SourceUpdated(context) {
    const { t, updated } = context;
    return hasContent(updated) ? (
        <p class="source-updated">
            {t.snapshot.updated} {Time(updated.time)}
        </p>
    ) : null;
}

/** Render the saved UTC label with its original timestamp when known. */
export function Time(time, { splitTime = false } = {}) {
    if (!time?.known) return time?.label ?? "";
    if (splitTime && time.label.includes(" ")) {
        const [day, clock] = time.label.split(" ", 2);
        return <time class="operation-time" datetime={time.value}><span>{day}</span>{" "}<span>{clock}</span></time>;
    }
    return <time datetime={time.value}>{time.label}</time>;
}

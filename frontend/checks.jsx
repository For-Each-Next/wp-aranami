/** Render saved consistency findings, evidence and pagination. */
import { jsx, iconHref, assetUrl, attribute, display, hasContent } from "./rendering.js";
import { Fragment } from "@vue/runtime-dom";
import { Accordion, HiddenFields, SourceUpdated } from "./shared.jsx";

export function ConsistencyFindings(context) {
    const { consistency_findings, consistency_ordered, consistency_status, start, t } = context;
    return (
        <section class="section-flat consistency-section" aria-labelledby="maintenance-consistency">
            <h2 id="maintenance-consistency">{t.consistency.heading}</h2>
            {hasContent(consistency_findings) ? (
                ((FindingsTag) => (
                    <FindingsTag
                        class={
                            "consistency-findings consistency-cards" +
                            (hasContent(consistency_ordered) ? " consistency-history-cards" : "")
                        }
                    >
                        {(consistency_findings ?? []).map((finding, findingIndex) => (
                            <Fragment key={findingIndex}>
                                {hasContent(consistency_ordered) ? (
                                    ConsistencyFinding({
                                        ...context,
                                        finding: finding,
                                        finding_ordinal: start + findingIndex,
                                    })
                                ) : (
                                    <li>
                                        {ConsistencyFinding({
                                            ...context,
                                            finding: finding,
                                        })}
                                    </li>
                                )}
                            </Fragment>
                        ))}
                    </FindingsTag>
                ))(hasContent(consistency_ordered) ? "div" : "ul")
            ) : hasContent(consistency_status?.empty) ? (
                <p>{t.consistency.empty}</p>
            ) : (
                <p>{t.backlog.empty}</p>
            )}
            {!hasContent(consistency_status?.observed_at) ||
            hasContent(consistency_status?.incomplete) ? (
                <p>{display(consistency_status?.message)}</p>
            ) : null}
            {SourceUpdated({
                ...context,
                updated: consistency_status?.updated,
            })}
        </section>
    );
}

/** Render parameter names with the interface's list separator. */
function codeList(items, language) {
    return items.map((name, index) => (
        <Fragment key={index}>
            <code>{display(name)}</code>
            {index < items.length - 1 ? (language === "en" ? ", " : "、") : null}
        </Fragment>
    ));
}

/** Render the visible, selectable wikitext for manual editing. */
function ConsistencyManualCode({ finding, language_tag, t }) {
    const preview = finding.repair_preview;
    return (
        <div class="consistency-code">
            <h5>{t.consistency.repair.manual_code}</h5>
            {preview.manual_shortened ? (
                <p class="consistency-repair-note">{t.consistency.repair.manual_shortened}</p>
            ) : null}
            <pre
                id={attribute(finding.code_id)}
                class="wikitext-preview"
                aria-label={attribute(t.consistency.repair.manual_code)}
                dir="ltr"
                tabindex="0"
                data-wikitext=""
            ><code>{display(finding.code)}</code></pre>
            {!preview.manual_shortened ? (
                <div class="consistency-copy-controls">
                    <button
                        type="button"
                        class="ui-button ui-button--action-default ui-button--weight-normal"
                        data-copy-target={attribute(finding.code_id)}
                        data-copy-success={attribute(t.consistency.code_copied)}
                        data-copy-failure={attribute(t.newsletter.copy_fallback)}
                    >
                        {t.consistency.copy_code}
                    </button>
                    <span data-copy-status="" role="status" aria-live="polite"></span>
                </div>
            ) : null}
            {!preview.manual_shortened && hasContent(finding.obsolete_parameters) ? (
                <p class="consistency-migration">
                    {t.consistency.remove_parameters}
                    {codeList(finding.obsolete_parameters, language_tag)}
                </p>
            ) : null}
            {!preview.manual_shortened && finding.legacy_dyk_count ? (
                <p class="consistency-migration">
                    {t.consistency.remove_dyk.replaceAll("{count}", String(finding.legacy_dyk_count))}
                </p>
            ) : null}
        </div>
    );
}

/** Show suggested wikitext, editor links and a collapsed comparison. */
function ConsistencyEdit(context) {
    const { finding, t } = context;
    const preview = finding?.repair_preview;
    if (!preview) return null;
    const labels = t.consistency.repair;
    const heading = `${finding.heading_id}-repair`;
    return (
        <section class="consistency-repair" aria-labelledby={heading}>
            <h4 id={heading}>{display(preview.heading)}</h4>
            <p>{display(preview.description)}</p>
            {preview.action || preview.manual_url ? (
                <div class="consistency-repair-actions">
                    {preview.action ? (
                        <a
                            href={attribute(preview.action.url)}
                            target="_blank"
                            rel="noopener"
                            class="ui-button ui-button--fake-button ui-button--fake-button--enabled ui-button--action-progressive ui-button--weight-primary consistency-review-action"
                        >{display(preview.action.label)}</a>
                    ) : null}
                    {preview.manual_url ? (
                        <a
                            href={attribute(preview.manual_url)}
                            target="_blank"
                            rel="noopener"
                            class="ui-button ui-button--fake-button ui-button--fake-button--enabled ui-button--action-default ui-button--weight-normal"
                        >{labels.edit_manually}</a>
                    ) : null}
                </div>
            ) : null}
            {finding.code ? ConsistencyManualCode(context) : null}
            {preview.changes.length || preview.detail_url ? (
                <Accordion class="consistency-repair-diff" label={labels.diff} headingLevel="h5">
                    {preview.changes.map((change, index) => (
                        <div class="consistency-repair-change" key={index}>
                            <h6>{display(change.label)}</h6>
                            <div class="consistency-repair-pair">
                                {[change.before, change.after].map(side => (
                                    <figure class="consistency-repair-value" key={side.label}>
                                        <figcaption>{display(side.label)}</figcaption>
                                        {side.code ? <pre dir="ltr"><code>{display(side.code)}</code></pre> : (
                                            <p>{display(side.empty)}</p>
                                        )}
                                    </figure>
                                ))}
                            </div>
                        </div>
                    ))}
                    {preview.detail_url ? (
                        <p class="consistency-repair-note">
                            {labels.shortened}{" "}<a href={attribute(preview.detail_url)}>{labels.complete}</a>
                        </p>
                    ) : null}
                </Accordion>
            ) : null}
        </section>
    );
}

export function ConsistencyFinding(context) {
    const { finding, finding_ordinal, language_tag, t } = context;
    return (
        <article class="consistency-card" aria-labelledby={attribute(finding?.heading_id)}>
            <header class="consistency-finding-heading">
                    <h3 id={attribute(finding?.heading_id)}>
                        {finding_ordinal !== undefined ? (
                            <>
                                <span class="consistency-ordinal">
                                    {display(finding_ordinal)}
                                    {"."}
                                </span>{" "}
                            </>
                        ) : null}
                        <bdi lang="zh">{display(finding?.article)}</bdi>
                    </h3>
                    <span class="consistency-talk">{display(finding?.talk)}</span>
            </header>
            <p class="consistency-description">{display(finding?.description)}</p>
            {hasContent(finding?.appearances) && hasContent(finding?.latest_date) ? (
                <p class="consistency-appearance-date">
                    {t.consistency.latest_appearance}{" "}
                    <time datetime={attribute(finding.latest_date)}>{display(finding.latest_date)}</time>
                </p>
            ) : null}
                    {hasContent(finding?.suggestion_note) ? (
                        <p class="consistency-description">{display(finding?.suggestion_note)}</p>
                    ) : null}
                    {ConsistencyEdit(context)}
                    {hasContent(finding?.suggestions) ? (
                        <>
                            <dl class="consistency-metrics">
                                {(finding?.suggestions ?? []).map((metric, metricIndex) => (
                                    <div key={metricIndex}>
                                        <dt>{display(metric?.label)}</dt>
                                        <dd
                                            {...(hasContent(metric?.unknown)
                                                ? {
                                                      class: "consistency-unknown",
                                                  }
                                                : {})}
                                        >
                                            {display(metric?.value)}
                                        </dd>
                                    </div>
                                ))}
                            </dl>
                            <p class="consistency-snapshot">
                                {t.consistency.snapshot_note}
                                {hasContent(finding?.snapshot_date) ? (
                                    <>
                                        {" "}
                                        <time datetime={attribute(finding?.snapshot_date)}>
                                            {display(finding?.snapshot_date)}
                                        </time>
                                        {"."}
                                    </>
                                ) : null}
                            </p>
                            <p class="consistency-snapshot">{t.consistency.quality_note}</p>
                        </>
                    ) : null}
            {ConsistencyEvidence(context)}
        </article>
    );
}

export function ConsistencyEvidence(context) {
    const { finding, t } = context;
    return (
        <div class="consistency-evidence-links">
            {hasContent(finding?.appearances) ? (
                <AppearanceList label={t.consistency.appearances} rows={finding.appearances} />
            ) : <EvidenceList label={t.consistency.check_sources} rows={finding?.evidence ?? []} />}
        </div>
    );
}

function EvidenceEvent({ row }) {
    return (
        <>
            {display(row.event_label)}
            {hasContent(row.event_date) ? (
                <>{" "}<time datetime={attribute(row.event_date)}>{display(row.event_date)}</time></>
            ) : null}
            {hasContent(row.expected_field) ? <>{" "}<code>{display(row.expected_field)}</code></> : null}
        </>
    );
}

function AppearanceList({ label, rows }) {
    return (
        <Accordion class="consistency-evidence" label={label} headingLevel="h4">
            <ol class="consistency-appearance-list">
                {rows.map((row, index) => (
                    <li key={index}>
                        <EvidenceEvent row={row} />
                        {hasContent(row.source) ? (
                            <>{" "}<bdi class="consistency-appearance-source" lang="zh">{display(row.source)}</bdi></>
                        ) : null}
                    </li>
                ))}
            </ol>
        </Accordion>
    );
}

function EvidenceList({ label, rows }) {
    return (
        <Accordion class="consistency-evidence" label={label} headingLevel="h4">
            <dl class="consistency-evidence-list">
                {rows.map((row, index) => (
                    <div key={index}>
                        <dt><EvidenceEvent row={row} /></dt>
                        <dd>
                            {hasContent(row.source) ? <bdi lang="zh">{display(row.source)}</bdi> : null}
                            {hasContent(row.source) && hasContent(row.checked) ? " · " : null}
                            {display(row.checked)}
                        </dd>
                    </div>
                ))}
            </dl>
        </Accordion>
    );
}

export function ConsistencyUserscript(context) {
    const { t } = context;
    return (
        <p class="consistency-userscript" id="consistency-userscript">
            {t.consistency.userscript_note}{" "}
            <a href={assetUrl(context, "consistency-repair.user.js")}>
                {t.consistency.userscript_install}
            </a>
        </p>
    );
}

export function MaintenancePagination(context) {
    const { first, following, last, previous, range_label, selection, t, worklist_path } = context;
    return (
        <nav class="ui-table-pager" aria-label={t.nav.checks} data-pages={context.worklist_pages} data-size={selection.limit || "10"} data-failed={t.reports.page_failed}>
            <form class="page-size ui-table-pager__start" action={attribute(worklist_path)} method="get">
                {HiddenFields(selection, ["page", "limit"])}
                <label class="visually-hidden" for="maintenance-limit">
                    {t.backlog.rows}
                </label>
                <select class="ui-select" id="maintenance-limit" name="limit">
                    {["10", "20", "50"].map((size, sizeIndex) => (
                        <option
                            key={sizeIndex}
                            value={attribute(size)}
                            {...(size === (selection?.["limit"] ?? "10") ? { selected: true } : {})}
                        >
                            {display(size)}
                        </option>
                    ))}
                </select>
                <noscript>
                    <button
                        class="ui-button ui-button--action-default ui-button--weight-normal page-size-submit"
                        type="submit"
                    >
                        {t.backlog.go}
                    </button>
                </noscript>
            </form>
            <div class="ui-table-pager__center">{display(range_label)}</div>
            <div class="ui-table-pager__end">
                {[
                    ["first", first, t.reports.first, "first"],
                    ["previous", previous, t.backlog.previous, "prev"],
                    ["next", following, t.backlog.next, "next"],
                    ["last", last, t.reports.last, "last"],
                ].map(([name, url, label, relation], nameIndex) => (
                    <Fragment key={nameIndex}>
                        {hasContent(url) ? (
                            <a
                                class="ui-button ui-button--fake-button ui-button--fake-button--enabled ui-button--icon-only ui-button--action-default ui-button--weight-quiet"
                                href={attribute(url)}
                                rel={attribute(relation)}
                                data-page={attribute(name)}
                                aria-label={attribute(label)}
                                title={attribute(label)}
                            >
                                <span class="ui-icon ui-icon--medium">
                                    <svg viewBox="0 0 20 20" aria-hidden="true">
                                        <use href={iconHref(context, "page-") + attribute(name)}></use>
                                    </svg>
                                </span>
                            </a>
                        ) : (
                            <button
                                class="ui-button ui-button--icon-only ui-button--action-default ui-button--weight-quiet"
                                type="button"
                                data-page={attribute(name)}
                                aria-label={attribute(label)}
                                title={attribute(label)}
                                disabled
                            >
                                <span class="ui-icon ui-icon--medium">
                                    <svg viewBox="0 0 20 20" aria-hidden="true">
                                        <use href={iconHref(context, "page-") + attribute(name)}></use>
                                    </svg>
                                </span>
                            </button>
                        )}
                    </Fragment>
                ))}
            </div>
        </nav>
    );
}

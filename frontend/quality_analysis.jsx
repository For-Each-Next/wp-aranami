/** Render saved assessments, charts and contributor directories. */
import { jsx, assetUrl, iconHref, attribute, display, format, hasContent, OptionalLink } from "./rendering.js";
import { Fragment } from "@vue/runtime-dom";
import { tableAssessmentDate } from "../src/webservice/public_html/quality_matrix.js";
import { Accordion, LocalTablePager, popup, table_labels } from "./shared.jsx";

/** Read the year from the saved cohort basis, including an explicit unknown. */
function articleCohortYear(article) {
    return article?.creation_year === undefined
        ? article?.assessment_year ?? ""
        : article.creation_year ?? "";
}

export function DistributionPanel(context, rows, dimension, caption) {
    const { t } = context;
    const heading = "analysis-" + dimension + "-pie-heading";
    const proseArticlesOnly = context.quality_analysis.grouped_grades;
    const shareFormat = proseArticlesOnly ? t.quality_analysis.grouped_grade_share : undefined;
    return (
        <figure class="analysis-pie-panel">
            <figcaption id={attribute(heading)} class="visually-hidden">
                {display(caption)}
            </figcaption>
            <div data-quality-chart={dimension === "class" ? "grades" : "importance"} data-chart-caption={caption} />
            <div class="table-scroll" tabindex="0" role="region" aria-labelledby={attribute(heading)}>
                <table class="analysis-pie-key" data-no-pagination="" data-prose-articles={proseArticlesOnly ? "" : undefined}
                    data-grade-share={shareFormat}>
                    <caption class="visually-hidden">{display(caption)}</caption>
                    <thead>
                        <tr>
                            <th scope="col">
                                {display(
                                    dimension === "class"
                                        ? t.quality_authorship.grade
                                        : t.quality_analysis.importance,
                                )}
                            </th>
                            <th scope="col">{t.quality_analysis.count_column}</th>
                            <th scope="col">{proseArticlesOnly ? (
                                <span class="analysis-prose-heading">
                                    {display(t.quality_analysis.length_distribution)}
                                    <span class="analysis-contribution-help" role="img" tabindex="0" aria-label={t.quality_analysis.article_prose_hint}>
                                        <svg width="16" height="16" viewBox="0 0 20 20" aria-hidden="true" focusable="false"><use href={iconHref(context, "help-notice")} /></svg>
                                    </span>
                                </span>
                            ) : display(t.quality_analysis.length_distribution)}</th>
                        </tr>
                    </thead>
                    <tbody>
                        {(rows ?? []).map((category, categoryIndex) => (
                            <tr key={categoryIndex}>
                                <th scope="row">
                                    <span class="analysis-assessment-label">
                                        <AssessmentSwatch color={category?.color} />
                                        {dimension === "class" ? (
                                            <a
                                                href="#analysis-articles"
                                                data-chart-group="grade"
                                                data-chart-value={attribute(category?.grade)}
                                                data-chart-label={attribute(category?.label)}
                                            >
                                                {display(category?.label)}
                                            </a>
                                        ) : (
                                            <a
                                                href="#analysis-articles"
                                                data-chart-group="importance"
                                                data-chart-value={attribute(category?.importance)}
                                                data-chart-label={attribute(category?.label)}
                                            >
                                                {display(category?.label)}
                                            </a>
                                        )}
                                    </span>
                                </th>
                                <td class="analysis-number">
                                    <span class="analysis-count">
                                        <span>{display(category?.count_label)}</span>
                                        <small>{display(shareFormat ? format(shareFormat, {share: category?.share_label}) : category?.share_label)}</small>
                                    </span>
                                </td>
                                <td
                                    class="analysis-mini-cell"
                                    data-quality-length={
                                        attribute(dimension === "class" ? "grade" : "importance") +
                                        ":" +
                                        attribute(
                                            dimension === "class" ? category?.grade : category?.importance,
                                        )
                                    }
                                >
                                    <span class="analysis-violin-placeholder">—</span>
                                </td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>
        </figure>
    );
}

export function QualityAnalysisContents(context) {
    const { quality_analysis, t } = context;
    const byCreation = quality_analysis?.matrix?.first_year !== undefined;
    return (
        <>
            <li>
                <a href="#analysis-overview">{t.quality_analysis.overview}</a>
                {hasContent(quality_analysis?.available) ? (
                    <ul>
                        <li>
                            <a href="#analysis-distribution">{t.quality_analysis.grades}</a>
                        </li>
                        <li>
                            <a href="#analysis-years">{byCreation ? t.quality_analysis.creation_year : t.quality_analysis.years}</a>
                        </li>
                    </ul>
                ) : null}
            </li>
            <li>
                <a href="#analysis-articles">{t.quality_analysis.articles}</a>
            </li>
            <li>
                <a href="#quality-authors">{t.quality_analysis.by_author}</a>
            </li>
        </>
    );
}

function AnalysisCheckbox({ label, input }) {
    return (
        <label class="cdx-checkbox cdx-checkbox--inline analysis-checkbox">
            <span class="cdx-checkbox__wrapper">
                <input type="checkbox" class="cdx-checkbox__input" {...input} />
                <span class="cdx-checkbox__icon" aria-hidden="true"></span>
                {label && <span class="cdx-checkbox__label">{label}</span>}
            </span>
        </label>
    );
}

function ContributionRadio({ role, label, help, icon }) {
    const id = "analysis-contribution-" + role;
    return (
        <div class="cdx-radio cdx-radio--inline analysis-contribution-radio">
            <div class="cdx-radio__wrapper">
                <input id={id} class="cdx-radio__input" type="radio" name="contribution-role" value={role}
                    aria-describedby={id + "-help"} data-analysis-author-role="" checked={role === "main"} />
                <span class="cdx-radio__icon" aria-hidden="true"></span>
                <label class="cdx-radio__label" for={id}>{label}</label>
                <span id={id + "-help"} class="analysis-contribution-help" role="img" tabindex="0" aria-label={help}>
                    <svg width="16" height="16" viewBox="0 0 20 20" aria-hidden="true" focusable="false">
                        <use href={icon} />
                    </svg>
                </span>
            </div>
        </div>
    );
}

function MatrixTable({ quality_analysis, t }) {
    const labels = t.quality_analysis;
    // Saved Vue pages created before grouping still have the original grades.
    const groups = quality_analysis.grade_groups ?? quality_analysis.matrix.grades.map(grade => ({
        value: grade.value,
        label: grade.label,
        grades: [grade],
    }));
    return (
        <div class="table-scroll" tabindex="0" role="region" aria-labelledby="analysis-assessment-filter">
            <table class="analysis-matrix" data-no-pagination="">
                <colgroup span="1"></colgroup>
                {groups.map(group => <colgroup key={group.value} span={group.grades.length}></colgroup>)}
                <thead>
                    <tr>
                        <th scope="col" rowspan="2">
                            <AnalysisCheckbox input={{"data-matrix-all": "", "aria-label": labels.select_all}} />
                        </th>
                        {groups.map(group => (
                            <th key={group.value} scope="colgroup" colspan={group.grades.length} title={group.title}>
                                <AnalysisCheckbox label={group.label} input={{
                                    "data-matrix-group": group.value,
                                    ...(group.title ? {title: group.title, "aria-label": group.title} : {}),
                                    checked: group.grades.every(grade => grade.checked),
                                }} />
                            </th>
                        ))}
                    </tr>
                    <tr>
                        {groups.flatMap(group => group.grades.map(grade => (
                            <th key={grade.value} scope="col">
                                <AnalysisCheckbox label={{
                                    article: labels.matrix_article,
                                    list: labels.matrix_list,
                                    unassessed: "-",
                                }[grade.kind] ?? grade.label} input={{
                                    "data-matrix-grade": grade.value,
                                    "aria-label": grade.label,
                                    checked: grade.checked,
                                }} />
                            </th>
                        )))}
                    </tr>
                </thead>
                <tbody>
                    {quality_analysis.matrix.importance.map(importance => (
                        <tr key={importance.value}>
                            <th scope="row">
                                <AnalysisCheckbox label={importance.label} input={{
                                    "data-matrix-importance": importance.value,
                                }} />
                            </th>
                            {groups.flatMap(group => group.grades.map(grade => (
                                <td key={grade.value}>
                                    <AnalysisCheckbox input={{
                                        "data-matrix-cell": "",
                                        "data-grade": grade.value,
                                        "data-grade-group": group.value,
                                        "data-importance": importance.value,
                                        "aria-label": importance.label + " · " + grade.label,
                                        checked: grade.checked,
                                    }} />
                                </td>
                            )))}
                        </tr>
                    ))}
                </tbody>
            </table>
        </div>
    );
}

function AssessmentMatrix(context) {
    const { t, quality_analysis } = context;
    return hasContent(quality_analysis?.matrix) ? (
        <>
          <Accordion label={t.quality_analysis.filters} headingLevel="h2" separation="outline" expanded filterPanel>
            <form
                action="/article-list/"
                method="get"
                class="analysis-selection form-layout"
                role="search"
                aria-label={t.quality_analysis.filters}
                data-quality-matrix={""}
                data-html-pages={quality_analysis.html_pages ? "" : undefined}
                data-directory-url={quality_analysis.directory_url}
                data-loading-page={quality_analysis.directory_url ? t.quality_analysis.loading_page : undefined}
                data-page-failed={quality_analysis.directory_url ? t.quality_analysis.page_failed : undefined}
                data-authorship-icon={iconHref(context, "circle-ellipsis")}
                {...(hasContent(quality_analysis?.metadata_url)
                    ? {
                          "data-metadata-url": attribute(quality_analysis?.metadata_url),
                          ...(!quality_analysis.directory_url ? {
                              "data-selected-page-ids": attribute(
                                  JSON.stringify(quality_analysis?.selected_page_ids ?? null),
                              ),
                          } : {}),
                          "data-loading": attribute(t.quality_analysis.loading_catalog),
                          "data-load-failed": attribute(t.quality_analysis.catalog_failed),
                          "data-retry": attribute(t.quality_analysis.retry),
                      }
                    : {
                          "data-metadata": attribute(JSON.stringify(quality_analysis?.matrix ?? null)),
                      })}
            >
                {hasContent(quality_analysis?.metadata_url) ? (
                    <div class="analysis-load-status">
                        <p
                            class="context"
                            data-quality-load-status={""}
                            role="status"
                            aria-live="polite"
                        ></p>
                        <button type="button" class="ui-button" data-quality-retry={""} hidden>
                            {t.quality_analysis.retry}
                        </button>
                    </div>
                ) : null}
                {ArticleFilterFields(context)}
                <fieldset class="form-fieldset">
                    <legend id="analysis-assessment-filter">
                        {quality_analysis.matrix.importance.length ? t.quality_analysis.assessment_filter : t.quality_authorship.grade}
                    </legend>
                    {MatrixTable(context)}
                </fieldset>
                {quality_analysis.directory_url && t.article_query ? (
                    <fieldset class="form-fieldset" data-analysis-advanced="" hidden>
                        <legend>{t.article_query.heading}</legend>
                        <div class="form-options analysis-advanced-options">
                            <button type="button" class="cdx-button" data-article-query-open="" aria-haspopup="dialog" aria-controls="article-query-dialog">
                                {t.article_query.set_filter}
                            </button>
                            <span data-article-query-summary="" role="status"><code dir="ltr" hidden></code><span>{t.article_query.unset}</span></span>
                        </div>
                    </fieldset>
                ) : null}
                <div class="analysis-filter-footer">
                    <p class="context" role="status" data-matrix-status=""
                        data-pending={t.quality_analysis.filters_pending}
                        data-working={t.quality_analysis.filters_working}
                        data-applied={t.quality_analysis.filters_applied}
                        data-participation-incomplete={t.quality_analysis.participation_incomplete}
                        data-failed={t.quality_analysis.filters_failed}>
                        <span class="quality-detail-loading" data-matrix-spinner="" hidden aria-hidden="true"></span>
                        <span data-matrix-message=""></span>
                    </p>
                    <div class="form-actions" data-requires-script="">
                        <button type="submit" class="cdx-button cdx-button--action-progressive cdx-button--weight-primary" data-matrix-apply="" disabled>
                            {t.quality_analysis.apply_filters}
                        </button>
                        <button type="reset" class="cdx-button" data-analysis-reset="" disabled>
                            {t.quality_analysis.reset}
                        </button>
                    </div>
                </div>
            </form>
          </Accordion>
            {quality_analysis.directory_url && t.article_query ? popup(
                context,
                <div data-article-query={JSON.stringify(t.article_query)}></div>,
                "article-query-dialog",
                t.article_query.heading,
                "#analysis-articles",
                "article-query",
            ) : null}
        </>
    ) : null;
}

function QualityOverview(context) {
    const { t, quality_analysis, quality_authorship } = context;
    const labels = t.quality_analysis;
    const byCreation = quality_analysis?.matrix?.first_year !== undefined;
    const yearHeading = byCreation ? labels.creation_year : labels.years;
    const yearIntro = byCreation ? labels.creation_years_intro : labels.years_intro;
    const yearNote = byCreation ? labels.creation_years_note : labels.years_note;
    return (
        <section id="analysis-overview" aria-labelledby="analysis-overview-heading">
            <h2 id="analysis-overview-heading">{t.quality_analysis.overview}</h2>
            {!hasContent(quality_analysis?.available) ? (
                <p class="notice">{t.quality_analysis.unavailable}</p>
            ) : (
                <>
                    <dl
                        class="analysis-summary analysis-coverage"
                        data-quality-coverage={""}
                        data-coverage-labels={attribute(
                            JSON.stringify(quality_analysis?.coverage_labels ?? null),
                        )}
                        {...(!hasContent(quality_analysis?.matrix)
                            ? {
                                  "data-coverage-comparison": attribute(
                                      JSON.stringify(quality_analysis?.assessment_comparison ?? null),
                                  ),
                              }
                            : {})}
                    >
                        {(quality_analysis?.coverage_cards ?? []).map((card, cardIndex) => (
                            <div key={cardIndex} class="analysis-coverage-card">
                                <dt>
                                    {display(card?.label)}{" "}
                                    <button
                                        type="button"
                                        class="cdx-button cdx-button--icon-only cdx-button--weight-quiet"
                                        hidden
                                        data-coverage-open={attribute(card?.key)}
                                        aria-haspopup="dialog"
                                        aria-controls="analysis-coverage-dialog"
                                        aria-label={attribute(
                                            format(t.quality_coverage.info, {
                                                label: card?.label,
                                            }),
                                        )}
                                    >
                                        <svg
                                            width="20"
                                            height="20"
                                            viewBox="0 0 20 20"
                                            aria-hidden="true"
                                            focusable="false"
                                        >
                                            <use href={iconHref(context, "circle-ellipsis")}></use>
                                        </svg>
                                    </button>
                                </dt>
                                <dd
                                    data-coverage-count={attribute(card?.key)}
                                    {...(card?.key === "total"
                                        ? {
                                              "data-matrix-total": "",
                                          }
                                        : {})}
                                >
                                    {display(card?.count)}
                                </dd>
                                <dd class="analysis-coverage-updated">
                                    <small>
                                        {hasContent(card?.updated_at) ? (
                                            <>
                                                {display(t.quality_coverage.updated)}{" "}
                                                <time datetime={attribute(card?.updated_at)}>
                                                    {display(card?.updated_label)}
                                                    {" UTC"}
                                                </time>
                                            </>
                                        ) : (
                                            display(t.quality_coverage.unknown_time)
                                        )}
                                    </small>
                                </dd>
                                {hasContent(card?.cycle_change_label) ? (
                                    <dd class="analysis-coverage-updated">
                                        <small data-coverage-cycle-change="">{display(card.cycle_change_label)}</small>
                                    </dd>
                                ) : null}
                            </div>
                        ))}
                    </dl>
                    {popup(
                        context,
                        <>
                            <p data-coverage-empty={""} hidden></p>
                            <div class="page-loading" data-coverage-loading="" hidden>
                                <div
                                    class="cdx-progress-bar"
                                    role="progressbar"
                                    aria-label={attribute(t.quality_analysis.loading_page)}
                                >
                                    <div class="cdx-progress-bar__bar"></div>
                                </div>
                            </div>
                            <div class="ui-table__header" hidden>
                                <span class="ui-table__header__caption" aria-hidden="true">{t.quality_coverage.comparison}</span>
                            </div>
                            <div
                                class="table-scroll"
                                tabindex="0"
                                role="region"
                                aria-labelledby="analysis-coverage-dialog-heading"
                                hidden
                            >
                                <table class="analysis-editor-table">
                                    <caption class="visually-hidden">{t.quality_coverage.comparison}</caption>
                                    <thead>
                                        <tr>
                                            <th scope="col">{"#"}</th>
                                            <th scope="col">{display(t.quality_authorship.article)}</th>
                                            <th scope="col" data-coverage-status-column="" hidden>{t.quality_coverage.lookup_status}</th>
                                            <th scope="col" data-coverage-comparison-column={""}>
                                                {display(t.quality_coverage.category)}
                                            </th>
                                            <th scope="col" data-coverage-comparison-column={""}>
                                                {display(t.quality_coverage.pageassessments)}
                                            </th>
                                            <th scope="col" data-coverage-comparison-column={""}>
                                                {display(t.quality_coverage.difference)}
                                            </th>
                                        </tr>
                                    </thead>
                                    <tbody data-coverage-rows={""}></tbody>
                                </table>
                            </div>
                            <div class="ui-table__footer">
                                <LocalTablePager name="coverage" title={t.quality_coverage.comparison}
                                    sizes={quality_analysis.page_sizes} t={t} assets={context.assets} hidden />
                            </div>
                        </>,
                        "analysis-coverage-dialog",
                        t.quality_coverage.comparison,
                        "#analysis-overview",
                    )}
                    <section id="analysis-distribution" aria-labelledby="analysis-distribution-heading">
                        <h3 id="analysis-distribution-heading" data-heading-link="">{t.quality_analysis.grades}</h3>
                        <div class="analysis-pies">
                            {DistributionPanel(
                                context,
                                quality_analysis?.grades,
                                "class",
                                t.quality_analysis.grade_pie,
                            )}
                            {hasContent(quality_analysis?.importance_available) ? (
                                DistributionPanel(
                                    context,
                                    quality_analysis?.importance_totals,
                                    "importance",
                                    t.quality_analysis.importance_pie,
                                )
                            ) : (
                                <section>
                                    <h3>{display(t.quality_analysis.importance_pie)}</h3>
                                    <p class="notice">
                                        {display(t.quality_analysis.importance_pending)}
                                    </p>
                                </section>
                            )}
                        </div>
                    </section>
                    <section id="analysis-years" aria-labelledby="analysis-years-heading">
                        <h3 id="analysis-years-heading" data-heading-link="">{yearHeading}</h3>
                        <p class="context">
                            {yearIntro}{" "}
                            <span data-undated-count="" data-label={attribute(yearNote)}
                                hidden={!quality_analysis?.unknown_dates}>
                                {quality_analysis?.unknown_dates ? display(
                                    format(yearNote, {
                                        count: quality_analysis.unknown_dates,
                                    }),
                                ) : null}
                            </span>
                        </p>
                        <div
                            class="analysis-year-scroll"
                            tabindex="0"
                            role="region"
                            aria-label={attribute(yearHeading)}
                        >
                            <div data-quality-chart="years" data-chart-caption={yearHeading} />
                        </div>
                        <ul class="analysis-legend" aria-label={attribute(t.quality_analysis.grades)}>
                            {(quality_analysis?.year_legend ?? []).map((grade, gradeIndex) => (
                                <li key={gradeIndex}>
                                    <AssessmentLabel color={grade?.color} label={grade?.label} grade={grade?.grade} />
                                </li>
                            ))}
                        </ul>
                    </section>
                </>
            )}
        </section>
    );
}

function ArticleFilterFields(context) {
    const labels = context.t.quality_analysis;
    const icon = iconHref(context, "help-notice");
    return (
        <>
                <div class="form-fields">
                    <label class="form-field">
                        <span class="form-label">{labels.search}</span>
                        <span class="cdx-text-input">
                            <input class="cdx-text-input__input" type="search" data-analysis-search="" autocomplete="off" maxlength="200" />
                        </span>
                    </label>
                    <div class="form-options">
                        <AnalysisCheckbox label={labels.case_sensitive} input={{"data-analysis-case-sensitive": ""}} />
                        <AnalysisCheckbox label={labels.script_sensitive} input={{"data-analysis-script-sensitive": ""}} />
                        <AnalysisCheckbox label={labels.regex} input={{"data-analysis-regex": ""}} />
                    </div>
                    <p id="analysis-regex-error" class="table-filter-error" data-analysis-regex-error="" role="status" hidden>{labels.regex_error}</p>
                </div>
                <div class="form-fields">
                    <label class="form-field">
                        <span class="form-label">{labels.author_filter}</span>
                        <span class="cdx-text-input">
                            <input class="cdx-text-input__input" type="search" data-analysis-author="" autocomplete="off" maxlength="200" list="analysis-author-names" />
                        </span>
                    </label>
                    <datalist id="analysis-author-names"></datalist>
                    <fieldset class="form-fieldset">
                        <legend class="visually-hidden">{labels.contribution_scope}</legend>
                        <div class="form-options analysis-contribution-options">
                            <ContributionRadio role="main" label={labels.contribution_main} help={labels.contribution_main_help} icon={icon} />
                            <ContributionRadio role="significant" label={labels.contribution_significant} help={labels.contribution_significant_help} icon={icon} />
                            <ContributionRadio role="all" label={labels.contribution_participated} help={labels.contribution_participated_help} icon={icon} />
                            <AnalysisCheckbox label={labels.contribution_creator_only} input={{"data-analysis-creator-only": ""}} />
                        </div>
                    </fieldset>
                </div>
        </>
    );
}

function ArticleHeaders(context, title, showContributors = true, showDailyViews = false, showWeighted = false) {
    const { t } = context;
    return (
        <>
            <caption class="visually-hidden">{display(title)}</caption>
            <colgroup>
                <col class="quality-column-ordinal" />
                <col class="quality-column-title" />
                <col class="quality-column-grade" />
                <col class="quality-column-importance" />
                <col class="quality-column-listed" />
                {showContributors ? <col class="quality-column-authors" /> : null}
                <col class="quality-column-prose" />
                <col class="quality-column-size" />
                {showWeighted ? <col class="quality-column-weighted" /> : null}
                {showDailyViews ? <col class="quality-column-views" /> : null}
                {showContributors ? <>
                    <col class="quality-column-created" />
                    <col class="quality-column-latest" />
                    <col class="quality-column-creator" />
                    <col class="quality-column-last-editor" />
                </> : null}
            </colgroup>
            <thead>
                <tr>
                    <th scope="col">{"#"}</th>
                    <th scope="col">{display(showContributors ? t.quality_analysis.article_name : t.quality_authorship.article)}</th>
                    <th scope="col" data-sort-type="number">{display(t.quality_authorship.grade)}</th>
                    <th scope="col" data-sort-type="number">{display(t.quality_analysis.importance)}</th>
                    <th scope="col" data-sort-type="date">{display(t.quality_authorship.listed)}</th>
                    {showContributors ? <th scope="col" title={attribute(t.quality_analysis.contribution_main_help)}>
                        {display(t.quality_analysis.contributors)}
                    </th> : null}
                    <th scope="col" data-sort-type="number">
                        {display(t.quality_analysis.prose)}
                    </th>
                    <th scope="col" data-sort-type="number">
                        {display(t.quality_analysis.source_size)}
                    </th>
                    {showWeighted ? <th scope="col" data-sort-type="number" data-first-sort="descending" title={attribute(t.quality_authorship.article_weighted_hint)}>
                        {display(t.quality_authorship.weighted_contribution)}
                    </th> : null}
                    {showDailyViews ? <th scope="col" data-sort-type="number" title={attribute(t.quality_analysis.daily_views_help)}>
                        {display(t.quality_analysis.daily_views)}
                    </th> : null}
                    {showContributors ? <>
                        <th scope="col" data-sort-type="date">{display(t.quality_analysis.created)}</th>
                        <th scope="col" data-sort-type="date">{display(t.quality_analysis.last_edited)}</th>
                        <th scope="col">{display(t.quality_analysis.creator)}</th>
                        <th scope="col">{display(t.quality_analysis.last_editor)}</th>
                    </> : null}
                </tr>
            </thead>
        </>
    );
}

function DetailInfo(context, id, title, url, { more = false, significant = false } = {}) {
    if (!id) return null;
    return (
        <>
            {" "}
            <a
                class="analysis-authorship-info"
                href={attribute(url || "#" + id)}
                aria-controls={id}
                aria-haspopup="dialog"
                title={attribute(title)}
                aria-label={attribute(title)}
                {...(url ? {
                    "data-quality-detail": id,
                    "data-significant-detail": significant ? "" : undefined,
                    "data-loading": context.t.quality_analysis.loading_details,
                    "data-load-failed": context.t.quality_analysis.details_failed,
                } : {})}
            >
                <svg class={more ? "analysis-more-authors" : undefined} width="16" height="16" viewBox="0 0 20 20" aria-hidden="true" focusable="false">
                    <use href={iconHref(context, "circle-ellipsis")}></use>
                </svg>
            </a>
        </>
    );
}

function MeasurementUnit(label, joined = false) {
    const unit = String(label ?? "").trim();
    return <small class="analysis-unit" data-unit={unit}>{joined ? unit : " " + unit}</small>;
}

function ContributionMeasurement(label, value, unit) {
    return <>{display(label)}{value != null && unit ? MeasurementUnit(unit, true) : null}</>;
}

function ProseMeasurement(context, label, value) {
    return <>{display(label)}{value != null ? MeasurementUnit(context.t.quality_analysis.words) : null}</>;
}

function SizeMeasurement(label, value) {
    return <>{display(label)}{value != null ? MeasurementUnit("kB") : null}</>;
}

function AuthorArticleCount(author) {
    return <>{display(author.article_count_label)}{MeasurementUnit(author.article_count_unit)}</>;
}

function AuthorCountCell(context, count, label, id, url, significant = false) {
    const { t } = context;
    return <td data-sort={attribute(count ?? "")} class="analysis-number" data-significant-count={significant ? "" : undefined}>
        {count == null ? display(t.data.unknown) : (
            <a href={attribute(url || "#" + id)}
                data-quality-detail={hasContent(url) ? attribute(id) : undefined}
                data-loading={hasContent(url) ? attribute(t.quality_analysis.loading_details) : undefined}
                data-load-failed={hasContent(url) ? attribute(t.quality_analysis.details_failed) : undefined}
                aria-controls={attribute(id)} aria-haspopup="dialog">
                {AuthorArticleCount(label)}
            </a>
        )}
    </td>;
}

function AssessmentSwatch({ color, grade }) {
    return (
        <span class="analysis-swatch-prefix">
            <svg viewBox="0 0 12 12" width="12" height="12" class="analysis-swatch" aria-hidden="true">
                <rect width="12" height="12" fill={attribute(color)} class={grade ? "analysis-grade-" + grade : undefined} />
            </svg>
        </span>
    );
}

function AssessmentLabel({ color, label, grade }) {
    return (
        <span class="analysis-assessment-label">
            <AssessmentSwatch color={color} grade={grade} />
            {display(label)}
        </span>
    );
}

/** Show the assessment date and any separately recorded milestone date. */
function AssessmentDate(context, article, date) {
    const labels = context.t.quality_analysis;
    const milestone = article.milestone_date && article.milestone_date !== date
        ? article.milestone_date_label
        : null;
    const tooltip = milestone && labels.milestone_date_source
        ? format(labels.milestone_date_source, {date: milestone})
        : null;
    return (
        <>
            {date ? (
                <time datetime={attribute(date)}>{display(article.date_label)}</time>
            ) : <span class="context">{display(labels.unknown_listing)}</span>}
            {tooltip ? (
                <span class="analysis-date-source" role="img" tabindex="0" aria-label={tooltip}>
                    <svg width="16" height="16" viewBox="0 0 20 20" aria-hidden="true" focusable="false">
                        <use href={iconHref(context, "message-notice")} />
                    </svg>
                </span>
            ) : null}
        </>
    );
}

function WeightedCell(row, initiallyHidden = false) {
    if (row.weighted_contribution === undefined) return null;
    return <td data-weighted-contribution="" data-sort={attribute(row.weighted_contribution ?? "")} class="analysis-number" hidden={initiallyHidden}>
        {display(row.weighted_contribution_label)}
    </td>;
}

function ArticleCells(context, article, number, showContributors = true, showDailyViews = false) {
    const { t } = context;
    const { authorship, contributors, prose_characters, source_bytes, daily_views } = article;
    const date = tableAssessmentDate(article);
    const details = article.details || article.popup;
    return (
        <>
            <th scope="row" class="analysis-number">{number}</th>
            <td data-sort={attribute(article.title_label)}>
                <a href={attribute(article.url)}>{display(article.title_label)}</a>
                {DetailInfo(context, article.article_popup_id, article.article_popup_title, article.article_detail_url)}
            </td>
            <td data-sort={attribute(article.grade_order)}>
                <AssessmentLabel color={article.grade_color} label={article.grade_label} />
            </td>
            <td data-sort={attribute(article.importance_order)}>
                <AssessmentLabel color={article.importance_color} label={article.importance_label} />
            </td>
            <td data-sort={attribute(date || "")}>
                {AssessmentDate(context, article, date)}
            </td>
            {showContributors ? (
                <td data-sort={attribute(contributors.map(author => author.label).join(", "))}>
                    {contributors.length ? contributors.map((author, index) => (
                        <Fragment key={index}>
                            {index ? "、" : null}
                            {author.url ? (
                                <a href={attribute(author.url)} title={author.article_label ? attribute(author.label) : undefined}>
                                    {display(author.article_label || author.label)}
                                </a>
                            ) : (
                                <span>{display(author.label)}</span>
                            )}
                        </Fragment>
                    )) : (
                        <span class="context">
                            {display((authorship.main_available ?? authorship.available)
                                ? t.quality_analysis.no_main_contributors : t.quality_analysis.main_unavailable)}
                        </span>
                    )}
                    {authorship.available ? DetailInfo(
                        context, article.authorship_popup_id, article.authorship_popup_title,
                        article.authorship_detail_url, {more: true},
                    ) : null}
                </td>
            ) : null}
            <td data-sort={attribute(prose_characters ?? "")} class="analysis-number">
                {ProseMeasurement(context, article.characters_label, prose_characters)}
            </td>
            <td data-sort={attribute(source_bytes ?? "")} class="analysis-number">
                {SizeMeasurement(article.source_label, source_bytes)}
            </td>
            {WeightedCell(article)}
            {showDailyViews ? <td data-sort={attribute(daily_views ?? "")} class="analysis-number">
                {display(article.daily_views_label ?? "—")}
                {daily_views == null ? null : MeasurementUnit(daily_views === 1
                    ? t.quality_analysis.daily_views_unit_one : t.quality_analysis.daily_views_unit)}
            </td> : null}
            {showContributors ? ["created", "latest"].map(key => (
                <td key={key} data-sort={attribute(details?.[key]?.sort ?? details?.[key]?.value ?? "")}>
                    {details?.[key] ? <time datetime={attribute(details[key].value)}>
                        {display(details[key].table_label ?? details[key].label)}
                    </time> : "—"}
                </td>
            )) : null}
            {showContributors ? ["creator", "last_editor"].map(key => (
                <td key={key} data-sort={attribute(article[key]?.label ?? "")}>
                    <OptionalLink href={attribute(article[key]?.url)}>{display(article[key]?.label ?? "—")}</OptionalLink>
                </td>
            )) : null}
        </>
    );
}

function EditorRow(context, editor, index) {
    return <tr class={editor.total ? "analysis-editor-total" : undefined}>
        <td class="analysis-number">{index}</td>
        <th scope="row">
            {editor.total ? <strong>{display(editor.label)}</strong> :
                <OptionalLink href={attribute(editor.url)}>{display(editor.name || editor.label)}</OptionalLink>}
        </th>
        <td class="analysis-number">{ProseMeasurement(context, editor.characters_label, editor.prose_characters)}</td>
        <td class="analysis-number" title={editor.bytes_title ?? undefined}>{SizeMeasurement(editor.bytes_label, editor.raw_bytes)}</td>
        <td class="analysis-number">{display(editor.share_label)}</td>
    </tr>;
}

function ArticleAuthorship(context, authorship, title, showRevision = true) {
    const { t } = context;
    return (
        <>
            {authorship.available ? (
                <>
                    {showRevision && authorship.range_end?.url ? (
                        <p class="analysis-authorship-evidence">
                            <a href={attribute(authorship.range_end.url)}>{t.quality_analysis.attributed_revision}</a>
                        </p>
                    ) : null}
                    <div class="table-scroll" tabindex="0" role="region" aria-label={attribute(title)}>
                        <table class="analysis-editor-table" data-no-pagination="">
                            <caption class="visually-hidden">{display(title)}</caption>
                            <thead>
                                <tr>
                                    <th scope="col">{"#"}</th>
                                    <th scope="col">{display(t.quality_analysis.author_filter)}</th>
                                    <th scope="col" title={attribute(t.quality_analysis.editor_characters_hint)}>
                                        {display(t.quality_analysis.editor_characters)}
                                    </th>
                                    <th scope="col" title={attribute(t.quality_analysis.editor_bytes_hint)}>
                                        {display(t.quality_analysis.editor_bytes)}
                                    </th>
                                    <th scope="col">{display(t.quality_analysis.editor_share)}</th>
                                </tr>
                            </thead>
                            <tbody>
                                {authorship.editors.length ? authorship.editors.map((editor, index) => (
                                    <Fragment key={index}>{EditorRow(context, editor, index + 1)}</Fragment>
                                )) : (
                                    <tr><td colspan="5">{display(t.quality_analysis.no_top_editors)}</td></tr>
                                )}
                                {(authorship.summary_rows ?? []).map(editor =>
                                    <Fragment key={editor.label}>{EditorRow(context, editor, editor.index)}</Fragment>)}
                            </tbody>
                        </table>
                    </div>
                </>
            ) : (
                <p class="notice">{display(t.quality_analysis.authorship_unavailable)}</p>
            )}
        </>
    );
}

function ArticleAuthorshipDialog(context, article, returnTo) {
    const { authorship, authorship_popup_id: id, authorship_popup_title: title } = article;
    return id && authorship.available ? popup(
        context,
        ArticleAuthorship(context, authorship, title),
        id,
        title,
        returnTo,
        "analysis-authorship-dialog",
    ) : null;
}

function EditActivity({ chart, history, labels, pageId }) {
    return chart || history ? (
        <div class="analysis-activity" data-quality-edit-activity="" data-activity-label={labels.edit_history}
            data-edit-tooltip={labels.edit_tooltip}
            data-quality-history={JSON.stringify(history ?? null)}
            data-page-id={pageId} data-assessment-label={pageId ? labels.assessment_history : undefined}
            data-prose-label={pageId ? labels.prose_axis : undefined}
            data-prose-unit={pageId ? labels.prose_unit : undefined}
            data-prose-tooltip={pageId ? labels.prose_tooltip : undefined}
            ref={element => {
                if (element) element.qualityEditActivity = chart;
            }} />
    ) : null;
}

function DetailTime({ value, unknown }) {
    if (!value) return display(unknown);
    const time = <time datetime={attribute(value.value)}>{display(value.label)}</time>;
    return value.url ? <a href={attribute(value.url)}>{time}</a> : time;
}

function ArticleDetailsDialog(context, article, returnTo) {
    const { t } = context;
    const labels = t.quality_analysis;
    const { article_popup_id: id, article_popup_title: title, details } = article;
    if (!id || !details) return null;
    return popup(
        context,
        <>
            <div class="analysis-detail-grid">
                <dl class="analysis-detail-fields">
                    <dt>{t.quality_authorship.article}</dt>
                    <dd><a href={attribute(article.url)}>{display(article.title_label)}</a></dd>
                    <dt>{labels.created}</dt><dd><DetailTime value={details.created} unknown={details.unknown} /></dd>
                    <dt>{labels.last_edited}</dt><dd><DetailTime value={details.latest} unknown={details.unknown} /></dd>
                    <dt>{labels.prose}</dt><dd>{ProseMeasurement(context, details.characters_label, details.prose_characters)}</dd>
                    <dt>{labels.source_size}</dt><dd>{SizeMeasurement(details.source_label, details.source_bytes)}</dd>
                </dl>
                <EditActivity chart={details.activity} history={details.history} labels={labels} pageId={article.page_id} />
            </div>
            <section class="analysis-article-contributors">
                <h4>{labels.significant_contributors}</h4>
                {ArticleAuthorship(context, article.authorship, article.authorship_popup_title, false)}
            </section>
        </>,
        id,
        title,
        returnTo,
        "analysis-article-dialog",
    );
}

function AuthorProfile(context, author) {
    const { quality_analysis, t } = context;
    const labels = t.quality_authorship;
    const active = author.last_active;
    const totals = author.project_totals ?? author;
    return <>
        <div class="quality-author-info analysis-detail-grid">
          <section>
            <h4>{display(labels.basic_info)}</h4>
            <dl class="analysis-detail-fields">
                <dt>{display(t.quality_analysis.author_filter)}</dt>
                <dd><a href={attribute(author.url)}>{display(author.name)}</a></dd>
                <dt>{display(labels.latest_active)}</dt>
                <dd>{active ? <>
                    <time datetime={attribute(active.value)} title={attribute(active.title)}>{display(active.label)}</time>
                    {MeasurementUnit(active.age)}
                </> : display(t.data.unknown)}</dd>
            </dl>
            <p>
                <a href={attribute(author.talk_url)}>{display(t.consistency.talk)}</a>{" · "}
                <a href={attribute(author.contributions_url)}>{display(labels.public_edits)}</a>
            </p>
          </section>
          <section>
            <h4><a href={attribute(quality_analysis.project_url)}>{display(labels.video_game_project)}</a></h4>
            <dl class="analysis-detail-fields">
                <dt>{display(labels.main_article_count)}</dt><dd data-author-main="">{AuthorArticleCount(totals)}</dd>
                <dt>{display(t.quality_analysis.prose)}</dt><dd data-author-prose="">{ProseMeasurement(context, totals.contributed_prose_label, totals.contributed_prose)}</dd>
                <dt>{display(t.quality_analysis.source_size)}</dt><dd data-author-size="">{SizeMeasurement(totals.contributed_bytes_label, totals.contributed_bytes)}</dd>
            </dl>
          </section>
        </div>
    </>;
}

function AuthorStatistics(context, articles, id, title, author) {
    const weighted = articles[0]?.weighted_contribution !== undefined;
    return popup(
        context,
        <>
            {author ? AuthorProfile(context, author) : null}
            <div class="quality-authorship-table" {...table_labels(context)} data-default-sort={weighted ? "column7" : "column4"} data-quality-unfiltered={author?.project_totals ? "" : undefined}>
                <div class="ui-table">
                    <div class="ui-table__table-wrapper table-scroll" tabindex="0" role="region" aria-label={attribute(title)}>
                        <table class="ui-table__table quality-data-table quality-article-directory quality-author-article-directory">
                            {ArticleHeaders(context, author ? context.t.quality_authorship.significant_article_list : title, false, false, weighted)}
                            <tbody>
                                {articles.map((article, index) => (
                                    <tr
                                        key={article.page_id}
                                        data-matrix-page={attribute(article.page_id)}
                                        data-matrix-grade={attribute(article.grade)}
                                        data-matrix-importance={attribute(article.importance)}
                                        {...(article.default_selected ? {} : { hidden: true, "data-cohort": "0" })}
                                    >
                                        {ArticleCells(context, article, article.display_number ?? index + 1, false)}
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                </div>
            </div>
            {articles.map(article => (
                <Fragment key={article.page_id}>{ArticleDetailsDialog(context, article, "#" + id)}</Fragment>
            ))}
        </>,
        id,
        title,
        "#quality-authors",
    );
}

function ArticleDirectory(context) {
    const { t, quality_analysis } = context;
    return (
        <section id="analysis-articles" aria-labelledby="analysis-articles-heading">
            {hasContent(quality_analysis?.available) ? (
                <>
                    <div
                        class="analysis-directory"
                        data-quality-analysis={""}
                        data-sort-caption={attribute(t.quality_authorship.sort_caption)}
                    >
                        <div class="ui-table">
                            <div class="ui-table__header">
                                <h2 id="analysis-articles-heading"><span class="ui-table__header__caption">{t.quality_analysis.articles}</span></h2>
                                <span class="cdx-button table-columns-placeholder" aria-hidden="true">{t.table_settings.adjust}</span>
                                <div data-column-settings="articles" data-column-defaults="1 2 3 6 8 5"
                                    data-column-icons={assetUrl(context, "assets/icons/report-icons.svg")}
                                    data-column-labels={JSON.stringify(t.table_settings)} hidden />
                            </div>
                            <p class="quality-page-status" role="status" data-analysis-page-status=""></p>
                            <div
                                class="ui-table__table-wrapper table-scroll"
                                tabindex="0"
                                role="region"
                                aria-label={attribute(t.quality_analysis.articles)}
                            >
                                <table class="ui-table__table quality-data-table quality-article-directory">
                                    {ArticleHeaders(context, t.quality_analysis.articles, true, true)}
                                    <tbody>
                                        {(quality_analysis?.articles ?? []).map(
                                            (article, articleIndex) => (
                                                <tr
                                                    key={articleIndex}
                                                    data-analysis-row={""}
                                                    data-page-id={attribute(article?.page_id)}
                                                    data-article-popup={article.popup ? JSON.stringify(article.popup) : undefined}
                                                    data-coverage-authorship={attribute(
                                                        hasContent(article?.authorship?.available)
                                                            ? 1
                                                            : 0,
                                                    )}
                                                    data-main-authors={attribute(
                                                        JSON.stringify(article?.main_authors),
                                                    )}
                                                    data-main-author-labels={attribute(
                                                        JSON.stringify(
                                                            article?.main_author_labels,
                                                        ),
                                                    )}
                                                    data-significant-authors={attribute(
                                                        JSON.stringify(
                                                            article?.significant_authors,
                                                        ),
                                                    )}
                                                    {...(hasContent(quality_analysis?.matrix) &&
                                                    !hasContent(article?.default_selected)
                                                        ? {
                                                              hidden: true,
                                                              "data-cohort": "0",
                                                          }
                                                        : {})}
                                                    data-grade={attribute(article?.grade)}
                                                    data-importance={attribute(article?.importance)}
                                                    data-title={attribute(article?.title)}
                                                    data-assessment-date-status={article?.details?.date_status || undefined}
                                                    data-date-diagnostic-url={article?.details?.date_diagnostic_url || undefined}
                                                    data-authorship-status={article?.details?.authorship_status || undefined}
                                                    data-authorship-diagnostic-url={article?.details?.authorship_diagnostic_url || undefined}
                                                    data-length-status={article?.details?.length_status || undefined}
                                                    data-year={attribute(articleCohortYear(article))}
                                                    data-assessment-year={attribute(article?.assessment_year ?? "")}
                                                    data-measured={attribute(
                                                        !(article?.prose_characters == null) ? 1 : 0,
                                                    )}
                                                >
                                                    {ArticleCells(context, article, articleIndex + 1, true, true)}
                                                </tr>
                                            ),
                                        )}
                                    </tbody>
                                </table>
                            </div>
                            <p data-analysis-no-matches="" hidden>{t.quality_analysis.no_matches}</p>
                            <div class="ui-table__footer">
                                <LocalTablePager name="articles" title={t.quality_analysis.articles}
                                    sizes={quality_analysis.page_sizes} t={t} assets={context.assets} hidden
                                    allLabel={quality_analysis.directory_url ? undefined : t.quality_analysis.all_rows} />
                            </div>
                        </div>
                    </div>
                    {popup(
                        context,
                        <>
                            <div class="page-loading" data-chart-loading="" hidden>
                                <div class="cdx-progress-bar" role="progressbar"
                                    aria-label={attribute(t.quality_analysis.loading_page)}>
                                    <div class="cdx-progress-bar__bar"></div>
                                </div>
                            </div>
                            <p class="notice" data-chart-error="" role="status" hidden></p>
                            <div data-chart-results="" hidden>
                                <p role="status" data-chart-article-count=""
                                    data-label={attribute(t.quality_analysis.chart_article_count)}></p>
                                <div class="ui-table__header">
                                    <span class="ui-table__header__caption" aria-hidden="true">{t.quality_analysis.articles}</span>
                                </div>
                                <div
                                    class="table-scroll"
                                    tabindex="0"
                                    role="region"
                                    aria-label={attribute(t.quality_analysis.articles)}
                                >
                                    <table class="analysis-chart-article-table quality-data-table quality-chart-articles">
                                        {ArticleHeaders(context, t.quality_analysis.articles, false)}
                                        <tbody data-chart-article-rows={""}></tbody>
                                    </table>
                                </div>
                                <div class="ui-table__footer">
                                    <LocalTablePager name="chart" title={t.quality_analysis.articles}
                                        sizes={quality_analysis.page_sizes} t={t} assets={context.assets} />
                                </div>
                                <div data-chart-page-dialogs=""></div>
                            </div>
                        </>,
                        "analysis-chart-articles",
                        t.quality_analysis.articles,
                        "#analysis-overview",
                    )}
                    <div data-article-page-dialogs="">
                        {(quality_analysis?.articles ?? []).filter(article => !article.article_detail_url).map(article => (
                            <Fragment key={article.page_id}>
                                {ArticleDetailsDialog(context, article, "#analysis-articles")}
                                {ArticleAuthorshipDialog(context, article, "#analysis-articles")}
                            </Fragment>
                        ))}
                    </div>
                </>
            ) : (
                <>
                    <h2 id="analysis-articles-heading">{t.quality_analysis.articles}</h2>
                    <p class="notice">{t.quality_analysis.unavailable}</p>
                </>
            )}
        </section>
    );
}

function RecentActivity({labels}) {
    const [before, after] = labels.activity_days.split("{days}");
    return (
        <fieldset class="form-fieldset" data-recent-activity="" aria-describedby="active-days-hint">
            <legend>{labels.recent_activity}</legend>
            <div class="contribution-activity-options">
                {["any", "1", "7", "30", "90", "365", "custom"].map(value => {
                    const id = "active-days-" + value;
                    return <div class="cdx-radio cdx-radio--inline analysis-contribution-radio" key={value}>
                        <div class="cdx-radio__wrapper">
                            <input class="cdx-radio__input" type="radio" id={id} name="activity" value={value} checked={value === "any"} />
                            <span class="cdx-radio__icon" aria-hidden="true"></span>
                            {value === "custom" ? <>
                                <label class="cdx-radio__label" for={id}><span aria-hidden="true">{before}</span>
                                    <span class="visually-hidden">{labels.activity_custom}</span></label>
                                <span class="cdx-text-input"><input class="cdx-text-input__input" name="active_days"
                                    type="number" min="0" step="1" inputmode="numeric" aria-label={labels.activity_custom}
                                    aria-describedby="active-days-hint" /></span>
                                <label for={id} aria-hidden="true">{after}</label>
                            </> : <label class="cdx-radio__label" for={id}>
                                {value === "any" ? labels.activity_any : value === "1" ? labels.activity_one : labels.activity_days.replace("{days}", value)}
                            </label>}
                        </div>
                    </div>;
                })}
            </div>
            <p id="active-days-hint" class="context">{labels.activity_hint}</p>
        </fieldset>
    );
}

function ContributionFilters({ t }) {
    const labels = t.quality_authorship;
    const dates = t.quality_history;
    const date = (name, label, error) => (
        <label>
            <span class="visually-hidden">{label}</span>
            <span class="cdx-text-input">
                <input class="cdx-text-input__input" type="date" name={name} max="9999-12-31" aria-describedby={error} />
            </span>
        </label>
    );
    return (
        <div class="contribution-filters" hidden>
            <Accordion label={t.quality_analysis.filters} headingLevel="h3" separation="outline" filterPanel>
                <form action="/article-list/#quality-authors" method="get" class="form-layout" data-contribution-period=""
                    data-incomplete={labels.period_incomplete} data-empty={labels.period_empty}
                    data-loading={labels.period_loading} data-failed={labels.period_failed}>
                    <p class="context">{labels.filter_scope}</p>
                    <fieldset class="form-fieldset" aria-describedby="contribution-period-hint">
                        <legend>{labels.period}</legend>
                        <div class="quality-history-date-fields">
                            {date("contribution_from", dates.date_from)}
                            <span aria-hidden="true">{dates.date_separator}</span>
                            {date("contribution_to", dates.date_to, "contribution-period-error")}
                        </div>
                        <p id="contribution-period-error" role="status" class="table-filter-error" data-contribution-error="" data-date-order={dates.date_order}></p>
                        <p id="contribution-period-hint" class="context">{labels.period_hint}</p>
                    </fieldset>
                    {RecentActivity({labels})}
                    <div class="form-actions">
                        <button type="submit" class="cdx-button cdx-button--action-progressive">{labels.filter}</button>
                        <button type="reset" class="cdx-button">{labels.reset_form}</button>
                        <span class="table-filter-error" data-contribution-failed="" role="status"></span>
                    </div>
                </form>
            </Accordion>
        </div>
    );
}

function QualityContributors(context) {
    const { t, quality_authorship } = context;
    return (
        <section aria-labelledby="quality-authors">
            <h2 id="quality-authors">{t.quality_analysis.by_author}</h2>
            <p class="section-description">{t.quality_authorship.description}</p>
            {quality_authorship?.available && quality_authorship.total !== undefined && <ContributionFilters t={t} />}
            {quality_authorship?.available && (quality_authorship.total !== undefined || hasContent(quality_authorship.authors)) &&
                <div class="ui-table__header">
                    <span class="ui-table__header__caption" aria-hidden="true">{display(t.quality_authorship.authors)}</span>
                    <span class="cdx-button table-columns-placeholder" aria-hidden="true">{display(t.table_settings.adjust)}</span>
                    <div data-column-settings="contributors" data-column-defaults="1 2 3 5"
                        data-column-icons={assetUrl(context, "assets/icons/report-icons.svg")}
                        data-column-labels={JSON.stringify(t.table_settings)} hidden />
                </div>}
            {!hasContent(quality_authorship?.available) ? (
                <p class="context">{t.quality_authorship.unavailable}</p>
            ) : !hasContent(quality_authorship?.authors) && quality_authorship.total === undefined ? (
                <p class="context">{t.quality_authorship.empty}</p>
            ) : (
                <div
                    class="quality-authorship-table"
                    {...table_labels(context)}
                    data-default-sort="column6"
                    data-author-total={quality_authorship.total}
                    data-author-empty={quality_authorship.total !== undefined ? t.quality_authorship.empty : undefined}
                >
                    <div class="ui-table">
                        <div
                            class="ui-table__table-wrapper table-scroll"
                            tabindex="0"
                            role="region"
                            aria-label={attribute(t.quality_authorship.authors)}
                        >
                            <table class="ui-table__table quality-data-table quality-author-directory">
                                <caption class="visually-hidden">
                                    {display(t.quality_authorship.authors)}
                                </caption>
                                <colgroup>
                                    <col class="quality-column-ordinal" />
                                    <col class="quality-column-title" />
                                    <col class="quality-column-count" />
                                    <col class="quality-column-prose" />
                                    <col class="quality-column-size" hidden />
                                    <col class="quality-column-active" />
                                    <col class="quality-column-weighted" hidden />
                                    <col />
                                    <col class="quality-column-count" />
                                    <col />
                                </colgroup>
                                <thead>
                                    <tr>
                                        <th scope="col" class="ui-table__table__cell--align-number">
                                            {"#"}
                                        </th>
                                        <th scope="col">{display(t.quality_analysis.author_filter)}</th>
                                        <th scope="col" data-sort-type="number">
                                            {display(t.quality_authorship.main_article_count)}
                                        </th>
                                        <th scope="col" data-sort-type="number">{display(t.quality_analysis.prose)}</th>
                                        <th scope="col" data-sort-type="number" hidden>{display(t.quality_analysis.source_size)}</th>
                                        <th scope="col" data-sort-type="date">
                                            {display(t.quality_authorship.latest_active)}
                                        </th>
                                        <th scope="col" data-sort-type="number" data-first-sort="descending" aria-sort="descending" title={attribute(t.quality_authorship.weighted_hint)} hidden>
                                            {display(t.quality_authorship.weighted_contribution)}
                                        </th>
                                        <th scope="col" data-sort-type="number" data-first-sort="descending" title={attribute(t.quality_authorship.edit_count_hint)}>
                                            {display(t.quality_authorship.edit_count)}
                                        </th>
                                        <th scope="col" data-sort-type="number" data-first-sort="descending">
                                            {display(t.quality_authorship.significant_article_count)}
                                        </th>
                                        <th scope="col" data-sort-type="number" data-first-sort="descending" title={attribute(t.quality_authorship.edited_article_count_hint)}>
                                            {display(t.quality_authorship.edited_article_count)}
                                        </th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {(quality_authorship?.authors ?? []).map((author, authorIndex) => (
                                        <tr
                                            key={authorIndex}
                                            data-matrix-author={attribute(author?.name)}
                                            data-author-contributions={author.contributions ? JSON.stringify(author.contributions) : undefined}
                                            {...(author?.default_selected !== undefined &&
                                            !hasContent(author?.default_selected)
                                                ? {
                                                      hidden: true,
                                                      "data-cohort": "0",
                                                  }
                                                : {})}
                                            {...(author?.page_ids !== undefined
                                                ? {
                                                      "data-page-ids": attribute(
                                                          JSON.stringify(author?.page_ids ?? null),
                                                      ),
                                                  }
                                                : {})}
                                        >
                                            <th scope="row" class="ui-table__table__cell--align-number">
                                                {display(author?.number)}
                                            </th>
                                            <td data-sort={attribute(author?.name)}>
                                                <a href={attribute(author?.url)}>
                                                    {display(author?.name)}
                                                </a>
                                                {DetailInfo(
                                                    context, author.significant_popup_id, author.info_title,
                                                    author.significant_detail_url, {significant: true},
                                                )}
                                            </td>
                                            {AuthorCountCell(context, author.credit, author, author.popup_id, author.detail_url)}
                                            <td data-contributed-prose="" data-sort={attribute(author.contributed_prose ?? "")} class="analysis-number">
                                                {ContributionMeasurement(author.contributed_prose_label, author.contributed_prose, t.quality_analysis.contribution_unit)}
                                            </td>
                                            <td data-contributed-bytes="" data-sort={attribute(author.contributed_bytes ?? "")} class="analysis-number" hidden>
                                                {SizeMeasurement(author.contributed_bytes_label, author.contributed_bytes)}
                                            </td>
                                            <td
                                                data-sort={attribute(
                                                    hasContent(author?.last_active)
                                                        ? author?.last_active?.value
                                                        : "",
                                                )}
                                            >
                                                {hasContent(author?.last_active) ? (
                                                    <>
                                                        <a href={attribute(author?.contributions_url)}>
                                                            <time
                                                                datetime={attribute(
                                                                    author?.last_active?.value,
                                                                )}
                                                                title={attribute(
                                                                    author?.last_active?.title,
                                                                )}
                                                            >
                                                                {display(author?.last_active?.label)}
                                                            </time>
                                                        </a>
                                                        {MeasurementUnit(author.last_active.age)}
                                                    </>
                                                ) : (
                                                    <span class="context">
                                                        {display(t.data.unknown)}
                                                    </span>
                                                )}
                                            </td>
                                            {WeightedCell(author, true)}
                                            <td data-author-edit-count="" data-sort={attribute(author.edit_count ?? "")} class="analysis-number">
                                                {display(author.edit_count_label ?? "—")}
                                            </td>
                                            {AuthorCountCell(context, author.significant_count, author.significant_count_display,
                                                author.significant_popup_id + "-articles", author.selected_significant_detail_url, true)}
                                            <td data-author-edited-articles="" data-sort={attribute(author.edited_article_count ?? "")} class="analysis-number">
                                                {display(author.edited_article_count_label ?? "—")}
                                            </td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                    </div>
                </div>
            )}
        </section>
    );
}

export function QualityAnalysis(context) {
    const { quality_analysis, quality_authorship, t } = context;
    const labels = t.quality_analysis;
    return (
        <>
            <p class="page-description">{labels.intro}</p>
            {AssessmentMatrix(context)}
            <div data-quality-results={""}>
                {QualityOverview(context)}
                {ArticleDirectory(context)}
                {QualityContributors(context)}
                {(quality_authorship?.authors ?? []).map((author, authorIndex) => (
                    <Fragment key={authorIndex}>
                        {!hasContent(author?.detail_url)
                            ? <>
                                  {AuthorStatistics(context, author.articles, author.popup_id, author.dialog_title)}
                                  {AuthorStatistics(context, author.significant_articles, author.significant_popup_id, author.info_title, author)}
                                  {author.selected_significant_articles && AuthorStatistics(context, author.selected_significant_articles,
                                      author.significant_popup_id + "-articles",
                                      format(t.quality_authorship.author_significant_articles, {name: author.name}))}
                              </>
                            : null}
                    </Fragment>
                ))}
            </div>
        </>
    );
}

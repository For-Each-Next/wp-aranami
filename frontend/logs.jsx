/** Show the selected day's saved activity and raw files. */
import { jsx } from "./rendering.js";
import { Fragment } from "@vue/runtime-dom";
import { Accordion, Time } from "./shared.jsx";

export function LogsContents({ t }) {
    return (
        <>
            <li><a href="#log-activity">{t.logs.activity}</a></li>
            <li><a href="#log-archive">{t.logs.archive}</a></li>
        </>
    );
}

function LogFilters({ archive_dates, language_tag, query, run_id, selected_date, t }) {
    return (
        <form class="log-filters form-layout form-module" method="get" action="/logs/">
            <input type="hidden" name="lang" value={language_tag} />
            <div class="form-fields form-columns">
                <div class="form-field">
                    <label class="form-label" for="log-date">{t.logs.utc_date}</label>
                    <div class="ui-text-input">
                        <input class="ui-text-input__input" id="log-date" type="date"
                               name="date" list="log-dates" required value={selected_date} />
                    </div>
                </div>
                <div class="form-field">
                    <label class="form-label" for="log-query">{t.logs.query}</label>
                    <div class="ui-text-input">
                        <input class="ui-text-input__input" id="log-query" type="search"
                               name="q" value={query} maxlength="256" />
                    </div>
                </div>
            </div>
            <datalist id="log-dates">
                {archive_dates.map(date => <option key={date} value={date} />)}
            </datalist>
            <Accordion class="log-run-filter" label={t.logs.run_id} headingLevel="h3" expanded={Boolean(run_id)}>
                <div class="ui-text-input">
                    <label class="visually-hidden" for="log-run-id">{t.logs.run_id}</label>
                    <input class="ui-text-input__input" id="log-run-id" name="run_id"
                           value={run_id} pattern="[0-9a-f]{32}" maxlength="32" />
                </div>
            </Accordion>
            <div class="form-actions">
                <button class="ui-button ui-button--action-progressive ui-button--weight-primary" type="submit">
                    {t.logs.apply}
                </button>
            </div>
            <p class="table-filter-error" role="status" data-table-filter-error="" data-failed={t.reports.page_failed} />
        </form>
    );
}

function ActivityTable({ activity, t }) {
    return (
        <div class="ui-table">
            <div class="ui-table__table-wrapper table-scroll" tabindex="0" role="region" aria-label={t.logs.activity}>
                <table class="ui-table__table operations-table activity-table" data-no-pagination="">
                    <thead><tr>
                        <th scope="col">{t.logs.utc_time}</th>
                        <th scope="col">{t.logs.event}</th>
                        <th scope="col">{t.logs.status}</th>
                    </tr></thead>
                    <tbody>
                        {activity.map(event => (
                            <tr key={event.id}>
                                <td>{Time(event.time)}</td>
                                <th scope="row">{event.target || event.label}
                                    {event.target ? <span class="operation-note">{event.label}</span> : null}
                                </th>
                                <td>
                                    {event.notes.map((note, index) => <span key={index} class="operation-note">{note}</span>)}
                                    {event.run_url ? <a href={event.run_url} data-table-filter-link="">{t.logs.view_run}</a> : null}
                                </td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>
        </div>
    );
}

function Archive({ archive_dates, files, t }) {
    return (
        <section class="section-flat" aria-labelledby="log-archive">
            <h2 id="log-archive">{t.logs.archive}</h2>
            {files.length ? (
                <div class="ui-table">
                    <div class="ui-table__table-wrapper table-scroll" tabindex="0" role="region" aria-label={t.logs.archive}>
                        <table class="ui-table__table operations-table log-files" data-no-pagination="">
                            <caption class="visually-hidden">{t.logs.archive}</caption>
                            <thead><tr>
                                <th scope="col">{t.logs.column_file}</th>
                                <th scope="col">{t.logs.stream}</th>
                            </tr></thead>
                            <tbody>
                                {files.map(file => (
                                    <tr key={file.name}>
                                        <th scope="row" class="log-download">
                                            <a class="filename" href={file.view_url}>{file.name}</a>
                                            <span class="operation-note">{file.size_label}</span>
                                        </th>
                                        <td>{file.stream_label}<div><a href={file.download_url}>{t.logs.download}</a></div></td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                </div>
            ) : <p class="context">{archive_dates.length ? t.logs.no_files_for_date : t.logs.empty}</p>}
        </section>
    );
}

export function Logs(context) {
    const { activity, log_availability, log_truncated, t } = context;
    return (
        <div id="log-browser" tabindex="-1">
            <section class="section-flat" aria-labelledby="log-activity">
                <h2 id="log-activity">{t.logs.activity}</h2>
                {LogFilters(context)}
                {log_availability === "unreadable" ? (
                    <p class="ui-message ui-message--warning" role="status">{t.logs.partial}</p>
                ) : log_availability === "missing" ? <p class="context">{t.logs.missing}</p> : null}
                {activity.length ? <ActivityTable activity={activity} t={t} /> : log_availability === "available" ? (
                    <p class="context">{t.logs.no_events}</p>
                ) : null}
                {log_truncated ? <p class="context">{t.logs.truncated}</p> : null}
            </section>
            {Archive(context)}
        </div>
    );
}

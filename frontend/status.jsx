/** Render saved service and report observations. */
import { jsx, clockAttributes, display, format, hasContent } from "./rendering.js";
import { Fragment } from "@vue/runtime-dom";
import { TablePager, Time } from "./shared.jsx";
import { groupedNumber } from "../src/webservice/public_html/number_format.js";

function ExecutionDuration({ event }) {
    return (
        <span
            data-clock={event.timer_start ? "elapsed" : undefined}
            data-started-at={event.timer_start ?? undefined}
            data-clock-expires={event.timer_expires ?? undefined}
            data-clock-unknown={event.timer_start ? "—" : undefined}
            data-duration-template={event.timer_start ? "{duration}" : undefined}
        >
            {event.duration}
        </span>
    );
}

function Notes({ notes }) {
    return notes.map((note, index) => (
        <span key={index} class="operation-note">{display(note)}</span>
    ));
}

function PublicationResults({ publications, t }) {
    const paginated = publications.length > 10;
    return (
        <section class="section-flat" aria-labelledby="report-publications-heading">
            <h2 id="report-publications-heading">{t.observability.publications}</h2>
            {publications.length ? (
                <div class="ui-table">
                    <div class="ui-table__table-wrapper table-scroll" tabindex="0" role="region"
                         aria-label={t.observability.publications}>
                        <table class={"ui-table__table publication-table" + (paginated ? " numbered-table" : "")}
                            data-no-pagination={paginated ? undefined : ""}>
                            <caption class="visually-hidden">{t.observability.publications}</caption>
                            <thead>
                                <tr>
                                    {paginated ? <th scope="col" class="row-number">#</th> : null}
                                    <th scope="col" class="publication-target">{t.observability.target}</th>
                                    <th scope="col" class="publication-status">{t.logs.status}</th>
                                    <th scope="col">{t.logs.started_at}</th>
                                    <th scope="col">{t.observability.confirmed_save}</th>
                                    <th scope="col">{t.logs.duration_label}</th>
                                </tr>
                            </thead>
                            <tbody>
                                {publications.map((publication, index) => (
                                    <tr key={index}>
                                        {paginated ? <td class="row-number">{groupedNumber(index + 1)}</td> : null}
                                        <th scope="row" class="publication-target">{display(publication.target)}</th>
                                        <td class="publication-status"><span class="publication-result">{display(publication.result)}</span>
                                            {publication.failure ? <span class="operation-note">{publication.failure}</span> : null}
                                        </td>
                                        <td>{Time(publication.started, { splitTime: true })}</td>
                                        <td>{Time(publication.saved, { splitTime: true })}</td>
                                        <td>{publication.duration}</td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                </div>
            ) : <p class="context">{t.observability.no_publications}</p>}
        </section>
    );
}

export function ReportDetails({ report_detail, t }) {
    const { event, identifier, publications, return_url } = report_detail;
    return (
        <div class="report-detail" id={identifier}>
            <p><a href={return_url}>{t.reports.return_to_monitor}</a></p>
            {event ? (
                <>
                    <dl class="routine-meta">
                        <div><dt>{t.logs.started_at}</dt><dd>{Time(event.time)}</dd></div>
                        <div><dt>{t.logs.status}</dt><dd>
                            {event.result}
                            <Notes notes={event.notes} />
                            {event.report_date ? (
                                <span class="operation-note">{format(t.reports.updated_daily, {date: event.report_date})}</span>
                            ) : null}
                        </dd></div>
                        <div><dt>{t.logs.duration_label}</dt><dd><ExecutionDuration event={event} /></dd></div>
                    </dl>
                    <p><a href={event.activity_url}>{t.logs.view_run}</a></p>
                </>
            ) : <p class="context">{t.ops.no_record}</p>}
            {publications ? <PublicationResults publications={publications} t={t} /> : null}
            {event && (event.stages.length || event.truncated) ? (
                <section class="section-flat" aria-labelledby="report-actions-heading">
                    <h2 id="report-actions-heading">{t.reports.actions}</h2>
                    {event.truncated ? <p class="context">{t.reports.stage_truncated}</p> : null}
                    <ul class="job-stages">
                        {event.stages.map((stage, index) => <li key={index}>{Time(stage.time)}{" "}{display(stage.label)}</li>)}
                    </ul>
                </section>
            ) : null}
        </div>
    );
}

export function ReportLog({ events, history_offset, history_pagination, language_tag, t, assets }) {
    return (
        <section class="section-flat" aria-labelledby="recent-events">
            <h3 id="recent-events" data-heading-link="">{t.reports.log}</h3>
            <p class="operations-links">
                <span>{events.length ? t.reports.history_note : t.reports.empty}</span>
                <a href={"/logs/?lang=" + language_tag}>{t.logs.heading}</a>
            </p>
            <div data-execution-history="" data-page={history_pagination.page} data-total={history_pagination.total}>
                <TablePager paging={history_pagination} action="/monitor/#recent-events"
                            fields={{ lang: language_tag }} css="history-pagination"
                            title={t.reports.log} t={t} assets={assets} />
                <div class="ui-table">
                    <div class="ui-table__table-wrapper table-scroll" tabindex="0" role="region" aria-label={t.reports.log}>
                        <table class="ui-table__table operations-table history-table numbered-table">
                            <caption class="visually-hidden">{t.reports.log}</caption>
                            <thead>
                                <tr>
                                    <th scope="col" class="row-number">#</th>
                                    <th scope="col">{t.logs.started_at}</th>
                                    <th scope="col">{t.logs.task_label}</th>
                                    <th scope="col">{t.logs.status}</th>
                                </tr>
                            </thead>
                            <tbody>
                                {events.map((event, index) => (
                                    <tr key={event.run_id} data-key={event.popup_id}>
                                        <td class="row-number">{groupedNumber(history_offset + index + 1)}</td>
                                        <td>{Time(event.time, { splitTime: true })}</td>
                                        <th scope="row">{event.task}</th>
                                        <td><a id={event.popup_id} class="status-link" href={event.detail_url}>{event.result}</a>
                                            {event.edit_suffix ? <span class="operation-note">{event.edit_suffix}</span> : null}
                                            {event.notes.map((note, index) => (
                                                <span key={index} class="operation-note">{" " + note}</span>
                                            ))}
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                </div>
            </div>
        </section>
    );
}

function RoutineRow({ routine, t }) {
    const { targets } = routine;
    return (
        <li class="routine-row" id={"routine-" + routine.identifier}>
            <div>
                <h4 id={"routine-" + routine.identifier + "-heading"}>
                    {targets.length === 1 ? <a href={targets[0].url} title={targets[0].title}>{targets[0].label}</a> : routine.name}
                </h4>
                {targets.length > 1 ? (
                    <ul class="routine-targets" role="list">
                        {targets.map(target => (
                            <li key={target.title}>
                                <a href={target.url} title={target.title} aria-label={target.title}>{target.label}</a>
                                {target.result ? " " + target.result : null}
                            </li>
                        ))}
                    </ul>
                ) : targets[0]?.result ? <span class="operation-note">{targets[0].result}</span> : null}
            </div>
            <p class="routine-status">
                <a class="status-link" id={"report-details-" + routine.identifier} href={routine.detail_url}>{routine.status}</a>
                <Notes notes={routine.notes} />
                {routine.coverage ? <span class="operation-note routine-coverage">{routine.coverage}</span> : null}
            </p>
            <dl class="routine-meta">
                {routine.observed.known ? (
                    <div><dt>{routine.running ? t.reports.execution_started : t.reports.last_execution}</dt><dd>{Time(routine.observed)}{" UTC"}</dd></div>
                ) : null}
                <div><dt>{t.reports.next_execution}</dt><dd
                    data-observation-expires={routine.schedule.expires ?? undefined}
                    data-stale-text={routine.schedule.expires ? t.ops.schedule_stale : undefined}
                >
                    {routine.schedule.time.known ? <>{Time(routine.schedule.time)}{" UTC"}</> : routine.schedule.label}
                </dd></div>
            </dl>
        </li>
    );
}

export function Routines(context) {
    const { routines, status_availability, status_available, t } = context;
    return (
        <div id="tool-status" {...clockAttributes(context.clock)}>
            <p id="live-notice" class="ui-message ui-message--notice ui-message--inline" role="status" hidden>
                {t.ops.live_stale}
            </p>
            {status_available ? null : <p class="ui-message ui-message--notice">{status_availability}</p>}
            <section class="section-flat" aria-labelledby="tool-status-heading">
                <h3 id="tool-status-heading" data-heading-link="">{t.reports.panel}</h3>
                <ul class="routine-rows" role="list">
                    {routines.map(routine => <RoutineRow key={routine.identifier} routine={routine} t={t} />)}
                </ul>
            </section>
        </div>
    );
}

export function Server(context) {
    const { server, t } = context;
    return (
        <div id="live-server-status" {...clockAttributes(context.clock)}>
            <h2 id="server-status-heading">{t.server.heading}</h2>
            <p id="server-runtime">
                {server.version_parts[0]}<a href={server.version_url}>{server.version}</a>{server.version_parts[1]}
                <span
                    data-clock={server.started ? "uptime" : undefined}
                    data-started-at={server.started ?? undefined}
                    data-uptime-template={server.template ?? undefined}
                    data-uptime-compact-template={server.compact_template ?? undefined}
                    data-uptime-unknown={server.started ? server.unknown : undefined}
                >{server.label}</span>
            </p>
            <ul>
                {server.links.map(link => <li key={link.url}><a href={link.url}>{link.label}</a></li>)}
            </ul>
        </div>
    );
}

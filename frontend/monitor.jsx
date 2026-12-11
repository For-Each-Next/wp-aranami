/** Present server status, schedules, and on-wiki report activity. */
import { jsx } from "./rendering.js";
import { Fragment } from "@vue/runtime-dom";
import { ReportDetails, ReportLog, Routines, Server } from "./status.jsx";

export function MonitorContents(context) {
    const { report_detail, t } = context;
    if (report_detail) {
        const { event, publications } = report_detail;
        return (
            <>
                {publications ? <li><a href="#report-publications-heading">{t.observability.publications}</a></li> : null}
                {event && (event.stages.length || event.truncated) ? <li><a href="#report-actions-heading">{t.reports.actions}</a></li> : null}
            </>
        );
    }
    return (
        <>
            <li>
                <a href="#site-reports-heading">{t.reports.heading}</a>
                <ul>
                    <li><a href="#tool-status-heading">{t.reports.panel}</a></li>
                    <li><a href="#recent-events">{t.reports.log}</a></li>
                </ul>
            </li>
            <li><a href="#server-status-heading">{t.server.heading}</a></li>
        </>
    );
}

export function Monitor(context) {
    const { report_detail, t } = context;
    if (report_detail) return ReportDetails(context);
    return (
        <>
            <section class="section-flat" aria-labelledby="site-reports-heading">
                <h2 id="site-reports-heading">{t.reports.heading}</h2>
                {Routines(context)}
                <div id="report-history" tabindex="-1">
                    {ReportLog(context)}
                </div>
            </section>
            <section class="section-flat" aria-labelledby="server-status-heading">
                {Server(context)}
            </section>
        </>
    );
}

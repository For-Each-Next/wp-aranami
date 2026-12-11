/** Build the dashboard from the current saved observations. */
import { jsx, attribute, display, hasContent } from "./rendering.js";
import { Fragment } from "@vue/runtime-dom";
import { ArticleEntries, Highlights, NoticeMessage, Reviews, SectionUpdated } from "./articles.jsx";

export function DashboardContents(context) {
    const { reviews, sections, t } = context;
    return (
        <>
            {hasContent(reviews) ? (
                <li>
                    <a href="#reviews">{t.reviews.heading}</a>
                </li>
            ) : null}
            <li>
                <a href="#discussions">{t.reviews.discussions}</a>
            </li>
            <li><a href="#project-activity">{t.page.project_activity}</a></li>
            {(sections ?? []).map((section) => (
                <li key={section.key}>
                    <a href={"#homepage-" + attribute(section.key)}>{display(section.title)}</a>
                </li>
            ))}
        </>
    );
}

function ActivityEntries({ entries, t }) {
    return (
        <ul class="project-activity-entries" role="list">
            {entries.map(entry => (
                <li key={entry.key} data-observation-key={entry.key} class={entry.closed ? "project-activity-closed" : undefined}>
                    <div class="project-activity-meta">
                        <strong>{entry.type}</strong>
                        {entry.date ? <time datetime={entry.date}>{entry.date_label}</time> : <span>{entry.date_label}</span>}
                        {entry.closed_date ? <span>{t.activity.completed_on}{" "}<time datetime={entry.closed_date.date}>{entry.closed_date.date_label}</time></span> : null}
                    </div>
                    {display(entry.sentence)}
                </li>
            ))}
        </ul>
    );
}

function ProjectActivity({ activity, t }) {
    return (
        <section class="reader-section project-activity" id="project-activity" aria-labelledby="project-activity-heading">
            <header class="reader-section-header">
                <h2 id="project-activity-heading">{t.page.project_activity}</h2>
                <SectionUpdated updated={activity.updated} label={t.page.updated} />
            </header>
            {activity.empty || activity.notice ? (
                <p class="reader-empty">{display(activity.empty || activity.notice)}</p>
            ) : null}
            {!activity.empty ? <>
                <h3>{t.activity.open}</h3>
                {activity.open.length ? <ActivityEntries entries={activity.open} t={t} /> : <p class="reader-empty">{t.activity.no_open}</p>}
                {['completed', 'scheduled'].map(group => activity[group].length ? (
                    <details key={group} class="dashboard-disclosure" data-reader-disclosure="">
                        <summary>{t.activity[group]}</summary>
                        <ActivityEntries entries={activity[group]} t={t} />
                    </details>
                ) : null)}
            </> : null}
        </section>
    );
}

export function Dashboard(context) {
    const { article_counts, discussions, discussions_url, notice, project_activity, tagline, t } = context;
    return (
        <>
            <div class="dashboard-welcome">
                <p><strong>{t.page.welcome}</strong><span>{display(tagline)}</span></p>
                {article_counts ? <p class="dashboard-article-counts">{display(article_counts)}</p> : null}
            </div>
            {notice ? <NoticeMessage message={notice} /> : null}
            <div class="dashboard-grid">
                <div class="dashboard-activity reader-panel">
                    <Reviews {...context} />
                    <section class="reader-section" id="discussions" aria-labelledby="discussions-heading">
                        <header class="reader-section-header">
                            <h2 id="discussions-heading">{t.reviews.discussions}</h2>
                            <SectionUpdated updated={discussions?.updated} label={t.page.updated} />
                        </header>
                        {discussions ? <ArticleEntries section={discussions} /> : null}
                    </section>
                    <p class="dashboard-discussions-link"><a href={discussions_url}>{t.discussions.heading}</a></p>
                    <ProjectActivity activity={project_activity} t={t} />
                </div>
                <Highlights {...context} />
            </div>
        </>
    );
}

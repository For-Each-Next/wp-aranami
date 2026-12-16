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
            {(sections ?? []).map((section) => (
                <li key={section.key}>
                    <a href={"#homepage-" + attribute(section.key)}>{display(section.title)}</a>
                </li>
            ))}
            <li><a href="#project-activity">{t.page.project_activity}</a></li>
        </>
    );
}

function ProjectActivity({ activity, title, labels, updatedLabel }) {
    const Shortcuts = activity.empty ? "div" : "nav";
    const shortcuts = activity.shortcuts ?? activity.groups;
    return (
        <section class="reader-section reader-panel project-activity" id="project-activity" aria-labelledby="project-activity-heading">
            <header class="reader-section-header">
                <h2 id="project-activity-heading">{title}</h2>
                <SectionUpdated updated={activity.updated} label={updatedLabel} />
            </header>
            {shortcuts.length ? (
                <Shortcuts class="project-activity-links" role={activity.empty ? "group" : undefined} aria-labelledby="project-activity-quick-links">
                    <span id="project-activity-quick-links">{labels.quick_links}</span>
                    {shortcuts.map((group) => group.anchor ? (
                        <a key={group.key} href={"#" + group.anchor} title={group.title}
                            aria-label={group.abbreviation + " · " + group.title}>{group.abbreviation}</a>
                    ) : (
                        <abbr key={group.key} title={group.title}>{group.abbreviation}</abbr>
                    ))}
                </Shortcuts>
            ) : null}
            {activity.empty || activity.notice ? (
                <p class="reader-empty">{display(activity.empty || activity.notice)}</p>
            ) : null}
            {!activity.empty ? activity.groups.map((group) => (
                <Fragment key={group.key}>
                    <h3 id={group.anchor}>{display(group.title)}</h3>
                    <ul>
                        {group.entries.map((entry) => (
                            <li key={entry.key} class={entry.closed ? "project-activity-closed" : undefined}>
                                {entry.date ? (
                                    <time datetime={entry.date}>{display(entry.date_label)}</time>
                                ) : <span class="project-activity-date">{display(entry.date_label)}</span>}
                                {labels.date_separator}
                                {display(entry.sentence)}
                            </li>
                        ))}
                    </ul>
                </Fragment>
            )) : null}
        </section>
    );
}

export function Dashboard(context) {
    const { article_counts, discussions, notice, project_activity, tagline, t } = context;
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
                </div>
                <Highlights {...context} />
            </div>
            <ProjectActivity activity={project_activity} title={t.page.project_activity} labels={t.activity} updatedLabel={t.page.updated} />
        </>
    );
}

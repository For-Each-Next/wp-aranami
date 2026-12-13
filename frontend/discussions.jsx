/** Display the saved discussion groups and update time. */
import { jsx, attribute, display, hasContent } from "./rendering.js";
import { ArticleEntries, NoticeMessage } from "./articles.jsx";

export function DiscussionsContents({ groups }) {
    return (groups ?? []).flatMap((section) => section.weeks ? DiscussionsContents({ groups: section.weeks }) : (
        <li key={section.key}>
            <a href={"#" + attribute(section.key)}>{display(section.title)}</a>
        </li>
    ));
}

/** Render one week or one group of nonarticle discussions. */
function DiscussionSection({ section }) {
    const headingId = section.key + "-heading";
    return (
        <section class="reader-section" id={section.key} aria-labelledby={headingId}>
            <header class="reader-section-header"><h2 id={headingId}>{display(section.title)}</h2></header>
            <ArticleEntries section={section} />
        </section>
    );
}

export function Discussions(context) {
    const { groups, unavailable, t } = context;
    const articles = groups?.find((section) => section.key === "discussion-articles");
    return (
        <div class="discussion-archive">
            <p class="reader-section-intro">{t.discussions.archive_intro}</p>
            {hasContent(unavailable) ? <NoticeMessage message={unavailable} /> : null}
            {articles ? (
                <div class="discussion-archive-grid">
                    <div class="reader-panel" id={articles.key} role="group" aria-labelledby={articles.key + "-heading"}>
                        <span class="visually-hidden" id={articles.key + "-heading"}>{display(articles.title)}</span>
                        {articles.weeks.map((week) => <DiscussionSection key={week.key} section={week} />)}
                    </div>
                    <div class="discussion-sidebar reader-panel reader-panel--secondary">
                        {groups.filter((section) => section !== articles).map((section) => (
                            <DiscussionSection key={section.key} section={section} />
                        ))}
                    </div>
                </div>
            ) : null}
        </div>
    );
}

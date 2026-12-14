/** Display saved discussion groups in contents order. */
import { jsx, attribute, display, hasContent } from "./rendering.js";
import { ArticleEntries, NoticeMessage } from "./articles.jsx";

export function DiscussionsContents({ groups }) {
    return (groups ?? []).map((group) => (
        <li key={group.key}>
            <a href={"#" + attribute(group.key)}>{display(group.title)}</a>
            <ul>
                {group.sections.map((section) => (
                    <li key={section.key}>
                        <a href={"#" + attribute(section.key)}>{display(section.title)}</a>
                    </li>
                ))}
            </ul>
        </li>
    ));
}

/** Render one week or one group of nonarticle discussions. */
function DiscussionSection({ section }) {
    const headingId = section.key + "-heading";
    return (
        <section class="reader-section" id={section.key} aria-labelledby={headingId}>
            <h3 id={headingId} data-heading-link="">{display(section.title)}</h3>
            <ArticleEntries section={section} topicHeading="h4" />
        </section>
    );
}

export function Discussions(context) {
    const { groups, unavailable, t } = context;
    return (
        <div class="discussion-archive">
            <p class="page-description">{t.discussions.archive_intro}</p>
            {hasContent(unavailable) ? <NoticeMessage message={unavailable} /> : null}
            {groups?.map((group) => (
                <section key={group.key} class="section-flat" id={group.key} aria-labelledby={group.key + "-heading"}>
                    <h2 id={group.key + "-heading"}>{display(group.title)}</h2>
                    {group.sections.map((section) => <DiscussionSection key={section.key} section={section} />)}
                </section>
            ))}
        </div>
    );
}

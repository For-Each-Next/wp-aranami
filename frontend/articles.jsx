/** Render saved article, review and discussion entries. */
import { jsx, attribute, display } from "./rendering.js";
import { Fragment } from "@vue/runtime-dom";

export function NoticeMessage({ message }) {
    return (
        <div class="cdx-message cdx-message--block cdx-message--notice" aria-live="polite">
            <span class="cdx-message__icon" aria-hidden="true"></span>
            <div class="cdx-message__content">{display(message)}</div>
        </div>
    );
}

function InfoChip({ status, activity }) {
    if (!status) return null;
    return (
        <div class={"cdx-info-chip cdx-info-chip--" + status.tone}
            data-discussion-activity={activity ? status.key : undefined}>
            {status.tone === "success" ? <span class="cdx-info-chip__icon" aria-hidden="true"></span> : null}
            <span class="cdx-info-chip__text">{display(status.label)}</span>
        </div>
    );
}

function ReviewMetadata({ card, sizeClass }) {
    const dates = card.review_dates ?? [];
    const counts = card.review_counts;
    const size = card.review_section_size;
    if (!(card.review_link || dates.length || counts || size)) return null;
    return (
        <ul class="reader-metadata" role="list">
            {card.review_link ? <li class="review-source">{display(card.review_link)}</li> : null}
            {dates.map((date) => {
                const title = attribute(date.label);
                const time = <time datetime={attribute(date.value)} title={title}>{display(date.elapsed)}</time>;
                return (
                    <li key={date.event} data-review-event={date.event}>
                        {display(date.prefix)}
                        {date.url ? (
                            <a href={attribute(date.url)} title={title}
                                class="review-timestamp" aria-label={title}>{time}</a>
                        ) : time}
                        {display(date.suffix)}
                    </li>
                );
            })}
            {counts?.participants ? <li class="review-participants">{display(counts.participants)}</li> : null}
            {counts?.comments ? <li class="review-comments">{display(counts.comments)}</li> : null}
            {size ? <li class={sizeClass} title={attribute(size.description)}>{display(size.label)}</li> : null}
        </ul>
    );
}

function ArticleExtract({ card, discussion }) {
    if (!card.extract) return null;
    return (
        <p class={discussion ? "article-extract discussion-opening" : "article-extract"}>
            <bdi lang={attribute(card.extract_language)}>{display(card.extract)}</bdi>
        </p>
    );
}

function HighlightMetadata({ card }) {
    if (card.pageviews_url) {
        return (
            <ul class="reader-metadata" role="list">
                <li><a href={attribute(card.pageviews_url)} class="pageviews-number">{display(card.views)}</a></li>
                {card.site_rank ? <li><a class="site-rank" href={attribute(card.site_rank_url)}>{display(card.site_rank)}</a></li> : null}
            </ul>
        );
    }
    const { showcase_type, kind, date, date_note } = card;
    if (!(showcase_type || kind || date)) return null;
    return (
        <ul class="reader-metadata" role="list">
            {showcase_type ? <li class="homepage-type">{display(showcase_type.description)}</li> : kind ? <li>{display(kind)}</li> : null}
            {date ? (
                <li>
                    <time datetime={attribute(date.value)} title={attribute(date.title || date.value)} aria-label={date.description ?? undefined}>{display(date.label)}</time>
                    {date_note ? <abbr class="date-note-marker" title={attribute(date_note)} aria-label={attribute(date_note)}>†</abbr> : null}
                </li>
            ) : null}
        </ul>
    );
}

function ArticleEntry({ card, heading, review }) {
    return (
        <article class="article-card-body" aria-labelledby={heading}>
            <header class="reader-row-heading">
                <h3 id={heading} class={card.long_title ? "article-summary long-title" : "article-summary"}><bdi lang={attribute(card.title_language)}>{display(card.link)}</bdi></h3>
                <InfoChip status={card.review_status} />
            </header>
            {review ? <ReviewMetadata card={card} sizeClass="review-section-size" /> : <HighlightMetadata card={card} />}
            <ArticleExtract card={card} />
        </article>
    );
}

function DiscussionEntry({ card, heading, topicId }) {
    return (
        <article class="article-card-body discussion-card" aria-labelledby={heading}>
            <header class="reader-row-heading">
                <h3 id={heading} class={card.long_title ? "discussion-topic long-title" : "discussion-topic"}>
                    <bdi class="discussion-subject" lang={attribute(card.title_language)}>{display(card.link)}</bdi>
                    {" — "}
                    <bdi id={topicId} lang={attribute(card.title_language)}>{display(card.discussion_link)}</bdi>
                </h3>
                <InfoChip status={card.discussion_activity} activity={true} />
            </header>
            <ReviewMetadata card={card} sizeClass="discussion-size" />
            <ArticleExtract card={card} discussion={true} />
        </article>
    );
}

export function ArticleEntries({ section }) {
    if (section.empty) return <p class="reader-empty">{display(section.empty)}</p>;
    const List = section.is_review ? "ul" : "ol";
    return (
        <List class={section.key === "pageviews" ? "reader-list ranking-list" : "reader-list"} role="list">
            {section.cards.map((card, index) => {
                const id = section.key + "-" + (index + 1);
                return (
                    <li key={id} class="article-card" data-observation-key={attribute(card.key)} value={card.rank ?? undefined}>
                        {section.is_discussion ? (
                            <DiscussionEntry card={card} heading={"article-" + id} topicId={"discussion-topic-" + id} />
                        ) : (
                            <ArticleEntry card={card} heading={"article-" + id} review={section.is_review} />
                        )}
                    </li>
                );
            })}
        </List>
    );
}

export function Highlights(context) {
    const { sections } = context;
    if (!sections?.length) return null;
    return (
        <div class="dashboard-highlights reader-panel reader-panel--secondary">
            {sections.map((section) => (
                <section key={section.key} class="reader-section" aria-labelledby={"homepage-" + section.key}>
                    <header class="reader-section-header">
                        <h2 id={"homepage-" + section.key}>{display(section.title)}</h2>
                        {section.period ? (
                            <time class="ranking-date" datetime={attribute(section.period.value)} title={attribute(section.period.value)}>{display(section.period.label)}</time>
                        ) : null}
                    </header>
                    {section.description ? <p class="reader-section-intro">{display(section.description)}</p> : null}
                    <ArticleEntries section={section} />
                </section>
            ))}
        </div>
    );
}

export function Reviews(context) {
    const { reviews, t } = context;
    if (!reviews) return null;
    return (
        <section class="reader-section" id="reviews" aria-labelledby="reviews-heading">
            <header class="reader-section-header">
                <h2 id="reviews-heading">{t.reviews.heading}</h2>
            </header>
            <ArticleEntries section={reviews} />
        </section>
    );
}

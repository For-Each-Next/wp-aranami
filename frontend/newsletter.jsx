/** Render draft selections and keep wikitext available as literal text. */
import { Fragment } from "@vue/runtime-dom";
import { jsx, iconHref, attribute, display, hasContent } from "./rendering.js";
import { Accordion, NewsletterDraft, Time } from "./shared.jsx";

export function NewsletterContents(context) {
    const { available, drafts } = context;
    if (!hasContent(available)) return null;
    return (drafts ?? []).map((draft, index) => {
        const draftNumber = index + 1;
        return (
            <li key={draftNumber}>
                <a href={`#newsletter-page-${draftNumber}`}>{display(draft.heading)}</a>
            </li>
        );
    });
}

/** Group the two saved-draft queries without carrying dates between issues. */
function NewsletterQuery(context) {
    const {
        archive_choices,
        archived_issue,
        draft_history,
        issue_choices,
        locale,
        selected_issue,
        t,
    } = context;
    return (
        <Accordion class="newsletter-query" label={t.newsletter.query} headingLevel="h2" separation="outline" expanded>
            <div class="form-fields">
                <form class="newsletter-controls form-layout" action="/newsletter/" method="get" data-newsletter-issue-form="">
                    <fieldset id="newsletter-issue" class="form-fieldset">
                        <legend id="newsletter-issue-label">{t.newsletter.issue}</legend>
                        <div class="form-fields" data-newsletter-issue-options="">
                            {hasContent(archived_issue) ? (
                                <p class="context" data-newsletter-archived-issue={attribute(selected_issue)}>
                                    {display(selected_issue)}
                                    {" ("}
                                    {display(t.newsletter.choice?.archived)}
                                    {")"}
                                </p>
                            ) : null}
                            <div class="newsletter-issue-selection form-options">
                                {(issue_choices ?? []).map(choice => (
                                    <div class="cdx-radio cdx-radio--inline" key={choice.value}>
                                        <div class="cdx-radio__wrapper">
                                            <input
                                                id={`newsletter-choice-${choice.value}`}
                                                class="cdx-radio__input"
                                                type="radio"
                                                name="issue"
                                                value={attribute(choice.value)}
                                                checked={hasContent(choice.checked)}
                                                required
                                            />
                                            <span class="cdx-radio__icon" aria-hidden="true"></span>
                                            <label class="cdx-radio__label" for={`newsletter-choice-${choice.value}`}>
                                                {display(choice.value)}{" ("}{display(choice.label)}{")"}
                                            </label>
                                        </div>
                                    </div>
                                ))}
                            </div>
                            {hasContent(archive_choices) ? (
                                <nav class="newsletter-archives" aria-label={t.newsletter.archives}>
                                    <span>{t.newsletter.archives}</span>
                                    <ul>
                                        {archive_choices.map(archive => (
                                            <li key={archive.value}>
                                                <a href={attribute(archive.url)} aria-current={archive.current ? "page" : undefined}>
                                                    {display(archive.value)}
                                                </a>
                                            </li>
                                        ))}
                                    </ul>
                                </nav>
                            ) : null}
                        </div>
                    </fieldset>
                    <noscript>
                        <button type="submit" class="ui-button ui-button--action-progressive ui-button--weight-primary">
                            {t.newsletter.issue_view}
                        </button>
                    </noscript>
                    <input type="hidden" name="lang" value={attribute(locale)} />
                </form>
                <div data-newsletter-date-controls="">
                    {hasContent(draft_history?.dates) || hasContent(draft_history?.selected) ? (
                        <form class="newsletter-date-controls" action="/newsletter/" method="get">
                            <div class="newsletter-date-selection form-layout">
                                <div class="form-field">
                                    <label
                                        class="form-label"
                                        id="newsletter-date-label"
                                        for="newsletter-data-date"
                                    >
                                        {display(t.newsletter.history?.date)}
                                    </label>
                                    <div class="ui-text-input">
                                        <input
                                            class="ui-text-input__input"
                                            id="newsletter-data-date"
                                            name="date"
                                            type="date"
                                            value={attribute(draft_history?.form_date)}
                                            {...(hasContent(draft_history?.minimum)
                                                ? {
                                                      min: attribute(draft_history?.minimum),
                                                      max: attribute(draft_history?.maximum),
                                                      list: "newsletter-saved-dates",
                                                  }
                                                : {})}
                                            required
                                        />
                                    </div>
                                </div>
                                <noscript>
                                    <button type="submit" class="ui-button ui-button--action-progressive ui-button--weight-primary">
                                        {display(t.newsletter.history?.view)}
                                    </button>
                                </noscript>
                            </div>
                            <input type="hidden" name="issue" value={attribute(selected_issue)} />
                            <input type="hidden" name="lang" value={attribute(locale)} />
                            {hasContent(draft_history?.dates) ? (
                                <datalist id="newsletter-saved-dates">
                                    {(draft_history?.dates ?? []).map((day, dayIndex) => (
                                        <option key={dayIndex} value={attribute(day)}></option>
                                    ))}
                                </datalist>
                            ) : null}
                        </form>
                    ) : null}
                </div>
            </div>
        </Accordion>
    );
}

export function Newsletter(context) {
    const {available, draft_history, drafts, introduction, newsletter_helper, t} = context;
    return (
        <div data-newsletter-content={""}>
            <p class="page-description">{display(introduction)}</p>
            <NewsletterQuery {...context} />
            <div
                class="ui-message ui-message--warning ui-message--inline"
                role="status"
                hidden
                data-newsletter-load-status={""}
                data-failure={t.newsletter.load_failed}
            >
                <svg class="ui-icon ui-message__icon" viewBox="0 0 20 20" aria-hidden="true">
                    <use href={iconHref(context, "message-notice")}></use>
                </svg>
                <div class="ui-message__content"></div>
            </div>
            <div data-newsletter-result={""}>
                {hasContent(draft_history?.selected) && hasContent(available) ? (
                    <p class="context newsletter-observation">
                        {display(t.newsletter.history?.through)}{" "}
                        <time datetime={attribute(draft_history?.selected)}>
                            {display(draft_history?.selected)}
                        </time>
                        {" · "}
                        {display(t.newsletter.history?.generated)}{" "}
                        {Time(draft_history.generated)}
                    </p>
                ) : null}
                {!hasContent(available) ? (
                    <div class="ui-message ui-message--notice" role="status">
                        <svg class="ui-icon ui-message__icon" viewBox="0 0 20 20" aria-hidden="true">
                            <use href={iconHref(context, "message-notice")}></use>
                        </svg>
                        <div class="ui-message__content">{t.newsletter.unavailable}</div>
                    </div>
                ) : null}
                {hasContent(newsletter_helper) ? (
                    <p class="context">
                        {display(t.newsletter.helper_note)}{" "}
                        <a href="/aranami-helper.user.js">{display(t.newsletter.helper_install)}</a>
                    </p>
                ) : null}
                {hasContent(available)
                    ? (drafts ?? []).map((draft, draftIndex) => (
                          <section
                              key={draftIndex}
                              class="newsletter-draft"
                              id={"newsletter-page-" + attribute(draftIndex + 1)}
                              aria-labelledby={attribute(draft.heading_id)}
                          >
                              <h2 id={attribute(draft.heading_id)}>
                                  {display(draft?.heading)}
                              </h2>
                              {NewsletterDraft({
                                  draft,
                                  draft_index: draftIndex + 1,
                              })}
                              <div class="newsletter-copy-controls">
                                  <button
                                      type="button"
                                      class="ui-button ui-button--action-default ui-button--weight-normal"
                                      data-newsletter-copy={
                                          "newsletter-text-" + attribute(draftIndex + 1)
                                      }
                                      data-copy-success={attribute(t.newsletter.copied)}
                                      data-copy-failure={attribute(t.newsletter.copy_fallback)}
                                      aria-describedby={
                                          "newsletter-copy-status-" + attribute(draftIndex + 1)
                                      }
                                  >
                                      {display(t.newsletter["copy"])}
                                  </button>
                                  <a
                                      class="ui-button ui-button--fake-button ui-button--fake-button--enabled ui-button--action-default ui-button--weight-normal"
                                      href={attribute(draft?.url)}
                                  >
                                      {display(t.newsletter.view_page)}
                                  </a>
                                  <a
                                      class="ui-button ui-button--fake-button ui-button--fake-button--enabled ui-button--action-progressive ui-button--weight-primary"
                                      href={attribute(draft?.edit_url)}
                                      data-newsletter-open={draft.edit_handoff?.url}
                                      data-newsletter-packet={draft.edit_handoff?.packet}
                                  >
                                      {display(t.newsletter.edit_page)}
                                  </a>
                                  <span
                                      id={"newsletter-copy-status-" + attribute(draftIndex + 1)}
                                      role="status"
                                      aria-live="polite"
                                      data-newsletter-status={""}
                                      data-newsletter-open-failure={draft.edit_handoff ? t.newsletter.helper_failure : null}
                                  ></span>
                              </div>
                          </section>
                      ))
                    : null}
            </div>
        </div>
    );
}

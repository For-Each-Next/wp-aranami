/** Render native GET pagination for the maintenance worklist. */
import { jsx, iconHref, attribute, display, hasContent } from "./rendering.js";
import { Fragment } from "@vue/runtime-dom";
import { HiddenFields } from "./shared.jsx";

export function MaintenancePagination(context) {
    const { first, following, last, previous, range_label, selection, t, worklist_path } = context;
    return (
        <nav class="ui-table-pager" aria-label={t.nav.checks} data-pages={context.worklist_pages} data-size={selection.limit || "10"} data-failed={t.reports.page_failed}>
            <form class="page-size ui-table-pager__start" action={attribute(worklist_path)} method="get">
                {HiddenFields(selection, ["page", "limit"])}
                <label class="visually-hidden" for="maintenance-limit">
                    {t.backlog.rows}
                </label>
                <select class="ui-select" id="maintenance-limit" name="limit">
                    {["10", "20", "50"].map((size, sizeIndex) => (
                        <option
                            key={sizeIndex}
                            value={attribute(size)}
                            {...(size === (selection?.["limit"] ?? "10") ? { selected: true } : {})}
                        >
                            {display(size)}
                        </option>
                    ))}
                </select>
                <noscript>
                    <button
                        class="ui-button ui-button--action-default ui-button--weight-normal page-size-submit"
                        type="submit"
                    >
                        {t.backlog.go}
                    </button>
                </noscript>
            </form>
            <div class="ui-table-pager__center">{display(range_label)}</div>
            <div class="ui-table-pager__end">
                {[
                    ["first", first, t.reports.first, "first"],
                    ["previous", previous, t.backlog.previous, "prev"],
                    ["next", following, t.backlog.next, "next"],
                    ["last", last, t.reports.last, "last"],
                ].map(([name, url, label, relation], nameIndex) => (
                    <Fragment key={nameIndex}>
                        {hasContent(url) ? (
                            <a
                                class="ui-button ui-button--fake-button ui-button--fake-button--enabled ui-button--icon-only ui-button--action-default ui-button--weight-quiet"
                                href={attribute(url)}
                                rel={attribute(relation)}
                                data-page={attribute(name)}
                                aria-label={attribute(label)}
                                title={attribute(label)}
                            >
                                <span class="ui-icon ui-icon--medium">
                                    <svg viewBox="0 0 20 20" aria-hidden="true">
                                        <use href={iconHref(context, "page-") + attribute(name)}></use>
                                    </svg>
                                </span>
                            </a>
                        ) : (
                            <button
                                class="ui-button ui-button--icon-only ui-button--action-default ui-button--weight-quiet"
                                type="button"
                                data-page={attribute(name)}
                                aria-label={attribute(label)}
                                title={attribute(label)}
                                disabled
                            >
                                <span class="ui-icon ui-icon--medium">
                                    <svg viewBox="0 0 20 20" aria-hidden="true">
                                        <use href={iconHref(context, "page-") + attribute(name)}></use>
                                    </svg>
                                </span>
                            </button>
                        )}
                    </Fragment>
                ))}
            </div>
        </nav>
    );
}

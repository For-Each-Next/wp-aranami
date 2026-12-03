/** Render the selected maintenance worklist with native GET controls. */
import { jsx, attribute, display, hasContent } from "./rendering.js";
import { Fragment } from "@vue/runtime-dom";
import { ConsistencyFindings, ConsistencyUserscript, MaintenancePagination } from "./checks.jsx";
import { HiddenFields } from "./shared.jsx";

export function Maintenance(context) {
    const { category_heading, clear_url, selection, t, task_choices, worklist_path } = context;
    return (
        <>
            {ConsistencyUserscript(context)}
            <a href={attribute(worklist_path)} class="back">
                {t.nav.checks}
            </a>
            <div id="maintenance-browser">
                <nav class="maintenance-navigation" aria-label={t.nav.checks}>
                    <details class="navigation-tools maintenance-menu">
                        <summary class="ui-button ui-button--action-default ui-button--weight-normal">
                            {t.nav.checks}
                        </summary>
                        <ul class="navigation-tools-list">
                            {(task_choices ?? []).map((choice, choiceIndex) => (
                                <li key={choiceIndex}>
                                    <a
                                        href={attribute(choice?.url)}
                                        {...(hasContent(choice?.current)
                                            ? { "aria-current": "page" }
                                            : {})}
                                    >
                                        {display(choice?.label)}
                                    </a>
                                </li>
                            ))}
                        </ul>
                    </details>
                </nav>
                <form
                    class="maintenance-search form-layout form-module"
                    role="search"
                    action={attribute(worklist_path)}
                    method="get"
                >
                    {HiddenFields(selection, ["page", "q", "regex"])}
                    <div class="form-fields">
                        <div class="form-field">
                            <label class="form-label" for="maintenance-query">
                                {t.backlog.search}
                            </label>
                            <div class="ui-text-input">
                                <input
                                    class="ui-text-input__input"
                                    id="maintenance-query"
                                    name="q"
                                    type="search"
                                    maxlength="200"
                                    value={attribute(selection?.["q"] ?? "")}
                                />
                            </div>
                        </div>
                    </div>
                    <div class="form-actions">
                        {hasContent(selection?.["q"] ?? undefined) ||
                            hasContent(selection?.["quality"] ?? undefined) ||
                            hasContent(selection?.["importance"] ?? undefined) ||
                            hasContent(selection?.["quality_to"] ?? undefined) ||
                            hasContent(selection?.["importance_to"] ?? undefined) ||
                            (selection?.["genre"] ?? "all") !== "all" ? (
                            <a
                                href={attribute(clear_url)}
                                class="ui-button ui-button--fake-button ui-button--fake-button--enabled ui-button--action-default ui-button--weight-quiet"
                            >
                                {display(t.backlog["clear"])}
                            </a>
                        ) : null}
                        <button
                            type="submit"
                            class="ui-button ui-button--action-progressive ui-button--weight-primary"
                        >
                            {t.backlog.search_action}
                        </button>
                    </div>
                </form>
                <div class="consistency-worklist" data-worklist-page="" data-page={context.worklist_page} data-total={context.worklist_total} tabindex="-1">
                    <div class="ui-table__header">
                        <div class="ui-table__header__caption">{display(category_heading)}</div>
                    </div>
                    {ConsistencyFindings(context)}
                    {MaintenancePagination(context)}
                </div>
            </div>
        </>
    );
}

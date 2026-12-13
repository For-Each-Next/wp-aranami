/** Present the grouped consistency checks and their saved coverage. */
import { Fragment } from "@vue/runtime-dom";
import { jsx, attribute, display, hasContent } from "./rendering.js";
import { SourceUpdated } from "./shared.jsx";

export function ConsistencyContents(context) {
    const { consistency_sections } = context;
    return (consistency_sections ?? []).map((section, sectionIndex) => (
        <li key={sectionIndex}>
            <a href={"#" + attribute(section?.key)}>{display(section?.label)}</a>
        </li>
    ));
}

export function Consistency(context) {
    const { consistency_sections, consistency_status, t } = context;
    return (
        <>
            {display(context.userscript_notice)}
            <div id="maintenance-consistency" class="consistency-section">
                <div class="consistency-groups">
                    {(consistency_sections ?? []).map(section => display(section.html))}
                </div>
                {hasContent(consistency_status?.empty) ? <p>{t.consistency.empty}</p> : null}
                {!hasContent(consistency_status?.observed_at) ||
                hasContent(consistency_status?.incomplete) ? (
                    <p>{display(consistency_status?.message)}</p>
                ) : null}
                {SourceUpdated({
                    ...context,
                    updated: consistency_status?.updated,
                })}
            </div>
        </>
    );
}

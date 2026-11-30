/** Present the grouped consistency checks and their saved coverage. */
import { jsx, attribute, display, hasContent } from "./rendering.js";
import { Fragment } from "@vue/runtime-dom";
import { SourceUpdated } from "./shared.jsx";
import { ConsistencyFinding, ConsistencyUserscript } from "./checks.jsx";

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
            {ConsistencyUserscript(context)}
            <div id="maintenance-consistency" class="consistency-section">
                <div class="consistency-groups">
                    {(consistency_sections ?? []).map(section => (
                        <Fragment key={section.key}>
                            {hasContent(section.html) ? display(section.html) : (
                                <section
                                    class="consistency-group"
                                    aria-labelledby={attribute(section?.key)}
                                >
                                    <header class="consistency-group-heading">
                                        <h2 id={attribute(section?.key)}>{display(section?.label)}</h2>
                                    </header>
                                    <ul class="consistency-findings consistency-cards">
                                        {(section?.findings ?? []).map((finding, findingIndex) => (
                                            <li key={findingIndex}>
                                                {ConsistencyFinding({ ...context, section, finding })}
                                            </li>
                                        ))}
                                    </ul>
                                    {hasContent(section.worklist_url) ? (
                                        <p class="consistency-worklist-link">
                                            <a href={attribute(section.worklist_url)}
                                                aria-label={attribute(`${section.label} · ${section.worklist_label}`)}>
                                                {display(section.worklist_label)}
                                            </a>
                                        </p>
                                    ) : null}
                                </section>
                            )}
                        </Fragment>
                    ))}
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

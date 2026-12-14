/** Enhance project activity and discussion times on both reader pages. */

const root = document.querySelector(".reader-layout .page-content");

/** Leave comment links to the browser's ordinary link behavior. */
function tooltipOwner(target) {
    if (!(target instanceof Element) || target.closest("a")) return null;
    return target.closest(".project-activity-tooltip, [data-review-event]");
}

/** Open the same popover used for native activation on hover or keyboard focus. */
function showActivityTooltip(event) {
    if (event.type === "pointerover" && event.pointerType !== "mouse") return;
    if (event.type === "focusin" && !event.target.matches(":focus-visible")) return;
    const tooltip = tooltipOwner(event.target);
    if (!tooltip || tooltip === tooltipOwner(event.relatedTarget)) return;
    const trigger = tooltip.querySelector("button[popovertarget]");
    const popup = trigger.popoverTargetElement;
    if (popup && !popup.matches(":popover-open")) {
        popup.showPopover({ source: trigger });
    }
}

/** Keep the text open while the pointer or keyboard is within the control. */
function hideActivityTooltip(event) {
    if (event.type === "pointerout" && event.pointerType !== "mouse") return;
    const tooltip = tooltipOwner(event.target);
    if (!tooltip || tooltip === tooltipOwner(event.relatedTarget)) return;
    if (event.type === "pointerout" && tooltip.querySelector(":focus-visible")) return;
    if (event.type === "focusout" && tooltip.matches(":hover")) return;
    const popup = tooltip.lastElementChild;
    if (popup.hidePopover && popup.matches(":popover-open")) popup.hidePopover();
}

root?.addEventListener("pointerover", showActivityTooltip);
root?.addEventListener("focusin", showActivityTooltip);
root?.addEventListener("pointerout", hideActivityTooltip);
root?.addEventListener("focusout", hideActivityTooltip);

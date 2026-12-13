/** Enhance the dashboard's project activity. */

const root = document.querySelector(".dashboard-grid")?.parentElement;

/** Open the same popover used for native activation on hover or keyboard focus. */
function showActivityTooltip(event) {
    if (event.type === "pointerover" && event.pointerType !== "mouse") return;
    if (event.type === "focusin" && !event.target.matches(":focus-visible")) return;
    const tooltip = event.target.closest(".project-activity-tooltip");
    if (!tooltip || tooltip.contains(event.relatedTarget)) return;
    const popup = tooltip.lastElementChild;
    if (popup.showPopover && !popup.matches(":popover-open")) {
        popup.showPopover({ source: tooltip.firstElementChild });
    }
}

/** Keep the text open while the pointer or keyboard is within the control. */
function hideActivityTooltip(event) {
    if (event.type === "pointerout" && event.pointerType !== "mouse") return;
    const tooltip = event.target.closest(".project-activity-tooltip");
    if (!tooltip || tooltip.contains(event.relatedTarget)) return;
    if (event.type === "pointerout" && tooltip.querySelector(":focus-visible")) return;
    if (event.type === "focusout" && tooltip.matches(":hover")) return;
    const popup = tooltip.lastElementChild;
    if (popup.hidePopover && popup.matches(":popover-open")) popup.hidePopover();
}

root?.addEventListener("pointerover", showActivityTooltip);
root?.addEventListener("focusin", showActivityTooltip);
root?.addEventListener("pointerout", hideActivityTooltip);
root?.addEventListener("focusout", hideActivityTooltip);

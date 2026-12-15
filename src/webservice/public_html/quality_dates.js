/** Reject reversed native date ranges before a search reads its controls. */
export function initializeDateRange(dateRange) {
    const [start, end] = dateRange.querySelectorAll("input[type=date]");
    const feedback = dateRange.querySelector("[data-date-order]");
    const form = dateRange.closest("form");
    function clearDateError() {
        feedback.textContent = "";
        end.removeAttribute("aria-invalid");
        end.parentElement.classList.remove("cdx-text-input--status-error");
    }
    dateRange.addEventListener("input", clearDateError);
    form.addEventListener("reset", clearDateError);
    form.addEventListener("paged-search-restored", clearDateError);
    form.addEventListener("submit", event => {
        if (start.value && end.value && start.value > end.value) {
            event.preventDefault();
            const error = form.querySelector("[data-paged-search-error]");
            if (error) error.textContent = "";
            end.setAttribute("aria-invalid", "true");
            end.parentElement.classList.add("cdx-text-input--status-error");
            feedback.textContent = feedback.dataset.dateOrder;
            end.focus();
        } else clearDateError();
    }, {capture: true});
    return {start, end};
}

/** Validate date bounds and keep chart labels available to keyboard and touch users. */
for (const dateRange of document.querySelectorAll("[data-history-date-range]")) {
    const [start, end] = dateRange.querySelectorAll("input[type=date]");
    const feedback = dateRange.querySelector("[data-history-date-error]");
    const form = dateRange.closest("form");
    function clearDateError() {
        feedback.textContent = "";
        end.removeAttribute("aria-invalid");
        end.parentElement.classList.remove("cdx-text-input--status-error");
    }
    dateRange.addEventListener("input", clearDateError);
    form.addEventListener("paged-search-restored", clearDateError);
    form.addEventListener("submit", event => {
        if (start.value && end.value && start.value > end.value) {
            event.preventDefault();
            form.querySelector("[data-paged-search-error]").textContent = "";
            end.setAttribute("aria-invalid", "true");
            end.parentElement.classList.add("cdx-text-input--status-error");
            feedback.textContent = feedback.dataset.dateOrder;
            end.focus();
        } else clearDateError();
    }, {capture: true});
}

const marksSelector = "[data-history-year]";

for (const chart of document.querySelectorAll(
    "[data-quality-history-chart], [data-quality-recognition-chart]",
)) {
    const marks = [...chart.querySelectorAll(marksSelector)];
    if (!marks.length) continue;

    const scroller = chart.closest(".table-scroll");
    const tooltip = scroller.parentElement.querySelector(".quality-history-tooltip");
    let current = marks[0];
    let hintMark;
    const positionHint = () => {
        if (!hintMark) return;

        const mark = hintMark.getBoundingClientRect();
        const frame = scroller.getBoundingClientRect();
        const { clientWidth, clientHeight } = document.documentElement;
        const left = Math.max(0, frame.left, mark.left);
        const right = Math.min(clientWidth, frame.right, mark.right);
        const top = Math.max(0, frame.top, mark.top);
        const bottom = Math.min(clientHeight, frame.bottom, mark.bottom);
        tooltip.hidden = left >= right || top >= bottom;
        if (tooltip.hidden) return;

        const gap = 6;
        const inset = 4;
        const x = (left + right - tooltip.offsetWidth) / 2;
        const above = top - tooltip.offsetHeight - gap;
        const y = above >= inset ? above : bottom + gap;
        tooltip.style.left = `${Math.max(inset, Math.min(x, clientWidth - tooltip.offsetWidth - inset))}px`;
        tooltip.style.top = `${Math.max(inset, Math.min(y, clientHeight - tooltip.offsetHeight - inset))}px`;
    };
    const showHint = mark => {
        hintMark = mark;
        tooltip.textContent = mark.getAttribute("aria-label");
        positionHint();
    };
    const hideHint = () => {
        hintMark = undefined;
        tooltip.hidden = true;
    };

    for (const mark of marks) {
        mark.tabIndex = mark === current ? 0 : -1;
    }
    chart.addEventListener("pointermove", event => {
        if (hintMark && event.pointerType !== "touch" && event.target.closest(marksSelector)) hideHint();
    });
    chart.addEventListener("click", event => {
        const mark = event.target.closest(marksSelector);
        if (!mark) return;
        mark.focus({ preventScroll: true });
        if (event.pointerType === "touch") showHint(mark);
    });
    chart.addEventListener("focusin", event => {
        if (!event.target.matches(marksSelector)) return;
        current.tabIndex = -1;
        current = event.target;
        current.tabIndex = 0;
        if (current.matches(":focus-visible")) showHint(current);
    });
    chart.addEventListener("focusout", hideHint);
    chart.addEventListener("keydown", event => {
        if (event.key === "Escape") {
            hideHint();
            return;
        }
        const index = marks.indexOf(current);
        const next = {
            ArrowLeft: index - 1,
            ArrowRight: index + 1,
            Home: 0,
            End: marks.length - 1,
        }[event.key];
        if (next === undefined) return;
        event.preventDefault();
        marks[next]?.focus();
    });
    window.addEventListener("scroll", positionHint, { capture: true, passive: true });
    window.addEventListener("resize", positionHint);
}

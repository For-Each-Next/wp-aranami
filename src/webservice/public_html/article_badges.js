/** Filter the native edition checkboxes and expose their selection as removable chips. */
const field = document.querySelector(".badge-editions");
if (field) {
    const summary = field.querySelector("summary");
    const chips = field.querySelector(".badge-edition-chips");
    const options = field.querySelector(".badge-edition-options");
    const checkboxes = [...options.querySelectorAll('input[name="edition"]')];
    const search = field.querySelector('input[type="search"]');
    const noMatches = field.querySelector('[role="status"]');

    function renderChips() {
        const selected = checkboxes.filter(checkbox => checkbox.checked);
        chips.replaceChildren(...selected.map(checkbox => {
            const chip = document.createElement("button");
            chip.type = "button";
            chip.className = "cdx-button cdx-button--size-small";
            chip.value = checkbox.value;
            chip.textContent = checkbox.value + " ×";
            chip.setAttribute("aria-label", field.dataset.removeLabel.replace("{code}", checkbox.value));
            chip.addEventListener("click", () => {
                const next = chip.nextElementSibling ?? chip.previousElementSibling ?? summary;
                checkbox.checked = false;
                chip.remove();
                next.focus();
            });
            return chip;
        }));
    }

    function filterEditions() {
        const query = search.value.trim().toLowerCase();
        let matches = 0;
        for (const checkbox of checkboxes) {
            const visible = checkbox.value.includes(query);
            checkbox.closest("label").hidden = !visible;
            if (visible) matches++;
        }
        noMatches.hidden = matches > 0;
    }

    search.addEventListener("input", filterEditions);
    search.addEventListener("keydown", event => {
        if (event.key === "Enter" || event.key === "ArrowDown") {
            event.preventDefault();
            options.querySelector("label:not([hidden]) input")?.focus();
        }
    });
    summary.addEventListener("click", () => {
        if (search.value) {
            search.value = "";
            filterEditions();
        }
    });
    options.addEventListener("change", renderChips);
    window.addEventListener("pageshow", renderChips);
    renderChips();
}

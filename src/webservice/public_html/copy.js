async function copySource(button) {
    const source = document.getElementById(button.dataset.copyTarget);
    const status = button
        .closest(".consistency-copy-controls, .log-copy-controls")
        ?.querySelector("[data-copy-status]");
    if (!source?.matches("pre[data-wikitext], [data-copy-source]") || !status) return;
    status.textContent = "";
    button.disabled = true;
    try {
        if (!navigator.clipboard?.writeText)
            throw new Error("Clipboard unavailable");
        await navigator.clipboard.writeText(source.textContent);
        status.textContent = button.dataset.copySuccess;
    } catch {
        source.focus();
        const selection = document.getSelection();
        if (selection) {
            const range = document.createRange();
            range.selectNodeContents(source);
            selection.removeAllRanges();
            selection.addRange(range);
        }
        status.textContent = button.dataset.copyFailure;
    } finally {
        button.disabled = false;
    }
}
function initializeCopyControls() {
    if (document.documentElement.hasAttribute("data-copy-controls")) return;
    document.documentElement.setAttribute("data-copy-controls", "");
    // Codex stops clicks from leaving its Vue accordion content.
    document.addEventListener("click", (event) => {
        if (!(event.target instanceof Element)) return;
        const button = event.target.closest("button[data-copy-target]");
        if (button && !button.disabled) void copySource(button);
    }, { capture: true });
}
export { initializeCopyControls };

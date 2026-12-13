/** Enhance saved newsletter drafts and issue selection. */
import {
    canLoadPageFragments, fragmentURL, loadFragmentPage, pageReadSignal, showPageProgress, updateLanguageLinks,
} from "./page_fragments.js";
import { initializeWikitext, showWikitextSource } from "./wikitext.js";

let chartObserver;

/** Load saved chart previews as they enter the viewport. */
function initializeChartPreviews(root) {
    chartObserver?.disconnect();
    chartObserver = null;
    const images = root.querySelectorAll("img[data-newsletter-chart-src]");
    if (!images.length) return;

    const load = (image) => {
        image.src = image.dataset.newsletterChartSrc;
        delete image.dataset.newsletterChartSrc;
    };
    if (typeof IntersectionObserver !== "function") {
        images.forEach(load);
        return;
    }
    chartObserver = new IntersectionObserver((entries, observer) => {
        for (const { target, isIntersecting } of entries) {
            if (!isIntersecting || !target.isConnected) continue;
            load(target);
            observer.unobserve(target);
        }
    });
    for (const image of images) chartObserver.observe(image);
}

function sizeNewsletterText(source) {
    if (
        globalThis.CSS?.supports("field-sizing", "content") ||
        !source.closest("details")?.open
    )
        return;
    source.rows = 1;
    const style = getComputedStyle(source);
    const lineHeight = parseFloat(style.lineHeight);
    const padding =
        parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
    source.rows = Math.max(
        4,
        Math.ceil((source.scrollHeight - padding) / lineHeight),
    );
}
function initializeNewsletterResult(root = document) {
    initializeChartPreviews(root);
    for (const link of root.querySelectorAll("[data-newsletter-figures]")) {
        link.addEventListener("click", () => {
            const files = document.getElementById(link.hash.slice(1))?.closest("details");
            if (files) files.open = true;
        });
    }
    for (const source of root.querySelectorAll("[data-newsletter-wikitext]")) {
        source
            .closest("details")
            ?.addEventListener("toggle", () => sizeNewsletterText(source));
        sizeNewsletterText(source);
    }
    for (const button of root.querySelectorAll("[data-newsletter-copy]")) {
        const source = document.getElementById(button.dataset.newsletterCopy);
        const controls =
            button.closest?.(".newsletter-copy-controls") ??
            button.parentElement;
        const status = controls?.querySelector("[data-newsletter-status]");
        if (!source || !status) continue;
        button.addEventListener("click", async () => {
            status.textContent = "";
            button.disabled = true;
            try {
                if (!navigator.clipboard?.writeText)
                    throw new Error("Clipboard unavailable");
                await navigator.clipboard.writeText(source.value);
                status.textContent = button.dataset.copySuccess;
            } catch {
                const accordion = source.closest("details");
                if (accordion) accordion.open = true;
                showWikitextSource(source);
                sizeNewsletterText(source);
                source.focus();
                source.select();
                status.textContent = button.dataset.copyFailure;
            } finally {
                button.disabled = false;
            }
        });
    }
}
/** Read the issue shown by the controls, including a displayed archive. */
function displayedNewsletterIssue(options) {
    return options.querySelector('input[name="issue"]:checked')?.value ??
        options.querySelector("[data-newsletter-archived-issue]")?.dataset.newsletterArchivedIssue;
}

function initializeIssueForm() {
    const form = document.querySelector("[data-newsletter-issue-form]");
    const options = form?.querySelector("[data-newsletter-issue-options]");
    const dateControls = document.querySelector("[data-newsletter-date-controls]");
    if (!options || !dateControls) return;
    dateControls.addEventListener("change", event => {
        const date = event.target;
        if (date.id === "newsletter-data-date" && date.value) date.form.requestSubmit();
    });
    if (!canLoadPageFragments()) {
        form.addEventListener("change", event => {
            if (event.target.name === "issue") form.requestSubmit();
        });
        return;
    }
    const status = document.querySelector("[data-newsletter-load-status]");
    const statusText = status.querySelector(".ui-message__content");
    let result = document.querySelector("[data-newsletter-result]");
    let displayedIssue = displayedNewsletterIssue(options);
    let requestNumber = 0;
    let controller;
    let finishLoading;
    async function loadIssue() {
        const selected = options.querySelector('input[name="issue"]:checked');
        if (!selected || selected.disabled) return;
        const request = ++requestNumber;
        controller?.abort();
        controller = new AbortController();
        const requestedIssue = selected.value;
        status.hidden = true;
        finishLoading?.();
        finishLoading = showPageProgress(result, form);
        try {
            const url = fragmentURL(form.action, "/newsletter/");
            if (!url) throw new Error("Unexpected newsletter destination");
            url.search = new URLSearchParams(new FormData(form)).toString();
            const page = await loadFragmentPage(url, pageReadSignal(controller.signal));
            if (request !== requestNumber) return;
            const replacement = page.querySelector("[data-newsletter-result]");
            const choices = page.querySelector("[data-newsletter-issue-options]");
            const dates = page.querySelector("[data-newsletter-date-controls]");
            if (!replacement || !choices || !dates || displayedNewsletterIssue(choices) !== requestedIssue) {
                throw new Error("Invalid newsletter response");
            }
            result.replaceWith(replacement);
            result = replacement;
            const restoreFocus = options.contains(document.activeElement);
            const dateFocused = dateControls.contains(document.activeElement);
            options.replaceChildren(...choices.children);
            dateControls.replaceChildren(...dates.children);
            if (restoreFocus) {
                const active = options.querySelector('input[name="issue"]:checked') ??
                    options.querySelector('input[name="issue"]');
                active?.focus({preventScroll: true});
            }
            if (dateFocused) {
                dateControls.querySelector("#newsletter-data-date")?.focus({preventScroll: true});
            }
            for (const selector of [
                ".contents-desktop > ul",
                ".contents-mobile .page-toc > ul",
            ]) {
                const links = page.querySelector(selector);
                if (links)
                    document.querySelector(selector)?.replaceWith(links);
            }
            updateLanguageLinks(page);
            displayedIssue = requestedIssue;
            history.replaceState(null, "", url);
            initializeNewsletterResult(result);
            initializeWikitext(result);
        } catch {
            if (request !== requestNumber) return;
            for (const option of options.querySelectorAll('input[name="issue"]')) {
                option.checked = option.value === displayedIssue;
            }
            statusText.textContent = status.dataset.failure;
            status.hidden = false;
        } finally {
            if (request === requestNumber) {
                finishLoading();
                finishLoading = undefined;
            }
        }
    }
    form.addEventListener("change", event => {
        if (event.target.name === "issue") return loadIssue();
    });
    form.addEventListener("submit", (event) => {
        event.preventDefault();
        loadIssue();
    });
}
initializeNewsletterResult();
initializeIssueForm();
globalThis.addEventListener("resize", () => {
    for (const source of document.querySelectorAll(
        "[data-newsletter-wikitext]",
    )) {
        sizeNewsletterText(source);
    }
});

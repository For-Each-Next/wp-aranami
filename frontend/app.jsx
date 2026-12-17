/** Load the localized view and render it into the frontend frame. */
import { createApp, Fragment } from "@vue/runtime-dom";
import { initializeQualityFigures, initializeQualitySelection } from "../src/webservice/public_html/quality_matrix.js";
import { About, AboutContents } from "./about.jsx";
import { Attribution, AttributionContents } from "./attribution.jsx";
import { Consistency, ConsistencyContents } from "./consistency.jsx";
import { Dashboard, DashboardContents } from "./dashboard.jsx";
import { Dataset, DatasetContents } from "./dataset.jsx";
import { Discussions, DiscussionsContents } from "./discussions.jsx";
import { Error as ErrorPage } from "./error.jsx";
import { Logs, LogsContents } from "./logs.jsx";
import { Maintenance, MaintenanceContents } from "./maintenance.jsx";
import { Monitor, MonitorContents } from "./monitor.jsx";
import { Newsletter, NewsletterContents } from "./newsletter.jsx";
import { QualityAnalysis, QualityAnalysisContents } from "./quality_analysis.jsx";
import { jsx, assetUrl, display, iconHref, restoreMarkup } from "./rendering.js";

const pages = {
    about: [About, AboutContents],
    attribution: [Attribution, AttributionContents],
    consistency: [Consistency, ConsistencyContents],
    dashboard: [Dashboard, DashboardContents],
    dataset: [Dataset, DatasetContents],
    discussions: [Discussions, DiscussionsContents],
    error: [ErrorPage],
    logs: [Logs, LogsContents],
    maintenance: [Maintenance, MaintenanceContents],
    monitor: [Monitor, MonitorContents],
    newsletter: [Newsletter, NewsletterContents],
    quality_analysis: [QualityAnalysis, QualityAnalysisContents],
};
const pageDataType = "application/vnd.aranami.page+json";

function Navigation({ context, contents }) {
    const { t, navigation } = context;
    const englishHistory = t.quality_history?.enwiki_heading;
    const primary = [
        ["/", t.nav.dashboard],
        ["/discussions/", t.discussions.heading],
    ];
    const menus = [
        [t.nav.article_lists, [
            ["/article-list/", t.quality_analysis.heading],
            ["/article-list-enwiki/", t.nav.enwiki_articles],
            ["/quality-history/", t.quality_analysis.guide_quality],
            ...(englishHistory ? [["/quality-history-enwiki/", englishHistory]] : []),
            ["/badges/", t.quality_analysis.badges],
        ]],
        [t.nav.tools, [
            ["/checks/", t.nav.checks],
            ["/newsletter/", t.nav.newsletter],
            ["/newsletter-enwiki/", t.nav.enwiki_newsletter],
        ]],
    ];
    const languages = navigation?.languages ?? [
        { url: "?lang=en", tag: "en", label: "English" },
        { url: "?lang=zh-hans", tag: "zh-Hans", label: "简体中文" },
        { url: "?lang=zh-hant", tag: "zh-Hant", label: "繁體中文" },
    ];
    const current = (href) => (navigation?.path === href ? "page" : undefined);
    return (
        <header class="masthead">
            <div class="shell header-inner">
                <div class="header-brand">
                    <details class="contents-mobile navigation-tools">
                        <summary aria-label={t.nav.contents}>
                            <svg class="contents-icon" width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
                                <use href={iconHref(context, "list-bullet")} />
                            </svg>
                        </summary>
                        <nav class="page-toc" aria-label={t.nav.contents}>
                            <PageContents context={context} contents={contents} />
                        </nav>
                    </details>
                    <a href="/" class="brand">
                        <img
                            src={assetUrl(context, "assets/images/aranami-wordmark.svg")}
                            width="205"
                            height="47"
                            alt="Aranami"
                        />
                    </a>
                </div>
                <nav class="global-navigation" aria-label={t.nav.global}>
                    {primary.map(([href, label]) => (
                        <a key={href} href={href} aria-current={current(href)}>
                            {label}
                        </a>
                    ))}
                    <div class="navigation-menus">
                        {menus.map(([title, links]) => (
                            <details key={title} class="navigation-tools">
                                <summary>{title}</summary>
                                <ul class="navigation-tools-list">
                                    {links.map(([href, label]) => (
                                        <li key={href}>
                                            <a href={href} aria-current={current(href)}>
                                                {label}
                                            </a>
                                        </li>
                                    ))}
                                </ul>
                            </details>
                        ))}
                    </div>
                </nav>
                <nav class="language-switcher" aria-label={t.nav.language}>
                    <details class="navigation-tools language-menu">
                        <summary aria-label={t.nav.language}>
                            <svg
                                class="language-icon"
                                width="20"
                                height="20"
                                viewBox="0 0 20 20"
                                aria-hidden="true"
                            >
                                <use href={iconHref(context, "language")} />
                            </svg>
                            <span class="language-label">{t.nav.language}</span>
                        </summary>
                        <ul class="navigation-tools-list">
                            {languages.map(({ url, tag, label, current }) => (
                                <li key={tag}>
                                    <a
                                        href={url}
                                        lang={tag}
                                        hreflang={tag}
                                        aria-current={current ? "true" : undefined}
                                    >
                                        {label}
                                    </a>
                                </li>
                            ))}
                        </ul>
                    </details>
                </nav>
            </div>
        </header>
    );
}

function PageContents({ context, contents }) {
    return (
        <ul>
            <li>
                <a href="#page-top">{context.t.nav.page_top}</a>
            </li>
            {contents?.(context)}
        </ul>
    );
}

function Layout({ context, view, contents, page }) {
    const { t, heading, footer_html } = context;
    const readerPage = page === "dashboard" || page === "discussions";
    return (
        <>
            <a href="#main" class="skip">
                {t.nav.skip}
            </a>
            <Navigation context={context} contents={contents} />
            <div class={readerPage ? "shell page-layout reader-layout" : "shell page-layout"}>
                <aside class="contents-panel">
                    <nav class="page-toc contents-desktop" aria-label={t.nav.contents}>
                        <p class="contents-heading">{t.nav.contents}</p>
                        <PageContents context={context} contents={contents} />
                    </nav>
                </aside>
                <main id="main" tabindex="-1">
                    <div class="page-heading">
                        <h1>{heading}</h1>
                    </div>
                    <div class="page-content">{view(context)}</div>
                </main>
            </div>
            {display(footer_html)}
        </>
    );
}

async function loadPageData() {
    const response = await fetch(location.pathname + location.search, {
        headers: { Accept: pageDataType },
    });
    if (response.headers.get("content-type")?.split(";", 1)[0] !== pageDataType) {
        throw new Error("Expected Aranami page data");
    }
    return response.json();
}

function loadStyles(styles) {
    const existing = new Set([...document.querySelectorAll('link[rel="stylesheet"]')].map(link => link.href));
    return Promise.all(styles.map((path) => {
        const href = new URL(path, location.href).href;
        if (existing.has(href)) return undefined;
        return new Promise((resolve, reject) => {
            const link = document.createElement("link");
            link.rel = "stylesheet";
            link.href = href;
            link.onload = resolve;
            link.onerror = reject;
            document.head.append(link);
        });
    }));
}

async function start() {
    const boot = document.getElementById("aranami-page");
    const host = document.getElementById("aranami-app");
    const { schema, page, context, markup, scripts, styles } = boot
        ? JSON.parse(boot.textContent)
        : await loadPageData();
    if (schema !== 1 || !Object.hasOwn(pages, page)) throw new Error("Unsupported page model");
    const [view, contents] = pages[page];
    restoreMarkup(context, markup);
    if (!boot) {
        await loadStyles(styles);
        document.title = context.heading + " · Aranami";
        document.documentElement.lang = context.language_tag;
    }
    const { backlog, nav, ops, reports } = context.t;
    Object.assign(document.body.dataset, {
        headingCopyLabel: nav.copy_section_link,
        headingCopySuccess: nav.section_link_copied,
        headingCopyFailure: nav.section_link_fallback,
        headingPermalinkLabel: nav.section_permalink,
        headingPagePermalinkLabel: nav.page_permalink,
        headingCopyClose: ops.close,
        tablePageIcons: assetUrl(context, "assets/icons/report-icons.svg"),
        tablePageLabels: JSON.stringify([
            reports.page_size, reports.page_status, reports.first,
            backlog.previous, backlog.next, reports.last,
            context.t.quality_analysis.page_number, context.t.quality_analysis.go_to_page,
        ]),
    });
    // Insert the page only after its first render succeeds.
    const rendered = document.createElement("div");
    const app = createApp({
        render: () => <Layout context={context} view={view} contents={contents} page={page} />,
    });
    app.config.errorHandler = (error) => {
        throw error;
    };
    app.mount(rendered);
    if (page === "quality_analysis") {
        const analysis = context.quality_analysis;
        if (analysis.matrix) initializeQualitySelection(rendered.querySelector("[data-quality-matrix]"));
        if (analysis.available) initializeQualityFigures(rendered, analysis, context.t.quality_analysis);
    }
    rendered.id = host.id;
    rendered.dataset.rendered = "vue";
    document.body.id = "page-top";
    host.replaceWith(rendered);
    boot?.remove();
    await Promise.all(scripts.map((script) => import(script)));
    if (location.hash) {
        try {
            document.getElementById(decodeURIComponent(location.hash.slice(1)))?.scrollIntoView();
        } catch {
            // Ignore malformed fragment escapes.
        }
    }
    rendered.dataset.ready = "true";
}

start().catch((error) => {
    const loading = document.querySelector("[data-page-loading]");
    if (loading) {
        const message = loading.querySelector("[data-page-error]") ?? loading;
        loading.querySelector('[role="progressbar"]')?.remove();
        loading.closest("[aria-busy]")?.removeAttribute("aria-busy");
        message.textContent = message.dataset.pageError;
    }
    console.error("Could not initialize Aranami", error);
});

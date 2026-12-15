/** Introduce Aranami and credit its sources. */
import { jsx, display } from "./rendering.js";

export function AboutContents(context) {
    const { t } = context;
    return (
        <li>
            <a href="#credits">{t.about.credits}</a>
        </li>
    );
}

export function About(context) {
    const { contact, extract_attribution, introduction, t } = context;
    return (
        <div class="about-page">
            <p class="page-description">{display(introduction)}</p>
            <p>{display(contact)}</p>
            <section class="section-flat" aria-labelledby="credits">
                <h2 id="credits">{t.about.credits}</h2>
                <ul class="about-credits">
                    <li>
                        {t.about.aranami_license_title}
                        {" · "}
                        <a href="https://creativecommons.org/publicdomain/zero/1.0/">{"CC0-1.0"}</a>
                    </li>
                    <li>
                        {t.about.logo_artwork}
                        {" · "}
                        {t.about.public_domain}
                        {" · "}
                        <a href="https://commons.wikimedia.org/wiki/File:Tsunami_by_hokusai_19th_century.jpg">
                            {t.about.logo_artwork_title}
                        </a>
                    </li>
                    <li>
                        {t.about.wikipedia}
                        {" · "}
                        {display(extract_attribution?.before)}
                        <a href="https://creativecommons.org/licenses/by-sa/4.0/">{"CC BY-SA 4.0"}</a>
                        {display(extract_attribution?.after)}
                    </li>
                    <li>
                        <a href="https://fastapi.tiangolo.com/">{"FastAPI"}</a>
                        {" · "}
                        <a href="https://github.com/fastapi/fastapi/blob/master/LICENSE">
                            {"MIT"}
                        </a>
                        {" · "}
                        <a href="/codex-license.html">{display(t.credits.title?.codex)}</a>
                    </li>
                    <li>
                        {t.credits.interface_icons}
                        {" · "}
                        <a href="https://doc.wikimedia.org/codex/latest/icons/overview.html">
                            {"Wikimedia Design, OOUI team and other contributors"}
                        </a>
                        {" · "}
                        <a href="https://creativecommons.org/licenses/by/4.0/">{"CC BY 4.0"}</a>
                    </li>
                    <li>
                        {t.about.wikicode_colors}
                        {" · "}
                        <a href="https://www.mediawiki.org/wiki/Extension:SyntaxHighlight">{"MediaWiki SyntaxHighlight"}</a>
                        {" ("}
                        <a href="https://github.com/wikimedia/mediawiki-extensions-SyntaxHighlight_GeSHi/blob/master/COPYING">{"GPL-2.0-or-later"}</a>
                        {") · "}
                        <a href="https://pygments.org/">{"Pygments"}</a>
                        {" ("}
                        <a href="https://github.com/pygments/pygments/blob/master/LICENSE">{"BSD-2-Clause"}</a>
                        {")"}
                    </li>
                    <li>
                        {t.about.newsletter_chart_fonts}
                        {" · "}
                        <a href="https://github.com/adobe-fonts/source-han-sans/releases/tag/2.005R">{"Adobe Source Han Sans"}</a>
                        {" · "}
                        <a href="/newsletter/charts/SourceHanSans.LICENSE">{"SIL OFL 1.1"}</a>
                    </li>
                    <li>
                        <a href="/assets/icons/credits.html">{t.about.review_icons}</a>
                    </li>
                    <li>
                        <a href="/assets/icons/maintenance/credits.html">{t.about.maintenance_icons}</a>
                    </li>
                    <li>
                        {t.about.alert_categories}
                        {" · "}
                        <a href="https://github.com/shizhao/alertlive">{"Alertlivebot"}</a>
                    </li>
                    <li>
                        {t.about.authorship_method}
                        {" · "}
                        <a href="https://doi.org/10.1145/2566486.2568026">{"WikiWho"}</a>
                        {" · Fabian Flöck & Maribel Acosta (2014)"}
                    </li>
                    <li>
                        {t.about.advanced_condition_design}
                        {" · "}
                        <a href="https://petscan.toolforge.org/">{"PetScan"}</a>
                        {" · Magnus Manske"}
                    </li>
                </ul>
            </section>
        </div>
    );
}

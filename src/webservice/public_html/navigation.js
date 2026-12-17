import { initializeHeadingLinks } from "./heading_links.js";
import { initializeWikiLinkTitles } from "./wiki_link_titles.js";

// Forward copied section links from the former About layout.
if (location.pathname === "/about/" && [
    "#server-status-heading",
].includes(location.hash)) {
    location.replace(`/monitor/${location.search}${location.hash}`);
}

// Measure the wrapped navigation before following fragments in the rendered view.
const masthead = document.querySelector(".masthead");
if (masthead) {
    const measure = () => document.documentElement.style.setProperty(
        "--masthead-height", `${masthead.getBoundingClientRect().height}px`,
    );
    measure();
    if (typeof ResizeObserver === "function") new ResizeObserver(measure).observe(masthead);
}

initializeHeadingLinks();
initializeWikiLinkTitles();
(() => {
    const menus = [...document.querySelectorAll(".navigation-tools")];
    const hoverOpened = /* @__PURE__ */ new WeakSet();
    const close = (menu, restoreFocus = false) => {
        hoverOpened.delete(menu);
        menu.open = false;
        if (restoreFocus) menu.querySelector("summary").focus();
    };
    for (const menu of menus) {
        if (menu.closest(".global-navigation")) {
            menu.addEventListener("pointerenter", (event) => {
                if (
                    event.pointerType !== "mouse" ||
                    !matchMedia("(hover: hover)").matches ||
                    menu.open
                )
                    return;
                hoverOpened.add(menu);
                menu.open = true;
            });
            menu.addEventListener("pointerleave", () => {
                if (
                    hoverOpened.has(menu) &&
                    !menu.contains(document.activeElement)
                )
                    close(menu);
            });
            menu.querySelector("summary").addEventListener(
                "click",
                (event) => {
                    if (menu.open && hoverOpened.has(menu)) {
                        event.preventDefault();
                        hoverOpened.delete(menu);
                    }
                },
            );
        }
        menu.addEventListener("toggle", () => {
            if (menu.open) {
                for (const other of menus) if (other !== menu) close(other);
            }
        });
        menu.addEventListener("keydown", (event) => {
            if (event.key === "Escape" && menu.open) {
                event.preventDefault();
                close(menu, true);
            }
            if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key))
                return;
            event.preventDefault();
            menu.open = true;
            const links = [...menu.querySelectorAll("a[href]")];
            if (!links.length) return;
            let index = links.indexOf(document.activeElement);
            if (event.key === "Home") index = 0;
            else if (event.key === "End") index = links.length - 1;
            else if (index < 0)
                index = event.key === "ArrowDown" ? 0 : links.length - 1;
            else
                index =
                    (index +
                        (event.key === "ArrowDown" ? 1 : -1) +
                        links.length) %
                    links.length;
            links[index].focus();
        });
        menu.addEventListener("click", (event) => {
            if (event.target.closest("a")) close(menu);
        });
    }
    document.addEventListener("keydown", (event) => {
        if (event.key !== "Escape") return;
        for (const menu of menus) {
            if (menu.open && hoverOpened.has(menu)) {
                event.preventDefault();
                close(menu);
            }
        }
    });
    document.addEventListener("click", (event) => {
        for (const menu of menus)
            if (!menu.contains(event.target)) close(menu);
    });
    document.addEventListener("focusin", (event) => {
        for (const menu of menus)
            if (!menu.contains(event.target)) close(menu);
    });
})();

const enhancements = [];
const page = document.body?.dataset;
if (document.querySelector(".reader-layout")) {
    enhancements.push(import("./dashboard.js"));
}
if (page?.tablePageLabels && !page.tablePagersReady && typeof MutationObserver === "function" &&
        document.querySelector("table:not([data-no-pagination], [data-no-pagination] *), .ui-table-pager, template[data-quality-results-template]")) {
    enhancements.push(import("./table_pager.js").then(({ initializeTablePagers }) => initializeTablePagers()));
}
if (document.querySelector("pre[data-wikitext], textarea[data-newsletter-wikitext]")) {
    enhancements.push(import("./wikitext.js").then(({ initializeWikitext }) => initializeWikitext()));
}
// Keep the page's native controls available if an optional enhancement fails.
if (enhancements.length) await Promise.allSettled(enhancements);

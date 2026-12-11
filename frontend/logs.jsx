/** Show the same localized event list and native controls in either renderer. */
import { jsx, display } from "./rendering.js";
import { Fragment } from "@vue/runtime-dom";

export function LogsContents({ t }) {
    return (
        <>
            <li><a href="#log-activity">{t.logs.activity}</a></li>
            <li><a href="#log-archive">{t.logs.archive}</a></li>
        </>
    );
}

export function Logs({ log_content }) {
    return display(log_content);
}

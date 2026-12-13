(() => {
    "use strict";
    const dialogOpeners = /* @__PURE__ */ new Map();
    document.addEventListener("click", (event) => {
        if (event.defaultPrevented) return;
        const control = event.target.closest?.(
            'a[aria-haspopup="dialog"],button[commandfor]',
        );
        if (!control) return;
        if (control.hasAttribute("data-dataset-link")) return;
        const link = control.nodeName === "A";
        if (
            link &&
            (event.ctrlKey ||
                event.metaKey ||
                event.shiftKey ||
                event.altKey ||
                event.button > 0)
        )
            return;
        const dialog = document.getElementById(
            control.getAttribute(link ? "aria-controls" : "commandfor"),
        );
        if (
            dialog?.nodeName !== "DIALOG" ||
            typeof dialog.showModal !== "function"
        )
            return;
        const command = link ? "show-modal" : control.getAttribute("command");
        if (command === "show-modal") {
            event.preventDefault();
            if (!dialog.open) {
                dialogOpeners.set(dialog, control);
                dialog.showModal();
            }
        } else if (command === "close") {
            event.preventDefault();
            dialog.close();
        }
    });
    document.addEventListener(
        "close",
        (event) => {
            const opener = dialogOpeners.get(event.target);
            dialogOpeners.delete(event.target);
            if (opener?.isConnected) opener.focus();
        },
        true,
    );
    document.addEventListener("keydown", (event) => {
        if (event.key !== "Tab") return;
        const dialog = event.target.closest?.("dialog[open]");
        if (!dialog) return;
        const controls = [
            ...dialog.querySelectorAll(
                "a[href],button,input,select,textarea,[tabindex]",
            ),
        ].filter(
            (node) =>
                node.tabIndex >= 0 &&
                !node.disabled &&
                node.getClientRects().length,
        );
        const first = controls[0];
        const last = controls.at(-1);
        if (!first) {
            event.preventDefault();
        } else if (
            event.shiftKey &&
            (document.activeElement === first ||
                document.activeElement === dialog)
        ) {
            event.preventDefault();
            last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault();
            first.focus();
        }
    });
    function openFragmentDialog() {
        const fragment = window.location.hash?.slice(1);
        if (!fragment) return;
        const dialog = document.getElementById(fragment);
        if (dialog?.nodeName === "DIALOG" && !dialog.open) dialog.showModal();
    }
    window.addEventListener("hashchange", openFragmentDialog);
    openFragmentDialog();
    if (document.currentScript?.hasAttribute("data-dialogs-only")) return;
    const regions = [
        "tool-status",
        "live-server-status",
        "live-uptime",
    ].map(id => document.getElementById(id)).filter(Boolean);
    if (!regions.some(region => region.id === "live-uptime")) return;
    const clockRoot = regions[0];
    const roots = regions.filter(region =>
        !regions.some(parent => parent !== region && parent.contains(region)),
    );
    const monitor = regions.length > 1;
    const fallbackInterval = 5000;
    const hasSocket = typeof WebSocket === "function";
    const requestTimeout = 10000;
    const firstFrameTimeout = 5000;
    const statusTimeout = 45000;
    const maxBackoff = 30000;
    const clockSelector = "[data-clock],[data-schedule-time],[data-observation-expires]";
    const clockRegions = new Map();
    let wholeAt = Infinity;
    let clockTimer;
    let pageActive = true;
    const pageVisible = () => pageActive && !document.hidden;
    let running = false;
    let transportTimer;
    let transport = null;
    let httpAt = Infinity;
    let socketAt = Infinity;
    let httpRetry = fallbackInterval;
    let socketRetry = 1000;
    const lastFailures = /* @__PURE__ */ new Map();
    let statusFailure = null;
    let statusUnavailable = false;
    let lastStatusAt = -Infinity;
    let anchor;
    let snapshotInstance = null;
    let snapshotSequence = -1;
    let snapshotStore = null;
    let snapshotRevision = null;
    let httpEtag = null;
    const retiredInstances = /* @__PURE__ */ new Set();
    function readClock(root) {
        const serverTime = Date.parse(root.dataset.serverTime);
        const messages = JSON.parse(root.dataset.clockMessages);
        if (
            !Number.isFinite(serverTime) ||
            !messages ||
            typeof messages !== "object"
        ) {
            throw new Error("Invalid clock");
        }
        for (const key2 of [
            "duration.seconds",
            "duration.minutes",
            "time.minutes_ago",
            "time.hours_ago",
            "time.weeks_ago",
            "time.months_ago",
            "time.years_ago",
            "time.minutes_ahead",
            "time.hours_ahead",
            "time.weeks_ahead",
            "time.months_ahead",
            "time.years_ahead",
            "time.days_ago",
            "time.days_ahead",
            "time.soon",
            "time.just_now",
        ]) {
            if (typeof messages[key2] !== "string")
                throw new Error("Invalid clock labels");
        }
        return {
            serverTime,
            messages,
            receivedAt: performance.now(),
            scheduleExpires: Date.parse(root.dataset.scheduleExpires),
            scheduleStale: root.dataset.scheduleStale,
        };
    }
    const format = (template, values) =>
        template.replace(/\{([a-z]+)\}/g, (match, key2) =>
            String(values[key2] ?? match),
        );
    const relativeUnits = [
        ["years", 525960],
        ["months", 43830],
        ["weeks", 10080],
        ["days", 1440],
        ["hours", 60],
    ];
    function relativeLabel(node, difference) {
        const minutes = Math.floor(Math.abs(difference) / 60000);
        const [unit, divisor] = relativeUnits.find(([, step]) => minutes >= step)
            ?? ["minutes", 1];
        const count = Math.floor(minutes / divisor);
        const direction = difference > 0 ? "ahead" : "ago";
        let message = `time.${unit}_${direction}`;
        if (minutes === 0) message = difference > 0 ? "time.soon" : "time.just_now";
        const singular = message + "_one";
        const template = count === 1 && anchor.messages[singular]
            ? anchor.messages[singular] : anchor.messages[message];
        const text = format(template, { count });
        return node.hasAttribute("data-relative-inline") ? text.slice(1, -1) : text;
    }
    function elapsedLabel(node, type, seconds) {
        const values = {
            days: Math.floor(seconds / 86400),
            hours: Math.floor(seconds / 3600) % 24,
            minutes: Math.floor(seconds / 60) % 60,
            seconds: seconds % 60,
        };
        const unit = seconds >= 86400 ? "days" : seconds >= 3600 ? "hours"
            : seconds >= 60 ? "minutes" : "seconds";
        const template = anchor.messages["duration." + unit];
        if (type === "uptime") {
            const compact = node.dataset.uptimeCompactTemplate;
            return compact && template
                ? format(compact, { ...values, duration: format(template, values) })
                : format(node.dataset.uptimeTemplate, values);
        }
        return format(node.dataset.durationTemplate, {
            duration: format(template, values) + "\u2026",
        });
    }
    function indexClocks(changedRoots) {
        for (const root of changedRoots) {
            const schedule = [];
            const observations = [];
            const whole = [];
            for (const node of [root, ...root.querySelectorAll(clockSelector)]) {
                if (node.hasAttribute("data-schedule-time")) schedule.push(node);
                const observedUntil = Date.parse(node.dataset.observationExpires);
                if (Number.isFinite(observedUntil)) observations.push({ node, expires: observedUntil });
                const type = node.dataset.clock;
                if (!type) continue;
                const time = Date.parse(type === "relative" ? node.dataset.observedAt : node.dataset.startedAt);
                if (!Number.isFinite(time)) continue;
                const expires = Date.parse(node.dataset.clockExpires);
                whole.push({ node, type, time, expires });
            }
            clockRegions.set(root, { schedule, observations, whole });
        }
    }
    function writeClock(node, text) {
        if (node.textContent !== text) node.textContent = text;
    }
    function updateWholeClocks(now) {
        const stale = now > anchor.scheduleExpires;
        let runningClocks = false;
        for (const region of clockRegions.values()) {
            if (stale) {
                for (const node of region.schedule) {
                    writeClock(node, node.dataset.staleText || anchor.scheduleStale);
                    node.removeAttribute("data-schedule-time");
                }
                region.schedule.length = 0;
            }
            region.observations = region.observations.filter(({ node, expires }) => {
                if (!node.isConnected) return false;
                if (now < expires) return true;
                writeClock(node, node.dataset.staleText || "");
                if (node.nodeName === "H2") node.setAttribute("aria-label", node.textContent);
                node.removeAttribute("data-observation-expires");
                return false;
            });
            region.whole = region.whole.filter(({ node, type, time, expires }) => {
                if (!node.isConnected) return false;
                if (now >= expires) {
                    writeClock(node, node.dataset.clockUnknown || "\u2014");
                    return false;
                }
                if (type === "uptime" && stale) {
                    writeClock(node, node.dataset.uptimeUnknown);
                    return false;
                }
                writeClock(node, type === "relative"
                    ? relativeLabel(node, time - now)
                    : elapsedLabel(node, type, Math.max(0, Math.floor((now - time) / 1000))));
                return true;
            });
            runningClocks ||= Boolean(region.whole.length || region.observations.length || region.schedule.length);
        }
        return runningClocks;
    }
    function tick() {
        clearTimeout(clockTimer);
        if (!pageVisible()) return;
        const at = performance.now();
        if (anchor && at >= wholeAt) {
            const now = anchor.serverTime + at - anchor.receivedAt;
            const hasClocks = updateWholeClocks(now);
            wholeAt = hasClocks ? at + 1000 : Infinity;
        }
        updateNotice();
        const staleAt = lastStatusAt + statusTimeout;
        const noticeAt = monitor && !statusUnavailable && staleAt > at ? staleAt : Infinity;
        const next = Math.min(wholeAt, noticeAt);
        if (Number.isFinite(next)) clockTimer = setTimeout(tick, next - at);
    }
    const key = (node) =>
        node.nodeType === Node.ELEMENT_NODE
            ? node.id || node.getAttribute("data-key")
            : null;
    const compatible = (left, right) =>
        left &&
        left.nodeType === right.nodeType &&
        left.nodeName === right.nodeName &&
        key(left) === key(right);
    function reconcile(current, next) {
        if (current.nodeType === Node.TEXT_NODE) {
            const currentText = current;
            const nextText = next;
            if (currentText.data === nextText.data) return false;
            currentText.data = nextText.data;
            return true;
        }
        const currentElement = current;
        const nextElement = next;
        if (current.isEqualNode?.(next)) return false;
        if (
            current.nodeName === "H2" &&
            currentElement.id === nextElement.id
        ) {
            const control = [...current.childNodes].find(
                (child) =>
                    child.nodeType === Node.ELEMENT_NODE &&
                    child.getAttribute("class") === "heading-copy",
            );
            if (control) {
                const label =
                    nextElement.textContent?.trim() || nextElement.id;
                nextElement.setAttribute("aria-label", label);
                nextElement.setAttribute(
                    "class",
                    [nextElement.getAttribute("class"), "has-heading-link"]
                        .filter(Boolean)
                        .join(" "),
                );
                next.appendChild(control.cloneNode(true));
            }
        }
        for (const attribute of [...currentElement.attributes]) {
            if (current.nodeName === "DIALOG" && attribute.name === "open")
                continue;
            if (!nextElement.hasAttribute(attribute.name)) {
                currentElement.removeAttribute(attribute.name);
            }
        }
        for (const attribute of nextElement.attributes) {
            if (
                currentElement.getAttribute(attribute.name) !== attribute.value
            ) {
                currentElement.setAttribute(attribute.name, attribute.value);
            }
        }
        const keyed = new Map(
            [...current.childNodes].filter(node => key(node)).map(node => [key(node), node]),
        );
        let cursor = current.firstChild;
        for (const child of next.childNodes) {
            let match = compatible(cursor, child) ? cursor : null;
            if (!match && key(child)) {
                const candidate = keyed.get(key(child));
                match = candidate && compatible(candidate, child) ? candidate : null;
            }
            if (!match) {
                match = child.cloneNode(true);
                current.insertBefore(match, cursor);
            } else {
                if (match !== cursor) current.insertBefore(match, cursor);
                reconcile(match, child);
            }
            cursor = match.nextSibling;
        }
        while (cursor) {
            const removed = cursor;
            cursor = cursor.nextSibling;
            removed.remove();
        }
        return true;
    }
    function notice(connected, failure) {
        const label = document.getElementById("live-notice");
        if (!label) return;
        if (label.hidden !== connected) label.hidden = connected;
        if (connected && label.hasAttribute("data-live-error"))
            label.removeAttribute("data-live-error");
        if (!connected && label.dataset.liveError !== failure)
            label.setAttribute("data-live-error", failure);
    }
    function updateNotice() {
        if (!monitor) return;
        const fresh = !statusUnavailable && performance.now() - lastStatusAt < statusTimeout;
        notice(fresh, statusFailure || "stale");
    }
    function acceptStatus(source) {
        lastStatusAt = performance.now();
        statusFailure = null;
        statusUnavailable = false;
        lastFailures.delete(source);
        httpRetry = fallbackInterval;
        tick();
    }
    function reportFailure(transport, failure, status) {
        statusFailure = failure;
        tick();
        const detail = { transport, failure, ...(status ? { status } : {}) };
        const signature = JSON.stringify(detail);
        if (lastFailures.get(transport) !== signature) {
            console.warn("Aranami live refresh failed:", detail);
            lastFailures.set(transport, signature);
        }
    }
    class StatusError extends Error {
        failure;
        /**
         * Attach a classified snapshot failure to a transport error.
         *
         * @param failure - Validation or rendering stage that failed.
         */
        constructor(failure) {
            super("Invalid live status");
            this.failure = failure;
        }
    }
    function applySnapshot(html) {
        let fragments;
        try {
            if (typeof html !== "string" || html.length > 8 * 1024 * 1024) {
                throw new Error("Invalid status response");
            }
            const next = new DOMParser().parseFromString(html, "text/html");
            fragments = new Map(regions.map(region => [region, next.getElementById(region.id)]));
            if ([...fragments.values()].some(fragment => !fragment))
                throw new Error("Incomplete status");
        } catch {
            throw new StatusError("response");
        }
        let nextAnchor;
        try {
            nextAnchor = readClock(fragments.get(clockRoot));
        } catch {
            throw new StatusError("clock");
        }
        try {
            const changed = [];
            for (const root of roots) {
                const fragment = fragments.get(root);
                if (fragment && reconcile(root, fragment)) changed.push(root);
            }
            if (snapshotInstance === null && anchor && nextAnchor.serverTime <= anchor.serverTime) {
                // A shared snapshot can have been rendered before this page.
                nextAnchor.serverTime = anchor.serverTime;
                nextAnchor.receivedAt = anchor.receivedAt;
            }
            anchor = nextAnchor;
            indexClocks(changed);
            wholeAt = 0;
        } catch {
            throw new StatusError("render");
        }
    }
    function validateEnvelope(frame) {
        if (
            !frame ||
            typeof frame !== "object" ||
            frame.schema !== 1 ||
            typeof frame.instance !== "string" ||
            !/^[0-9a-f]{32}$/.test(frame.instance) ||
            !Number.isSafeInteger(frame.sequence) ||
            frame.sequence < 0
        ) throw new StatusError("protocol");
    }
    function applyFrame(frame) {
        validateEnvelope(frame);
        if (
            frame.type !== "status" ||
            frame.sequence < 1 ||
            !(
                frame.store_id === null ||
                (typeof frame.store_id === "string" &&
                    /^[0-9a-f]{32}$/.test(frame.store_id))
            ) ||
            !(
                frame.revision === null ||
                (Number.isSafeInteger(frame.revision) && frame.revision >= 0)
            ) ||
            typeof frame.observed_at !== "string" ||
            !Number.isFinite(Date.parse(frame.observed_at))
        ) {
            throw new StatusError("protocol");
        }
        if (
            retiredInstances.has(frame.instance) ||
            (snapshotInstance === frame.instance &&
                frame.sequence < snapshotSequence)
        )
            return false;
        if (
            frame.store_id !== null &&
            frame.store_id === snapshotStore &&
            snapshotRevision !== null &&
            frame.revision !== null &&
            frame.revision < snapshotRevision
        )
            return false;
        if (frame.instance === snapshotInstance && frame.sequence === snapshotSequence)
            return true;
        applySnapshot(frame.html);
        if (snapshotInstance && snapshotInstance !== frame.instance) {
            retiredInstances.add(snapshotInstance);
            if (retiredInstances.size > 16)
                retiredInstances.delete(retiredInstances.values().next().value);
        }
        snapshotInstance = frame.instance;
        snapshotSequence = frame.sequence;
        snapshotStore = frame.store_id;
        snapshotRevision = frame.revision;
        httpEtag = null;
        return true;
    }
    const canTransport = () => pageVisible() && window.navigator?.onLine !== false;

    function queueTransport(at) {
        if (Number.isFinite(at)) {
            transportTimer = setTimeout(runTransport, Math.max(0, at - performance.now()));
        }
    }
    function runTransport() {
        clearTimeout(transportTimer);
        if (!running || !canTransport()) return;
        const now = performance.now();
        if (transport) {
            const current = transport;
            if (current.kind === "websocket" && current.connection.readyState > WebSocket.OPEN) {
                loseSocket(current, "closed");
            } else if (now < current.deadline) {
                queueTransport(current.deadline);
            } else if (current.kind === "websocket") {
                loseSocket(current, "timeout");
            } else {
                failHttp("timeout", undefined, current.deadline);
                cancelHttp(current);
            }
            return;
        }
        // A failed reconnect cannot keep pushing a due HTTP read back.
        if (now >= httpAt) loadHttp(now);
        else if (now >= socketAt) connectSocket(now);
        else queueTransport(Math.min(httpAt, socketAt));
    }
    function cancelHttp(request) {
        request.deadline = Infinity;
        request.controller.abort();
    }
    function failHttp(failure, status, at = performance.now()) {
        reportFailure("http", failure, status);
        httpRetry = Math.min(httpRetry * 2, maxBackoff);
        httpAt = at + httpRetry;
    }
    function httpCurrent(request) {
        if (transport !== request || !running || !canTransport() || request.controller.signal.aborted)
            return false;
        if (performance.now() < request.deadline) return true;
        runTransport();
        return false;
    }
    async function loadHttp(now) {
        const controller = new AbortController();
        const request = { kind: "http", controller, deadline: now + requestTimeout };
        transport = request;
        queueTransport(request.deadline);
        const aborted = new Promise(resolve =>
            controller.signal.addEventListener("abort", resolve, { once: true }),
        );
        let failure = "network";
        let status;
        try {
            const etag = httpEtag;
            const response = await Promise.race([
                fetch("/api/live", {
                    cache: "no-store",
                    credentials: "same-origin",
                    headers: {
                        "Accept-Language": document.documentElement.lang,
                        ...(etag ? { "If-None-Match": etag } : {}),
                    },
                    signal: controller.signal,
                }),
                aborted,
            ]);
            if (!httpCurrent(request)) return;
            if (response.status === 304 && etag) {
                acceptStatus("http");
            } else {
                if (!response.ok) {
                    failure = "http";
                    status = response.status;
                    throw new Error("Status unavailable");
                }
                failure = "response";
                if (!response.headers.get("Content-Type")?.startsWith("application/json"))
                    throw new Error("Status unavailable");
                const frame = await Promise.race([response.json(), aborted]);
                if (!httpCurrent(request)) return;
                if (applyFrame(frame)) {
                    httpEtag = response.headers.get("ETag");
                    acceptStatus("http");
                }
            }
            httpAt = performance.now() + httpRetry;
        } catch (error) {
            if (httpCurrent(request)) {
                failHttp(error instanceof StatusError ? error.failure : failure, status);
            }
        } finally {
            transport = null;
            runTransport();
        }
    }
    function closeSocket(current) {
        transport = null;
        const connection = current.connection;
        if (connection) {
            connection.onmessage = connection.onerror = connection.onclose = null;
            connection.close();
        }
    }
    function loseSocket(current, failure) {
        if (current !== transport) return;
        closeSocket(current);
        if (!running || !canTransport()) return;
        reportFailure("websocket", failure);
        const now = performance.now();
        if (!Number.isFinite(httpAt)) httpAt = now;
        const delay = Math.round(Math.min(maxBackoff, socketRetry * (0.8 + Math.random() * 0.4)));
        socketAt = now + delay;
        socketRetry = Math.min(socketRetry * 2, maxBackoff);
        runTransport();
    }
    function receiveSocket(current, data) {
        if (current !== transport || !running || !canTransport()) return;
        if (performance.now() >= current.deadline) {
            loseSocket(current, "timeout");
            return;
        }
        try {
            if (typeof data !== "string" || data.length > 8 * 1024 * 1024)
                throw new StatusError("protocol");
            const frame = JSON.parse(data);
            if (frame?.type === "status") {
                if (!applyFrame(frame)) return;
                current.instance = frame.instance;
                current.sequence = frame.sequence;
                acceptStatus("websocket");
            } else {
                validateEnvelope(frame);
                if (frame.type === "heartbeat") {
                    if (frame.instance !== current.instance || frame.sequence < current.sequence) return;
                    if (!statusUnavailable && frame.sequence === snapshotSequence) {
                        lastStatusAt = performance.now();
                        tick();
                    }
                } else if (frame.type === "unavailable" && frame.error === "status_unavailable") {
                    if (retiredInstances.has(frame.instance) ||
                        (frame.instance === snapshotInstance && frame.sequence < snapshotSequence) ||
                        (current.instance && (frame.instance !== current.instance || frame.sequence < current.sequence))
                    ) return;
                    current.instance = frame.instance;
                    current.sequence = frame.sequence;
                    statusUnavailable = true;
                    reportFailure("websocket", "response");
                } else {
                    throw new StatusError("protocol");
                }
            }
            current.deadline = performance.now() + statusTimeout;
            socketRetry = 1000;
            httpAt = Infinity;
            runTransport();
        } catch (error) {
            loseSocket(current, error instanceof StatusError ? error.failure : "protocol");
        }
    }
    function connectSocket(now) {
        socketAt = Infinity;
        const current = {
            kind: "websocket",
            connection: null,
            deadline: now + firstFrameTimeout,
            instance: null,
            sequence: -1,
        };
        transport = current;
        const lang = document.documentElement.lang.toLowerCase().replaceAll("_", "-");
        const locale = ["en", "zh", "zh-hans", "zh-hant", "zh-hant-tw", "zh-hant-hk"].includes(lang)
            ? lang : "en";
        const scheme = window.location.protocol === "https:" ? "wss:" : "ws:";
        try {
            current.connection = new WebSocket(
                `${scheme}//${window.location.host}/api/live/ws?lang=${locale}`,
            );
        } catch {
            loseSocket(current, "connect");
            return;
        }
        current.connection.onmessage = event => receiveSocket(current, event.data);
        current.connection.onerror = () => loseSocket(current, "network");
        current.connection.onclose = () => loseSocket(current, "closed");
        queueTransport(current.deadline);
    }
    function syncTransport() {
        if (!monitor) return;
        const allowed = canTransport();
        if (running !== allowed) {
            running = allowed;
            if (running) {
                httpAt = hasSocket ? Infinity : performance.now();
                socketAt = hasSocket ? performance.now() : Infinity;
            } else if (transport?.kind === "http") {
                cancelHttp(transport);
            } else if (transport) {
                closeSocket(transport);
            }
        }
        runTransport();
    }
    function syncPage() {
        tick();
        syncTransport();
    }

    document.addEventListener("visibilitychange", syncPage);
    window.addEventListener("pagehide", () => {
        pageActive = false;
        syncPage();
    });
    window.addEventListener("pageshow", () => {
        pageActive = true;
        syncPage();
    });
    window.addEventListener("online", syncTransport);
    window.addEventListener("offline", syncTransport);
    window.addEventListener("focus", syncPage);
    try {
        anchor = readClock(clockRoot);
        lastStatusAt = performance.now();
        indexClocks(roots);
        wholeAt = 0;
    } catch {}
    syncPage();
})();

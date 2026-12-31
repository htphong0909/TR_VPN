const API_BASE = "";

let currentState = "DISCONNECTED";
let allServersCache = [];
let activeServerFilter = "all";
let activeLogEventSource = null;
let logReconnectTimer = null;
const MAX_LOG_LINES = 500;
let statusPollInFlight = false;

const BROWSER_LABELS = {
    "msedge.exe": "Edge",
    "chrome.exe": "Chrome",
    "firefox.exe": "Firefox",
};
const BROWSER_ORDER = ["msedge.exe", "chrome.exe", "firefox.exe"];

document.addEventListener("DOMContentLoaded", async () => {
    bindUIEvents();
    initLogStream();
    startStatusPolling();
    await loadPreferences();
    loadServers();
    loadUpdateStatus();
});

function bindUIEvents() {
    const bindClick = (id, handler) => {
        const el = document.getElementById(id);
        if (el) el.addEventListener("click", handler);
    };

    bindClick("tabBtnVpn", () => switchMainTab("vpn"));
    bindClick("tabBtnLogs", () => switchMainTab("logs"));
    bindClick("btnOpenLogsTab", () => switchMainTab("logs"));
    bindClick("btnHudRefresh", () => reloadServers());
    bindClick("btnHudMinimize", () => triggerWindowAction("/api/window/minimize"));
    bindClick("btnHudCloseTray", () => triggerWindowAction("/api/window/hide"));
    bindClick("btnAutoConnect", () => handleAutoConnect());
    bindClick("btnDisconnect", () => handleDisconnect());
    bindClick("btnReloadServers", () => reloadServers());
    bindClick("btnClearLogs", () => clearLogs());
    bindClick("btnCheckUpdate", () => handleCheckUpdate());

    ["btnPortalRhaon", "btnPortalHangame"].forEach((id) => {
        const btn = document.getElementById(id);
        if (btn) {
            btn.addEventListener("click", () => {
                const url = btn.dataset ? btn.dataset.url : btn.getAttribute("data-url");
                if (url) launchWebsite(url);
            });
        }
    });

    const chkProxy = document.getElementById("chkProxyMode");
    if (chkProxy) {
        chkProxy.addEventListener("change", () => {
            if (isConnectionActive()) return;
            toggleProxyOptions();
            savePreferences();
        });
    }

    document.querySelectorAll('input[name="browser"]').forEach((radio) => {
        radio.addEventListener("change", () => {
            if (isConnectionActive()) return;
            updateBrowserFooterLabel();
            savePreferences();
        });
    });

    const filterIds = ["filterAll", "filterFast"];
    filterIds.forEach((id) => {
        const pill = document.getElementById(id);
        if (pill) {
            pill.addEventListener("click", () => {
                activeServerFilter = (pill.dataset && pill.dataset.filter) || "all";
                filterIds.forEach((pid) => {
                    const el = document.getElementById(pid);
                    if (el && el.classList) el.classList.toggle("active", pid === id);
                });
                applyServerFilters();
            });
        }
    });
}

function switchMainTab(tab) {
    const isLogs = tab === "logs";
    const hudSeg = document.getElementById("hudSegmented");
    const tabVpn = document.getElementById("tabBtnVpn");
    const tabLogs = document.getElementById("tabBtnLogs");
    const viewVpn = document.getElementById("viewVpnLobby");
    const viewLogs = document.getElementById("viewLogs");

    if (hudSeg && hudSeg.dataset) hudSeg.dataset.active = isLogs ? "logs" : "vpn";
    if (tabVpn && tabVpn.classList) tabVpn.classList.toggle("active", !isLogs);
    if (tabLogs && tabLogs.classList) tabLogs.classList.toggle("active", isLogs);
    if (viewVpn) viewVpn.hidden = isLogs;
    if (viewLogs) viewLogs.hidden = !isLogs;
}

function updateBrowserFooterLabel() {
    const label = document.getElementById("footerBrowserLabel");
    const segBar = document.getElementById("browserSegBar");
    const { browser } = getSelectedOptions();
    if (label) label.textContent = BROWSER_LABELS[browser] || browser;
    if (segBar && segBar.dataset) {
        const idx = BROWSER_ORDER.indexOf(browser);
        segBar.dataset.activeIndex = String(idx >= 0 ? idx : 0);
    }
}

async function loadPreferences() {
    try {
        const resp = await fetch(`${API_BASE}/api/preferences`);
        if (!resp.ok) return;
        const prefs = await resp.json();
        if (isConnectionActive()) {
            syncRoutingControls(true);
            return;
        }
        applySelectedPreferences(prefs);
        syncRoutingControls(false);
    } catch (e) {
        console.error("Load preferences failed:", e);
    }
}

async function savePreferences() {
    if (isConnectionActive()) return;
    const { mode, browser } = getSelectedOptions();
    updateBrowserFooterLabel();
    try {
        await fetch(`${API_BASE}/api/preferences`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ mode, browser }),
        });
    } catch (e) {
        console.error("Save preferences failed:", e);
    }
}

async function triggerWindowAction(endpoint) {
    try {
        await fetch(`${API_BASE}${endpoint}`, { method: "POST" });
    } catch (e) {
        console.error("Window action failed:", e);
    }
}

// SSE Log Stream
function initLogStream() {
    const consoleBox = document.getElementById("consoleOutput");
    const ticker = document.getElementById("liveLogTicker");
    if (logReconnectTimer !== null) {
        clearTimeout(logReconnectTimer);
        logReconnectTimer = null;
    }
    if (activeLogEventSource) {
        try {
            activeLogEventSource.close();
        } catch (e) {
            // ignore close error on stale EventSource
        }
        activeLogEventSource = null;
    }

    const evtSource = new EventSource(`${API_BASE}/api/logs/stream`);
    activeLogEventSource = evtSource;

    evtSource.onmessage = (event) => {
        const line = event.data;
        if (ticker) {
            ticker.textContent = line;
        }
        if (!consoleBox) return;

        const p = document.createElement("div");
        p.textContent = line;

        if (line.includes("✅") || line.includes("🎉") || line.includes("THÀNH CÔNG") || line.includes("[+]")) {
            p.style.color = "#047857";
        } else if (line.includes("❌") || line.includes("Lỗi") || line.includes("Thất bại")) {
            p.style.color = "#dc2626";
        } else if (line.includes("⚠️") || line.includes("CẢNH BÁO")) {
            p.style.color = "#d97706";
        } else if (line.includes("🚀") || line.includes("⚙️") || line.includes("---")) {
            p.style.color = "#0369a1";
        }

        consoleBox.appendChild(p);
        while (consoleBox.childElementCount > MAX_LOG_LINES) {
            if (!consoleBox.firstElementChild) break;
            consoleBox.removeChild(consoleBox.firstElementChild);
        }
        consoleBox.scrollTop = consoleBox.scrollHeight;
    };

    evtSource.onerror = () => {
        if (activeLogEventSource !== evtSource) return;
        try {
            evtSource.close();
        } catch (e) {
            // ignore close error on failing EventSource
        }
        activeLogEventSource = null;
        if (logReconnectTimer === null) {
            logReconnectTimer = setTimeout(() => {
                logReconnectTimer = null;
                initLogStream();
            }, 3000);
        }
    };
}

function clearLogs() {
    const consoleBox = document.getElementById("consoleOutput");
    if (consoleBox) consoleBox.textContent = "";
}

// Status Polling
function startStatusPolling() {
    setInterval(async () => {
        if (statusPollInFlight) return;
        statusPollInFlight = true;
        try {
            const resp = await fetch(`${API_BASE}/api/status`);
            if (resp.ok) {
                const data = await resp.json();
                updateUIState(data);
            }
        } catch (e) {
            console.error("Status poll failed:", e);
        } finally {
            statusPollInFlight = false;
        }
    }, 1500);
}

function updateTelemetryCard(data) {
    const cardEl = document.getElementById("telemetryGlass");
    const hostEl = document.getElementById("telemetryHost");
    const chipEl = document.getElementById("telemetryStateChip");
    const speedBar = document.getElementById("telemetrySpeedBar");
    const speedVal = document.getElementById("telemetrySpeedVal");
    const rttBar = document.getElementById("telemetryRttBar");
    const rttVal = document.getElementById("telemetryRttVal");
    if (cardEl && cardEl.dataset) {
        if (data.state === "CONNECTED") {
            cardEl.dataset.state = data.healthy === false ? "degraded" : "connected";
        } else if (data.state === "CONNECTING" || data.state === "RECONNECTING") {
            cardEl.dataset.state = "connecting";
        } else {
            cardEl.dataset.state = "idle";
        }
    }
    if (!hostEl) return;

    const matched = data.host
        ? allServersCache.find((s) => s.hostname === data.host)
        : allServersCache.find((s) => s.reachable !== false);

    hostEl.textContent = data.host || (matched ? `Gợi ý: ${matched.hostname}` : "Chưa chọn máy chủ");
    if (chipEl) {
        if (data.state === "CONNECTED") {
            chipEl.textContent = data.healthy === false ? "Cảnh báo" : "Đang bảo vệ";
        } else if (data.state === "CONNECTING" || data.state === "RECONNECTING") {
            chipEl.textContent = "Đang xử lý";
        } else {
            chipEl.textContent = "Sẵn sàng";
        }
    }
    if (matched) {
        const spd = Number(matched.speed || 0);
        const rawRtt = matched.real_rtt_ms != null ? matched.real_rtt_ms : matched.ping;
        const rtt = rawRtt != null ? Number(rawRtt) : null;
        if (speedVal) speedVal.textContent = `${spd} Mbps`;
        if (speedBar) speedBar.style.width = `${Math.min(100, Math.max(8, (spd / 400) * 100))}%`;
        if (matched.reachable === false || rtt === null || Number.isNaN(rtt)) {
            if (rttVal) rttVal.textContent = matched.reachable === false ? "Timeout" : "--";
            if (rttBar) rttBar.style.width = "0%";
        } else {
            if (rttVal) rttVal.textContent = `${rtt} ms`;
            if (rttBar) rttBar.style.width = `${Math.min(100, Math.max(10, 100 - (rtt / 300) * 100))}%`;
        }
    } else {
        if (speedVal) speedVal.textContent = "--";
        if (speedBar) speedBar.style.width = "0%";
        if (rttVal) rttVal.textContent = "--";
        if (rttBar) rttBar.style.width = "0%";
    }
}

function updateUIState(data) {
    currentState = data.state;
    const dot = document.getElementById("statusDot");
    const label = document.getElementById("statusLabel");
    const btnAuto = document.getElementById("btnAutoConnect");
    const btnDisc = document.getElementById("btnDisconnect");
    const btnDiscLabel = document.getElementById("btnDisconnectLabel") || btnDisc;
    const badgeVpn = document.getElementById("badgeVpnIp");
    const errBanner = document.getElementById("statusErrorBanner");

    if (errBanner) {
        if (data.last_error) {
            errBanner.textContent = data.last_error;
            errBanner.hidden = false;
        } else {
            errBanner.hidden = true;
            errBanner.textContent = "";
        }
    }

    dot.className = "status-dot";

    if (data.state === "CONNECTED") {
        const degraded = data.healthy === false;
        dot.classList.add(degraded ? "degraded" : "connected");
        label.textContent = degraded
            ? `CẢNH BÁO GIÁN ĐOẠN: ${data.host || "VPN"}`
            : `ĐÃ KẾT NỐI: ${data.host || "VPN"}`;
        btnAuto.disabled = true;
        btnDisc.disabled = false;
        btnDiscLabel.textContent = "Ngắt kết nối an toàn";
        badgeVpn.textContent = `VPN: ${data.vpn_ip || "10.211.x.x"}`;
        badgeVpn.style.color = degraded ? "#b45309" : "#047857";
    } else if (data.state === "RECONNECTING") {
        dot.classList.add("reconnecting");
        label.textContent = `ĐANG CHUYỂN SERVER... (${data.host || ""})`;
        btnAuto.disabled = true;
        btnDisc.disabled = false;
        btnDiscLabel.textContent = "Hủy kết nối";
        badgeVpn.textContent = "VPN: Đang phục hồi...";
        badgeVpn.style.color = "#b45309";
    } else if (data.state === "CONNECTING") {
        dot.classList.add("connecting");
        label.textContent = `ĐANG KẾT NỐI... (${data.host || ""})`;
        btnAuto.disabled = true;
        btnDisc.disabled = false;
        btnDiscLabel.textContent = "Hủy kết nối";
        badgeVpn.textContent = "VPN: Đang cấu hình...";
        badgeVpn.style.color = "#b45309";
    } else if (data.state === "DISCONNECTING") {
        dot.classList.add("connecting");
        label.textContent = "ĐANG NGẮT KẾT NỐI...";
        btnAuto.disabled = true;
        btnDisc.disabled = true;
        btnDiscLabel.textContent = "Đang ngắt...";
        badgeVpn.textContent = "VPN: Đang dọn dẹp...";
    } else {
        label.textContent = "CHƯA KẾT NỐI";
        btnAuto.disabled = false;
        btnDisc.disabled = true;
        btnDiscLabel.textContent = "Ngắt kết nối an toàn";
        badgeVpn.textContent = "VPN: Chưa kết nối";
        badgeVpn.style.color = "#0369a1";
    }

    const locked = isConnectionActive(data.state);
    if (btnAuto && btnAuto.classList) {
        btnAuto.classList.toggle("is-busy", data.state === "CONNECTING" || data.state === "RECONNECTING");
    }
    if (locked) {
        applySelectedPreferences(data);
    }
    syncRoutingControls(locked);

    updateTelemetryCard(data);
}

// Server List
function setServerTableStatus(message, isError = false) {
    const tbody = document.getElementById("serverTableBody");
    if (!tbody) return;
    tbody.textContent = "";
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 6;
    td.className = "loading-cell";
    if (isError) {
        td.style.color = "#dc2626";
    }
    td.textContent = message;
    tr.appendChild(td);
    tbody.appendChild(tr);
}

function applyServerFilters() {
    const filtered = allServersCache.filter((s) => {
        if (activeServerFilter === "fast") {
            const rtt = s.real_rtt_ms != null ? Number(s.real_rtt_ms) : Number(s.ping || 999);
            if (s.reachable === false || rtt >= 80) return false;
        }
        return true;
    });

    renderServerTable(filtered);
}

async function fetchServerList(endpoint, fetchOptions = undefined) {
    try {
        const resp = await fetch(`${API_BASE}${endpoint}`, fetchOptions);
        if (!resp.ok) {
            throw new Error(`HTTP ${resp.status}`);
        }
        allServersCache = await resp.json();
        applyServerFilters();
    } catch (e) {
        setServerTableStatus("Lỗi tải danh sách máy chủ. Vui lòng bấm Làm mới.", true);
    }
}

async function loadServers() {
    return fetchServerList("/api/servers");
}

async function reloadServers() {
    const btn = document.getElementById("btnReloadServers");
    if (btn) btn.disabled = true;
    setServerTableStatus("Đang tải và tối ưu danh sách máy chủ...");
    try {
        await fetchServerList("/api/servers/reload", { method: "POST" });
    } finally {
        if (btn) btn.disabled = false;
    }
}

function renderServerTable(servers) {
    const tbody = document.getElementById("serverTableBody");
    tbody.textContent = "";
    if (!servers || servers.length === 0) {
        setServerTableStatus("Không có máy chủ nào khả dụng.");
        return;
    }

    servers.forEach((s) => {
        const tr = document.createElement("tr");
        if (s.reachable === false) {
            tr.style.opacity = "0.45";
        }

        const tdScore = document.createElement("td");
        const scoreBadge = document.createElement("span");
        scoreBadge.className = "score-badge";
        scoreBadge.textContent = s.score ?? "";
        tdScore.appendChild(scoreBadge);
        tr.appendChild(tdScore);

        const tdHost = document.createElement("td");
        const hostStrong = document.createElement("strong");
        hostStrong.textContent = s.hostname ?? "";
        tdHost.appendChild(hostStrong);
        if (s.proto) {
            const protoTag = document.createElement("span");
            protoTag.className = "proto-tag";
            protoTag.textContent = String(s.proto).toUpperCase();
            tdHost.appendChild(protoTag);
        }
        tr.appendChild(tdHost);

        const tdSpeed = document.createElement("td");
        const speedText = document.createElement("span");
        speedText.className = "speed-text";
        speedText.textContent = `${s.speed} Mbps`;
        tdSpeed.appendChild(speedText);
        tr.appendChild(tdSpeed);

        const pingDisplay = s.real_rtt_ms != null ? `${s.real_rtt_ms} ms` : (s.reachable === false ? "Timeout" : `${s.ping} ms`);
        const tdPing = document.createElement("td");
        tdPing.textContent = pingDisplay;
        tr.appendChild(tdPing);

        const tdSessions = document.createElement("td");
        tdSessions.textContent = s.sessions ?? "";
        tr.appendChild(tdSessions);

        const tdAction = document.createElement("td");
        const btn = document.createElement("button");
        btn.className = "btn-connect-row";
        btn.type = "button";
        btn.textContent = "Kết nối";
        btn.addEventListener("click", () => handleManualConnect(s.hostname));
        tdAction.appendChild(btn);
        tr.appendChild(tdAction);

        tbody.appendChild(tr);
    });
}

// Actions
const ACTIVE_CONNECTION_STATES = new Set([
    "CONNECTING",
    "CONNECTED",
    "RECONNECTING",
    "DISCONNECTING",
]);

function isConnectionActive(state = currentState) {
    return ACTIVE_CONNECTION_STATES.has(state);
}

function getSelectedOptions() {
    const chk = document.getElementById("chkProxyMode");
    const isProxy = chk ? chk.checked : true;
    const mode = isProxy ? "proxy" : "global";
    const browserRadio = document.querySelector('input[name="browser"]:checked');
    const browser = browserRadio ? browserRadio.value : "msedge.exe";
    return { mode, browser };
}

function applySelectedPreferences(prefs) {
    if (!prefs) return;
    const chkProxy = document.getElementById("chkProxyMode");
    if (chkProxy && prefs.mode) {
        chkProxy.checked = prefs.mode !== "global";
    }
    if (prefs.browser) {
        document.querySelectorAll('input[name="browser"]').forEach((r) => {
            r.checked = r.value === prefs.browser;
        });
    }
    updateBrowserFooterLabel();
}

function syncRoutingControls(locked = isConnectionActive(currentState)) {
    const chk = document.getElementById("chkProxyMode");
    const isProxy = chk ? chk.checked : true;
    const isLocked = Boolean(locked);
    if (chk) chk.disabled = isLocked;

    const container = document.getElementById("routingSettings")
        || (chk && chk.closest ? chk.closest(".routing-settings") : null);
    if (container && container.classList) {
        container.classList.toggle("is-locked", isLocked);
    }

    const lockBadge = document.getElementById("routingLockBadge");
    if (lockBadge) lockBadge.hidden = !isLocked;

    const options = document.getElementById("browserOptions");
    if (!options) return;
    options.style.opacity = isLocked ? "0.62" : (isProxy ? "1" : "0.45");
    options.querySelectorAll("input").forEach((i) => {
        i.disabled = isLocked || !isProxy;
    });
}

function toggleProxyOptions() {
    syncRoutingControls();
}

async function startConnection(host = null) {
    const { mode, browser } = getSelectedOptions();
    const body = host ? { host, mode, browser } : { mode, browser };
    try {
        const resp = await fetch(`${API_BASE}/api/connect`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
        });
        if (resp && resp.ok) {
            currentState = "CONNECTING";
            const btnAuto = document.getElementById("btnAutoConnect");
            if (btnAuto && btnAuto.classList) btnAuto.classList.add("is-busy");
            syncRoutingControls(true);
        }
    } catch (e) {
        alert("Lỗi gửi yêu cầu kết nối: " + e.message);
    }
}

async function handleAutoConnect() {
    return startConnection(null);
}

async function handleManualConnect(host) {
    return startConnection(host);
}

async function handleDisconnect() {
    try {
        await fetch(`${API_BASE}/api/disconnect`, { method: "POST" });
    } catch (e) {
        alert("Lỗi ngắt kết nối: " + e.message);
    }
}

async function launchWebsite(url) {
    const { browser } = getSelectedOptions();
    try {
        const resp = await fetch(`${API_BASE}/api/launch-website`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ url, browser }),
        });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({}));
            alert(err.detail || `Không thể mở bằng trình duyệt ${browser}.`);
        }
    } catch (e) {
        alert("Lỗi kết nối tới backend: " + e.message);
    }
}

async function loadUpdateStatus() {
    const tag = document.getElementById("versionTag");
    if (!tag) return;
    try {
        const resp = await fetch(`${API_BASE}/api/update/status`);
        if (!resp.ok) return;
        const data = await resp.json();
        const ver = data.version || "3.1.0";
        const commitPart = data.short_commit ? ` (${data.short_commit})` : "";
        const offlineNote = data.last_check_status === "offline" ? " • Offline" : "";
        tag.textContent = `v${ver}${commitPart}${offlineNote}`;
    } catch (e) {
        console.error("Load update status failed:", e);
    }
}

async function handleCheckUpdate() {
    const btn = document.getElementById("btnCheckUpdate");
    if (!btn) return;
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Đang kiểm tra...";
    try {
        const resp = await fetch(`${API_BASE}/api/update/check`, { method: "POST" });
        const body = await resp.json().catch(() => ({}));
        if (!resp.ok) {
            alert(body.detail || "Không thể kiểm tra cập nhật.");
            return;
        }
        if (body.status === "updating") {
            btn.textContent = "Đang cập nhật & khởi động lại...";
            return;
        }
        await loadUpdateStatus();
        if (body.status === "up_to_date") {
            btn.textContent = "Đã là bản mới nhất";
            setTimeout(() => { btn.textContent = orig; }, 2500);
            return;
        }
    } catch (e) {
        alert("Lỗi kiểm tra cập nhật: " + e.message);
    } finally {
        if (btn.textContent !== "Đang cập nhật & khởi động lại...") {
            btn.disabled = false;
            if (btn.textContent === "Đang kiểm tra...") {
                btn.textContent = orig;
            }
        }
    }
}

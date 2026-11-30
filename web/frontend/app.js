const API_BASE = "";

let currentState = "DISCONNECTED";

document.addEventListener("DOMContentLoaded", () => {
    initLogStream();
    startStatusPolling();
    loadServers();
    loadUpdateStatus();
    const btnUpdate = document.getElementById("btnCheckUpdate");
    if (btnUpdate) {
        btnUpdate.addEventListener("click", handleCheckUpdate);
    }
});

// SSE Log Stream
function initLogStream() {
    const consoleBox = document.getElementById("consoleOutput");
    const evtSource = new EventSource(`${API_BASE}/api/logs/stream`);

    evtSource.onmessage = (event) => {
        const line = event.data;
        const p = document.createElement("div");
        p.textContent = line;
        
        // Color highlighting based on keywords
        if (line.includes("✅") || line.includes("🎉") || line.includes("THÀNH CÔNG") || line.includes("[+]")) {
            p.style.color = "#34d399";
        } else if (line.includes("❌") || line.includes("Lỗi") || line.includes("Thất bại")) {
            p.style.color = "#f87171";
        } else if (line.includes("⚠️") || line.includes("CẢNH BÁO")) {
            p.style.color = "#fbbf24";
        } else if (line.includes("🚀") || line.includes("⚙️") || line.includes("---")) {
            p.style.color = "#38bdf8";
        }
        
        consoleBox.appendChild(p);
        consoleBox.scrollTop = consoleBox.scrollHeight;
    };

    evtSource.onerror = () => {
        setTimeout(initLogStream, 3000);
    };
}

function clearLogs() {
    document.getElementById("consoleOutput").innerHTML = "";
}

// Status Polling
function startStatusPolling() {
    setInterval(async () => {
        try {
            const resp = await fetch(`${API_BASE}/api/status`);
            if (resp.ok) {
                const data = await resp.json();
                updateUIState(data);
            }
        } catch (e) {
            console.error("Status poll failed:", e);
        }
    }, 1500);
}

function updateUIState(data) {
    currentState = data.state;
    const dot = document.getElementById("statusDot");
    const label = document.getElementById("statusLabel");
    const btnAuto = document.getElementById("btnAutoConnect");
    const btnDisc = document.getElementById("btnDisconnect");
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
        btnDisc.textContent = "🛑 NGẮT KẾT NỐI AN TOÀN";
        badgeVpn.textContent = `VPN IP: ${data.vpn_ip || "10.211.x.x"}`;
        badgeVpn.style.color = degraded ? "#fbbf24" : "#34d399";
    } else if (data.state === "RECONNECTING") {
        dot.classList.add("reconnecting");
        label.textContent = `ĐANG TỰ ĐỘNG CHUYỂN SERVER... (${data.host || ""})`;
        btnAuto.disabled = true;
        btnDisc.disabled = false;
        btnDisc.textContent = "⚠️ HỦY KẾT NỐI";
        badgeVpn.textContent = "VPN: Đang phục hồi...";
        badgeVpn.style.color = "#fbbf24";
    } else if (data.state === "CONNECTING") {
        dot.classList.add("connecting");
        label.textContent = `ĐANG KẾT NỐI... (${data.host || ""})`;
        btnAuto.disabled = true;
        btnDisc.disabled = false;
        btnDisc.textContent = "⚠️ HỦY KẾT NỐI";
        badgeVpn.textContent = "VPN: Đang cấu hình...";
        badgeVpn.style.color = "#fbbf24";
    } else if (data.state === "DISCONNECTING") {
        dot.classList.add("connecting");
        label.textContent = "ĐANG NGẮT KẾT NỐI...";
        btnAuto.disabled = true;
        btnDisc.disabled = true;
        btnDisc.textContent = "⏳ Đang ngắt...";
        badgeVpn.textContent = "VPN: Đang dọn dẹp...";
    } else {
        label.textContent = "CHƯA KẾT NỐI";
        btnAuto.disabled = false;
        btnDisc.disabled = true;
        btnDisc.textContent = "🛑 NGẮT KẾT NỐI AN TOÀN";
        badgeVpn.textContent = "VPN: Chưa kết nối";
        badgeVpn.style.color = "#94a3b8";
    }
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
        td.style.color = "#f87171";
    }
    td.textContent = message;
    tr.appendChild(td);
    tbody.appendChild(tr);
}

async function fetchServerList(endpoint, fetchOptions = undefined) {
    try {
        const resp = await fetch(`${API_BASE}${endpoint}`, fetchOptions);
        if (!resp.ok) {
            throw new Error(`HTTP ${resp.status}`);
        }
        renderServerTable(await resp.json());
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
function getSelectedOptions() {
    const isProxy = document.getElementById("chkProxyMode").checked;
    const mode = isProxy ? "proxy" : "global";
    const browserRadio = document.querySelector('input[name="browser"]:checked');
    const browser = browserRadio ? browserRadio.value : "msedge.exe";
    return { mode, browser };
}

function toggleProxyOptions() {
    const isProxy = document.getElementById("chkProxyMode").checked;
    const options = document.getElementById("browserOptions");
    options.style.opacity = isProxy ? "1" : "0.4";
    options.querySelectorAll("input").forEach(i => i.disabled = !isProxy);
}

async function handleAutoConnect() {
    const { mode, browser } = getSelectedOptions();
    try {
        await fetch(`${API_BASE}/api/connect`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ mode, browser })
        });
    } catch (e) {
        alert("Lỗi gửi yêu cầu kết nối: " + e.message);
    }
}

async function handleManualConnect(host) {
    const { mode, browser } = getSelectedOptions();
    try {
        await fetch(`${API_BASE}/api/connect`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ host, mode, browser })
        });
    } catch (e) {
        alert("Lỗi gửi yêu cầu kết nối: " + e.message);
    }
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
            body: JSON.stringify({ url, browser })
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
        const ver = data.version || "3.1";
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

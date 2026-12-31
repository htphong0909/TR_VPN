import unittest
import os
import sys
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from web.backend.server import create_app

class TestWebBackendApi(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.client = TestClient(self.app)

    def test_status_endpoint(self):
        resp = self.client.get("/api/status")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("state", data)
        self.assertEqual(data["state"], "DISCONNECTED")

    def test_blacklist_endpoint(self):
        resp = self.client.get("/api/blacklist")
        self.assertEqual(resp.status_code, 200)
        self.assertIsInstance(resp.json(), dict)

    def test_frontend_serving(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("AUTO KOREA VPN", resp.text)
        self.assertIn("tr.rhaon.co.kr", resp.text)

    def test_frontend_static_css(self):
        resp = self.client.get("/style.css")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("app-container", resp.text)

    def test_frontend_static_js(self):
        resp = self.client.get("/app.js")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("initLogStream", resp.text)

    def test_frontend_supports_reconnecting_and_error_banner(self):
        html_resp = self.client.get("/")
        self.assertIn("statusErrorBanner", html_resp.text)

        js_resp = self.client.get("/app.js")
        self.assertIn("RECONNECTING", js_resp.text)
        self.assertIn("data.healthy", js_resp.text)
        self.assertIn("last_error", js_resp.text)

    def test_frontend_real_rtt_proto_and_safe_launch_error(self):
        css_resp = self.client.get("/style.css")
        self.assertEqual(css_resp.status_code, 200)
        self.assertIn(".status-dot.reconnecting", css_resp.text)
        self.assertIn(".status-dot.degraded", css_resp.text)
        self.assertIn(".error-banner", css_resp.text)
        self.assertIn(".proto-tag", css_resp.text)

        js_resp = self.client.get("/app.js")
        self.assertIn("real_rtt_ms", js_resp.text)
        self.assertIn("proto-tag", js_resp.text)
        self.assertIn("err.detail", js_resp.text)
        self.assertNotIn("window.open", js_resp.text)
        self.assertNotIn("onclick=", js_resp.text)
        render_fn = js_resp.text.split("function renderServerTable(servers)", 1)[1].split("function getSelectedOptions", 1)[0]
        self.assertIn("textContent", render_fn)
        self.assertIn("addEventListener", render_fn)
        self.assertNotIn("tr.innerHTML", render_fn)

    def test_update_status_and_check_endpoints(self):
        from unittest.mock import patch
        from core.updater.runner import StartupResult
        from web.backend import api as web_api

        resp = self.client.get("/api/update/status")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("version", body)
        self.assertIn("last_check_status", body)

        with patch.object(web_api.controller, "get_status", return_value={"state": "CONNECTED"}):
            blocked = self.client.post("/api/update/check")
            self.assertEqual(blocked.status_code, 400)

        with patch.object(web_api.controller, "get_status", return_value={"state": "DISCONNECTED"}):
            with patch("web.backend.api.run_startup_gate", return_value=StartupResult(proceed=True, status="up_to_date")):
                ok_resp = self.client.post("/api/update/check")
                self.assertEqual(ok_resp.status_code, 200)
                self.assertEqual(ok_resp.json()["status"], "up_to_date")

            dummy_staged = object()
            with patch("web.backend.api.run_startup_gate", return_value=StartupResult(proceed=True, status="update_staged", staged_commit="abc1234", staged_update=dummy_staged)):
                with patch("web.backend.api.trigger_staged_swap") as mock_swap, \
                     patch("web.backend.api.time.sleep"):
                    upd_resp = self.client.post("/api/update/check")
                    self.assertEqual(upd_resp.status_code, 200)
                    self.assertEqual(upd_resp.json()["status"], "updating")
                    self.assertEqual(upd_resp.json()["staged_commit"], "abc1234")
                    mock_swap.assert_called_once()

        html_resp = self.client.get("/")
        self.assertIn("btnCheckUpdate", html_resp.text)
        self.assertIn("versionTag", html_resp.text)
        js_resp = self.client.get("/app.js")
        self.assertIn("/api/update/status", js_resp.text)
        self.assertIn("/api/update/check", js_resp.text)

    def test_update_check_returns_500_when_blocked_reason_present(self):
        from unittest.mock import patch
        from core.updater.runner import StartupResult
        from web.backend import api as web_api

        with patch.object(web_api.controller, "get_status", return_value={"state": "DISCONNECTED"}):
            with patch(
                "web.backend.api.run_startup_gate",
                return_value=StartupResult(proceed=False, blocked_reason="Manifest corrupted"),
            ):
                resp = self.client.post("/api/update/check")
                self.assertEqual(resp.status_code, 500)
                self.assertEqual(resp.json()["detail"], "Manifest corrupted")

    def test_update_check_delayed_swap_error_logs_and_records_cooldown(self):
        import tempfile
        from unittest.mock import patch
        from core.updater.runner import StartupResult
        from core.updater.state import load_update_state, save_update_state, set_failed_cooldown
        from web.backend import api as web_api

        dummy_staged = object()
        with tempfile.TemporaryDirectory() as tmp:
            with patch("web.backend.api.BASE_DIR", tmp), \
                 patch("web.backend.api.time.sleep") as mock_sleep, \
                 patch.object(web_api.controller, "get_status", return_value={"state": "DISCONNECTED"}), \
                 patch.object(web_api.controller, "push_log") as mock_push_log, \
                 patch(
                     "web.backend.api.run_startup_gate",
                     return_value=StartupResult(
                         proceed=True,
                         status="update_staged",
                         staged_commit="deadbeef1234",
                         staged_update=dummy_staged,
                     ),
                 ), \
                 patch("web.backend.api.trigger_staged_swap", side_effect=RuntimeError("swap failed")), \
                 patch("web.backend.api.set_failed_cooldown", wraps=set_failed_cooldown) as mock_cooldown, \
                 patch("web.backend.api.save_update_state", wraps=save_update_state) as mock_save:
                resp = self.client.post("/api/update/check")

            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json()["status"], "updating")
            mock_sleep.assert_called_once_with(0.35)
            mock_push_log.assert_called_once()
            self.assertIn("swap failed", mock_push_log.call_args[0][0])
            mock_cooldown.assert_called_once()
            mock_save.assert_called_once()
            saved = load_update_state(tmp)
            self.assertEqual(saved["last_check_status"], "error")
            self.assertEqual(saved["last_error"], "swap failed")
            self.assertEqual(saved["failed_commit_cooldown"]["commit"], "deadbeef1234")

    def test_update_check_delayed_swap_survives_state_save_error(self):
        import tempfile
        from unittest.mock import patch
        from core.updater.runner import StartupResult
        from web.backend import api as web_api

        dummy_staged = object()
        with tempfile.TemporaryDirectory() as tmp:
            with patch("web.backend.api.BASE_DIR", tmp), \
                 patch("web.backend.api.time.sleep"), \
                 patch.object(web_api.controller, "get_status", return_value={"state": "DISCONNECTED"}), \
                 patch.object(web_api.controller, "push_log") as mock_push_log, \
                 patch(
                     "web.backend.api.run_startup_gate",
                     return_value=StartupResult(
                         proceed=True,
                         status="update_staged",
                         staged_commit="deadbeef1234",
                         staged_update=dummy_staged,
                     ),
                 ), \
                 patch("web.backend.api.trigger_staged_swap", side_effect=RuntimeError("swap failed")), \
                 patch("web.backend.api.save_update_state", side_effect=OSError("disk full")):
                resp = self.client.post("/api/update/check")

        self.assertEqual(resp.status_code, 200)
        mock_push_log.assert_called_once()
        self.assertIn("swap failed", mock_push_log.call_args[0][0])

    def test_frontend_load_and_reload_servers_show_error_on_http_500(self):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available")

        app_js = self.client.get("/app.js").text
        driver = r"""
const vm = require("vm");
const appCode = process.argv[1];
function makeNode(tag) {
    return {
        tag,
        colSpan: 1,
        className: "",
        style: {},
        _text: "",
        children: [],
        get textContent() {
            return this._text + this.children.map(c => c.textContent).join("");
        },
        set textContent(v) {
            this._text = String(v);
            this.children = [];
        },
        appendChild(c) { this.children.push(c); }
    };
}
const tbody = makeNode("tbody");
tbody.textContent = "Đang tải danh sách máy chủ khả dụng...";
const elements = {
    serverTableBody: tbody,
    consoleOutput: { innerHTML: "", appendChild() {}, scrollTop: 0, scrollHeight: 0 },
    btnCheckUpdate: null,
    versionTag: null,
};
const sandbox = {
    console,
    setTimeout,
    setInterval: () => 0,
    alert: () => {},
    EventSource: function() { return {}; },
    document: {
        addEventListener: () => {},
        getElementById: (id) => elements[id] || null,
        createElement: makeNode,
        querySelector: () => null,
    },
    fetch: async () => ({ ok: false, status: 500, json: async () => ({ detail: "Internal Server Error" }) }),
};
vm.createContext(sandbox);
vm.runInContext(appCode, sandbox);
(async () => {
    await sandbox.loadServers();
    const afterLoad = tbody.textContent || tbody.innerHTML;
    await sandbox.reloadServers();
    const afterReload = tbody.textContent || tbody.innerHTML;
    console.log(JSON.stringify({ afterLoad, afterReload }));
})();
"""
        proc = subprocess.run([node, "-e", driver, app_js], capture_output=True, text=True, check=True, timeout=10)
        out = json.loads(proc.stdout.strip())
        self.assertIn("Lỗi tải danh sách máy chủ", out["afterLoad"])
        self.assertNotIn("Đang tải", out["afterLoad"])
        self.assertIn("Lỗi tải danh sách máy chủ", out["afterReload"])
        self.assertNotIn("Đang tải", out["afterReload"])

    def test_preferences_endpoints_get_put_and_validation(self):
        import json
        import tempfile
        from unittest.mock import patch
        from core.vpn import blacklist

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with patch.object(blacklist, "CONFIG_FILE", cfg_path):
                r1 = self.client.get("/api/preferences")
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(r1.json(), {"browser": "msedge.exe", "mode": "proxy"})

                r2 = self.client.put("/api/preferences", json={"browser": "chrome.exe", "mode": "global"})
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(r2.json(), {"browser": "chrome.exe", "mode": "global"})

                r3 = self.client.get("/api/preferences")
                self.assertEqual(r3.status_code, 200)
                self.assertEqual(r3.json(), {"browser": "chrome.exe", "mode": "global"})

                with open(cfg_path, "r", encoding="utf-8") as f:
                    on_disk = json.load(f)
                self.assertEqual(on_disk["preferences"], {"browser": "chrome.exe", "mode": "global"})

                bad = self.client.put("/api/preferences", json={"browser": "invalid.exe"})
                self.assertEqual(bad.status_code, 400)

    def test_preferences_put_rejected_while_connection_active(self):
        import tempfile
        from unittest.mock import patch
        from core.vpn import blacklist
        from web.backend import api as web_api
        from web.backend.controller import AppState

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with patch.object(blacklist, "CONFIG_FILE", cfg_path):
                initial = self.client.put(
                    "/api/preferences",
                    json={"browser": "chrome.exe", "mode": "proxy"},
                )
                self.assertEqual(initial.status_code, 200)

                for state in (
                    AppState.CONNECTING,
                    AppState.CONNECTED,
                    AppState.RECONNECTING,
                    AppState.DISCONNECTING,
                ):
                    with patch.object(web_api.controller, "get_status", return_value={"state": state}):
                        blocked = self.client.put(
                            "/api/preferences",
                            json={"browser": "firefox.exe", "mode": "global"},
                        )
                        self.assertEqual(blocked.status_code, 409, f"Expected 409 in state {state}")
                        get_resp = self.client.get("/api/preferences")
                        self.assertEqual(get_resp.status_code, 200)
                        self.assertEqual(get_resp.json(), {"browser": "chrome.exe", "mode": "proxy"})

                with patch.object(
                    web_api.controller,
                    "get_status",
                    return_value={"state": AppState.DISCONNECTED},
                ):
                    unlocked = self.client.put(
                        "/api/preferences",
                        json={"browser": "firefox.exe", "mode": "global"},
                    )
                self.assertEqual(unlocked.status_code, 200)
                self.assertEqual(unlocked.json(), {"browser": "firefox.exe", "mode": "global"})

    def test_window_action_endpoints_invoke_registered_callbacks(self):
        from unittest.mock import MagicMock
        from web.backend import api as web_api

        show_cb = MagicMock()
        hide_cb = MagicMock()
        min_cb = MagicMock()
        dispose_cb = MagicMock()

        orig = dict(web_api._window_actions)
        web_api.register_window_actions(
            show_cb=show_cb,
            hide_cb=hide_cb,
            minimize_cb=min_cb,
            dispose_tray_cb=dispose_cb,
        )
        try:
            self.assertEqual(self.client.post("/api/window/show").status_code, 200)
            self.assertEqual(self.client.post("/api/window/hide").status_code, 200)
            self.assertEqual(self.client.post("/api/window/minimize").status_code, 200)
            show_cb.assert_called_once()
            hide_cb.assert_called_once()
            min_cb.assert_called_once()
        finally:
            web_api._window_actions.update(orig)

    def test_connect_syncs_valid_preferences(self):
        import tempfile
        from unittest.mock import patch
        from core.vpn import blacklist
        from web.backend import api as web_api

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with patch.object(blacklist, "CONFIG_FILE", cfg_path), \
                 patch.object(web_api.controller, "get_status", return_value={"state": "DISCONNECTED"}), \
                 patch.object(web_api.controller, "begin_connect", return_value="sid-1"), \
                 patch.object(web_api.controller, "_run_connection_task"):
                resp = self.client.post(
                    "/api/connect",
                    json={"host": "1.2.3.4", "mode": "global", "browser": "firefox.exe"},
                )
            self.assertEqual(resp.status_code, 200)
            with patch.object(blacklist, "CONFIG_FILE", cfg_path):
                self.assertEqual(
                    blacklist.get_preferences(),
                    {"browser": "firefox.exe", "mode": "global"},
                )

    def test_update_check_before_swap_disposes_tray(self):
        from unittest.mock import MagicMock, patch
        from core.updater.runner import StartupResult
        from web.backend import api as web_api

        dispose_cb = MagicMock()
        orig = dict(web_api._window_actions)
        web_api.register_window_actions(dispose_tray_cb=dispose_cb)
        try:
            def _invoke_before_swap(*args, **kwargs):
                cb = kwargs.get("on_before_swap")
                if cb is not None:
                    cb()

            dummy_staged = object()
            with patch("web.backend.api.time.sleep"), \
                 patch.object(web_api.controller, "get_status", return_value={"state": "DISCONNECTED"}), \
                 patch.object(web_api.controller, "cancel_or_disconnect") as mock_disconnect, \
                 patch(
                     "web.backend.api.run_startup_gate",
                     return_value=StartupResult(
                         proceed=True,
                         status="update_staged",
                         staged_commit="abc1234",
                         staged_update=dummy_staged,
                     ),
                 ), \
                 patch("web.backend.api.trigger_staged_swap", side_effect=_invoke_before_swap):
                resp = self.client.post("/api/update/check")
            self.assertEqual(resp.status_code, 200)
            mock_disconnect.assert_called_once_with(async_mode=False)
            dispose_cb.assert_called_once()
        finally:
            web_api._window_actions.update(orig)

    def test_frontend_liquid_glass_tr_structure_and_assets(self):
        bg_resp = self.client.get("/assets/tr-sky-bg.jpg")
        self.assertEqual(bg_resp.status_code, 200)
        self.assertGreater(len(bg_resp.content), 10000)

        html_resp = self.client.get("/")
        self.assertEqual(html_resp.status_code, 200)
        self.assertIn("Sảnh VPN", html_resp.text)
        self.assertIn("Nhật ký", html_resp.text)
        self.assertNotIn("Hạn chế", html_resp.text)
        self.assertIn("tabBtnVpn", html_resp.text)
        self.assertIn("tabBtnLogs", html_resp.text)
        self.assertIn("btnHudCloseTray", html_resp.text)
        self.assertIn("btnHudMinimize", html_resp.text)
        self.assertIn("filterAll", html_resp.text)
        self.assertIn("filterFast", html_resp.text)
        self.assertNotIn("filterTcp", html_resp.text)
        self.assertNotIn("TCP ưu tiên", html_resp.text)
        self.assertNotIn("serverSearchInput", html_resp.text)
        self.assertNotIn("Tìm máy chủ", html_resp.text)

        css_resp = self.client.get("/style.css")
        self.assertEqual(css_resp.status_code, 200)
        self.assertIn("tr-sky-bg.jpg", css_resp.text)
        self.assertIn("backdrop-filter", css_resp.text)

    def test_frontend_preferences_tabs_and_window_actions_behavior(self):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available")

        app_js = self.client.get("/app.js").text
        driver = r"""
const vm = require("vm");
const appCode = process.argv[1];
function makeNode(tag) {
    return {
        tag,
        colSpan: 1,
        className: "",
        style: {},
        hidden: false,
        disabled: false,
        checked: false,
        value: "",
        dataset: {},
        _text: "",
        children: [],
        _listeners: {},
        classList: {
            _set: new Set(),
            add(c) { this._set.add(c); },
            remove(c) { this._set.delete(c); },
            toggle(c, force) { force ? this._set.add(c) : this._set.delete(c); },
            contains(c) { return this._set.has(c); },
        },
        get textContent() { return this._text + this.children.map(c => c.textContent).join(""); },
        set textContent(v) { this._text = String(v); this.children = []; },
        appendChild(c) { this.children.push(c); },
        addEventListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); },
        dispatch(ev) { (this._listeners[ev] || []).forEach(fn => fn({ target: this, currentTarget: this })); },
    };
}
const chkProxy = makeNode("input");
chkProxy.checked = true;
const radios = ["msedge.exe", "chrome.exe", "firefox.exe"].map(v => {
    const r = makeNode("input");
    r.value = v;
    r.checked = (v === "msedge.exe");
    return r;
});
const tabBtnVpn = makeNode("button");
const tabBtnLogs = makeNode("button");
const viewVpnLobby = makeNode("section");
const viewLogs = makeNode("section");
viewLogs.hidden = true;
const elements = {
    chkProxyMode: chkProxy,
    browserOptions: { style: {}, querySelectorAll: () => radios },
    tabBtnVpn,
    tabBtnLogs,
    viewVpnLobby,
    viewLogs,
    serverTableBody: makeNode("tbody"),
    consoleOutput: makeNode("div"),
    liveLogTicker: makeNode("span"),
    footerBrowserLabel: makeNode("strong"),
    btnHudCloseTray: makeNode("button"),
    btnHudMinimize: makeNode("button"),
    btnHudRefresh: makeNode("button"),
    btnAutoConnect: makeNode("button"),
    btnDisconnect: makeNode("button"),
    btnReloadServers: makeNode("button"),
    btnClearLogs: makeNode("button"),
    btnOpenLogsTab: makeNode("button"),
    btnPortalRhaon: makeNode("button"),
    btnPortalHangame: makeNode("button"),
    btnCheckUpdate: makeNode("button"),
    versionTag: makeNode("span"),
    filterAll: makeNode("button"),
    filterFast: makeNode("button"),
};
const calls = [];
const sandbox = {
    console,
    setTimeout,
    setInterval: () => 0,
    alert: () => {},
    EventSource: function() { return {}; },
    document: {
        addEventListener: () => {},
        getElementById: (id) => elements[id] || null,
        createElement: makeNode,
        querySelector: (sel) => sel.includes("browser") ? radios.find(r => r.checked) || null : null,
        querySelectorAll: (sel) => sel.includes("browser") ? radios : [],
    },
    fetch: async (url, opts) => {
        calls.push({ url, method: (opts && opts.method) || "GET", body: opts && opts.body });
        if (url.endsWith("/api/preferences") && (!opts || opts.method !== "PUT")) {
            return { ok: true, json: async () => ({ browser: "chrome.exe", mode: "global" }) };
        }
        if (url.endsWith("/api/preferences") && opts && opts.method === "PUT") {
            return { ok: true, json: async () => JSON.parse(opts.body) };
        }
        return { ok: true, json: async () => ({}) };
    },
};
vm.createContext(sandbox);
vm.runInContext(appCode, sandbox);
(async () => {
    await sandbox.loadPreferences();
    const afterLoad = {
        proxyChecked: chkProxy.checked,
        chromeChecked: radios[1].checked,
        footerText: elements.footerBrowserLabel.textContent,
    };
    radios[1].checked = false;
    radios[2].checked = true;
    await sandbox.savePreferences();
    sandbox.switchMainTab("logs");
    const logsOpen = { lobbyHidden: viewVpnLobby.hidden, logsHidden: viewLogs.hidden };
    sandbox.switchMainTab("vpn");
    const vpnOpen = { lobbyHidden: viewVpnLobby.hidden, logsHidden: viewLogs.hidden };
    await sandbox.triggerWindowAction("/api/window/hide");
    console.log(JSON.stringify({ afterLoad, logsOpen, vpnOpen, calls }));
})();
"""
        proc = subprocess.run([node, "-e", driver, app_js], capture_output=True, text=True, check=True, timeout=10)
        out = json.loads(proc.stdout.strip())
        self.assertFalse(out["afterLoad"]["proxyChecked"])
        self.assertTrue(out["afterLoad"]["chromeChecked"])
        self.assertIn("Chrome", out["afterLoad"]["footerText"])
        self.assertTrue(out["logsOpen"]["lobbyHidden"])
        self.assertFalse(out["logsOpen"]["logsHidden"])
        self.assertFalse(out["vpnOpen"]["lobbyHidden"])
        self.assertTrue(out["vpnOpen"]["logsHidden"])
        put_calls = [c for c in out["calls"] if c["url"].endswith("/api/preferences") and c["method"] == "PUT"]
        self.assertEqual(len(put_calls), 1)
        self.assertEqual(json.loads(put_calls[0]["body"]), {"browser": "firefox.exe", "mode": "global"})
        hide_calls = [c for c in out["calls"] if c["url"].endswith("/api/window/hide") and c["method"] == "POST"]
        self.assertEqual(len(hide_calls), 1)

    def test_frontend_disconnect_svg_preserved_and_telemetry_rtt_states(self):
        import json
        import re
        import shutil
        import subprocess

        html_resp = self.client.get("/")
        self.assertEqual(html_resp.status_code, 200)
        btn_match = re.search(
            r'<button[^>]*\bid=["\']btnDisconnect["\'][^>]*>(.*?)</button>',
            html_resp.text,
            re.DOTALL,
        )
        self.assertIsNotNone(btn_match, "Expected #btnDisconnect button in index.html")
        btn_inner = btn_match.group(1)
        self.assertIn("<svg", btn_inner)
        self.assertRegex(btn_inner, r'<span[^>]*\bid=["\']btnDisconnectLabel["\'][^>]*>')

        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available")

        app_js = self.client.get("/app.js").text
        driver = r"""
const vm = require("vm");
const appCode = process.argv[1];
function makeNode(tag) {
    return {
        tag,
        colSpan: 1,
        className: "",
        style: {},
        hidden: false,
        disabled: false,
        checked: false,
        value: "",
        dataset: {},
        _text: "",
        children: [],
        _listeners: {},
        classList: {
            _set: new Set(),
            add(c) { this._set.add(c); },
            remove(c) { this._set.delete(c); },
            toggle(c, force) { force ? this._set.add(c) : this._set.delete(c); },
            contains(c) { return this._set.has(c); },
        },
        get textContent() { return this._text + this.children.map(c => c.textContent).join(""); },
        set textContent(v) { this._text = String(v); this.children = []; },
        appendChild(c) { this.children.push(c); },
        addEventListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); },
    };
}

const autoSvg = makeNode("svg");
const autoLabel = makeNode("span");
autoLabel.textContent = "Tự động kết nối tối ưu";
const btnAutoConnect = makeNode("button");
btnAutoConnect.appendChild(autoSvg);
btnAutoConnect.appendChild(autoLabel);

const discSvg = makeNode("svg");
const btnDisconnectLabel = makeNode("span");
btnDisconnectLabel.textContent = "Ngắt kết nối an toàn";
const btnDisconnect = makeNode("button");
btnDisconnect.appendChild(discSvg);
btnDisconnect.appendChild(btnDisconnectLabel);

const elements = {
    statusDot: makeNode("span"),
    statusLabel: makeNode("span"),
    btnAutoConnect,
    btnDisconnect,
    btnDisconnectLabel,
    badgeVpnIp: makeNode("span"),
    statusErrorBanner: makeNode("div"),
    telemetryHost: makeNode("span"),
    telemetryStateChip: makeNode("span"),
    telemetrySpeedBar: makeNode("div"),
    telemetrySpeedVal: makeNode("strong"),
    telemetryRttBar: makeNode("div"),
    telemetryRttVal: makeNode("strong"),
    serverTableBody: makeNode("tbody"),
};

const servers = [
    { hostname: "kr-null", speed: 120, reachable: true, real_rtt_ms: null, ping: null, sessions: 4 },
    { hostname: "kr-down", speed: 90, reachable: false, real_rtt_ms: null, ping: 45, sessions: 1 },
    { hostname: "kr-zero", speed: 200, reachable: true, real_rtt_ms: 0, ping: 12, sessions: 3 },
];

const sandbox = {
    console,
    setTimeout,
    setInterval: () => 0,
    alert: () => {},
    EventSource: function() { return {}; },
    document: {
        addEventListener: () => {},
        getElementById: (id) => elements[id] || null,
        createElement: makeNode,
        querySelector: () => null,
        querySelectorAll: () => [],
    },
    fetch: async (url) => {
        if (url.endsWith("/api/servers")) {
            return { ok: true, json: async () => servers };
        }
        return { ok: true, json: async () => ({}) };
    },
};
vm.createContext(sandbox);
vm.runInContext(appCode, sandbox);
(async () => {
    await sandbox.loadServers();
    const uiStates = [];
    for (const st of ["CONNECTED", "RECONNECTING", "CONNECTING", "DISCONNECTING", "DISCONNECTED"]) {
        sandbox.updateUIState({ state: st, host: "kr-zero", vpn_ip: "10.0.0.2", healthy: true });
        uiStates.push({
            state: st,
            discHasSvg: btnDisconnect.children.length === 2 && btnDisconnect.children[0] === discSvg,
            discLabel: btnDisconnectLabel.textContent,
            autoHasSvg: btnAutoConnect.children.length === 2 && btnAutoConnect.children[0] === autoSvg,
        });
    }

    sandbox.updateTelemetryCard({ state: "DISCONNECTED", host: "kr-null" });
    const tNull = { text: elements.telemetryRttVal.textContent, width: elements.telemetryRttBar.style.width };

    sandbox.updateTelemetryCard({ state: "DISCONNECTED", host: "kr-down" });
    const tDown = { text: elements.telemetryRttVal.textContent, width: elements.telemetryRttBar.style.width };

    sandbox.updateTelemetryCard({ state: "CONNECTED", host: "kr-zero" });
    const tZero = { text: elements.telemetryRttVal.textContent, width: elements.telemetryRttBar.style.width };

    console.log(JSON.stringify({ uiStates, tNull, tDown, tZero }));
})();
"""
        proc = subprocess.run([node, "-e", driver, app_js], capture_output=True, text=True, check=True, timeout=10)
        out = json.loads(proc.stdout.strip())

        expected_labels = {
            "CONNECTED": "Ngắt kết nối an toàn",
            "RECONNECTING": "Hủy kết nối",
            "CONNECTING": "Hủy kết nối",
            "DISCONNECTING": "Đang ngắt...",
            "DISCONNECTED": "Ngắt kết nối an toàn",
        }
        for entry in out["uiStates"]:
            st = entry["state"]
            self.assertTrue(entry["discHasSvg"], f"SVG lost in state {st}")
            self.assertTrue(entry["autoHasSvg"], f"AutoConnect SVG lost in state {st}")
            self.assertEqual(entry["discLabel"], expected_labels[st])

        self.assertEqual(out["tNull"], {"text": "--", "width": "0%"})
        self.assertEqual(out["tDown"], {"text": "Timeout", "width": "0%"})
        self.assertEqual(out["tZero"], {"text": "0 ms", "width": "100%"})

    def test_frontend_routing_controls_locked_when_connection_active(self):
        import json
        import re
        import shutil
        import subprocess

        html_resp = self.client.get("/")
        self.assertEqual(html_resp.status_code, 200)
        self.assertRegex(html_resp.text, r'id=["\']routingSettings["\']')
        self.assertRegex(html_resp.text, r'id=["\']routingLockBadge["\']')

        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available")

        app_js = self.client.get("/app.js").text
        driver = r"""
const vm = require("vm");
const appCode = process.argv[1];
function makeNode(tag) {
    return {
        tag,
        colSpan: 1,
        className: "",
        style: {},
        hidden: false,
        disabled: false,
        checked: false,
        value: "",
        dataset: {},
        _text: "",
        children: [],
        _listeners: {},
        classList: {
            _set: new Set(),
            add(c) { this._set.add(c); },
            remove(c) { this._set.delete(c); },
            toggle(c, force) { force ? this._set.add(c) : this._set.delete(c); },
            contains(c) { return this._set.has(c); },
        },
        get textContent() { return this._text + this.children.map(c => c.textContent).join(""); },
        set textContent(v) { this._text = String(v); this.children = []; },
        appendChild(c) { this.children.push(c); },
        addEventListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); },
        querySelectorAll(sel) {
            return sel === "input" ? this.children.flatMap(c => c.tag === "input" ? [c] : c.querySelectorAll("input")) : [];
        },
    };
}

const chkProxyMode = makeNode("input");
chkProxyMode.checked = true;
const radios = ["msedge.exe", "chrome.exe", "firefox.exe"].map((v, idx) => {
    const r = makeNode("input");
    r.value = v;
    r.checked = idx === 0;
    return r;
});
const browserOptions = makeNode("div");
radios.forEach((r) => browserOptions.appendChild(r));
const routingSettings = makeNode("div");
const routingLockBadge = makeNode("span");
routingLockBadge.hidden = true;
const btnDisconnectLabel = makeNode("span");
const btnDisconnect = makeNode("button");
btnDisconnect.appendChild(makeNode("svg"));
btnDisconnect.appendChild(btnDisconnectLabel);

const elements = {
    routingSettings,
    routingLockBadge,
    chkProxyMode,
    browserOptions,
    footerBrowserLabel: makeNode("span"),
    statusDot: makeNode("span"),
    statusLabel: makeNode("span"),
    btnAutoConnect: makeNode("button"),
    btnDisconnect,
    btnDisconnectLabel,
    badgeVpnIp: makeNode("span"),
    statusErrorBanner: makeNode("div"),
};

const putCalls = [];
const sandbox = {
    console,
    setTimeout,
    setInterval: () => 0,
    alert: () => {},
    EventSource: function() { return {}; },
    document: {
        addEventListener: () => {},
        getElementById: (id) => elements[id] || null,
        createElement: makeNode,
        querySelector: (sel) => sel.includes("browser") ? radios.find(r => r.checked) || null : null,
        querySelectorAll: (sel) => sel.includes("browser") ? radios : [],
    },
    fetch: async (url, opts) => {
        if (url.endsWith("/api/preferences") && opts && opts.method === "PUT") {
            putCalls.push(JSON.parse(opts.body));
        }
        return { ok: true, json: async () => ({ status: "CONNECTING" }) };
    },
};
vm.createContext(sandbox);
vm.runInContext(appCode, sandbox);
sandbox.bindUIEvents();
(async () => {
    const activeSnapshots = [];
    for (const st of ["CONNECTING", "CONNECTED", "RECONNECTING", "DISCONNECTING"]) {
        sandbox.updateUIState({
            state: st,
            host: "kr1",
            vpn_ip: "10.0.0.2",
            healthy: true,
            mode: "proxy",
            browser: "chrome.exe",
        });
        activeSnapshots.push({
            state: st,
            chkDisabled: chkProxyMode.disabled,
            radiosDisabled: radios.every(r => r.disabled),
            isLockedClass: routingSettings.classList.contains("is-locked"),
            badgeVisible: routingLockBadge.hidden === false,
            chromeChecked: radios[1].checked,
            footer: elements.footerBrowserLabel.textContent,
        });
    }

    // Attempted preference save / change events while CONNECTED must be ignored cleanly
    await sandbox.savePreferences();
    (chkProxyMode._listeners.change || []).forEach(fn => fn());
    (radios[2]._listeners.change || []).forEach(fn => fn());

    // Unlocking back to DISCONNECTED in proxy mode re-enables both switch & radios
    sandbox.updateUIState({ state: "DISCONNECTED", host: null, mode: "proxy", browser: "chrome.exe" });
    const unlockedProxy = {
        chkDisabled: chkProxyMode.disabled,
        radiosDisabled: radios.some(r => r.disabled),
        isLockedClass: routingSettings.classList.contains("is-locked"),
        badgeHidden: routingLockBadge.hidden === true,
    };

    // Returning to DISCONNECTED while global mode stays selected keeps browser radios disabled, switch enabled
    sandbox.updateUIState({ state: "CONNECTED", host: "kr1", mode: "global", browser: "firefox.exe" });
    sandbox.updateUIState({ state: "DISCONNECTED", host: null });
    const unlockedGlobal = {
        chkChecked: chkProxyMode.checked,
        chkDisabled: chkProxyMode.disabled,
        radiosDisabled: radios.every(r => r.disabled),
        isLockedClass: routingSettings.classList.contains("is-locked"),
    };

    // Clicking handleAutoConnect when /api/connect succeeds locks controls immediately
    chkProxyMode.checked = true;
    sandbox.syncRoutingControls(false);
    await sandbox.handleAutoConnect();
    const afterConnectClick = {
        chkDisabled: chkProxyMode.disabled,
        radiosDisabled: radios.every(r => r.disabled),
        isLockedClass: routingSettings.classList.contains("is-locked"),
    };

    console.log(JSON.stringify({
        activeSnapshots,
        putCountWhileLocked: putCalls.length,
        unlockedProxy,
        unlockedGlobal,
        afterConnectClick,
    }));
})();
"""
        proc = subprocess.run([node, "-e", driver, app_js], capture_output=True, text=True, check=True, timeout=10)
        out = json.loads(proc.stdout.strip())
        for snap in out["activeSnapshots"]:
            st = snap["state"]
            self.assertTrue(snap["chkDisabled"], f"#chkProxyMode not disabled in {st}")
            self.assertTrue(snap["radiosDisabled"], f"radios not disabled in {st}")
            self.assertTrue(snap["isLockedClass"], f".is-locked missing in {st}")
            self.assertTrue(snap["badgeVisible"], f"#routingLockBadge hidden in {st}")
            self.assertTrue(snap["chromeChecked"], f"browser not synced to chrome in {st}")
            self.assertEqual(snap["footer"], "Chrome")
        self.assertEqual(out["putCountWhileLocked"], 0)
        self.assertEqual(
            out["unlockedProxy"],
            {"chkDisabled": False, "radiosDisabled": False, "isLockedClass": False, "badgeHidden": True},
        )
        self.assertEqual(
            out["unlockedGlobal"],
            {"chkChecked": False, "chkDisabled": False, "radiosDisabled": True, "isLockedClass": False},
        )
        self.assertEqual(
            out["afterConnectClick"],
            {"chkDisabled": True, "radiosDisabled": True, "isLockedClass": True},
        )

    def test_frontend_layout_no_horizontal_overflow_and_ios26_motion(self):
        import json
        import re
        import shutil
        import subprocess

        html_text = self.client.get("/").text
        css_text = self.client.get("/style.css").text
        app_js = self.client.get("/app.js").text

        self.assertRegex(html_text, r'id=["\']hudSegmented["\']')
        self.assertRegex(html_text, r'id=["\']hudSegThumb["\']')
        self.assertRegex(html_text, r'id=["\']browserSegBar["\']')
        self.assertRegex(html_text, r'id=["\']browserSegThumb["\']')
        self.assertRegex(html_text, r'id=["\']telemetryGlass["\']')

        # Anti-shift grid & min-width: 0 contracts
        app_header_rule = re.search(r"\.app-header\s*\{([^}]*)\}", css_text, re.DOTALL)
        self.assertIsNotNone(app_header_rule)
        self.assertIn("display: grid", app_header_rule.group(1))
        self.assertIn("minmax(0, 1fr)", app_header_rule.group(1))

        app_body_rule = re.search(r"\.app-body\s*\{([^}]*)\}", css_text, re.DOTALL)
        self.assertIsNotNone(app_body_rule)
        self.assertIn("minmax(0, 1fr)", app_body_rule.group(1))

        for cls in (".right-panel", ".table-container", ".ticker-glass", ".ticker-text"):
            rule = re.search(re.escape(cls) + r"\s*\{([^}]*)\}", css_text, re.DOTALL)
            self.assertIsNotNone(rule, f"Missing CSS rule for {cls}")
            self.assertIn("min-width: 0", rule.group(1), f"{cls} must enforce min-width: 0")

        self.assertIn("prefers-reduced-motion", css_text)
        self.assertNotIn("search-glass", css_text)
        self.assertNotIn("serverSearchInput", app_js)
        self.assertNotIn("filterTcp", app_js)

        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available")

        driver = r"""
const vm = require("vm");
const appCode = process.argv[1];
function makeNode(tag) {
    return {
        tag,
        colSpan: 1,
        className: "",
        style: {},
        hidden: false,
        disabled: false,
        checked: false,
        value: "",
        dataset: {},
        _text: "",
        children: [],
        _listeners: {},
        classList: {
            _set: new Set(),
            add(c) { this._set.add(c); },
            remove(c) { this._set.delete(c); },
            toggle(c, force) { force ? this._set.add(c) : this._set.delete(c); },
            contains(c) { return this._set.has(c); },
        },
        get textContent() { return this._text + this.children.map(c => c.textContent).join(""); },
        set textContent(v) { this._text = String(v); this.children = []; },
        appendChild(c) { this.children.push(c); },
        addEventListener(ev, fn) { (this._listeners[ev] = this._listeners[ev] || []).push(fn); },
        querySelectorAll(sel) {
            return sel === "input" ? this.children.flatMap(c => c.tag === "input" ? [c] : c.querySelectorAll("input")) : [];
        },
    };
}

const hudSegmented = makeNode("nav");
const browserSegBar = makeNode("div");
const telemetryGlass = makeNode("div");
const radios = ["msedge.exe", "chrome.exe", "firefox.exe"].map((v, idx) => {
    const r = makeNode("input");
    r.value = v;
    r.checked = idx === 0;
    return r;
});
const browserOptions = makeNode("div");
radios.forEach((r) => browserOptions.appendChild(r));
const btnDisconnectLabel = makeNode("span");
const btnDisconnect = makeNode("button");
btnDisconnect.appendChild(makeNode("svg"));
btnDisconnect.appendChild(btnDisconnectLabel);

const elements = {
    hudSegmented,
    hudSegThumb: makeNode("span"),
    browserSegBar,
    browserSegThumb: makeNode("span"),
    telemetryGlass,
    tabBtnVpn: makeNode("button"),
    tabBtnLogs: makeNode("button"),
    viewVpnLobby: makeNode("section"),
    viewLogs: makeNode("section"),
    chkProxyMode: makeNode("input"),
    browserOptions,
    footerBrowserLabel: makeNode("span"),
    statusDot: makeNode("span"),
    statusLabel: makeNode("span"),
    btnAutoConnect: makeNode("button"),
    btnDisconnect,
    btnDisconnectLabel,
    badgeVpnIp: makeNode("span"),
    statusErrorBanner: makeNode("div"),
};

const sandbox = {
    console,
    setTimeout,
    setInterval: () => 0,
    alert: () => {},
    EventSource: function() { return {}; },
    document: {
        addEventListener: () => {},
        getElementById: (id) => elements[id] || null,
        createElement: makeNode,
        querySelector: (sel) => sel.includes("browser") ? radios.find(r => r.checked) || null : null,
        querySelectorAll: (sel) => sel.includes("browser") ? radios : [],
    },
    fetch: async () => ({ ok: true, json: async () => ({}) }),
};
vm.createContext(sandbox);
vm.runInContext(appCode, sandbox);

sandbox.switchMainTab("logs");
const tabAfterLogs = hudSegmented.dataset.active;
sandbox.switchMainTab("vpn");
const tabAfterVpn = hudSegmented.dataset.active;

radios[0].checked = false;
radios[1].checked = true;
sandbox.updateBrowserFooterLabel();
const browserIdxChrome = browserSegBar.dataset.activeIndex;

radios[1].checked = false;
radios[2].checked = true;
sandbox.updateBrowserFooterLabel();
const browserIdxFirefox = browserSegBar.dataset.activeIndex;

sandbox.updateUIState({ state: "CONNECTED", host: "kr1", healthy: true, mode: "proxy", browser: "chrome.exe" });
const telConnected = telemetryGlass.dataset.state;
sandbox.updateUIState({ state: "DISCONNECTED", host: null });
const telDisconnected = telemetryGlass.dataset.state;

console.log(JSON.stringify({
    tabAfterLogs,
    tabAfterVpn,
    browserIdxChrome,
    browserIdxFirefox,
    telConnected,
    telDisconnected,
}));
"""
        proc = subprocess.run([node, "-e", driver, app_js], capture_output=True, text=True, check=True, timeout=10)
        out = json.loads(proc.stdout.strip())
        self.assertEqual(out["tabAfterLogs"], "logs")
        self.assertEqual(out["tabAfterVpn"], "vpn")
        self.assertEqual(out["browserIdxChrome"], "1")
        self.assertEqual(out["browserIdxFirefox"], "2")
        self.assertEqual(out["telConnected"], "connected")
        self.assertEqual(out["telDisconnected"], "idle")

    def test_stream_logs_uses_bounded_queue_and_emits_keepalive_on_timeout(self):
        import asyncio
        from unittest.mock import patch
        from web.backend import api as web_api

        captured_queues = []
        orig_subscribe = web_api.controller.subscribe_logs

        def spy_subscribe(q):
            captured_queues.append(q)
            orig_subscribe(q)

        orig_wait_for = asyncio.wait_for

        async def run_check():
            async def fake_wait_for(coro, timeout):
                self.assertEqual(timeout, 20.0)
                coro.close()
                raise asyncio.TimeoutError()

            with patch.object(web_api.controller, "subscribe_logs", side_effect=spy_subscribe), \
                 patch("web.backend.api.asyncio.wait_for", side_effect=fake_wait_for):
                resp = await web_api.stream_logs()
                gen = resp.body_iterator
                first = await orig_wait_for(gen.__anext__(), timeout=2.0)
                keepalive = await orig_wait_for(gen.__anext__(), timeout=2.0)
                await gen.aclose()
                return first, keepalive

        first, keepalive = asyncio.run(run_check())
        self.assertEqual(len(captured_queues), 1)
        self.assertEqual(captured_queues[0].maxsize, 500)
        self.assertIn("Kết nối luồng log", first)
        self.assertEqual(keepalive, ": keepalive\n\n")
        self.assertNotIn(captured_queues[0], web_api.controller._log_subscribers)

    def test_frontend_log_stream_reconnect_cap_and_status_poll_guard(self):
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("node is not available")

        app_js = self.client.get("/app.js").text
        driver = r"""
const vm = require("vm");
const appCode = process.argv[1];
function makeNode(tag) {
    return {
        tag,
        style: {},
        _text: "",
        children: [],
        scrollTop: 0,
        scrollHeight: 99,
        get childElementCount() { return this.children.length; },
        get firstElementChild() { return this.children[0] || null; },
        get textContent() { return this._text + this.children.map(c => c.textContent).join(""); },
        set textContent(v) { this._text = String(v); this.children = []; },
        appendChild(c) { this.children.push(c); },
        removeChild(c) {
            const idx = this.children.indexOf(c);
            if (idx >= 0) this.children.splice(idx, 1);
        },
    };
}
const consoleOutput = makeNode("div");
const liveLogTicker = makeNode("span");
const elements = { consoleOutput, liveLogTicker };
const sources = [];
const scheduledTimeouts = [];
let nextTimeoutId = 1;
let clearedTimeoutIds = [];
let statusIntervalFn = null;
let statusFetchCalls = 0;
let resolveFirstStatus = null;

function FakeEventSource(url) {
    this.url = url;
    this.closed = false;
    this.close = () => { this.closed = true; };
    sources.push(this);
}

const sandbox = {
    console,
    setTimeout: (fn, ms) => {
        const id = nextTimeoutId++;
        scheduledTimeouts.push({ id, fn, ms, cleared: false });
        return id;
    },
    clearTimeout: (id) => {
        clearedTimeoutIds.push(id);
        const found = scheduledTimeouts.find(t => t.id === id);
        if (found) found.cleared = true;
    },
    setInterval: (fn) => { statusIntervalFn = fn; return 1; },
    alert: () => {},
    EventSource: FakeEventSource,
    document: {
        addEventListener: () => {},
        getElementById: (id) => elements[id] || null,
        createElement: makeNode,
        querySelector: () => null,
        querySelectorAll: () => [],
    },
    fetch: () => {
        statusFetchCalls += 1;
        if (statusFetchCalls === 1) {
            return new Promise((resolve) => {
                resolveFirstStatus = () => resolve({ ok: false });
            });
        }
        return Promise.resolve({ ok: false });
    },
};
vm.createContext(sandbox);
vm.runInContext(appCode, sandbox);

(async () => {
    sandbox.initLogStream();
    sandbox.initLogStream();
    const firstClosedOnManualReconnect = sources[0].closed;

    // Trigger double onerror on active source: must close it and schedule only 1 reconnect timer
    sources[1].onerror();
    const closedOnError = sources[1].closed;
    sources[1].onerror();
    const timersAfterDoubleError = scheduledTimeouts.filter(t => !t.cleared).length;
    const delayMs = scheduledTimeouts[scheduledTimeouts.length - 1].ms;

    // Execute reconnect timer
    const timerFn = scheduledTimeouts[scheduledTimeouts.length - 1].fn;
    timerFn();
    const sourceCountAfterTimer = sources.length;

    // Emit 510 log lines -> capped at 500, oldest removed
    for (let i = 1; i <= 510; i++) {
        sources[2].onmessage({ data: `line-${i}` });
    }
    const lineCount = consoleOutput.childElementCount;
    const firstLine = consoleOutput.firstElementChild.textContent;
    const lastLine = consoleOutput.children[consoleOutput.children.length - 1].textContent;

    // Status poll overlap guard
    sandbox.startStatusPolling();
    const p1 = statusIntervalFn();
    const p2 = statusIntervalFn();
    const callsWhileInFlight = statusFetchCalls;
    resolveFirstStatus();
    await Promise.all([p1, p2]);
    await statusIntervalFn();
    const callsAfterFinish = statusFetchCalls;

    console.log(JSON.stringify({
        firstClosedOnManualReconnect,
        closedOnError,
        timersAfterDoubleError,
        delayMs,
        sourceCountAfterTimer,
        lineCount,
        firstLine,
        lastLine,
        callsWhileInFlight,
        callsAfterFinish,
    }));
})();
"""
        proc = subprocess.run([node, "-e", driver, app_js], capture_output=True, text=True, check=True, timeout=10)
        out = json.loads(proc.stdout.strip())
        self.assertTrue(out["firstClosedOnManualReconnect"])
        self.assertTrue(out["closedOnError"])
        self.assertEqual(out["timersAfterDoubleError"], 1)
        self.assertEqual(out["delayMs"], 3000)
        self.assertEqual(out["sourceCountAfterTimer"], 3)
        self.assertEqual(out["lineCount"], 500)
        self.assertEqual(out["firstLine"], "line-11")
        self.assertEqual(out["lastLine"], "line-510")
        self.assertEqual(out["callsWhileInFlight"], 1)
        self.assertEqual(out["callsAfterFinish"], 2)

if __name__ == "__main__":
    unittest.main()

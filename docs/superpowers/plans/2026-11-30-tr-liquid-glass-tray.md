# Tales Runner Liquid Glass UI, Browser Profile Persistence & System Tray Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Redesign the Auto Korea VPN frontend to match Tales Runner (`giao_dien_TR`) using iOS 26 Clear Liquid Glass with 2 tabs (`Sảnh VPN` and `Nhật ký`), persist the user's selected browser/proxy profile in `config.json`, and minimize the desktop window to the Windows system tray on close (`X`) until explicitly exited from the tray context menu.

**Architecture:** Browser preferences live alongside `blacklist` in `config.json` via thread-safe atomic helpers in `core/vpn/blacklist.py` and REST endpoints in `web/backend/api.py`. Window hide/restore/minimize and Windows `NotifyIcon` tray lifecycle live in a dedicated `core/desktop/tray.py` module using already-installed `pythonnet` (`System.Windows.Forms`) integrated into `main_app.py` and `web/backend/api.py`. The frontend (`web/frontend/`) renders over a bundled Talesland sky illustration (`web/frontend/assets/tr-sky-bg.jpg`) using Clear Liquid Glass surfaces, inline SVG icons, safe `textContent` DOM builders, and 2-tab switching (`Sảnh VPN` / `Nhật ký`).

**Tech Stack:** Python 3.12 (portable `runtime\python.exe`), FastAPI, PyWebView (WinForms backend), `pythonnet` (`clr` / `System.Windows.Forms`), Vanilla HTML/CSS/JS (Chromium WebView2), `unittest`, Node.js (for frontend DOM behavioral tests).

**Spec:** `docs/superpowers/specs/2026-11-30-tr-liquid-glass-tray-design.md`

## Global Constraints

- Windows 10/11 x64 (`runtime\python.exe` / `runtime\pythonw.exe`), Administrator elevation via `AutoKoreaVPN.exe`.
- Do NOT add new external Python packages to `requirements.txt`; use `pythonnet` (`clr` + `System.Windows.Forms` + `System.Drawing`) already present in `runtime/`.
- Top HUD navigation has strictly **2 tabs**: `Sảnh VPN` and `Nhật ký` (do NOT include a `Hạn chế` / Blacklist tab).
- Clicking `X` (close) hides the window to the bottom-right Windows system tray (off the main taskbar); clicking `—` minimizes normally to the taskbar; right-clicking the tray icon → `Thoát hẳn` disconnects VPN cleanly and exits the process.
- Preserve lazy-import order in `main_app.py` (`run_startup_gate` executes before importing `requests`, `webview`, `fastapi`, `core.common`, `core.vpn`, `core.routing`, `web.backend`, `core.desktop`).
- Preserve all existing DOM security invariants in `web/frontend/app.js` and `index.html` (`textContent`, `addEventListener`, no `window.open`, no inline `onclick=`, no `tr.innerHTML`), and preserve test-checked IDs/classes (`AUTO KOREA VPN`, `tr.rhaon.co.kr`, `statusErrorBanner`, `btnCheckUpdate`, `versionTag`, `.app-container`, `.status-dot.reconnecting`, `.status-dot.degraded`, `.error-banner`, `.proto-tag`).
- Do NOT commit untracked local `AUTO_VPN.rar` or include it in `update_manifest.json`.

---

## File Structure

- Modify: `core/vpn/blacklist.py` — Add thread-safe `RLock`, atomic temp+`os.replace` writes, `SUPPORTED_BROWSERS`, `SUPPORTED_MODES`, `DEFAULT_PREFERENCES`, `get_preferences()`, `update_preferences()`.
- Create: `tests/test_preferences.py` — Unit tests for preference defaults, persistence, validation, and preservation of `last_connected` / `blacklist`.
- Modify: `web/backend/api.py` — Add `PreferencesRequest`, `GET/PUT /api/preferences`, sync `POST /api/connect` preferences, `register_window_actions(...)`, `POST /api/window/show|hide|minimize`, and dispose tray in `/api/update/check` swap callback.
- Create: `core/desktop/__init__.py` — Package marker for desktop window/tray helpers.
- Create: `core/desktop/tray.py` — `WindowTrayManager` + `format_tray_status` + `attach_winforms_tray` using `System.Windows.Forms.NotifyIcon` and `ContextMenuStrip`.
- Modify: `main_app.py` — Loopback show-window probe in `check_single_instance()`, wire `WindowTrayManager` and `register_window_actions` inside `main()`.
- Create: `tests/test_tray_manager.py` — Unit tests for `WindowTrayManager`, `format_tray_status`, window closing/restore/exit lifecycle, and `main_app.check_single_instance()`.
- Create: `web/frontend/assets/tr-sky-bg.jpg` — Bundled Talesland sky/cloud/rainbow illustration (copied from generated artifact).
- Modify: `.gitattributes` — Add `*.jpg binary` and `*.png binary`.
- Modify: `web/frontend/index.html` — Clear Liquid Glass × Tales Runner HTML layout with 2 HUD tabs (`Sảnh VPN`, `Nhật ký`), inline SVGs, telemetry meters, browser pills, filter bar, and bottom dock.
- Modify: `web/frontend/style.css` — Full Clear Liquid Glass theme (`backdrop-filter`, specular rims, concentric radii, accessible dark-ink contrast, 2-tab layout).
- Modify: `web/frontend/app.js` — `loadPreferences()`, `savePreferences()`, `switchMainTab()`, `applyServerFilters()`, `updateTelemetryCard()`, `triggerWindowAction()`, live ticker + preserved safe DOM table & HTTP 500 error handling.
- Modify: `tests/test_web_backend_api.py` — API tests for `/api/preferences` & `/api/window/*`, static asset test for `assets/tr-sky-bg.jpg`, and Node VM tests for preferences sync, 2-tab switching, filtering, and HTTP 500 handling.
- Modify: `update_manifest.json` — Refreshed file size + SHA-256 manifest excluding untracked `.rar` archives.

---

### Task 1: Persistent Browser & Mode Preferences (`config.json`)

**Files:**
- Modify: `core/vpn/blacklist.py:1-72`
- Create: `tests/test_preferences.py`

**Interfaces:**
- Consumes: `core.common.CONFIG_FILE`
- Produces:
  - `SUPPORTED_BROWSERS: tuple[str, ...]` = `("msedge.exe", "chrome.exe", "firefox.exe")`
  - `SUPPORTED_MODES: tuple[str, ...]` = `("proxy", "global")`
  - `DEFAULT_PREFERENCES: dict[str, str]` = `{"browser": "msedge.exe", "mode": "proxy"}`
  - `get_preferences() -> dict[str, str]`
  - `update_preferences(browser: Optional[str] = None, mode: Optional[str] = None) -> dict[str, str]`

- [ ] **Step 1: Write the failing tests in `tests/test_preferences.py`**

```python
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.vpn import blacklist


class TestPreferencesPersistence(unittest.TestCase):
    def test_get_preferences_returns_defaults_when_config_missing_or_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with patch.object(blacklist, "CONFIG_FILE", cfg_path):
                prefs = blacklist.get_preferences()
                self.assertEqual(prefs, {"browser": "msedge.exe", "mode": "proxy"})
                self.assertTrue(os.path.isfile(cfg_path))

                with open(cfg_path, "w", encoding="utf-8") as f:
                    json.dump({"last_connected": "kr1", "blacklist": {"bad": {"reason": "x"}}}, f)
                prefs_legacy = blacklist.get_preferences()
                self.assertEqual(prefs_legacy, {"browser": "msedge.exe", "mode": "proxy"})

    def test_update_preferences_persists_across_reloads_without_clobbering_blacklist(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"last_connected": "kr-top", "blacklist": {"dead": {"reason": "timeout"}}}, f)

            with patch.object(blacklist, "CONFIG_FILE", cfg_path):
                saved = blacklist.update_preferences(browser="chrome.exe", mode="global")
                self.assertEqual(saved, {"browser": "chrome.exe", "mode": "global"})
                self.assertEqual(blacklist.get_preferences(), {"browser": "chrome.exe", "mode": "global"})

                cfg = blacklist.load_config()
                self.assertEqual(cfg["last_connected"], "kr-top")
                self.assertIn("dead", cfg["blacklist"])
                self.assertEqual(cfg["preferences"], {"browser": "chrome.exe", "mode": "global"})

    def test_update_preferences_rejects_invalid_browser_or_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with patch.object(blacklist, "CONFIG_FILE", cfg_path):
                with self.assertRaises(ValueError):
                    blacklist.update_preferences(browser="opera.exe")
                with self.assertRaises(ValueError):
                    blacklist.update_preferences(mode="split-weird")

    def test_get_preferences_falls_back_when_stored_values_corrupted(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"last_connected": None, "blacklist": {}, "preferences": {"browser": "bad.exe", "mode": 123}}, f)
            with patch.object(blacklist, "CONFIG_FILE", cfg_path):
                self.assertEqual(blacklist.get_preferences(), {"browser": "msedge.exe", "mode": "proxy"})


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.\runtime\python.exe -m unittest tests.test_preferences -v`
Expected: FAIL/ERROR with `AttributeError: module 'core.vpn.blacklist' has no attribute 'get_preferences'`.

- [ ] **Step 3: Implement thread-safe preferences helpers in `core/vpn/blacklist.py`**

Update `core/vpn/blacklist.py` to:
```python
import copy
import os
import json
import threading
import time
from typing import Optional
from core.common import CONFIG_FILE

SUPPORTED_BROWSERS = ("msedge.exe", "chrome.exe", "firefox.exe")
SUPPORTED_MODES = ("proxy", "global")
DEFAULT_PREFERENCES = {
    "browser": "msedge.exe",
    "mode": "proxy",
}

DEFAULT_CONFIG = {
    "last_connected": None,
    "blacklist": {},
    "preferences": dict(DEFAULT_PREFERENCES),
}

BLACKLIST_TTL_SECONDS = 6 * 3600
_CONFIG_LOCK = threading.RLock()


def _normalize_preferences(raw_prefs) -> dict[str, str]:
    prefs = dict(DEFAULT_PREFERENCES)
    if isinstance(raw_prefs, dict):
        browser = raw_prefs.get("browser")
        mode = raw_prefs.get("mode")
        if browser in SUPPORTED_BROWSERS:
            prefs["browser"] = browser
        if mode in SUPPORTED_MODES:
            prefs["mode"] = mode
    return prefs


def load_config():
    with _CONFIG_LOCK:
        if not os.path.exists(CONFIG_FILE):
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            save_config(cfg)
            return cfg
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if not isinstance(cfg, dict):
                return copy.deepcopy(DEFAULT_CONFIG)

            # Tự động dọn dẹp các máy chủ trong blacklist đã hết hạn TTL (6 giờ)
            now = time.time()
            cleaned_bl = {}
            changed = False
            raw_bl = cfg.get("blacklist", {})
            if not isinstance(raw_bl, dict):
                raw_bl = {}
                changed = True
            for host, info in raw_bl.items():
                if isinstance(info, dict):
                    added_at = info.get("timestamp", 0)
                    if now - added_at < BLACKLIST_TTL_SECONDS:
                        cleaned_bl[host] = info
                    else:
                        changed = True
                else:
                    cleaned_bl[host] = info

            cfg["blacklist"] = cleaned_bl
            cfg["preferences"] = _normalize_preferences(cfg.get("preferences"))

            if changed:
                save_config(cfg)

            return cfg
        except Exception:
            return copy.deepcopy(DEFAULT_CONFIG)


def save_config(config):
    with _CONFIG_LOCK:
        tmp_path = CONFIG_FILE + ".tmp"
        try:
            parent = os.path.dirname(CONFIG_FILE)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(config, f, indent=4, ensure_ascii=False)
            os.replace(tmp_path, CONFIG_FILE)
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass


def add_to_blacklist(host, reason):
    with _CONFIG_LOCK:
        config = load_config()
        date_str = time.strftime("%Y-%m-%d %H:%M:%S")
        config.setdefault("blacklist", {})[host] = {
            "date": date_str,
            "reason": reason,
            "timestamp": time.time()
        }
        save_config(config)


def remove_from_blacklist(host):
    with _CONFIG_LOCK:
        config = load_config()
        if host in config.get("blacklist", {}):
            del config["blacklist"][host]
            save_config(config)


def get_last_connected():
    return load_config().get("last_connected")


def set_last_connected(host):
    with _CONFIG_LOCK:
        config = load_config()
        config["last_connected"] = host
        save_config(config)


def get_preferences() -> dict[str, str]:
    with _CONFIG_LOCK:
        cfg = load_config()
        return _normalize_preferences(cfg.get("preferences"))


def update_preferences(browser: Optional[str] = None, mode: Optional[str] = None) -> dict[str, str]:
    with _CONFIG_LOCK:
        config = load_config()
        prefs = _normalize_preferences(config.get("preferences"))
        if browser is not None:
            if browser not in SUPPORTED_BROWSERS:
                raise ValueError(f"Trình duyệt không được hỗ trợ: {browser}")
            prefs["browser"] = browser
        if mode is not None:
            if mode not in SUPPORTED_MODES:
                raise ValueError(f"Chế độ phân luồng không hợp lệ: {mode}")
            prefs["mode"] = mode
        config["preferences"] = prefs
        save_config(config)
        return dict(prefs)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\runtime\python.exe -m unittest tests.test_preferences tests.test_connection_controller -v`
Expected: PASS (all tests in `test_preferences` and `test_connection_controller`).

- [ ] **Step 5: Commit**

```bash
git add core/vpn/blacklist.py tests/test_preferences.py
git commit -m "feat(config): persist browser and proxy mode preferences in config.json"
```

---

### Task 2: Backend Preferences & Window Control API Endpoints

**Files:**
- Modify: `web/backend/api.py:1-190`
- Modify: `tests/test_web_backend_api.py:1-265`

**Interfaces:**
- Consumes: `core.vpn.blacklist.get_preferences`, `core.vpn.blacklist.update_preferences`, `core.vpn.blacklist.SUPPORTED_BROWSERS`, `core.vpn.blacklist.SUPPORTED_MODES`
- Produces:
  - `GET /api/preferences` -> `{"browser": str, "mode": str}`
  - `PUT /api/preferences` -> `{"browser": str, "mode": str}` (400 on invalid input)
  - `register_window_actions(show_cb=None, hide_cb=None, minimize_cb=None, dispose_tray_cb=None) -> None`
  - `POST /api/window/show`, `POST /api/window/hide`, `POST /api/window/minimize` -> `{"status": "OK"}`

- [ ] **Step 1: Write failing API tests in `tests/test_web_backend_api.py`**

Add these test methods to `TestWebBackendApi`:
```python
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
```

- [ ] **Step 2: Run new API tests to verify they fail**

Run: `.\runtime\python.exe -m unittest tests.test_web_backend_api.TestWebBackendApi.test_preferences_endpoints_get_put_and_validation tests.test_web_backend_api.TestWebBackendApi.test_window_action_endpoints_invoke_registered_callbacks -v`
Expected: FAIL (`404 Not Found` for `/api/preferences`, `AttributeError` for `_window_actions`).

- [ ] **Step 3: Implement preferences & window routes in `web/backend/api.py`**

In `web/backend/api.py`:
1. Update imports from `core.vpn.blacklist`:
```python
from core.vpn.blacklist import (
    SUPPORTED_BROWSERS,
    SUPPORTED_MODES,
    get_preferences,
    load_config,
    remove_from_blacklist,
    update_preferences,
)
```
2. Add window action registry and `PreferencesRequest`:
```python
def _noop():
    return None


_window_actions = {
    "show": _noop,
    "hide": _noop,
    "minimize": _noop,
    "dispose_tray": _noop,
}


def register_window_actions(
    show_cb=None,
    hide_cb=None,
    minimize_cb=None,
    dispose_tray_cb=None,
) -> None:
    """Register native desktop window and tray callbacks for HTTP routes."""
    _window_actions["show"] = show_cb or _noop
    _window_actions["hide"] = hide_cb or _noop
    _window_actions["minimize"] = minimize_cb or _noop
    _window_actions["dispose_tray"] = dispose_tray_cb or _noop


class PreferencesRequest(BaseModel):
    browser: Optional[str] = None
    mode: Optional[str] = None
```
3. Add endpoints:
```python
@router.get("/preferences")
def api_get_preferences():
    return get_preferences()


@router.put("/preferences")
def api_update_preferences(req: PreferencesRequest):
    try:
        return update_preferences(browser=req.browser, mode=req.mode)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/window/show")
def window_show():
    _window_actions["show"]()
    return {"status": "OK"}


@router.post("/window/hide")
def window_hide():
    _window_actions["hide"]()
    return {"status": "OK"}


@router.post("/window/minimize")
def window_minimize():
    _window_actions["minimize"]()
    return {"status": "OK"}
```
4. Inside `connect_server` (lines 62-64), sync valid preferences when connecting:
```python
    mode = req.mode or "proxy"
    browser = req.browser or "msedge.exe"
    if browser in SUPPORTED_BROWSERS or mode in SUPPORTED_MODES:
        try:
            update_preferences(
                browser=browser if browser in SUPPORTED_BROWSERS else None,
                mode=mode if mode in SUPPORTED_MODES else None,
            )
        except Exception:
            pass
```
5. Inside `check_for_updates` (`_delayed_swap`, line 178), dispose tray before swap exit:
```python
                def _before_swap():
                    controller.cancel_or_disconnect(async_mode=False)
                    _window_actions["dispose_tray"]()

                trigger_staged_swap(
                    BASE_DIR,
                    res.staged_update,
                    manifest,
                    on_before_swap=_before_swap,
                )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.\runtime\python.exe -m unittest tests.test_web_backend_api tests.test_connection_controller -v`
Expected: PASS (all existing and new tests pass).

- [ ] **Step 5: Commit**

```bash
git add web/backend/api.py tests/test_web_backend_api.py
git commit -m "feat(api): add preferences and window tray control endpoints"
```

---

### Task 3: Windows System Tray Manager & Close-to-Tray Lifecycle

**Files:**
- Create: `core/desktop/__init__.py`
- Create: `core/desktop/tray.py`
- Modify: `main_app.py:35-137`
- Create: `tests/test_tray_manager.py`
- Modify: `tests/test_connection_controller.py:335-369` (verify `register_window_actions` compatibility)

**Interfaces:**
- Consumes: `icon_app.ico`, `pywebview` `window` (`show()`, `hide()`, `minimize()`, `restore()`, `destroy()`, `events.closing`, `events.shown`), `web.backend.api.register_window_actions`
- Produces:
  - `core.desktop.tray.format_tray_status(status: dict) -> tuple[str, str, bool]`
  - `core.desktop.tray.WindowTrayManager(window, icon_path, status_provider, on_disconnect, on_exit)`
    - `.on_window_closing() -> bool`
    - `.hide_to_tray() -> None`
    - `.restore_from_tray() -> None`
    - `.minimize_to_taskbar() -> None`
    - `.request_exit() -> None`
    - `.attach_winforms_tray() -> bool`
    - `.dispose() -> None`

- [ ] **Step 1: Write failing tests in `tests/test_tray_manager.py`**

```python
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.desktop.tray import WindowTrayManager, format_tray_status


class TestTrayManager(unittest.TestCase):
    def test_format_tray_status_respects_63_char_winforms_tooltip_limit(self):
        menu_txt, tip, can_disc = format_tray_status({"state": "DISCONNECTED", "host": None})
        self.assertIn("Chưa kết nối", menu_txt)
        self.assertLessEqual(len(tip), 63)
        self.assertFalse(can_disc)

        long_host = "vpn-" + ("x" * 80)
        menu_conn, tip_conn, can_disc_conn = format_tray_status({"state": "CONNECTED", "host": long_host})
        self.assertIn("Đã kết nối", menu_conn)
        self.assertLessEqual(len(tip_conn), 63)
        self.assertTrue(can_disc_conn)

    def test_closing_window_hides_to_tray_until_force_exit(self):
        fake_win = MagicMock()
        on_disconnect = MagicMock()
        on_exit = MagicMock()
        mgr = WindowTrayManager(
            window=fake_win,
            icon_path=None,
            status_provider=lambda: {"state": "CONNECTED", "host": "kr1"},
            on_disconnect=on_disconnect,
            on_exit=on_exit,
        )

        # pywebview Event.set() cancels closing ONLY when a closing handler returns False
        closing_result = mgr.on_window_closing()
        self.assertIs(closing_result, False)
        fake_win.hide.assert_called_once()
        on_exit.assert_not_called()

        mgr.restore_from_tray()
        fake_win.restore.assert_called_once()
        fake_win.show.assert_called_once()

        mgr.minimize_to_taskbar()
        fake_win.minimize.assert_called_once()

    def test_request_exit_sets_force_exit_runs_cleanup_and_allows_close(self):
        fake_win = MagicMock()
        on_exit = MagicMock()
        mgr = WindowTrayManager(
            window=fake_win,
            icon_path=None,
            status_provider=lambda: {"state": "DISCONNECTED"},
            on_disconnect=MagicMock(),
            on_exit=on_exit,
        )

        mgr.request_exit()
        self.assertTrue(mgr.force_exit)
        on_exit.assert_called_once()
        fake_win.destroy.assert_called_once()
        self.assertIs(mgr.on_window_closing(), True)

    def test_check_single_instance_attempts_loopback_restore_before_messagebox(self):
        import main_app

        class FakeKernel:
            def CreateMutexW(self, *args):
                return 123
            def GetLastError(self):
                return 183
            def CloseHandle(self, h):
                return 1

        class FakeResp:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        with patch("main_app.ctypes.windll.kernel32", FakeKernel()), \
             patch("main_app.ctypes.windll.user32.MessageBoxW") as mock_msg, \
             patch("main_app.urllib.request.urlopen", return_value=FakeResp()) as mock_open:
            res = main_app.check_single_instance()

        self.assertFalse(res)
        mock_open.assert_called_once()
        mock_msg.assert_not_called()


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.\runtime\python.exe -m unittest tests.test_tray_manager -v`
Expected: FAIL/ERROR with `ModuleNotFoundError: No module named 'core.desktop'`.

- [ ] **Step 3: Create `core/desktop/__init__.py` and `core/desktop/tray.py`**

Create `core/desktop/__init__.py` (empty file).
Create `core/desktop/tray.py`:
```python
import os
import threading
from typing import Any, Callable, Optional


def format_tray_status(status: dict[str, Any]) -> tuple[str, str, bool]:
    """Return (menu_status_text, tray_tooltip_<=63_chars, can_disconnect)."""
    state = (status or {}).get("state") or "DISCONNECTED"
    host = (status or {}).get("host") or ""
    can_disconnect = state in ("CONNECTING", "CONNECTED", "RECONNECTING")

    if state == "CONNECTED":
        menu_text = f"Trạng thái: Đã kết nối ({host or 'VPN'})"
        tip = f"Auto Korea VPN - {host}" if host else "Auto Korea VPN - Đã kết nối"
    elif state == "CONNECTING":
        menu_text = f"Trạng thái: Đang kết nối ({host or '...'})"
        tip = "Auto Korea VPN - Đang kết nối..."
    elif state == "RECONNECTING":
        menu_text = f"Trạng thái: Đang chuyển server ({host or '...'})"
        tip = "Auto Korea VPN - Đang chuyển server..."
    elif state == "DISCONNECTING":
        menu_text = "Trạng thái: Đang ngắt kết nối..."
        tip = "Auto Korea VPN - Đang ngắt kết nối..."
    else:
        menu_text = "Trạng thái: Chưa kết nối"
        tip = "Auto Korea VPN - Chưa kết nối"

    if len(tip) > 63:
        tip = tip[:60] + "..."
    return menu_text, tip, can_disconnect


class WindowTrayManager:
    """Coordinate close-to-tray hiding, restore, and full shutdown via WinForms NotifyIcon."""

    def __init__(
        self,
        window: Any,
        icon_path: Optional[str],
        status_provider: Callable[[], dict[str, Any]],
        on_disconnect: Callable[[], Any],
        on_exit: Callable[[], Any],
    ):
        self._window = window
        self._icon_path = icon_path
        self._status_provider = status_provider
        self._on_disconnect = on_disconnect
        self._on_exit = on_exit
        self.force_exit = False
        self._exit_started = False
        self._lock = threading.Lock()
        self._notify_icon = None
        self._menu = None
        self._status_item = None
        self._disconnect_item = None
        self._icon_handle = None

    def on_window_closing(self) -> bool:
        """Intercept window X close button: return False to cancel close in pywebview unless force_exit."""
        if self.force_exit:
            return True
        self.hide_to_tray()
        return False

    def hide_to_tray(self) -> None:
        if self._window is not None:
            try:
                self._window.hide()
            except Exception:
                pass

    def restore_from_tray(self) -> None:
        if self._window is not None:
            try:
                self._window.restore()
                self._window.show()
            except Exception:
                pass

    def minimize_to_taskbar(self) -> None:
        if self._window is not None:
            try:
                self._window.minimize()
            except Exception:
                pass

    def _invoke_on_ui_thread(self, fn: Callable[[], None]) -> bool:
        """Marshal WinForms control calls onto BrowserForm's STA UI thread when available."""
        try:
            uid = getattr(self._window, "uid", None)
            if uid is not None:
                from webview.platforms import winforms as wv_winforms
                import clr
                from System import Func, Type

                form = wv_winforms.BrowserView.instances.get(uid)
                if form is not None and not form.IsDisposed:
                    if form.InvokeRequired:
                        form.Invoke(Func[Type](fn))
                    else:
                        fn()
                    return True
        except Exception:
            pass
        try:
            fn()
            return True
        except Exception:
            return False

    def _refresh_tray_labels(self) -> None:
        try:
            st = self._status_provider()
        except Exception:
            st = {"state": "DISCONNECTED"}
        menu_text, tip, can_disconnect = format_tray_status(st)
        if self._status_item is not None:
            self._status_item.Text = menu_text
        if self._disconnect_item is not None:
            self._disconnect_item.Enabled = can_disconnect
        if self._notify_icon is not None:
            self._notify_icon.Text = tip

    def request_exit(self) -> None:
        """Perform full shutdown: disconnect VPN, dispose tray icon, and destroy window."""
        with self._lock:
            if self._exit_started:
                return
            self._exit_started = True
            self.force_exit = True

        self.dispose()
        try:
            self._on_exit()
        except Exception:
            pass
        if self._window is not None:
            try:
                self._window.destroy()
            except Exception:
                pass

    def attach_winforms_tray(self) -> bool:
        """Create WinForms NotifyIcon + ContextMenuStrip on the active WinForms UI thread."""
        if self._notify_icon is not None:
            return True

        def _create():
            if self._notify_icon is not None:
                return
            import clr

            clr.AddReference("System.Windows.Forms")
            clr.AddReference("System.Drawing")
            import System.Drawing as Drawing
            import System.Windows.Forms as WinForms

            menu = WinForms.ContextMenuStrip()

            open_item = WinForms.ToolStripMenuItem("Mở Auto Korea VPN")
            open_item.Font = Drawing.Font(open_item.Font, Drawing.FontStyle.Bold)
            open_item.Click += lambda s, e: self.restore_from_tray()

            status_item = WinForms.ToolStripMenuItem("Trạng thái: Chưa kết nối")
            status_item.Enabled = False

            disc_item = WinForms.ToolStripMenuItem("Ngắt kết nối VPN")
            disc_item.Enabled = False
            disc_item.Click += lambda s, e: threading.Thread(
                target=self._on_disconnect, daemon=True
            ).start()

            exit_item = WinForms.ToolStripMenuItem("Thoát hẳn")
            exit_item.Click += lambda s, e: threading.Thread(
                target=self.request_exit, daemon=True
            ).start()

            menu.Items.Add(open_item)
            menu.Items.Add(status_item)
            menu.Items.Add(disc_item)
            menu.Items.Add(WinForms.ToolStripSeparator())
            menu.Items.Add(exit_item)
            menu.Opening += lambda s, e: self._refresh_tray_labels()

            if self._icon_path and os.path.isfile(self._icon_path):
                icon_obj = Drawing.Icon(self._icon_path)
            else:
                icon_obj = Drawing.SystemIcons.Application

            tray = WinForms.NotifyIcon()
            tray.Icon = icon_obj
            tray.Text = "Auto Korea VPN"
            tray.ContextMenuStrip = menu
            tray.Visible = True

            def _on_mouse_click(sender, args):
                if args.Button == WinForms.MouseButtons.Left:
                    self.restore_from_tray()

            tray.MouseClick += _on_mouse_click
            tray.DoubleClick += lambda s, e: self.restore_from_tray()

            self._notify_icon = tray
            self._menu = menu
            self._status_item = status_item
            self._disconnect_item = disc_item
            self._icon_handle = icon_obj
            self._refresh_tray_labels()

        return self._invoke_on_ui_thread(_create) and self._notify_icon is not None

    def dispose(self) -> None:
        def _cleanup():
            tray = self._notify_icon
            self._notify_icon = None
            if tray is not None:
                try:
                    tray.Visible = False
                    tray.Dispose()
                except Exception:
                    pass
            menu = self._menu
            self._menu = None
            if menu is not None:
                try:
                    menu.Dispose()
                except Exception:
                    pass
            icon_obj = self._icon_handle
            self._icon_handle = None
            if icon_obj is not None:
                try:
                    icon_obj.Dispose()
                except Exception:
                    pass

        self._invoke_on_ui_thread(_cleanup)
```

- [ ] **Step 4: Wire `WindowTrayManager` and loopback restore into `main_app.py`**

Update `main_app.py`:
1. Add stdlib imports `import urllib.error` and `import urllib.request` at top (both are stdlib and NOT in `test_splash_classes_and_main_app_import_order`'s forbidden list).
2. Update `check_single_instance()`:
```python
def check_single_instance():
    mutex_name = "AutoKoreaVPN_Standalone_v3_Mutex"
    kernel32 = ctypes.windll.kernel32
    mutex = kernel32.CreateMutexW(None, False, mutex_name)
    last_error = kernel32.GetLastError()
    ERROR_ALREADY_EXISTS = 183
    if last_error == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(mutex)
        try:
            req = urllib.request.Request(f"{SERVER_URL}/api/window/show", data=b"", method="POST")
            with urllib.request.urlopen(req, timeout=0.8) as resp:
                if getattr(resp, "status", 200) == 200:
                    return False
        except Exception:
            pass
        ctypes.windll.user32.MessageBoxW(0, "Ứng dụng Auto Korea VPN hiện đang chạy.", "Thông báo", 64)
        return False
    return True
```
3. Inside `main()`, after `window = webview.create_window(...)`:
```python
    from core.desktop.tray import WindowTrayManager
    from web.backend.api import register_window_actions

    tray_holder = {"mgr": None}

    def _shutdown_from_tray():
        try:
            controller.stop_watchdog()
        finally:
            try:
                controller.cancel_or_disconnect(async_mode=False)
            except Exception:
                pass
            emergency_cleanup()
            server.should_exit = True

    tray_mgr = WindowTrayManager(
        window=window,
        icon_path=os.path.join(base_dir, "icon_app.ico"),
        status_provider=controller.get_status,
        on_disconnect=lambda: controller.cancel_or_disconnect(async_mode=True),
        on_exit=_shutdown_from_tray,
    )
    tray_holder["mgr"] = tray_mgr
    register_window_actions(
        show_cb=tray_mgr.restore_from_tray,
        hide_cb=tray_mgr.hide_to_tray,
        minimize_cb=tray_mgr.minimize_to_taskbar,
        dispose_tray_cb=tray_mgr.dispose,
    )
    window.events.closing += tray_mgr.on_window_closing
    window.events.shown += lambda: tray_mgr.attach_winforms_tray()

    try:
        webview.start(storage_path=storage_dir)
    finally:
        try:
            if tray_holder["mgr"] is not None:
                tray_holder["mgr"].dispose()
            controller.stop_watchdog()
        finally:
            emergency_cleanup()
            server.should_exit = True
            os._exit(0)
```
4. Also note: update `run_startup_gate` in `main_app.py` (`on_before_swap`) or keep `emergency_cleanup` (since `WinFormsSplash` runs before tray is created, `on_before_swap=emergency_cleanup` stays clean).

- [ ] **Step 5: Run tests to verify they pass**

Run: `.\runtime\python.exe -m unittest tests.test_tray_manager tests.test_connection_controller tests.test_updater_runner -v`
Expected: PASS (all tests including `test_main_app_initializes_tap_and_watchdog_lifecycle` and `test_splash_classes_and_main_app_import_order` pass!).

- [ ] **Step 6: Commit**

```bash
git add core/desktop/__init__.py core/desktop/tray.py main_app.py tests/test_tray_manager.py
git commit -m "feat(tray): minimize to Windows system tray on close and exit via tray menu"
```

---

### Task 4: Talesland Sky Backdrop Asset, Binary Attributes & Clear Liquid Glass HTML/CSS

**Files:**
- Create: `web/frontend/assets/tr-sky-bg.jpg` (copied from `C:\Users\htpho\.gemini\antigravity-cli\brain\8830895d-30a2-4da9-9462-ea1aedf0607b\tr_sky_bg_1796049096088.jpg`)
- Modify: `.gitattributes:1-7`
- Modify: `web/frontend/index.html:1-128`
- Modify: `web/frontend/style.css:1-588`
- Modify: `tests/test_web_backend_api.py`

**Interfaces:**
- Consumes: `web/frontend/assets/tr-sky-bg.jpg`
- Produces:
  - HTML elements expected by `app.js` and `tests/test_web_backend_api.py`:
    - `#statusDot`, `#statusLabel`, `#badgeVpnIp`, `#statusErrorBanner`
    - `#btnAutoConnect`, `#btnDisconnect`, `#chkProxyMode`, `#browserOptions`, `input[name="browser"]` (`msedge.exe`, `chrome.exe`, `firefox.exe`)
    - `#btnCheckUpdate`, `#versionTag`
    - Top HUD tabs: `#tabBtnVpn`, `#tabBtnLogs` (`Sảnh VPN`, `Nhật ký`), views: `#viewVpnLobby`, `#viewLogs`
    - HUD action buttons: `#btnHudRefresh`, `#btnHudMinimize`, `#btnHudCloseTray`
    - Server toolbar & table: `#serverSearchInput`, `#filterAll`, `#filterTcp`, `#filterFast`, `#btnReloadServers`, `#serverTableBody`
    - Telemetry meters: `#telemetryHost`, `#telemetrySpeedVal`, `#telemetrySpeedBar`, `#telemetryRttVal`, `#telemetryRttBar`
    - Ticker & Full logs: `#liveLogTicker`, `#btnOpenLogsTab`, `#consoleOutput`, `#btnClearLogs`
    - Footer saved browser label: `#footerBrowserLabel`
  - CSS selectors required by `tests/test_web_backend_api.py`:
    - `.app-container`, `.status-dot.reconnecting`, `.status-dot.degraded`, `.error-banner`, `.proto-tag`

- [ ] **Step 1: Write failing static asset & structure tests in `tests/test_web_backend_api.py`**

Add test method to `TestWebBackendApi`:
```python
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

        css_resp = self.client.get("/style.css")
        self.assertEqual(css_resp.status_code, 200)
        self.assertIn("tr-sky-bg.jpg", css_resp.text)
        self.assertIn("backdrop-filter", css_resp.text)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.\runtime\python.exe -m unittest tests.test_web_backend_api.TestWebBackendApi.test_frontend_liquid_glass_tr_structure_and_assets -v`
Expected: FAIL (`404 != 200` on `/assets/tr-sky-bg.jpg`).

- [ ] **Step 3: Copy sky artwork asset and update `.gitattributes`**

Run PowerShell copy:
```powershell
New-Item -ItemType Directory -Force -Path "C:\WORKSPACE\AUTO_VPN\web\frontend\assets" | Out-Null
Copy-Item "C:\Users\htpho\.gemini\antigravity-cli\brain\8830895d-30a2-4da9-9462-ea1aedf0607b\tr_sky_bg_1796049096088.jpg" "C:\WORKSPACE\AUTO_VPN\web\frontend\assets\tr-sky-bg.jpg" -Force
```
Update `.gitattributes`:
```gitattributes
* text=auto eol=lf
*.bat -text
*.exe binary
*.dll binary
*.ico binary
*.pkg binary
*.zip binary
*.jpg binary
*.png binary
```

- [ ] **Step 4: Rewrite `web/frontend/index.html`**

Create clean semantic HTML without inline `onclick=`/`onchange=` (note: `btnAutoConnect`, `btnDisconnect`, portals, `chkProxyMode`, `btnReloadServers`, `btnClearLogs` will all be bound via `addEventListener` in `app.js`):
```html
<!DOCTYPE html>
<html lang="vi">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Auto Korea VPN Manager - Tales Runner Edition</title>
    <link rel="stylesheet" href="style.css">
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="https://fonts.googleapis.com/css2?family=Be+Vietnam+Pro:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;600&display=swap" rel="stylesheet">
</head>
<body>
    <div class="app-container">
        <!-- TOP FLOATING HUD BAR -->
        <header class="app-header lg-glass">
            <div class="hud-brand">
                <div class="status-indicator">
                    <span class="status-dot" id="statusDot"></span>
                    <span class="status-label" id="statusLabel">CHƯA KẾT NỐI</span>
                </div>
                <div class="brand-title-wrap">
                    <h1>AUTO KOREA VPN</h1>
                </div>
            </div>

            <nav class="hud-segmented" aria-label="Chuyển màn hình">
                <button type="button" class="seg-item active" id="tabBtnVpn">Sảnh VPN</button>
                <button type="button" class="seg-item" id="tabBtnLogs">Nhật ký</button>
            </nav>

            <div class="hud-actions">
                <button type="button" class="glass-icon-btn" id="btnHudRefresh" title="Làm mới danh sách máy chủ">
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/></svg>
                </button>
                <button type="button" class="glass-icon-btn" id="btnHudMinimize" title="Thu nhỏ xuống Taskbar">
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M5 12h14"/></svg>
                </button>
                <button type="button" class="glass-icon-btn close-tray" id="btnHudCloseTray" title="Thu nhỏ xuống góc phải dưới (Khay hệ thống)">
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><path d="M18 6L6 18M6 6l12 12"/></svg>
                </button>
            </div>
        </header>

        <!-- MAIN STAGE WINDOW -->
        <main class="tr-window-shell">
            <div class="tr-floating-header">
                <div class="tr-crest-group">
                    <div class="liquid-medallion" aria-hidden="true">
                        <svg width="22" height="22" viewBox="0 0 24 24" fill="#fffdf5" stroke="#9a3412" stroke-width="1.5"><polygon points="12 2 14.9 9.1 22 12 14.9 14.9 12 22 9.1 14.9 2 12 9.1 9.1 12 2"/></svg>
                    </div>
                    <div class="region-glass-pill lg-glass">Máy chủ Hàn Quốc (KR)</div>
                </div>
                <div class="version-bar lg-glass">
                    <span class="version-tag" id="versionTag">v3.1.0</span>
                    <button class="btn-update-mini" id="btnCheckUpdate" type="button">Kiểm tra cập nhật</button>
                </div>
            </div>

            <!-- VIEW 1: SẢNH VPN -->
            <section class="app-body lg-glass" id="viewVpnLobby">
                <!-- LEFT PANEL: CONTROLS & PROFILE -->
                <aside class="left-panel lg-glass">
                    <div class="pane-heading">
                        <h2>Điều khiển kết nối</h2>
                        <span class="badge" id="badgeVpnIp">VPN: Chưa kết nối</span>
                    </div>

                    <div id="statusErrorBanner" class="error-banner" hidden></div>

                    <div class="telemetry-glass">
                        <div class="telemetry-top">
                            <span class="telemetry-host" id="telemetryHost">Chưa chọn máy chủ</span>
                            <span class="telemetry-badge" id="telemetryStateChip">Sẵn sàng</span>
                        </div>
                        <div class="meter-row">
                            <span>Tốc độ</span>
                            <div class="meter-track"><div class="meter-fill-sky" id="telemetrySpeedBar" style="width:0%"></div></div>
                            <strong class="meter-val" id="telemetrySpeedVal">--</strong>
                        </div>
                        <div class="meter-row">
                            <span>Độ trễ</span>
                            <div class="meter-track"><div class="meter-fill-mint" id="telemetryRttBar" style="width:0%"></div></div>
                            <strong class="meter-val" id="telemetryRttVal">--</strong>
                        </div>
                    </div>

                    <div class="action-buttons">
                        <button type="button" class="btn btn-primary" id="btnAutoConnect">
                            <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>
                            Tự động kết nối tối ưu
                        </button>
                        <button type="button" class="btn btn-danger" id="btnDisconnect" disabled>
                            <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>
                            Ngắt kết nối an toàn
                        </button>
                    </div>

                    <div class="routing-settings">
                        <label class="switch-container">
                            <input type="checkbox" id="chkProxyMode" checked>
                            <span class="switch-slider"></span>
                            <span class="switch-text">Kích hoạt Phân luồng (Proxifier Hook)</span>
                        </label>
                        <div class="browser-selector" id="browserOptions">
                            <span class="sub-label">Trình duyệt tách luồng (tự lưu profile)</span>
                            <div class="browser-seg-bar">
                                <label class="radio-label"><input type="radio" name="browser" value="msedge.exe" checked><span>Edge</span></label>
                                <label class="radio-label"><input type="radio" name="browser" value="chrome.exe"><span>Chrome</span></label>
                                <label class="radio-label"><input type="radio" name="browser" value="firefox.exe"><span>Firefox</span></label>
                            </div>
                        </div>
                    </div>

                    <div class="game-portals">
                        <h3 class="sub-title">Cổng Game Tales Runner</h3>
                        <div class="portal-grid">
                            <button type="button" class="btn btn-portal" id="btnPortalRhaon" data-url="https://tr.rhaon.co.kr/">
                                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1"><circle cx="12" cy="12" r="10"/><path d="M2 12h20"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>
                                Trang chủ Rhaon
                            </button>
                            <button type="button" class="btn btn-portal secondary" id="btnPortalHangame" data-url="https://tr.hangame.com/">
                                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1"><rect x="2" y="6" width="20" height="12" rx="4"/><path d="M6 12h4M8 10v4M15 11h.01M18 13h.01"/></svg>
                                Trang chủ Hangame
                            </button>
                        </div>
                    </div>
                </aside>

                <!-- RIGHT PANEL: SERVER LOBBY -->
                <section class="right-panel lg-glass">
                    <div class="server-header">
                        <div class="filter-pills" id="serverFilterGroup">
                            <button type="button" class="filter-pill active" id="filterAll" data-filter="all">Tất cả</button>
                            <button type="button" class="filter-pill" id="filterTcp" data-filter="tcp">TCP ưu tiên</button>
                            <button type="button" class="filter-pill" id="filterFast" data-filter="fast">Ping &lt; 80ms</button>
                        </div>
                        <div class="server-tools">
                            <input type="search" id="serverSearchInput" class="search-glass" placeholder="Tìm máy chủ hoặc IP...">
                            <button type="button" class="btn btn-sm" id="btnReloadServers">
                                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/></svg>
                                Làm mới
                            </button>
                        </div>
                    </div>

                    <div class="table-container">
                        <table class="server-table">
                            <thead>
                                <tr>
                                    <th>Điểm</th>
                                    <th>Máy Chủ</th>
                                    <th>Tốc Độ</th>
                                    <th>Ping</th>
                                    <th>Phiên</th>
                                    <th>Hành Động</th>
                                </tr>
                            </thead>
                            <tbody id="serverTableBody">
                                <tr>
                                    <td colspan="6" class="loading-cell">Đang tải danh sách máy chủ khả dụng...</td>
                                </tr>
                            </tbody>
                        </table>
                    </div>

                    <div class="ticker-glass">
                        <span class="ticker-text" id="liveLogTicker">Đang kết nối luồng nhật ký hệ thống...</span>
                        <button type="button" class="btn-ticker-link" id="btnOpenLogsTab">Xem Nhật ký →</button>
                    </div>
                </section>
            </section>

            <!-- VIEW 2: NHẬT KÝ -->
            <section class="logs-view lg-glass" id="viewLogs" hidden>
                <div class="terminal-header">
                    <span class="terminal-title">Nhật ký hoạt động hệ thống (Thời gian thực)</span>
                    <button type="button" class="btn-clear" id="btnClearLogs">Xóa log</button>
                </div>
                <div class="terminal-console" id="consoleOutput"></div>
            </section>
        </main>

        <!-- BOTTOM FLOATING DOCK -->
        <footer class="bottom-dock lg-glass">
            <span><strong>AUTO KOREA VPN</strong> · Profile trình duyệt: <strong id="footerBrowserLabel">Edge</strong></span>
            <span>Bấm <strong>✕</strong> thu nhỏ xuống góc phải dưới · Chuột phải icon khay để thoát hẳn</span>
        </footer>
    </div>

    <script src="app.js"></script>
</body>
</html>
```

- [ ] **Step 5: Write `web/frontend/style.css` implementing Clear Liquid Glass × Tales Runner**

Write `web/frontend/style.css` with:
- `:root` palette tokens for Talesland Sky + Clear Liquid Glass (`--ink-primary: #0f172a`, `--ink-secondary: #475569`, `--accent-amber`, `--accent-emerald`, `--accent-sky`, `--accent-violet`, `--accent-ruby`)
- `body` using `background: url('assets/tr-sky-bg.jpg') center / cover no-repeat fixed`
- `.app-container` (`height: 100vh; padding: 12px 18px; display: flex; flex-direction: column; gap: 10px;`)
- `.lg-glass` material (`backdrop-filter: blur(24px) saturate(190%)`, `-webkit-backdrop-filter: blur(24px) saturate(190%)`, specular inset rim shadows + pseudo-element gradient border)
- `.app-header`, `.hud-segmented`, `.seg-item.active`, `.glass-icon-btn`, `.glass-icon-btn.close-tray`
- `.tr-window-shell`, `.tr-floating-header`, `.liquid-medallion`, `.region-glass-pill`, `.version-bar`, `.btn-update-mini`
- `.app-body` (`display: grid; grid-template-columns: 336px 1fr; gap: 12px; flex: 1; min-height: 0; border-radius: 26px; padding: 14px;`)
- `.left-panel`, `.telemetry-glass`, `.meter-track`, `.meter-fill-sky`, `.meter-fill-mint`, `.btn-primary`, `.btn-danger`, `.routing-settings`, `.switch-slider`, `.browser-seg-bar`, `.radio-label input:checked + span`, `.portal-grid`, `.btn-portal`
- `.right-panel`, `.filter-pills`, `.filter-pill.active`, `.search-glass`, `.table-container`, `.server-table`, `.score-badge`, `.speed-text`, `.proto-tag`, `.btn-connect-row`, `.ticker-glass`, `.btn-ticker-link`
- `.logs-view`, `.terminal-header`, `.terminal-console` (light frosted surface `#f8fbff` with dark crisp monospace text `#1e293b` and custom themed scrollbar!)
- `.status-dot`, `.status-dot.connected`, `.status-dot.connecting`, `.status-dot.reconnecting`, `.status-dot.degraded`, `.error-banner`, `.bottom-dock`, `[hidden] { display: none !important; }`.

```css
:root {
    --ink-primary: #0f172a;
    --ink-secondary: #475569;
    --ink-muted: #64748b;
    --accent-sky: #0284c7;
    --accent-cobalt: #2563eb;
    --accent-emerald: #10b981;
    --accent-amber: #f97316;
    --accent-red: #ef4444;
    --accent-violet: #7c3aed;
    --font-ui: 'Be Vietnam Pro', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
    --font-mono: 'JetBrains Mono', Consolas, monospace;
}

* {
    box-sizing: border-box;
    margin: 0;
    padding: 0;
}

[hidden] {
    display: none !important;
}

body {
    background: #1b78d6 url('assets/tr-sky-bg.jpg') center / cover no-repeat fixed;
    color: var(--ink-primary);
    font-family: var(--font-ui);
    min-height: 100vh;
    overflow: hidden;
    user-select: none;
}

body::before {
    content: "";
    position: fixed;
    inset: 0;
    background:
        radial-gradient(circle at 50% 18%, rgba(255, 255, 255, 0.16), transparent 55%),
        linear-gradient(180deg, rgba(14, 116, 214, 0.08) 0%, rgba(255, 255, 255, 0.04) 100%);
    pointer-events: none;
    z-index: 0;
}

.app-container {
    position: relative;
    z-index: 1;
    display: flex;
    flex-direction: column;
    height: 100vh;
    padding: 12px 18px 14px;
    gap: 10px;
}

.lg-glass {
    position: relative;
    backdrop-filter: blur(24px) saturate(190%);
    -webkit-backdrop-filter: blur(24px) saturate(190%);
    box-shadow:
        inset 0 1.5px 1px rgba(255, 255, 255, 0.88),
        inset 0 -1px 1px rgba(255, 255, 255, 0.28),
        0 18px 40px rgba(15, 45, 95, 0.16);
}

.lg-glass::after {
    content: "";
    position: absolute;
    inset: 0;
    border-radius: inherit;
    padding: 1px;
    background: linear-gradient(145deg, rgba(255, 255, 255, 0.92) 0%, rgba(255, 255, 255, 0.35) 45%, rgba(147, 197, 253, 0.45) 100%);
    -webkit-mask: linear-gradient(#fff 0 0) content-box, linear-gradient(#fff 0 0);
    -webkit-mask-composite: xor;
    mask-composite: exclude;
    pointer-events: none;
}

/* TOP FLOATING HUD */
.app-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 6px 10px 6px 14px;
    border-radius: 999px;
    background: linear-gradient(180deg, rgba(255, 255, 255, 0.48) 0%, rgba(232, 244, 255, 0.34) 100%);
    flex-shrink: 0;
}

.hud-brand {
    display: flex;
    align-items: center;
    gap: 10px;
}

.status-indicator {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    padding: 5px 12px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.68);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.95), 0 2px 8px rgba(15, 23, 42, 0.08);
}

.status-dot {
    width: 9px;
    height: 9px;
    border-radius: 50%;
    background-color: var(--accent-red);
    box-shadow: 0 0 0 3px rgba(239, 68, 68, 0.2);
    transition: all 0.25s ease;
}

.status-dot.connected {
    background-color: var(--accent-emerald);
    box-shadow: 0 0 0 3px rgba(16, 185, 129, 0.22);
    animation: pulse 2s infinite;
}

.status-dot.connecting,
.status-dot.reconnecting,
.status-dot.degraded {
    background-color: var(--accent-amber);
    box-shadow: 0 0 0 3px rgba(249, 115, 22, 0.22);
    animation: pulse 1s infinite;
}

@keyframes pulse {
    0% { transform: scale(0.95); opacity: 0.85; }
    50% { transform: scale(1.12); opacity: 1; }
    100% { transform: scale(0.95); opacity: 0.85; }
}

.status-label {
    font-size: 11.5px;
    font-weight: 700;
    color: #0c2d5c;
}

.brand-title-wrap h1 {
    font-size: 13.5px;
    font-weight: 800;
    color: #0c2d5c;
    letter-spacing: -0.01em;
}

.hud-segmented {
    display: flex;
    align-items: center;
    gap: 4px;
    padding: 3px;
    border-radius: 999px;
    background: rgba(15, 45, 95, 0.14);
    box-shadow: inset 0 1px 2px rgba(15, 45, 95, 0.14);
}

.seg-item {
    border: none;
    background: transparent;
    font-family: var(--font-ui);
    padding: 5px 20px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 700;
    color: #0f3366;
    cursor: pointer;
    transition: all 0.18s ease;
}

.seg-item.active {
    background: linear-gradient(180deg, rgba(255, 255, 255, 0.96) 0%, rgba(240, 248, 255, 0.88) 100%);
    color: #0369a1;
    box-shadow: 0 2px 10px rgba(14, 116, 214, 0.18), inset 0 1px 0 #ffffff;
}

.hud-actions {
    display: flex;
    align-items: center;
    gap: 6px;
}

.glass-icon-btn {
    border: none;
    width: 30px;
    height: 30px;
    border-radius: 50%;
    background: rgba(255, 255, 255, 0.62);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.95), 0 2px 6px rgba(15, 45, 95, 0.1);
    display: grid;
    place-items: center;
    color: #0c356a;
    cursor: pointer;
    transition: transform 0.16s ease, background 0.16s ease;
}

.glass-icon-btn:hover {
    transform: scale(1.06);
    background: rgba(255, 255, 255, 0.86);
}

.glass-icon-btn.close-tray {
    background: linear-gradient(180deg, rgba(254, 107, 107, 0.95), rgba(220, 38, 38, 0.92));
    color: #ffffff;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.65), 0 3px 10px rgba(220, 38, 38, 0.28);
}

/* FLOATING WINDOW HEADER & SHELL */
.tr-window-shell {
    flex: 1;
    min-height: 0;
    display: flex;
    flex-direction: column;
    gap: 8px;
}

.tr-floating-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 8px 0 4px;
    flex-shrink: 0;
}

.tr-crest-group {
    display: flex;
    align-items: center;
    gap: 10px;
}

.liquid-medallion {
    width: 40px;
    height: 40px;
    border-radius: 50%;
    background: linear-gradient(145deg, rgba(255, 244, 194, 0.94), rgba(245, 179, 36, 0.85));
    box-shadow: inset 0 2px 2px rgba(255, 255, 255, 0.95), 0 6px 16px rgba(180, 100, 5, 0.25);
    display: grid;
    place-items: center;
    border: 1.5px solid rgba(255, 255, 255, 0.92);
}

.region-glass-pill {
    padding: 6px 16px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.72);
    font-size: 12.5px;
    font-weight: 800;
    color: #0369a1;
}

.version-bar {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 5px 10px 5px 14px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.56);
}

.version-tag {
    font-size: 11.5px;
    font-weight: 700;
    color: #0c356a;
}

.btn-update-mini {
    background: linear-gradient(135deg, rgba(56, 189, 248, 0.2), rgba(37, 99, 235, 0.16));
    border: 1px solid rgba(2, 132, 199, 0.28);
    color: #0369a1;
    font-family: var(--font-ui);
    font-size: 11px;
    font-weight: 700;
    padding: 4px 11px;
    border-radius: 999px;
    cursor: pointer;
    transition: all 0.16s ease;
}

.btn-update-mini:hover:not(:disabled) {
    background: rgba(255, 255, 255, 0.9);
}

.btn-update-mini:disabled {
    opacity: 0.55;
    cursor: not-allowed;
}

/* MAIN LIQUID GLASS BODY */
.app-body {
    flex: 1;
    min-height: 0;
    border-radius: 26px;
    padding: 14px;
    background: linear-gradient(145deg, rgba(255, 255, 255, 0.52) 0%, rgba(235, 246, 255, 0.38) 100%);
    display: grid;
    grid-template-columns: 340px 1fr;
    gap: 14px;
}

.left-panel {
    border-radius: 20px;
    padding: 14px;
    background: linear-gradient(160deg, rgba(255, 255, 255, 0.74) 0%, rgba(239, 247, 255, 0.58) 100%);
    display: flex;
    flex-direction: column;
    gap: 11px;
    min-height: 0;
    overflow-y: auto;
}

.right-panel {
    border-radius: 20px;
    padding: 14px;
    background: linear-gradient(160deg, rgba(255, 255, 255, 0.86) 0%, rgba(244, 249, 255, 0.74) 100%);
    display: flex;
    flex-direction: column;
    gap: 10px;
    min-height: 0;
}

.pane-heading {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
}

.pane-heading h2 {
    font-size: 13.5px;
    font-weight: 800;
    color: #0c2d5c;
}

.badge {
    padding: 4px 10px;
    font-size: 11px;
    border-radius: 999px;
    background: rgba(2, 132, 199, 0.1);
    color: #0369a1;
    font-family: var(--font-mono);
    font-weight: 600;
}

.error-banner {
    background: rgba(239, 68, 68, 0.14);
    border: 1px solid rgba(239, 68, 68, 0.35);
    color: #b91c1c;
    border-radius: 12px;
    padding: 8px 11px;
    font-size: 12px;
    font-weight: 600;
}

/* TELEMETRY CARD */
.telemetry-glass {
    border-radius: 16px;
    padding: 11px 12px;
    background: rgba(255, 255, 255, 0.68);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.92), 0 4px 14px rgba(15, 45, 95, 0.05);
}

.telemetry-top {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 8px;
    gap: 8px;
}

.telemetry-host {
    font-size: 13.5px;
    font-weight: 800;
    color: var(--ink-primary);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

.telemetry-badge {
    font-size: 11px;
    font-weight: 700;
    padding: 3px 9px;
    border-radius: 999px;
    background: rgba(16, 185, 129, 0.14);
    color: #047857;
    flex-shrink: 0;
}

.meter-row {
    display: grid;
    grid-template-columns: 52px 1fr 56px;
    align-items: center;
    gap: 8px;
    font-size: 11.5px;
    color: var(--ink-secondary);
    margin-top: 6px;
}

.meter-track {
    height: 7px;
    border-radius: 999px;
    background: rgba(15, 45, 95, 0.1);
    overflow: hidden;
}

.meter-fill-sky {
    height: 100%;
    border-radius: 999px;
    background: linear-gradient(90deg, #38bdf8, #2563eb);
    transition: width 0.25s ease;
}

.meter-fill-mint {
    height: 100%;
    border-radius: 999px;
    background: linear-gradient(90deg, #84cc16, #10b981);
    transition: width 0.25s ease;
}

.meter-val {
    text-align: right;
    font-family: var(--font-mono);
    font-size: 11px;
    color: var(--ink-primary);
}

/* ACTION BUTTONS */
.action-buttons {
    display: flex;
    flex-direction: column;
    gap: 8px;
}

.btn {
    border: none;
    border-radius: 14px;
    font-family: var(--font-ui);
    font-size: 13px;
    font-weight: 700;
    cursor: pointer;
    transition: transform 0.15s ease, box-shadow 0.15s ease, opacity 0.15s ease;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 8px;
}

.btn:active:not(:disabled) {
    transform: scale(0.985);
}

.btn:disabled {
    opacity: 0.48;
    cursor: not-allowed;
}

.btn-primary {
    background: linear-gradient(135deg, rgba(255, 168, 38, 0.98) 0%, rgba(249, 115, 22, 0.95) 100%);
    color: #ffffff;
    padding: 12px 14px;
    font-size: 13.5px;
    font-weight: 800;
    box-shadow: inset 0 1.5px 1px rgba(255, 255, 255, 0.72), 0 10px 22px rgba(249, 115, 22, 0.26);
}

.btn-primary:hover:not(:disabled) {
    transform: translateY(-1px);
    box-shadow: inset 0 1.5px 1px rgba(255, 255, 255, 0.8), 0 12px 26px rgba(249, 115, 22, 0.34);
}

.btn-danger {
    background: rgba(239, 68, 68, 0.14);
    border: 1px solid rgba(239, 68, 68, 0.26);
    color: #b91c1c;
    padding: 9px 12px;
    font-size: 12.5px;
}

.btn-danger:hover:not(:disabled) {
    background: rgba(239, 68, 68, 0.22);
}

/* BROWSER PROFILE & ROUTING */
.routing-settings {
    background: rgba(255, 255, 255, 0.6);
    border-radius: 16px;
    padding: 11px 12px;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.9);
}

.switch-container {
    display: flex;
    align-items: center;
    gap: 10px;
    cursor: pointer;
    margin-bottom: 9px;
}

.switch-container input {
    display: none;
}

.switch-slider {
    width: 38px;
    height: 22px;
    background: rgba(100, 116, 139, 0.35);
    border-radius: 999px;
    position: relative;
    transition: 0.2s ease;
    flex-shrink: 0;
}

.switch-slider::before {
    content: "";
    position: absolute;
    width: 18px;
    height: 18px;
    border-radius: 50%;
    background: #ffffff;
    box-shadow: 0 2px 4px rgba(0, 0, 0, 0.18);
    top: 2px;
    left: 2px;
    transition: 0.2s ease;
}

.switch-container input:checked + .switch-slider {
    background: #34c759;
}

.switch-container input:checked + .switch-slider::before {
    transform: translateX(16px);
}

.switch-text {
    font-size: 12px;
    font-weight: 700;
    color: var(--ink-primary);
}

.browser-selector {
    display: flex;
    flex-direction: column;
    gap: 6px;
}

.sub-label {
    font-size: 11px;
    color: var(--ink-secondary);
}

.browser-seg-bar {
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 4px;
    padding: 3px;
    border-radius: 12px;
    background: rgba(15, 45, 95, 0.08);
}

.radio-label {
    cursor: pointer;
}

.radio-label input {
    display: none;
}

.radio-label span {
    display: block;
    text-align: center;
    padding: 6px 4px;
    border-radius: 9px;
    font-size: 12px;
    font-weight: 700;
    color: var(--ink-secondary);
    transition: all 0.16s ease;
}

.radio-label input:checked + span {
    background: #ffffff;
    color: var(--accent-sky);
    box-shadow: 0 2px 8px rgba(15, 45, 95, 0.12);
}

/* PORTALS */
.game-portals {
    margin-top: auto;
}

.sub-title {
    font-size: 11.5px;
    font-weight: 700;
    color: var(--ink-secondary);
    margin-bottom: 6px;
}

.portal-grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px;
}

.btn-portal {
    background: rgba(255, 255, 255, 0.72);
    color: #0369a1;
    padding: 9px 8px;
    font-size: 11.5px;
    border-radius: 12px;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.94), 0 4px 12px rgba(14, 116, 214, 0.08);
}

.btn-portal.secondary {
    color: var(--accent-violet);
}

.btn-portal:hover {
    background: #ffffff;
    transform: translateY(-1px);
}

/* SERVER LOBBY */
.server-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
}

.filter-pills {
    display: flex;
    gap: 5px;
}

.filter-pill {
    border: none;
    padding: 5px 12px;
    border-radius: 999px;
    font-family: var(--font-ui);
    font-size: 11.5px;
    font-weight: 700;
    background: rgba(15, 45, 95, 0.07);
    color: var(--ink-secondary);
    cursor: pointer;
}

.filter-pill.active {
    background: linear-gradient(135deg, #38bdf8, #2563eb);
    color: #ffffff;
    box-shadow: 0 4px 12px rgba(37, 99, 235, 0.22);
}

.server-tools {
    display: flex;
    align-items: center;
    gap: 6px;
}

.search-glass {
    width: 170px;
    padding: 6px 11px;
    border-radius: 999px;
    border: 1px solid rgba(15, 45, 95, 0.14);
    background: rgba(255, 255, 255, 0.78);
    font-family: var(--font-ui);
    font-size: 12px;
    color: var(--ink-primary);
    outline: none;
}

.search-glass:focus {
    border-color: var(--accent-sky);
    background: #ffffff;
}

.btn-sm {
    background: rgba(255, 255, 255, 0.85);
    color: #0369a1;
    padding: 6px 12px;
    font-size: 11.5px;
    border-radius: 999px;
    box-shadow: inset 0 1px 0 #ffffff, 0 2px 8px rgba(15, 45, 95, 0.08);
}

.btn-sm:hover:not(:disabled) {
    background: #ffffff;
}

.table-container {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    border-radius: 14px;
    background: rgba(255, 255, 255, 0.65);
    border: 1px solid rgba(15, 45, 95, 0.08);
}

.table-container::-webkit-scrollbar,
.terminal-console::-webkit-scrollbar,
.left-panel::-webkit-scrollbar {
    width: 6px;
}

.table-container::-webkit-scrollbar-thumb,
.terminal-console::-webkit-scrollbar-thumb,
.left-panel::-webkit-scrollbar-thumb {
    background: rgba(15, 45, 95, 0.18);
    border-radius: 999px;
}

.server-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 12.5px;
    text-align: left;
}

.server-table th {
    background: rgba(239, 246, 255, 0.96);
    padding: 9px 10px;
    font-size: 11.5px;
    font-weight: 700;
    color: var(--ink-secondary);
    position: sticky;
    top: 0;
    z-index: 1;
    border-bottom: 1px solid rgba(15, 45, 95, 0.1);
}

.server-table td {
    padding: 9px 10px;
    border-bottom: 1px solid rgba(15, 45, 95, 0.06);
    color: var(--ink-primary);
    font-variant-numeric: tabular-nums;
}

.server-table tr:hover td {
    background: rgba(56, 189, 248, 0.08);
}

.score-badge {
    display: inline-block;
    background: rgba(250, 204, 21, 0.24);
    color: #854d0e;
    font-weight: 800;
    font-size: 11.5px;
    padding: 3px 9px;
    border-radius: 999px;
    font-family: var(--font-mono);
}

.proto-tag {
    display: inline-block;
    font-size: 10px;
    font-family: var(--font-mono);
    font-weight: 700;
    padding: 1px 6px;
    border-radius: 6px;
    background: rgba(14, 165, 233, 0.12);
    color: #0369a1;
    margin-left: 6px;
}

.speed-text {
    color: var(--accent-sky);
    font-weight: 700;
    font-family: var(--font-mono);
}

.btn-connect-row {
    border: none;
    background: linear-gradient(135deg, rgba(52, 211, 153, 0.94), rgba(16, 185, 129, 0.95));
    color: #ffffff;
    padding: 5px 13px;
    border-radius: 999px;
    font-family: var(--font-ui);
    font-size: 11.5px;
    cursor: pointer;
    font-weight: 700;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.6), 0 4px 10px rgba(16, 185, 129, 0.22);
}

.btn-connect-row:hover {
    filter: brightness(1.04);
}

.loading-cell {
    text-align: center;
    padding: 36px;
    color: var(--ink-secondary);
}

/* TICKER & LOGS VIEW */
.ticker-glass {
    border-radius: 14px;
    padding: 8px 12px;
    background: rgba(241, 248, 255, 0.85);
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    font-size: 11.5px;
    color: var(--ink-secondary);
    flex-shrink: 0;
}

.ticker-text {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}

.btn-ticker-link {
    border: none;
    background: none;
    font-family: var(--font-ui);
    font-size: 11.5px;
    font-weight: 700;
    color: var(--accent-sky);
    cursor: pointer;
    flex-shrink: 0;
}

.logs-view {
    flex: 1;
    min-height: 0;
    border-radius: 26px;
    padding: 16px 18px;
    background: linear-gradient(145deg, rgba(255, 255, 255, 0.72) 0%, rgba(239, 247, 255, 0.62) 100%);
    display: flex;
    flex-direction: column;
    gap: 10px;
}

.terminal-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
}

.terminal-title {
    font-size: 13.5px;
    font-weight: 800;
    color: #0c2d5c;
}

.btn-clear {
    background: rgba(255, 255, 255, 0.8);
    border: 1px solid rgba(15, 45, 95, 0.14);
    color: var(--ink-secondary);
    font-family: var(--font-ui);
    font-size: 11.5px;
    font-weight: 700;
    padding: 5px 12px;
    border-radius: 999px;
    cursor: pointer;
}

.terminal-console {
    flex: 1;
    min-height: 0;
    background: rgba(248, 251, 255, 0.88);
    border: 1px solid rgba(15, 45, 95, 0.1);
    border-radius: 16px;
    padding: 14px;
    font-family: var(--font-mono);
    font-size: 12px;
    line-height: 1.6;
    overflow-y: auto;
    white-space: pre-wrap;
    word-break: break-word;
    color: #1e293b;
}

/* BOTTOM FLOATING DOCK */
.bottom-dock {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 7px 16px;
    border-radius: 999px;
    background: rgba(15, 32, 68, 0.62);
    color: #f1f5f9;
    font-size: 11.5px;
    flex-shrink: 0;
}
```

- [ ] **Step 6: Run test to verify it passes**

Run: `.\runtime\python.exe -m unittest tests.test_web_backend_api -v`
Expected: PASS (note: existing `app.js` still passes all `TestWebBackendApi` assertions, and new `test_frontend_liquid_glass_tr_structure_and_assets` passes!).

- [ ] **Step 7: Commit**

```bash
git add .gitattributes web/frontend/assets/tr-sky-bg.jpg web/frontend/index.html web/frontend/style.css tests/test_web_backend_api.py
git commit -m "feat(ui): apply Tales Runner Clear Liquid Glass theme with 2 HUD tabs"
```

---

### Task 5: Frontend Behavior — Preferences Persistence, 2-Tab Navigation, Filtering & Window Actions

**Files:**
- Modify: `web/frontend/app.js:1-352`
- Modify: `tests/test_web_backend_api.py`

**Interfaces:**
- Consumes:
  - `GET /api/preferences`, `PUT /api/preferences`
  - `POST /api/window/hide`, `POST /api/window/minimize`
  - `GET /api/status`, `GET /api/servers`, `POST /api/servers/reload`, `POST /api/connect`, `POST /api/disconnect`, `POST /api/launch-website`, `GET /api/logs/stream`, `GET /api/update/status`, `POST /api/update/check`
- Produces:
  - Preserved global functions: `initLogStream()`, `clearLogs()`, `startStatusPolling()`, `updateUIState(data)`, `loadServers()`, `reloadServers()`, `renderServerTable(servers)`, `getSelectedOptions()`, `toggleProxyOptions()`, `handleAutoConnect()`, `handleManualConnect(host)`, `handleDisconnect()`, `launchWebsite(url)`, `loadUpdateStatus()`, `handleCheckUpdate()`
  - New functions: `loadPreferences()`, `savePreferences()`, `switchMainTab(tab)`, `applyServerFilters()`, `updateTelemetryCard(data)`, `triggerWindowAction(endpoint)`

- [ ] **Step 1: Write failing Node VM behavioral tests in `tests/test_web_backend_api.py`**

Add test method to `TestWebBackendApi`:
```python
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
    serverSearchInput: makeNode("input"),
    filterAll: makeNode("button"),
    filterTcp: makeNode("button"),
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.\runtime\python.exe -m unittest tests.test_web_backend_api.TestWebBackendApi.test_frontend_preferences_tabs_and_window_actions_behavior -v`
Expected: FAIL (`TypeError: sandbox.loadPreferences is not a function`).

- [ ] **Step 3: Update `web/frontend/app.js`**

Update `web/frontend/app.js` cleanly preserving all security and DOM requirements:
```javascript
const API_BASE = "";

let currentState = "DISCONNECTED";
let allServersCache = [];
let activeServerFilter = "all";

const BROWSER_LABELS = {
    "msedge.exe": "Edge",
    "chrome.exe": "Chrome",
    "firefox.exe": "Firefox",
};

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
            toggleProxyOptions();
            savePreferences();
        });
    }

    document.querySelectorAll('input[name="browser"]').forEach((radio) => {
        radio.addEventListener("change", () => {
            updateBrowserFooterLabel();
            savePreferences();
        });
    });

    ["filterAll", "filterTcp", "filterFast"].forEach((id) => {
        const pill = document.getElementById(id);
        if (pill) {
            pill.addEventListener("click", () => {
                activeServerFilter = (pill.dataset && pill.dataset.filter) || "all";
                ["filterAll", "filterTcp", "filterFast"].forEach((pid) => {
                    const el = document.getElementById(pid);
                    if (el && el.classList) el.classList.toggle("active", pid === id);
                });
                applyServerFilters();
            });
        }
    });

    const searchInput = document.getElementById("serverSearchInput");
    if (searchInput) {
        searchInput.addEventListener("input", () => applyServerFilters());
    }
}

function switchMainTab(tab) {
    const isLogs = tab === "logs";
    const tabVpn = document.getElementById("tabBtnVpn");
    const tabLogs = document.getElementById("tabBtnLogs");
    const viewVpn = document.getElementById("viewVpnLobby");
    const viewLogs = document.getElementById("viewLogs");

    if (tabVpn && tabVpn.classList) tabVpn.classList.toggle("active", !isLogs);
    if (tabLogs && tabLogs.classList) tabLogs.classList.toggle("active", isLogs);
    if (viewVpn) viewVpn.hidden = isLogs;
    if (viewLogs) viewLogs.hidden = !isLogs;
}

function updateBrowserFooterLabel() {
    const label = document.getElementById("footerBrowserLabel");
    if (!label) return;
    const { browser } = getSelectedOptions();
    label.textContent = BROWSER_LABELS[browser] || browser;
}

async function loadPreferences() {
    try {
        const resp = await fetch(`${API_BASE}/api/preferences`);
        if (!resp.ok) return;
        const prefs = await resp.json();
        const chkProxy = document.getElementById("chkProxyMode");
        if (chkProxy && prefs.mode) {
            chkProxy.checked = prefs.mode !== "global";
        }
        if (prefs.browser) {
            document.querySelectorAll('input[name="browser"]').forEach((r) => {
                r.checked = r.value === prefs.browser;
            });
        }
        toggleProxyOptions();
        updateBrowserFooterLabel();
    } catch (e) {
        console.error("Load preferences failed:", e);
    }
}

async function savePreferences() {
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
    const evtSource = new EventSource(`${API_BASE}/api/logs/stream`);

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
        consoleBox.scrollTop = consoleBox.scrollHeight;
    };

    evtSource.onerror = () => {
        setTimeout(initLogStream, 3000);
    };
}

function clearLogs() {
    const consoleBox = document.getElementById("consoleOutput");
    if (consoleBox) consoleBox.textContent = "";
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

function updateTelemetryCard(data) {
    const hostEl = document.getElementById("telemetryHost");
    const chipEl = document.getElementById("telemetryStateChip");
    const speedBar = document.getElementById("telemetrySpeedBar");
    const speedVal = document.getElementById("telemetrySpeedVal");
    const rttBar = document.getElementById("telemetryRttBar");
    const rttVal = document.getElementById("telemetryRttVal");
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
        const rtt = matched.real_rtt_ms != null ? Number(matched.real_rtt_ms) : Number(matched.ping || 0);
        if (speedVal) speedVal.textContent = `${spd} Mbps`;
        if (speedBar) speedBar.style.width = `${Math.min(100, Math.max(8, (spd / 400) * 100))}%`;
        if (rttVal) rttVal.textContent = rtt ? `${rtt} ms` : "--";
        if (rttBar) rttBar.style.width = `${Math.min(100, Math.max(10, 100 - (rtt / 300) * 100))}%`;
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
        btnDisc.textContent = "Ngắt kết nối an toàn";
        badgeVpn.textContent = `VPN: ${data.vpn_ip || "10.211.x.x"}`;
        badgeVpn.style.color = degraded ? "#b45309" : "#047857";
    } else if (data.state === "RECONNECTING") {
        dot.classList.add("reconnecting");
        label.textContent = `ĐANG CHUYỂN SERVER... (${data.host || ""})`;
        btnAuto.disabled = true;
        btnDisc.disabled = false;
        btnDisc.textContent = "Hủy kết nối";
        badgeVpn.textContent = "VPN: Đang phục hồi...";
        badgeVpn.style.color = "#b45309";
    } else if (data.state === "CONNECTING") {
        dot.classList.add("connecting");
        label.textContent = `ĐANG KẾT NỐI... (${data.host || ""})`;
        btnAuto.disabled = true;
        btnDisc.disabled = false;
        btnDisc.textContent = "Hủy kết nối";
        badgeVpn.textContent = "VPN: Đang cấu hình...";
        badgeVpn.style.color = "#b45309";
    } else if (data.state === "DISCONNECTING") {
        dot.classList.add("connecting");
        label.textContent = "ĐANG NGẮT KẾT NỐI...";
        btnAuto.disabled = true;
        btnDisc.disabled = true;
        btnDisc.textContent = "Đang ngắt...";
        badgeVpn.textContent = "VPN: Đang dọn dẹp...";
    } else {
        label.textContent = "CHƯA KẾT NỐI";
        btnAuto.disabled = false;
        btnDisc.disabled = true;
        btnDisc.textContent = "Ngắt kết nối an toàn";
        badgeVpn.textContent = "VPN: Chưa kết nối";
        badgeVpn.style.color = "#0369a1";
    }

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
    const searchInput = document.getElementById("serverSearchInput");
    const q = searchInput ? String(searchInput.value || "").trim().toLowerCase() : "";

    const filtered = allServersCache.filter((s) => {
        if (activeServerFilter === "tcp" && String(s.proto || "").toLowerCase() !== "tcp") {
            return false;
        }
        if (activeServerFilter === "fast") {
            const rtt = s.real_rtt_ms != null ? Number(s.real_rtt_ms) : Number(s.ping || 999);
            if (s.reachable === false || rtt >= 80) return false;
        }
        if (q) {
            const host = String(s.hostname || "").toLowerCase();
            const ip = String(s.ip || "").toLowerCase();
            if (!host.includes(q) && !ip.includes(q)) return false;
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
function getSelectedOptions() {
    const chk = document.getElementById("chkProxyMode");
    const isProxy = chk ? chk.checked : true;
    const mode = isProxy ? "proxy" : "global";
    const browserRadio = document.querySelector('input[name="browser"]:checked');
    const browser = browserRadio ? browserRadio.value : "msedge.exe";
    return { mode, browser };
}

function toggleProxyOptions() {
    const chk = document.getElementById("chkProxyMode");
    const isProxy = chk ? chk.checked : true;
    const options = document.getElementById("browserOptions");
    if (!options) return;
    options.style.opacity = isProxy ? "1" : "0.45";
    options.querySelectorAll("input").forEach((i) => { i.disabled = !isProxy; });
}

async function handleAutoConnect() {
    const { mode, browser } = getSelectedOptions();
    try {
        await fetch(`${API_BASE}/api/connect`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ mode, browser }),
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
            body: JSON.stringify({ host, mode, browser }),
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
```

- [ ] **Step 4: Run all frontend & API tests to verify they pass**

Run: `.\runtime\python.exe -m unittest tests.test_web_backend_api -v`
Expected: PASS (all existing assertions + new `test_frontend_preferences_tabs_and_window_actions_behavior` pass!).

- [ ] **Step 5: Commit**

```bash
git add web/frontend/app.js tests/test_web_backend_api.py
git commit -m "feat(ui): wire browser profile persistence, 2-tab nav, filters, and tray controls"
```

---

### Task 6: Rebuild `update_manifest.json` & Final Full Verification

**Files:**
- Modify: `update_manifest.json`

**Interfaces:**
- Consumes: `tools/build_manifest.py`, `core/updater/integrity.py`
- Produces: Up-to-date `update_manifest.json` tracking all repository files including `web/frontend/assets/tr-sky-bg.jpg`, `core/desktop/`, new tests, and excluding local `AUTO_VPN.rar`.

- [ ] **Step 1: Rebuild `update_manifest.json` without untracked `.rar` archives**

Run:
```powershell
.\runtime\python.exe -B -c "
import json, os
from tools.build_manifest import build_manifest
m = build_manifest('.')
for k in [k for k in list(m['files']) if k.lower().endswith('.rar') or k.startswith('giao_dien_TR/')]:
    del m['files'][k]
text = json.dumps(m, indent=2, ensure_ascii=False) + '\n'
with open('update_manifest.json.tmp', 'wb') as f:
    f.write(text.encode('utf-8'))
os.replace('update_manifest.json.tmp', 'update_manifest.json')
print('Wrote update_manifest.json:', len(m['files']), 'files')
"
```

- [ ] **Step 2: Verify manifest integrity and inspect git diff**

Run:
```powershell
.\runtime\python.exe -c "
from core.updater.integrity import verify_manifest_integrity
from core.updater.state import load_manifest
m = load_manifest('.')
assert 'AUTO_VPN.rar' not in m['files']
assert 'web/frontend/assets/tr-sky-bg.jpg' in m['files']
rep = verify_manifest_integrity('.', m, repair_3proxy=False)
print('MANIFEST_OK:', rep.ok, 'missing:', rep.missing_files, 'corrupted:', rep.corrupted_files)
assert rep.ok
"
```
Expected: `MANIFEST_OK: True missing: [] corrupted: []`.

- [ ] **Step 3: Run full unit test suite**

Run: `.\runtime\python.exe -m unittest discover -s tests -p "test_*.py" -v`
Expected: `OK` with 0 failures and 0 errors.

- [ ] **Step 4: Commit `update_manifest.json`**

```bash
git add update_manifest.json
git commit -m "chore(manifest): refresh update_manifest.json for TR Liquid Glass UI and tray"
```

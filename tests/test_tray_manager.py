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
        self.assertEqual(len(tip_conn), 63)
        self.assertTrue(tip_conn.endswith("..."))
        self.assertTrue(can_disc_conn)

        for state, expected_phrase, expected_can_disc in (
            ("CONNECTING", "Đang kết nối", True),
            ("RECONNECTING", "Đang chuyển server", True),
            ("DISCONNECTING", "Đang ngắt kết nối", False),
        ):
            m, t, cd = format_tray_status({"state": state, "host": "kr1"})
            self.assertIn(expected_phrase, m)
            self.assertLessEqual(len(t), 63)
            self.assertEqual(cd, expected_can_disc)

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
        mgr.request_exit()  # idempotent on duplicate invocations
        self.assertTrue(mgr.force_exit)
        on_exit.assert_called_once()
        fake_win.destroy.assert_called_once()
        self.assertIs(mgr.on_window_closing(), True)
        fake_win.hide.assert_not_called()

    def test_dispose_hides_and_disposes_tray_resources_and_blocks_late_attach(self):
        fake_win = MagicMock()
        fake_win.uid = None
        mgr = WindowTrayManager(
            window=fake_win,
            icon_path=None,
            status_provider=lambda: {"state": "CONNECTED", "host": "kr9"},
            on_disconnect=MagicMock(),
            on_exit=MagicMock(),
        )
        fake_tray = MagicMock()
        fake_menu = MagicMock()
        fake_icon = MagicMock()
        fake_status_item = MagicMock()
        fake_disc_item = MagicMock()

        mgr._notify_icon = fake_tray
        mgr._menu = fake_menu
        mgr._icon_handle = fake_icon
        mgr._status_item = fake_status_item
        mgr._disconnect_item = fake_disc_item

        mgr._refresh_tray_labels()
        self.assertIn("kr9", fake_status_item.Text)
        self.assertTrue(fake_disc_item.Enabled)
        self.assertIn("kr9", fake_tray.Text)

        mgr.dispose()
        self.assertFalse(fake_tray.Visible)
        fake_tray.Dispose.assert_called_once()
        fake_menu.Dispose.assert_called_once()
        fake_icon.Dispose.assert_called_once()
        self.assertIsNone(mgr._notify_icon)
        self.assertIsNone(mgr._menu)
        self.assertIsNone(mgr._icon_handle)

        mgr.force_exit = True
        self.assertFalse(mgr.attach_winforms_tray())

    def test_invoke_on_ui_thread_requires_live_form_and_never_falls_back_when_required(self):
        from webview.platforms import winforms as wv_winforms

        class FakeWindow:
            def __init__(self, uid):
                self.uid = uid

        class FakeForm:
            def __init__(self, *, disposed=False, invoke_required=True, invoke_error=None):
                self.IsDisposed = disposed
                self.InvokeRequired = invoke_required
                self._invoke_error = invoke_error
                self.invoke_calls = []

            def Invoke(self, delegate):
                if self._invoke_error is not None:
                    raise self._invoke_error
                self.invoke_calls.append(delegate)

        def make_mgr(uid):
            return WindowTrayManager(
                window=FakeWindow(uid),
                icon_path=None,
                status_provider=lambda: {"state": "DISCONNECTED"},
                on_disconnect=MagicMock(),
                on_exit=MagicMock(),
            )

        # 1. uid is None
        calls = []
        mgr_no_uid = make_mgr(None)
        self.assertIs(mgr_no_uid._invoke_on_ui_thread(lambda: calls.append("called"), require_live_form=True), False)
        self.assertEqual(calls, [])
        self.assertIs(mgr_no_uid._invoke_on_ui_thread(lambda: calls.append("fallback"), require_live_form=False), True)
        self.assertEqual(calls, ["fallback"])

        # 2. BrowserView.instances.get(uid) is None
        calls.clear()
        with patch.dict(wv_winforms.BrowserView.instances, {}, clear=True):
            mgr_missing = make_mgr("missing-uid")
            self.assertIs(mgr_missing._invoke_on_ui_thread(lambda: calls.append("called"), require_live_form=True), False)
            self.assertEqual(calls, [])
            self.assertIs(mgr_missing._invoke_on_ui_thread(lambda: calls.append("fallback"), require_live_form=False), True)
            self.assertEqual(calls, ["fallback"])

        # 3. form.IsDisposed is True
        calls.clear()
        disposed_form = FakeForm(disposed=True)
        with patch.dict(wv_winforms.BrowserView.instances, {"disposed-uid": disposed_form}, clear=True):
            mgr_disposed = make_mgr("disposed-uid")
            self.assertIs(mgr_disposed._invoke_on_ui_thread(lambda: calls.append("called"), require_live_form=True), False)
            self.assertEqual(calls, [])
            self.assertEqual(disposed_form.invoke_calls, [])
            self.assertIs(mgr_disposed._invoke_on_ui_thread(lambda: calls.append("fallback"), require_live_form=False), True)
            self.assertEqual(calls, ["fallback"])

        # 4. form.Invoke raises
        calls.clear()
        broken_form = FakeForm(disposed=False, invoke_required=True, invoke_error=RuntimeError("invoke failed"))
        with patch.dict(wv_winforms.BrowserView.instances, {"broken-uid": broken_form}, clear=True):
            mgr_broken = make_mgr("broken-uid")
            self.assertIs(mgr_broken._invoke_on_ui_thread(lambda: calls.append("called"), require_live_form=True), False)
            self.assertEqual(calls, [])
            self.assertIs(mgr_broken._invoke_on_ui_thread(lambda: calls.append("fallback"), require_live_form=False), True)
            self.assertEqual(calls, ["fallback"])

        # 5. Live non-disposed form marshals via form.Invoke when InvokeRequired=True
        calls.clear()
        live_form = FakeForm(disposed=False, invoke_required=True)
        with patch.dict(wv_winforms.BrowserView.instances, {"live-uid": live_form}, clear=True):
            mgr_live = make_mgr("live-uid")
            self.assertIs(mgr_live._invoke_on_ui_thread(lambda: calls.append("direct"), require_live_form=True), True)
            self.assertEqual(len(live_form.invoke_calls), 1)
            self.assertEqual(calls, [])

    def test_check_single_instance_attempts_loopback_restore_before_messagebox(self):
        import main_app

        class FakeKernel:
            def __init__(self):
                self.closed_handles = []

            def CreateMutexW(self, *args):
                return 123

            def GetLastError(self):
                return 183

            def CloseHandle(self, h):
                self.closed_handles.append(h)
                return 1

        class FakeResp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        kernel = FakeKernel()
        with patch("main_app.ctypes.windll.kernel32", kernel), \
             patch("main_app.ctypes.windll.user32.MessageBoxW") as mock_msg, \
             patch("main_app.urllib.request.urlopen", return_value=FakeResp()) as mock_open:
            res = main_app.check_single_instance()

        self.assertFalse(res)
        self.assertEqual(kernel.closed_handles, [123])
        mock_open.assert_called_once()
        req = mock_open.call_args[0][0]
        self.assertEqual(req.full_url, f"{main_app.SERVER_URL}/api/window/show")
        self.assertEqual(req.get_method(), "POST")
        mock_msg.assert_not_called()

    def test_check_single_instance_falls_back_to_messagebox_when_loopback_fails(self):
        import main_app

        class FakeKernel:
            def CreateMutexW(self, *args):
                return 456

            def GetLastError(self):
                return 183

            def CloseHandle(self, h):
                return 1

        with patch("main_app.ctypes.windll.kernel32", FakeKernel()), \
             patch("main_app.ctypes.windll.user32.MessageBoxW") as mock_msg, \
             patch("main_app.urllib.request.urlopen", side_effect=OSError("connection refused")):
            res = main_app.check_single_instance()

        self.assertFalse(res)
        mock_msg.assert_called_once()

    def test_main_app_wires_tray_callbacks_and_close_event(self):
        import main_app
        from core.updater.runner import StartupResult
        from web.backend import api as web_api
        from webview.event import Event, EventContainer

        class FakeResp:
            status_code = 200

        class FakeServer:
            should_exit = False

        class FakeWindow:
            def __init__(self):
                self.uid = "master"
                self.events = EventContainer()
                self.events.closing = Event(self, True)
                self.events.shown = Event(self)
                self.hide_calls = 0
                self.restore_calls = 0
                self.show_calls = 0
                self.minimize_calls = 0

            def hide(self):
                self.hide_calls += 1

            def restore(self):
                self.restore_calls += 1

            def show(self):
                self.show_calls += 1

            def minimize(self):
                self.minimize_calls += 1

            def destroy(self):
                pass

        fake_win = FakeWindow()
        orig_actions = dict(web_api._window_actions)

        def fake_webview_start(**kwargs):
            # Simulate clicking X (closing event): handler must cancel close and hide window
            should_cancel = fake_win.events.closing.set()
            self.assertTrue(should_cancel)
            # Simulate API endpoints registered by main_app
            web_api._window_actions["show"]()
            web_api._window_actions["minimize"]()
            web_api._window_actions["hide"]()

        try:
            with patch("main_app.ctypes.windll.shell32.IsUserAnAdmin", return_value=1), \
                 patch("main_app.WinFormsSplash"), \
                 patch("main_app.run_startup_gate", return_value=StartupResult(proceed=True)), \
                 patch("main_app.atexit.register"), \
                 patch("main_app.ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID"), \
                 patch("core.common.add_defender_exclusion"), \
                 patch("core.routing.proxy.ensure_3proxy_ready"), \
                 patch("main_app.check_single_instance", return_value=True), \
                 patch("main_app.emergency_cleanup"), \
                 patch("web.backend.server.start_server_in_thread", return_value=(FakeServer(), None)), \
                 patch("requests.get", return_value=FakeResp()), \
                 patch("core.vpn.adapter.ensure_tap_interface"), \
                 patch.object(web_api.controller, "start_watchdog"), \
                 patch.object(web_api.controller, "stop_watchdog"), \
                 patch("webview.create_window", return_value=fake_win), \
                 patch("webview.start", side_effect=fake_webview_start), \
                 patch("main_app.os._exit"):
                main_app.main()

            self.assertEqual(fake_win.hide_calls, 2)  # once on closing, once on window_hide callback
            self.assertEqual(fake_win.restore_calls, 1)
            self.assertEqual(fake_win.show_calls, 1)
            self.assertEqual(fake_win.minimize_calls, 1)
            self.assertEqual(len(fake_win.events.shown), 1)
        finally:
            web_api._window_actions.update(orig_actions)


if __name__ == "__main__":
    unittest.main()

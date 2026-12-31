import os
import sys
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from web.backend.controller import (
    AppState,
    ConnectionController,
    select_auto_connect_hosts,
    find_browser_executable,
)
from web.backend.server import create_app


class TestConnectionController(unittest.TestCase):
    def test_select_auto_connect_hosts_prioritizes_reachable_last_connected(self):
        servers = [
            {"hostname": "srv1", "reachable": True},
            {"hostname": "srv2", "reachable": True},
            {"hostname": "srv_last", "reachable": True},
            {"hostname": "srv_dead", "reachable": False},
        ]
        chosen = select_auto_connect_hosts(servers, last_connected="srv_last", blacklist={}, limit=4)
        self.assertEqual(chosen[0], "srv_last")
        self.assertEqual(chosen[:3], ["srv_last", "srv1", "srv2"])
        self.assertNotIn("srv_dead", chosen)

    def test_select_auto_connect_hosts_skips_blacklisted_and_falls_back_if_no_reachable(self):
        servers = [
            {"hostname": "srv_bad", "reachable": True},
            {"hostname": "srv_unreach", "reachable": False},
        ]
        chosen = select_auto_connect_hosts(
            servers,
            last_connected="srv_bad",
            blacklist={"srv_bad": {"reason": "timeout"}},
            limit=4,
        )
        self.assertEqual(chosen, ["srv_unreach"])

    def test_find_browser_executable_checks_known_paths(self):
        with patch("web.backend.controller.os.path.exists", side_effect=lambda p: p.endswith(r"\msedge.exe")):
            path = find_browser_executable("msedge.exe")
            self.assertIsNotNone(path)
            self.assertTrue(path.endswith("msedge.exe"))
        self.assertIsNone(find_browser_executable("unknown-browser.exe"))

    def test_zombie_tunnel_is_rejected_and_falls_back_to_second_server(self):
        ctrl = ConnectionController()
        ctrl.cached_servers = [
            {"hostname": "zombie_kr", "reachable": True},
            {"hostname": "healthy_kr", "reachable": True},
        ]

        connect_calls = []
        blacklisted = []

        def fake_connect(host, log_cb=print, cancel_check=lambda: False, is_proxy_mode=True, timeout_seconds=15):
            connect_calls.append(host)
            return True, "AutoKoreaVPN"

        def fake_verify(proxy_port=10800, timeout=4.0, log_cb=print):
            if connect_calls[-1] == "zombie_kr":
                return False, None, None, "Timeout"
            return True, "218.52.95.131", "KR", "OK"

        with patch("web.backend.controller.ensure_tap_interface", return_value=True), \
             patch("web.backend.controller.create_and_connect", side_effect=fake_connect), \
             patch("web.backend.controller.get_interface_ip", return_value="10.211.1.11"), \
             patch("web.backend.controller.default_supervisor.start_routing", return_value=True), \
             patch("web.backend.controller.default_supervisor.stop_routing"), \
             patch("web.backend.controller.default_supervisor.verify_hook_end_to_end", return_value=(True, "OK"), create=True), \
             patch("core.vpn.adapter.get_default_route_interface", return_value="Ethernet", create=True), \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", create=True), \
             patch("core.vpn.adapter.flush_dns_cache", return_value=True, create=True), \
             patch("web.backend.controller.clean_old_profiles"), \
             patch("web.backend.controller.verify_socks5_kr_egress", side_effect=fake_verify), \
             patch("web.backend.controller.add_to_blacklist", side_effect=lambda h, r: blacklisted.append((h, r))), \
             patch("web.backend.controller.set_last_connected"):
            ctrl._run_connection_task(["zombie_kr", "healthy_kr"], "proxy", "msedge.exe", session_id=1)

        st = ctrl.get_status()
        self.assertEqual(st["state"], AppState.CONNECTED)
        self.assertEqual(st["host"], "healthy_kr")
        self.assertEqual(st["egress_ip"], "218.52.95.131")
        self.assertEqual(blacklisted, [("zombie_kr", "Tunnel no KR egress")])

    def test_no_dhcp_ip_blacklists_host_and_falls_back(self):
        ctrl = ConnectionController()
        blacklisted = []

        def fake_get_ip(alias):
            return None if fake_connect_hosts[-1] == "no_dhcp_kr" else "10.211.1.55"

        fake_connect_hosts = []

        def fake_connect(host, log_cb=print, cancel_check=lambda: False, is_proxy_mode=True, timeout_seconds=15):
            fake_connect_hosts.append(host)
            return True, "AutoKoreaVPN"

        with patch("web.backend.controller.ensure_tap_interface", return_value=True), \
             patch("web.backend.controller.create_and_connect", side_effect=fake_connect), \
             patch("web.backend.controller.get_interface_ip", side_effect=fake_get_ip), \
             patch("web.backend.controller.time.sleep"), \
             patch("web.backend.controller.time.perf_counter", side_effect=[0.0, 9.0, 0.0, 0.1]), \
             patch("web.backend.controller.default_supervisor.start_routing", return_value=True), \
             patch("web.backend.controller.default_supervisor.stop_routing"), \
             patch("web.backend.controller.default_supervisor.verify_hook_end_to_end", return_value=(True, "OK"), create=True), \
             patch("core.vpn.adapter.get_default_route_interface", return_value="Ethernet", create=True), \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", create=True), \
             patch("core.vpn.adapter.flush_dns_cache", return_value=True, create=True), \
             patch("web.backend.controller.clean_old_profiles"), \
             patch("web.backend.controller.verify_socks5_kr_egress", return_value=(True, "218.52.95.131", "KR", "OK")), \
             patch("web.backend.controller.add_to_blacklist", side_effect=lambda h, r: blacklisted.append((h, r))), \
             patch("web.backend.controller.set_last_connected"):
            sid = ctrl.begin_connect(["no_dhcp_kr", "ok_kr"], "proxy", "msedge.exe")
            ctrl._run_connection_task(["no_dhcp_kr", "ok_kr"], "proxy", "msedge.exe", session_id=sid)

        st = ctrl.get_status()
        self.assertEqual(st["state"], AppState.CONNECTED)
        self.assertEqual(st["host"], "ok_kr")
        self.assertEqual(blacklisted, [("no_dhcp_kr", "No DHCP IP")])

    def test_cancel_mid_connect_prevents_stale_connected_state(self):
        ctrl = ConnectionController()
        started = threading.Event()

        def slow_connect(host, log_cb=print, cancel_check=lambda: False, is_proxy_mode=True, timeout_seconds=15):
            started.set()
            for _ in range(20):
                if cancel_check():
                    return False, None
                time.sleep(0.02)
            return True, "AutoKoreaVPN"

        with patch("web.backend.controller.ensure_tap_interface", return_value=True), \
             patch("web.backend.controller.create_and_connect", side_effect=slow_connect), \
             patch("web.backend.controller.default_supervisor.stop_routing"), \
             patch("web.backend.controller.clean_old_profiles"), \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", create=True), \
             patch("core.vpn.adapter.flush_dns_cache", return_value=True, create=True):
            sid = ctrl.begin_connect(["srv1"], "proxy", "msedge.exe")
            t = threading.Thread(target=ctrl._run_connection_task, args=(["srv1"], "proxy", "msedge.exe", sid), daemon=True)
            t.start()
            try:
                started.wait(timeout=2)
                ctrl.cancel_or_disconnect(async_mode=False)
            finally:
                t.join(timeout=2)

        self.assertEqual(ctrl.get_status()["state"], AppState.DISCONNECTED)

    def test_cancel_or_disconnect_while_disconnecting_does_not_spawn_duplicate_cleanup(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._state["state"] = AppState.DISCONNECTING
            ctrl._desired_connected = True
            ctrl._session_id = 3

        with patch.object(ctrl, "_cleanup_network") as mock_cleanup, \
             patch("web.backend.controller.threading.Thread") as mock_thread:
            result = ctrl.cancel_or_disconnect(async_mode=True)

        self.assertEqual(result, AppState.DISCONNECTING)
        self.assertFalse(ctrl._desired_connected)
        self.assertEqual(ctrl._session_id, 4)
        mock_cleanup.assert_not_called()
        mock_thread.assert_not_called()

    def test_begin_connect_reconnecting_raises_when_user_disconnected(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._desired_connected = False
            ctrl._state["state"] = AppState.DISCONNECTED

        with self.assertRaises(RuntimeError) as ctx:
            ctrl.begin_connect(["srv1"], "proxy", "msedge.exe", reconnecting=True)
        self.assertIn("Reconnect aborted by user disconnect", str(ctx.exception))

    def test_watchdog_triggers_auto_failover_when_tunnel_drops(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._state["state"] = AppState.CONNECTED
            ctrl._state["host"] = "dropped_kr"
            ctrl._state["mode"] = "proxy"
            ctrl._state["browser"] = "msedge.exe"
            ctrl._desired_connected = True
            ctrl._session_id = 5

        ctrl.cached_servers = [
            {"hostname": "dropped_kr", "reachable": True},
            {"hostname": "backup_kr", "reachable": True},
        ]

        blacklisted = []
        with patch("web.backend.controller.check_vpn_status", return_value=False), \
             patch("web.backend.controller.load_config", return_value={"blacklist": {}, "last_connected": None}), \
             patch("web.backend.controller.add_to_blacklist", side_effect=lambda h, r: blacklisted.append(h)), \
             patch("web.backend.controller.get_korea_servers_from_web", return_value=ctrl.cached_servers), \
             patch("web.backend.controller.ensure_tap_interface", return_value=True), \
             patch("web.backend.controller.create_and_connect", return_value=(True, "AutoKoreaVPN")), \
             patch("web.backend.controller.get_interface_ip", return_value="10.211.1.22"), \
             patch("web.backend.controller.default_supervisor.start_routing", return_value=True), \
             patch("web.backend.controller.default_supervisor.stop_routing"), \
             patch("web.backend.controller.default_supervisor.verify_hook_end_to_end", return_value=(True, "OK"), create=True), \
             patch("core.vpn.adapter.get_default_route_interface", return_value="Ethernet", create=True), \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", create=True), \
             patch("core.vpn.adapter.flush_dns_cache", return_value=True, create=True), \
             patch("web.backend.controller.clean_old_profiles"), \
             patch("web.backend.controller.verify_socks5_kr_egress", return_value=(True, "218.52.95.131", "KR", "OK")), \
             patch("web.backend.controller.set_last_connected"):
            ctrl.run_watchdog_step()

        st = ctrl.get_status()
        self.assertEqual(st["state"], AppState.CONNECTED)
        self.assertEqual(st["host"], "backup_kr")
        self.assertIn("dropped_kr", blacklisted)

    def test_user_disconnect_during_watchdog_reload_does_not_revive_connection(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._state["state"] = AppState.CONNECTED
            ctrl._state["host"] = "dropped_kr"
            ctrl._state["mode"] = "proxy"
            ctrl._state["browser"] = "msedge.exe"
            ctrl._desired_connected = True
            ctrl._session_id = 5

        reload_started = threading.Event()
        allow_reload_finish = threading.Event()

        def slow_reload():
            reload_started.set()
            allow_reload_finish.wait(timeout=2)
            return [{"hostname": "backup_kr", "reachable": True}]

        with patch("web.backend.controller.check_vpn_status", return_value=False), \
             patch("web.backend.controller.add_to_blacklist"), \
             patch("web.backend.controller.default_supervisor.stop_routing"), \
             patch("web.backend.controller.clean_old_profiles"), \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", create=True), \
             patch("core.vpn.adapter.flush_dns_cache", return_value=True, create=True), \
             patch.object(ctrl, "reload_servers", side_effect=slow_reload), \
             patch("web.backend.controller.load_config", return_value={"blacklist": {}, "last_connected": None}), \
             patch("web.backend.controller.create_and_connect") as mock_connect:
            t = threading.Thread(target=ctrl.run_watchdog_step, daemon=True)
            t.start()
            try:
                self.assertTrue(reload_started.wait(timeout=2))
                ctrl.cancel_or_disconnect(async_mode=False)
            finally:
                allow_reload_finish.set()
                t.join(timeout=2)

        st = ctrl.get_status()
        self.assertEqual(st["state"], AppState.DISCONNECTED)
        self.assertFalse(ctrl._desired_connected)
        mock_connect.assert_not_called()

    def test_launch_website_returns_400_when_selected_browser_missing(self):
        app = create_app()
        client = TestClient(app)
        with patch("web.backend.controller.find_browser_executable", return_value=None):
            resp = client.post("/api/launch-website", json={"url": "https://tr.rhaon.co.kr/", "browser": "firefox.exe"})
        self.assertEqual(resp.status_code, 400)

    def test_launch_website_returns_200_and_spawns_browser_without_shell(self):
        app = create_app()
        client = TestClient(app)
        with patch("web.backend.controller.find_browser_executable", return_value=r"C:\Browser\msedge.exe"), \
             patch("web.backend.controller.subprocess.Popen") as mock_popen:
            resp = client.post("/api/launch-website", json={"url": "https://tr.rhaon.co.kr/", "browser": "msedge.exe"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "LAUNCHED")
        mock_popen.assert_called_once()
        args, kwargs = mock_popen.call_args
        self.assertEqual(args[0], [r"C:\Browser\msedge.exe", "https://tr.rhaon.co.kr/"])
        self.assertNotIn("shell", kwargs)

    def test_launch_website_rejects_invalid_urls_and_cli_flags(self):
        app = create_app()
        client = TestClient(app)
        bad_urls = [
            "--gpu-launcher=calc",
            " --gpu-launcher=calc",
            "-incognito",
            "",
            "   ",
            "file:///C:/Windows/win.ini",
            "javascript:alert(1)",
            "https:///missing-host",
            "not-a-url",
        ]
        with patch("web.backend.controller.find_browser_executable", return_value=r"C:\Browser\msedge.exe"), \
             patch("web.backend.controller.subprocess.Popen") as mock_popen:
            for bad_url in bad_urls:
                with self.subTest(url=bad_url):
                    resp = client.post("/api/launch-website", json={"url": bad_url, "browser": "msedge.exe"})
                    self.assertEqual(resp.status_code, 400)
                    self.assertEqual(resp.json()["detail"], "URL không hợp lệ: chỉ hỗ trợ liên kết http/https.")
            mock_popen.assert_not_called()

    def test_launch_website_allows_valid_portal_urls(self):
        app = create_app()
        client = TestClient(app)
        valid_urls = [
            "https://tr.rhaon.co.kr/",
            "https://tr.hangame.com/",
        ]
        with patch("web.backend.controller.find_browser_executable", return_value=r"C:\Browser\msedge.exe"), \
             patch("web.backend.controller.subprocess.Popen") as mock_popen:
            for portal_url in valid_urls:
                with self.subTest(url=portal_url):
                    resp = client.post("/api/launch-website", json={"url": portal_url, "browser": "msedge.exe"})
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(resp.json()["status"], "LAUNCHED")
            self.assertEqual(mock_popen.call_count, 2)
            self.assertEqual(mock_popen.call_args_list[0].args[0], [r"C:\Browser\msedge.exe", "https://tr.rhaon.co.kr/"])
            self.assertEqual(mock_popen.call_args_list[1].args[0], [r"C:\Browser\msedge.exe", "https://tr.hangame.com/"])

    def test_api_connect_and_disconnect_lifecycle(self):
        import tempfile
        from core.vpn import blacklist
        import web.backend.api as api_mod

        orig_controller = api_mod.controller
        test_ctrl = ConnectionController()
        test_ctrl.cached_servers = [{"hostname": "kr1", "reachable": True}]
        api_mod.controller = test_ctrl
        try:
            app = create_app()
            client = TestClient(app)

            with tempfile.TemporaryDirectory() as tmp:
                cfg_path = os.path.join(tmp, "config.json")
                with patch.object(blacklist, "CONFIG_FILE", cfg_path), \
                     patch("web.backend.api.load_config", return_value={"last_connected": None, "blacklist": {}}), \
                     patch.object(test_ctrl, "_run_connection_task"):
                    resp = client.post("/api/connect", json={"mode": "proxy", "browser": "msedge.exe"})
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(resp.json()["status"], "CONNECTING")
                    self.assertEqual(resp.json()["target_hosts"], ["kr1"])

                    resp2 = client.post("/api/connect", json={"mode": "proxy", "browser": "msedge.exe"})
                    self.assertEqual(resp2.status_code, 400)

            with patch("web.backend.controller.default_supervisor.stop_routing"), \
                 patch("web.backend.controller.clean_old_profiles"), \
                 patch("core.vpn.adapter.cleanup_stale_vpn_routes", create=True), \
                 patch("core.vpn.adapter.flush_dns_cache", return_value=True, create=True):
                disc_resp = client.post("/api/disconnect")
                self.assertEqual(disc_resp.status_code, 200)
                self.assertEqual(disc_resp.json()["status"], AppState.DISCONNECTED)
        finally:
            api_mod.controller = orig_controller

    def test_main_app_initializes_tap_and_watchdog_lifecycle(self):
        import main_app
        from core.updater.runner import StartupResult
        from web.backend import api as web_api

        class FakeResp:
            status_code = 200

        class FakeServer:
            should_exit = False

        orig_actions = dict(web_api._window_actions)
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
                 patch("core.vpn.adapter.ensure_tap_interface") as mock_tap, \
                 patch.object(web_api.controller, "start_watchdog") as mock_start_wd, \
                 patch.object(web_api.controller, "stop_watchdog") as mock_stop_wd, \
                 patch("webview.create_window"), \
                 patch("webview.start"), \
                 patch("main_app.os._exit") as mock_exit:
                main_app.main()

            mock_tap.assert_called_once_with(web_api.controller.push_log)
            mock_start_wd.assert_called_once()
            mock_stop_wd.assert_called_once()
            mock_exit.assert_called_once_with(0)
        finally:
            web_api._window_actions.clear()
            web_api._window_actions.update(orig_actions)

    def test_main_app_duplicate_instance_does_not_register_emergency_cleanup(self):
        import main_app
        from core.updater.runner import StartupResult

        with patch("main_app.ctypes.windll.shell32.IsUserAnAdmin", return_value=1), \
             patch("main_app.WinFormsSplash"), \
             patch("main_app.run_startup_gate", return_value=StartupResult(proceed=True)), \
             patch("main_app.check_single_instance", return_value=False), \
             patch("main_app.atexit.register") as mock_atexit_register, \
             patch("main_app.emergency_cleanup") as mock_cleanup, \
             patch("core.common.add_defender_exclusion") as mock_defender, \
             patch("core.routing.proxy.ensure_3proxy_ready") as mock_3proxy:
            with self.assertRaises(SystemExit) as ctx:
                main_app.main()

        self.assertEqual(ctx.exception.code, 0)
        mock_atexit_register.assert_not_called()
        mock_cleanup.assert_not_called()
        mock_defender.assert_not_called()
        mock_3proxy.assert_not_called()

    def test_user_disconnect_and_new_connect_during_watchdog_reload_does_not_hijack(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._state["state"] = AppState.CONNECTED
            ctrl._state["host"] = "dropped_kr"
            ctrl._state["mode"] = "proxy"
            ctrl._state["browser"] = "msedge.exe"
            ctrl._desired_connected = True
            ctrl._session_id = 5

        reload_started = threading.Event()
        allow_reload_finish = threading.Event()

        def slow_reload():
            reload_started.set()
            allow_reload_finish.wait(timeout=2)
            return [{"hostname": "backup_kr", "reachable": True}]

        with patch("web.backend.controller.check_vpn_status", return_value=False), \
             patch("web.backend.controller.add_to_blacklist"), \
             patch("web.backend.controller.default_supervisor.stop_routing"), \
             patch("web.backend.controller.clean_old_profiles"), \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", create=True), \
             patch("core.vpn.adapter.flush_dns_cache", return_value=True, create=True), \
             patch.object(ctrl, "reload_servers", side_effect=slow_reload), \
             patch("web.backend.controller.load_config", return_value={"blacklist": {}, "last_connected": None}), \
             patch("web.backend.controller.create_and_connect") as mock_connect:
            t = threading.Thread(target=ctrl.run_watchdog_step, daemon=True)
            t.start()
            try:
                self.assertTrue(reload_started.wait(timeout=2))
                ctrl.cancel_or_disconnect(async_mode=False)
                manual_sid = ctrl.begin_connect(["manual_kr"], "proxy", "chrome.exe")
            finally:
                allow_reload_finish.set()
                t.join(timeout=2)

        st = ctrl.get_status()
        self.assertEqual(st["state"], AppState.CONNECTING)
        self.assertEqual(st["browser"], "chrome.exe")
        self.assertEqual(ctrl._session_id, manual_sid)
        mock_connect.assert_not_called()

    def test_watchdog_no_backup_servers_sets_disconnected_error(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._state["state"] = AppState.CONNECTED
            ctrl._state["host"] = "dropped_kr"
            ctrl._state["mode"] = "proxy"
            ctrl._state["browser"] = "msedge.exe"
            ctrl._desired_connected = True
            ctrl._session_id = 5

        with patch("web.backend.controller.check_vpn_status", return_value=False), \
             patch("web.backend.controller.add_to_blacklist"), \
             patch("web.backend.controller.default_supervisor.stop_routing"), \
             patch("web.backend.controller.clean_old_profiles"), \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", create=True), \
             patch("core.vpn.adapter.flush_dns_cache", return_value=True, create=True), \
             patch.object(ctrl, "reload_servers", return_value=[{"hostname": "dropped_kr", "reachable": True}]), \
             patch("web.backend.controller.load_config", return_value={"blacklist": {}, "last_connected": None}):
            ctrl.run_watchdog_step()

        st = ctrl.get_status()
        self.assertEqual(st["state"], AppState.DISCONNECTED)
        self.assertFalse(st["healthy"])
        self.assertFalse(ctrl._desired_connected)
        self.assertIsNotNone(st["last_error"])

    def test_push_log_cross_thread_delivery_to_async_subscriber(self):
        import asyncio

        ctrl = ConnectionController()
        received = []

        async def run_async_check():
            q: asyncio.Queue = asyncio.Queue()
            ctrl.subscribe_logs(q)
            t = threading.Thread(target=ctrl.push_log, args=("hello from worker",), daemon=True)
            t.start()
            msg = await asyncio.wait_for(q.get(), timeout=2.0)
            received.append(msg)
            ctrl.unsubscribe_logs(q)
            t.join(timeout=2)

        asyncio.run(run_async_check())
        self.assertEqual(len(received), 1)
        self.assertIn("hello from worker", received[0])

    def test_get_status_does_not_hold_lock_during_health_checks(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._state["state"] = AppState.CONNECTED
            ctrl._state["mode"] = "proxy"
            ctrl._desired_connected = True
            ctrl._session_id = 4

        other_thread_acquired = []

        def fake_is_healthy():
            result = []

            def try_lock():
                acquired = ctrl._lock.acquire(blocking=False)
                result.append(acquired)
                if acquired:
                    ctrl._lock.release()

            t = threading.Thread(target=try_lock, daemon=True)
            t.start()
            t.join(timeout=1)
            other_thread_acquired.extend(result)
            return True

        with patch("web.backend.controller.check_vpn_status", return_value=True), \
             patch("web.backend.controller.default_supervisor.is_healthy", side_effect=fake_is_healthy):
            st = ctrl.get_status()

        self.assertTrue(st["healthy"])
        self.assertEqual(other_thread_acquired, [True])

    def test_reload_servers_serializes_concurrent_calls(self):
        ctrl = ConnectionController()
        active = 0
        max_active = 0
        counter_lock = threading.Lock()
        first_entered = threading.Event()

        def slow_fetch(log_cb=print):
            nonlocal active, max_active
            with counter_lock:
                active += 1
                max_active = max(max_active, active)
                first_entered.set()
            time.sleep(0.15)
            with counter_lock:
                active -= 1
            return [{"hostname": "kr1", "reachable": True}]

        with patch("web.backend.controller.get_korea_servers_from_web", side_effect=slow_fetch):
            t1 = threading.Thread(target=ctrl.reload_servers, daemon=True)
            t2 = threading.Thread(target=ctrl.reload_servers, daemon=True)
            t1.start()
            self.assertTrue(first_entered.wait(timeout=1))
            t2.start()
            t1.join(timeout=2)
            t2.join(timeout=2)

        self.assertEqual(max_active, 1)

    def test_watchdog_sets_reconnecting_before_cleanup_and_recovers_on_reload_error(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._state["state"] = AppState.CONNECTED
            ctrl._state["host"] = "dropped_kr"
            ctrl._state["mode"] = "proxy"
            ctrl._state["browser"] = "msedge.exe"
            ctrl._desired_connected = True
            ctrl._session_id = 5

        observed_states = []

        def fake_stop_routing(log_cb=print):
            observed_states.append(("stop_routing", ctrl.get_status()["state"]))

        def failing_reload():
            observed_states.append(("reload_servers", ctrl.get_status()["state"]))
            raise RuntimeError("vpngate unreachable")

        with patch("web.backend.controller.check_vpn_status", return_value=False), \
             patch("web.backend.controller.add_to_blacklist"), \
             patch("web.backend.controller.default_supervisor.stop_routing", side_effect=fake_stop_routing), \
             patch("web.backend.controller.clean_old_profiles"), \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", create=True), \
             patch("core.vpn.adapter.flush_dns_cache", return_value=True, create=True), \
             patch.object(ctrl, "reload_servers", side_effect=failing_reload):
            ctrl.run_watchdog_step()

        self.assertEqual(
            observed_states,
            [("stop_routing", AppState.RECONNECTING), ("reload_servers", AppState.RECONNECTING)],
        )
        st = ctrl.get_status()
        self.assertEqual(st["state"], AppState.DISCONNECTED)
        self.assertFalse(st["healthy"])
        self.assertFalse(ctrl._desired_connected)
        self.assertIn("vpngate unreachable", st["last_error"])

    def test_begin_connect_reconnecting_rejects_superseding_session_and_watchdog_holds_lock(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._desired_connected = True
            ctrl._session_id = 7
            ctrl._state["state"] = AppState.CONNECTED

        with self.assertRaises(RuntimeError):
            ctrl.begin_connect(["backup_kr"], "proxy", "msedge.exe", reconnecting=True, expected_session_id=5)

        with ctrl._lock:
            ctrl._state["state"] = AppState.CONNECTING
        with self.assertRaises(RuntimeError):
            ctrl.begin_connect(["backup_kr"], "proxy", "msedge.exe", reconnecting=True)

        # Verify run_watchdog_step holds _lock across session check and begin_connect
        ctrl2 = ConnectionController()
        with ctrl2._lock:
            ctrl2._state["state"] = AppState.CONNECTED
            ctrl2._state["host"] = "dropped_kr"
            ctrl2._state["mode"] = "proxy"
            ctrl2._state["browser"] = "msedge.exe"
            ctrl2._desired_connected = True
            ctrl2._session_id = 9

        lock_held_during_begin_connect = []
        orig_begin_connect = ctrl2.begin_connect

        def spy_begin_connect(*args, **kwargs):
            res = []

            def try_lock():
                acquired = ctrl2._lock.acquire(blocking=False)
                res.append(not acquired)
                if acquired:
                    ctrl2._lock.release()

            t = threading.Thread(target=try_lock, daemon=True)
            t.start()
            t.join(timeout=1)
            lock_held_during_begin_connect.extend(res)
            return orig_begin_connect(*args, **kwargs)

        with patch("web.backend.controller.check_vpn_status", return_value=False), \
             patch("web.backend.controller.add_to_blacklist"), \
             patch("web.backend.controller.default_supervisor.stop_routing"), \
             patch("web.backend.controller.clean_old_profiles"), \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", create=True), \
             patch("core.vpn.adapter.flush_dns_cache", return_value=True, create=True), \
             patch.object(ctrl2, "reload_servers", return_value=[{"hostname": "backup_kr", "reachable": True}]), \
             patch("web.backend.controller.load_config", return_value={"blacklist": {}, "last_connected": None}), \
             patch.object(ctrl2, "begin_connect", side_effect=spy_begin_connect), \
             patch.object(ctrl2, "_run_connection_task"):
            ctrl2.run_watchdog_step()

        self.assertEqual(lock_held_during_begin_connect, [True])

    def test_tap_interface_failure_sets_healthy_false(self):
        ctrl = ConnectionController()
        sid = ctrl.begin_connect(["kr1"], "proxy", "msedge.exe")
        with patch("web.backend.controller.ensure_tap_interface", return_value=False):
            ctrl._run_connection_task(["kr1"], "proxy", "msedge.exe", session_id=sid)

        st = ctrl.get_status()
        self.assertEqual(st["state"], AppState.DISCONNECTED)
        self.assertFalse(st["healthy"])
        self.assertFalse(ctrl._desired_connected)
        self.assertEqual(st["last_error"], "Card mạng AutoKoreaVPN chưa sẵn sàng.")

    def test_watchdog_skips_cleanup_when_superseded_after_blacklist(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._state["state"] = AppState.CONNECTED
            ctrl._state["host"] = "dropped_kr"
            ctrl._state["mode"] = "proxy"
            ctrl._state["browser"] = "msedge.exe"
            ctrl._desired_connected = True
            ctrl._session_id = 5

        cleanup_states = []

        def fake_stop_routing(log_cb=print):
            cleanup_states.append((ctrl._session_id, ctrl._state["state"]))

        def hijack_during_blacklist(host, reason):
            ctrl.cancel_or_disconnect(async_mode=False)
            ctrl.begin_connect(["fresh_kr"], "proxy", "msedge.exe")

        with patch("web.backend.controller.check_vpn_status", return_value=False), \
             patch("web.backend.controller.add_to_blacklist", side_effect=hijack_during_blacklist), \
             patch("web.backend.controller.default_supervisor.stop_routing", side_effect=fake_stop_routing), \
             patch("web.backend.controller.clean_old_profiles"), \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", create=True), \
             patch("core.vpn.adapter.flush_dns_cache", return_value=True, create=True):
            ctrl.run_watchdog_step()

        # Only the explicit cancel_or_disconnect should have triggered stop_routing (while DISCONNECTING),
        # never the stale watchdog thread after begin_connect started session 7 (CONNECTING).
        self.assertEqual(cleanup_states, [(6, AppState.DISCONNECTING)])
        st = ctrl.get_status()
        self.assertEqual(st["state"], AppState.CONNECTING)
        self.assertEqual(ctrl._session_id, 7)

    def test_push_log_survives_non_utf8_stdout_and_delivers_to_subscribers(self):
        import asyncio
        import io

        ctrl = ConnectionController()
        strict_ascii = io.TextIOWrapper(io.BytesIO(), encoding="ascii", errors="strict")

        async def run_check():
            q: asyncio.Queue = asyncio.Queue()
            ctrl.subscribe_logs(q)
            try:
                with patch.object(sys, "stdout", strict_ascii):
                    ctrl.push_log("⏳ Đang tải danh sách máy chủ từ VPN Gate...")
                msg = await asyncio.wait_for(q.get(), timeout=1.0)
                self.assertIn("Đang tải danh sách máy chủ", msg)
            finally:
                ctrl.unsubscribe_logs(q)

        asyncio.run(run_check())

    def test_hook_verification_failure_refuses_connected_cleans_up_and_does_not_blacklist(self):
        ctrl = ConnectionController()
        blacklisted = []
        cleanups = []

        with patch("web.backend.controller.ensure_tap_interface", return_value=True), \
             patch("web.backend.controller.create_and_connect", return_value=(True, "AutoKoreaVPN")) as mock_connect, \
             patch("web.backend.controller.get_interface_ip", return_value="10.211.1.11"), \
             patch("web.backend.controller.default_supervisor.start_routing", return_value=True), \
             patch("web.backend.controller.default_supervisor.stop_routing", side_effect=lambda cb: cleanups.append("stop_routing")), \
             patch("web.backend.controller.default_supervisor.verify_hook_end_to_end", return_value=(False, "Browser bypassed proxy"), create=True), \
             patch("core.vpn.adapter.get_default_route_interface", return_value="Ethernet", create=True), \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", side_effect=lambda *a, **k: cleanups.append("routes"), create=True), \
             patch("core.vpn.adapter.flush_dns_cache", side_effect=lambda: cleanups.append("dns") or True, create=True), \
             patch("web.backend.controller.clean_old_profiles", side_effect=lambda cb: cleanups.append("profiles")), \
             patch("web.backend.controller.verify_socks5_kr_egress", return_value=(True, "218.52.95.131", "KR", "OK")), \
             patch("web.backend.controller.add_to_blacklist", side_effect=lambda h, r: blacklisted.append((h, r))), \
             patch("web.backend.controller.set_last_connected") as mock_set_last:
            sid = ctrl.begin_connect(["healthy_kr", "backup_kr"], "proxy", "msedge.exe")
            ctrl._run_connection_task(["healthy_kr", "backup_kr"], "proxy", "msedge.exe", session_id=sid)

        st = ctrl.get_status()
        self.assertEqual(st["state"], AppState.DISCONNECTED)
        self.assertIsNone(st["host"])
        self.assertIsNone(st["vpn_ip"])
        self.assertIsNone(st["egress_ip"])
        self.assertFalse(st["healthy"])
        self.assertIn("Chế độ Hook (Proxifier) không hoạt động thực tế", st["last_error"])
        self.assertIn("Browser bypassed proxy", st["last_error"])
        self.assertEqual(blacklisted, [])
        self.assertEqual(mock_connect.call_count, 1)
        # First stop_routing is the pre-connect reset; followed by all 4 _cleanup_network steps
        self.assertEqual(cleanups, ["stop_routing", "stop_routing", "profiles", "routes", "dns"])
        mock_set_last.assert_not_called()

    def test_default_route_hijack_in_proxy_mode_re_enforces_configure_tap_interface(self):
        ctrl = ConnectionController()

        with patch("web.backend.controller.ensure_tap_interface", return_value=True), \
             patch("web.backend.controller.create_and_connect", return_value=(True, "AutoKoreaVPN")), \
             patch("web.backend.controller.get_interface_ip", return_value="10.211.1.11"), \
             patch("web.backend.controller.default_supervisor.start_routing", return_value=True), \
             patch("web.backend.controller.default_supervisor.stop_routing"), \
             patch("web.backend.controller.default_supervisor.verify_hook_end_to_end", return_value=(True, "OK"), create=True), \
             patch("core.vpn.adapter.get_default_route_interface", return_value="AutoKoreaVPN", create=True), \
             patch("core.vpn.adapter.configure_tap_interface", return_value=True, create=True) as mock_cfg_tap, \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", create=True), \
             patch("core.vpn.adapter.flush_dns_cache", return_value=True, create=True), \
             patch("web.backend.controller.clean_old_profiles"), \
             patch("web.backend.controller.verify_socks5_kr_egress", return_value=(True, "218.52.95.131", "KR", "OK")), \
             patch("web.backend.controller.set_last_connected"):
            sid = ctrl.begin_connect(["healthy_kr"], "proxy", "msedge.exe")
            ctrl._run_connection_task(["healthy_kr"], "proxy", "msedge.exe", session_id=sid)

        mock_cfg_tap.assert_called_once_with("AutoKoreaVPN", proxy_mode=True, log_cb=ctrl.push_log)
        st = ctrl.get_status()
        self.assertEqual(st["state"], AppState.CONNECTED)
        self.assertEqual(st["egress_ip"], "218.52.95.131")

    def test_disconnect_resets_state_even_when_cleanup_network_raises(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._state.update({
                "state": AppState.CONNECTED,
                "host": "kr1",
                "vpn_ip": "10.211.1.9",
                "egress_ip": "218.52.95.10",
                "healthy": False,
            })
            ctrl._desired_connected = True
            ctrl._session_id = 3

        with patch.object(ctrl, "_cleanup_network", side_effect=RuntimeError("cleanup boom")):
            result = ctrl.cancel_or_disconnect(async_mode=False)

        self.assertEqual(result, AppState.DISCONNECTED)
        st = ctrl.get_status()
        self.assertEqual(st["state"], AppState.DISCONNECTED)
        self.assertIsNone(st["host"])
        self.assertIsNone(st["vpn_ip"])
        self.assertIsNone(st["egress_ip"])
        self.assertTrue(st["healthy"])

    def test_cleanup_network_isolates_partial_failures(self):
        ctrl = ConnectionController()
        calls = []

        def fail_stop(cb):
            calls.append("stop_routing")
            raise RuntimeError("stop failed")

        def fail_profiles(cb):
            calls.append("clean_old_profiles")
            raise RuntimeError("profiles failed")

        def fail_routes(*args, **kwargs):
            calls.append("cleanup_stale_vpn_routes")
            raise RuntimeError("routes failed")

        def ok_dns():
            calls.append("flush_dns_cache")
            return True

        with patch("web.backend.controller.default_supervisor.stop_routing", side_effect=fail_stop), \
             patch("web.backend.controller.clean_old_profiles", side_effect=fail_profiles), \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", side_effect=fail_routes, create=True), \
             patch("core.vpn.adapter.flush_dns_cache", side_effect=ok_dns, create=True):
            ctrl._cleanup_network()

        self.assertEqual(
            calls,
            ["stop_routing", "clean_old_profiles", "cleanup_stale_vpn_routes", "flush_dns_cache"],
        )

    def test_concurrent_cancel_during_start_routing_cleans_up_and_never_leaves_connected(self):
        ctrl = ConnectionController()
        routing_started = threading.Event()
        allow_routing_finish = threading.Event()
        events = []
        events_lock = threading.Lock()

        def slow_start_routing(vpn_name, browsers, log_cb, vpn_ip=None):
            with events_lock:
                events.append("start_routing_enter")
            routing_started.set()
            allow_routing_finish.wait(timeout=2.0)
            with events_lock:
                events.append("start_routing_exit")
            return True

        def spy_stop_routing(log_cb=print):
            with events_lock:
                events.append("stop_routing")

        with patch("web.backend.controller.ensure_tap_interface", return_value=True), \
             patch("web.backend.controller.create_and_connect", return_value=(True, "AutoKoreaVPN")), \
             patch("web.backend.controller.get_interface_ip", return_value="10.211.1.11"), \
             patch("web.backend.controller.default_supervisor.start_routing", side_effect=slow_start_routing), \
             patch("web.backend.controller.default_supervisor.stop_routing", side_effect=spy_stop_routing), \
             patch("web.backend.controller.clean_old_profiles"), \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", create=True), \
             patch("core.vpn.adapter.flush_dns_cache", return_value=True, create=True), \
             patch("web.backend.controller.verify_socks5_kr_egress") as mock_verify:
            sid = ctrl.begin_connect(["kr1"], "proxy", "msedge.exe")
            t_conn = threading.Thread(
                target=ctrl._run_connection_task,
                args=(["kr1"], "proxy", "msedge.exe", sid),
                daemon=True,
            )
            t_conn.start()
            self.assertTrue(routing_started.wait(timeout=2.0))

            t_disc = threading.Thread(
                target=lambda: ctrl.cancel_or_disconnect(async_mode=False),
                daemon=True,
            )
            t_disc.start()
            try:
                # Give disconnect thread time to mark DISCONNECTING and block on _network_lock
                deadline = time.perf_counter() + 1.0
                while ctrl._state["state"] != AppState.DISCONNECTING and time.perf_counter() < deadline:
                    time.sleep(0.01)
                time.sleep(0.05)
                with events_lock:
                    # Disconnect cleanup must stay blocked while start_routing holds _network_lock
                    enter_idx = events.index("start_routing_enter")
                    stop_while_routing = "stop_routing" in events[enter_idx:]
            finally:
                allow_routing_finish.set()
                t_conn.join(timeout=2.0)
                t_disc.join(timeout=2.0)

        self.assertFalse(stop_while_routing)
        self.assertEqual(ctrl.get_status()["state"], AppState.DISCONNECTED)
        self.assertFalse(ctrl._desired_connected)
        mock_verify.assert_not_called()
        # stop_routing from disconnect must occur strictly after start_routing exited
        last_stop_idx = len(events) - 1 - events[::-1].index("stop_routing")
        self.assertGreater(last_stop_idx, events.index("start_routing_exit"))

    def test_watchdog_detects_openvpn_non_connected_mgmt_state_and_fails_over(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._state.update({
                "state": AppState.CONNECTED,
                "host": "stalled_kr",
                "vpn_ip": "10.211.1.12",
                "mode": "proxy",
                "browser": "msedge.exe",
            })
            ctrl._desired_connected = True
            ctrl._session_id = 5

        blacklisted = []
        with patch("web.backend.controller.check_vpn_status", return_value=True), \
             patch("web.backend.controller.default_supervisor.is_healthy", return_value=True), \
             patch("core.vpn.openvpn.query_openvpn_mgmt_state", return_value="RECONNECTING,init_instance", create=True), \
             patch("web.backend.controller.add_to_blacklist", side_effect=lambda h, r: blacklisted.append((h, r))), \
             patch.object(ctrl, "_cleanup_network"), \
             patch.object(ctrl, "reload_servers", return_value=[{"hostname": "backup_kr", "reachable": True}]), \
             patch("web.backend.controller.load_config", return_value={"blacklist": {}, "last_connected": None}), \
             patch.object(ctrl, "_run_connection_task") as mock_reconnect:
            ctrl.run_watchdog_step()

        self.assertEqual(blacklisted, [("stalled_kr", "OpenVPN state: RECONNECTING,init_instance")])
        mock_reconnect.assert_called_once()
        self.assertEqual(mock_reconnect.call_args[0][0], ["backup_kr"])

    def test_watchdog_short_circuits_deep_checks_when_fast_check_fails(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._state.update({
                "state": AppState.CONNECTED,
                "host": "dropped_kr",
                "vpn_ip": "10.211.1.12",
                "mode": "proxy",
                "browser": "msedge.exe",
            })
            ctrl._desired_connected = True
            ctrl._session_id = 5

        with patch("web.backend.controller.check_vpn_status", return_value=False), \
             patch("core.vpn.openvpn.query_openvpn_mgmt_state", create=True) as mock_mgmt, \
             patch("core.vpn.egress.verify_socks5_liveness", create=True) as mock_live, \
             patch("web.backend.controller.add_to_blacklist"), \
             patch.object(ctrl, "_cleanup_network"), \
             patch.object(ctrl, "reload_servers", return_value=[]), \
             patch("web.backend.controller.load_config", return_value={"blacklist": {}, "last_connected": None}):
            ctrl.run_watchdog_step()

        mock_mgmt.assert_not_called()
        mock_live.assert_not_called()

    def test_watchdog_recovers_tap_ip_drift_via_restart_3proxy_only(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._state.update({
                "state": AppState.CONNECTED,
                "host": "kr_drift",
                "vpn_ip": "10.211.1.10",
                "mode": "proxy",
                "browser": "msedge.exe",
                "healthy": True,
            })
            ctrl._desired_connected = True
            ctrl._session_id = 6
            ctrl._last_deep_check_ts = time.monotonic()

        with patch("web.backend.controller.check_vpn_status", return_value=True), \
             patch("web.backend.controller.default_supervisor.is_healthy", return_value=True), \
             patch("core.vpn.openvpn.query_openvpn_mgmt_state", return_value="CONNECTED,SUCCESS", create=True), \
             patch("web.backend.controller.get_interface_ip", return_value="10.211.1.99"), \
             patch("web.backend.controller.default_supervisor.restart_3proxy_only", return_value=True, create=True) as mock_restart, \
             patch("web.backend.controller.add_to_blacklist") as mock_bl:
            ctrl.run_watchdog_step()

        mock_restart.assert_called_once_with("10.211.1.99", ctrl.push_log)
        mock_bl.assert_not_called()
        st = ctrl.get_status()
        self.assertEqual(st["state"], AppState.CONNECTED)
        self.assertEqual(st["vpn_ip"], "10.211.1.99")

    def test_watchdog_fails_over_when_restart_3proxy_only_fails_after_ip_drift(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._state.update({
                "state": AppState.CONNECTED,
                "host": "kr_drift",
                "vpn_ip": "10.211.1.10",
                "mode": "proxy",
                "browser": "msedge.exe",
            })
            ctrl._desired_connected = True
            ctrl._session_id = 6

        blacklisted = []
        with patch("web.backend.controller.check_vpn_status", return_value=True), \
             patch("web.backend.controller.default_supervisor.is_healthy", return_value=True), \
             patch("core.vpn.openvpn.query_openvpn_mgmt_state", return_value="CONNECTED,SUCCESS", create=True), \
             patch("web.backend.controller.get_interface_ip", return_value="10.211.1.99"), \
             patch("web.backend.controller.default_supervisor.restart_3proxy_only", return_value=False, create=True), \
             patch("web.backend.controller.add_to_blacklist", side_effect=lambda h, r: blacklisted.append((h, r))), \
             patch.object(ctrl, "_cleanup_network"), \
             patch.object(ctrl, "reload_servers", return_value=[{"hostname": "backup_kr", "reachable": True}]), \
             patch("web.backend.controller.load_config", return_value={"blacklist": {}, "last_connected": None}), \
             patch.object(ctrl, "_run_connection_task") as mock_reconnect:
            ctrl.run_watchdog_step()

        self.assertEqual(blacklisted, [("kr_drift", "3proxy restart failed after IP drift")])
        mock_reconnect.assert_called_once()

    def test_watchdog_deep_liveness_tolerates_one_failure_and_fails_over_on_second(self):
        ctrl = ConnectionController()
        ctrl.deep_check_interval_sec = 30.0
        with ctrl._lock:
            ctrl._state.update({
                "state": AppState.CONNECTED,
                "host": "zombie_kr",
                "vpn_ip": "10.211.1.15",
                "mode": "proxy",
                "browser": "msedge.exe",
                "healthy": True,
            })
            ctrl._desired_connected = True
            ctrl._session_id = 8
            ctrl._last_deep_check_ts = 100.0

        blacklisted = []
        with patch("web.backend.controller.check_vpn_status", return_value=True), \
             patch("web.backend.controller.default_supervisor.is_healthy", return_value=True), \
             patch("core.vpn.openvpn.query_openvpn_mgmt_state", return_value="CONNECTED,SUCCESS", create=True), \
             patch("web.backend.controller.get_interface_ip", return_value="10.211.1.15"), \
             patch("core.vpn.egress.verify_socks5_liveness", return_value=(False, None, None, "timeout"), create=True) as mock_live, \
             patch("web.backend.controller.add_to_blacklist", side_effect=lambda h, r: blacklisted.append((h, r))), \
             patch.object(ctrl, "_cleanup_network"), \
             patch.object(ctrl, "reload_servers", return_value=[{"hostname": "fresh_kr", "reachable": True}]), \
             patch("web.backend.controller.load_config", return_value={"blacklist": {}, "last_connected": None}), \
             patch.object(ctrl, "_run_connection_task") as mock_reconnect:
            # First deep check at t=131 (>= 30s): 1st failure -> healthy=False, no failover yet
            with patch("web.backend.controller.time.monotonic", return_value=131.0):
                ctrl.run_watchdog_step()
            self.assertEqual(mock_live.call_count, 1)
            self.assertFalse(ctrl._state["healthy"])
            self.assertEqual(ctrl._state["state"], AppState.CONNECTED)
            self.assertEqual(ctrl._consecutive_deep_failures, 1)
            mock_reconnect.assert_not_called()

            # At t=139 (8s later < 10s retry interval): deep check skipped
            with patch("web.backend.controller.time.monotonic", return_value=139.0):
                ctrl.run_watchdog_step()
            self.assertEqual(mock_live.call_count, 1)
            mock_reconnect.assert_not_called()

            # At t=142 (11s later >= 10s retry interval): 2nd consecutive failure -> zombie failover!
            with patch("web.backend.controller.time.monotonic", return_value=142.0):
                ctrl.run_watchdog_step()
            self.assertEqual(mock_live.call_count, 2)
            self.assertEqual(ctrl._consecutive_deep_failures, 0)
            self.assertEqual(blacklisted, [("zombie_kr", "Tunnel stalled / zombie")])
            mock_reconnect.assert_called_once()

    def test_watchdog_global_mode_uses_direct_liveness_and_recovers_healthy(self):
        ctrl = ConnectionController()
        ctrl.deep_check_interval_sec = 30.0
        with ctrl._lock:
            ctrl._state.update({
                "state": AppState.CONNECTED,
                "host": "global_kr",
                "vpn_ip": "10.211.1.20",
                "mode": "global",
                "browser": "msedge.exe",
                "healthy": False,
            })
            ctrl._desired_connected = True
            ctrl._session_id = 9
            ctrl._last_deep_check_ts = 10.0
            ctrl._consecutive_deep_failures = 1

        with patch("web.backend.controller.check_vpn_status", return_value=True), \
             patch("core.vpn.openvpn.query_openvpn_mgmt_state", return_value="CONNECTED,SUCCESS", create=True), \
             patch("web.backend.controller.get_interface_ip", return_value="10.211.1.20"), \
             patch("core.vpn.egress.verify_direct_liveness", return_value=(True, "1.2.3.4", "KR", "OK"), create=True) as mock_direct, \
             patch("web.backend.controller.time.monotonic", return_value=25.0):
            ctrl.run_watchdog_step()

        mock_direct.assert_called_once_with(timeout=4.0)
        self.assertEqual(ctrl._consecutive_deep_failures, 0)
        self.assertTrue(ctrl._state["healthy"])

    def test_push_log_drops_oldest_on_full_bounded_queue_without_unsubscribing(self):
        import asyncio

        ctrl = ConnectionController()

        async def run_check():
            q: asyncio.Queue = asyncio.Queue(maxsize=2)
            ctrl.subscribe_logs(q)
            try:
                ctrl.push_log("msg-1")
                ctrl.push_log("msg-2")
                ctrl.push_log("msg-3")
                # Let call_soon_threadsafe callbacks run
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                self.assertIn(q, ctrl._log_subscribers)
                items = [q.get_nowait(), q.get_nowait()]
                self.assertTrue(q.empty())
                self.assertIn("msg-2", items[0])
                self.assertIn("msg-3", items[1])
            finally:
                ctrl.unsubscribe_logs(q)

        asyncio.run(run_check())

    def test_main_app_emergency_cleanup_cleans_routes_and_flushes_dns(self):
        import main_app

        calls = []
        with patch("core.routing.supervisor.default_supervisor.stop_routing", side_effect=lambda cb: calls.append("stop")), \
             patch("core.vpn.openvpn.clean_old_profiles", side_effect=lambda cb: calls.append("profiles")), \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", side_effect=lambda *a, **k: calls.append("routes"), create=True), \
             patch("core.vpn.adapter.flush_dns_cache", side_effect=lambda: calls.append("dns") or True, create=True):
            main_app.emergency_cleanup()

        self.assertEqual(calls, ["stop", "profiles", "routes", "dns"])

    def test_get_status_preserves_watchdog_degraded_healthy_false(self):
        ctrl = ConnectionController()
        with ctrl._lock:
            ctrl._state.update({
                "state": AppState.CONNECTED,
                "host": "zombie_kr",
                "mode": "proxy",
                "healthy": False,
            })
            ctrl._desired_connected = True
            ctrl._session_id = 4
            ctrl._consecutive_deep_failures = 1

        with patch("web.backend.controller.check_vpn_status", return_value=True), \
             patch("web.backend.controller.default_supervisor.is_healthy", return_value=True):
            st = ctrl.get_status()

        self.assertFalse(st["healthy"])

    def test_cancel_during_verify_hook_end_to_end_passes_cancel_check_and_lock(self):
        ctrl = ConnectionController()
        captured = {}

        def fake_verify_hook(**kwargs):
            captured.update(kwargs)
            ctrl.cancel_or_disconnect(async_mode=False)
            self.assertTrue(kwargs["cancel_check"]())
            return (False, "Cancelled")

        with patch("web.backend.controller.ensure_tap_interface", return_value=True), \
             patch("web.backend.controller.create_and_connect", return_value=(True, "AutoKoreaVPN")), \
             patch("web.backend.controller.get_interface_ip", return_value="10.211.1.11"), \
             patch("web.backend.controller.default_supervisor.start_routing", return_value=True), \
             patch("web.backend.controller.default_supervisor.stop_routing"), \
             patch("web.backend.controller.default_supervisor.verify_hook_end_to_end", side_effect=fake_verify_hook, create=True), \
             patch("core.vpn.adapter.get_default_route_interface", return_value="Ethernet", create=True), \
             patch("core.vpn.adapter.cleanup_stale_vpn_routes", create=True), \
             patch("core.vpn.adapter.flush_dns_cache", return_value=True, create=True), \
             patch("web.backend.controller.clean_old_profiles"), \
             patch("web.backend.controller.verify_socks5_kr_egress", return_value=(True, "218.52.95.131", "KR", "OK")):
            sid = ctrl.begin_connect(["kr1"], "proxy", "msedge.exe")
            ctrl._run_connection_task(["kr1"], "proxy", "msedge.exe", session_id=sid)

        self.assertIs(captured.get("recovery_lock"), ctrl._network_lock)
        self.assertTrue(callable(captured.get("cancel_check")))
        self.assertEqual(ctrl.get_status()["state"], AppState.DISCONNECTED)


if __name__ == "__main__":
    unittest.main()

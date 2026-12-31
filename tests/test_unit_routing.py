import unittest
import os
import sys
import io
import json
import socket
import subprocess
import tempfile
import threading
import xml.etree.ElementTree as ET
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.routing.proxifier import (
    HOOK_PROBE_EXE_NAME,
    PROXIFIER_EXIT_CMD_ID,
    generate_direct_passthrough_profile,
    generate_proxifier_profile,
    inject_registry_license,
    stop_proxifier,
    verify_proxifier_hook_active,
)
from core.routing.proxy import is_proxy_socket_alive, start_3proxy, stop_3proxy
from core.routing.supervisor import RouteSupervisor


class TestUnitRouting(unittest.TestCase):
    def test_profile_generation(self):
        ppx = generate_proxifier_profile(10800, ["msedge.exe", "chrome.exe", "msedge.exe"])
        root = ET.fromstring(ppx)
        self.assertEqual(root.tag, "ProxifierProfile")
        self.assertEqual(root.attrib.get("version"), "102")
        self.assertEqual(root.attrib.get("product_minver"), "400")
        self.assertIn("10800", ppx)
        self.assertIn("STOVE_Isolation", ppx)
        self.assertIn("Game_Direct", ppx)
        self.assertIn("trgame.exe", ppx)
        self.assertIn("msedge.exe", ppx)
        self.assertIn("chrome.exe", ppx)
        self.assertIn('mode="mode_block_443"', ppx)
        self.assertIn('<ProcessOtherUsers enabled="true" />', ppx)
        self.assertIn('<ConnectionLoopDetection enabled="true" resolve="true" />', ppx)
        self.assertIn('<HandleDirectConnections enabled="false" />', ppx)
        self.assertIn('<ProcessServices enabled="false" />', ppx)
        self.assertIn("<ExclusionList", ppx)
        self.assertIn("127.0.0.1", ppx)
        self.assertIn(HOOK_PROBE_EXE_NAME, ppx)
        self.assertEqual(HOOK_PROBE_EXE_NAME, "akvpn_hook_probe.exe")
        self.assertIn("msedgewebview2.exe", ppx)
        self.assertIn("pythonw.exe", ppx)
        self.assertIn("AutoKoreaVPN.exe", ppx)
        self.assertIn("python.exe", ppx)
        self.assertEqual(ppx.count("msedge.exe"), 1)

    def test_direct_passthrough_profile_generation(self):
        ppx = generate_direct_passthrough_profile()
        root = ET.fromstring(ppx)
        self.assertEqual(root.tag, "ProxifierProfile")
        self.assertEqual(root.attrib.get("version"), "102")
        self.assertEqual(root.attrib.get("product_minver"), "400")
        self.assertIn('<AutoModeDetection enabled="false" />', ppx)
        self.assertIn('<ViaProxy enabled="false" />', ppx)
        self.assertIn('<HandleDirectConnections enabled="false" />', ppx)
        self.assertIn('<ProcessOtherUsers enabled="true" />', ppx)
        self.assertIn('<ProcessServices enabled="false" />', ppx)
        self.assertIn('<Udp mode="mode_bypass" />', ppx)
        proxy_list = root.find("ProxyList")
        self.assertIsNotNone(proxy_list)
        self.assertEqual(len(list(proxy_list)), 0)
        rules = root.findall("./RuleList/Rule")
        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0].findtext("Name"), "Default")
        self.assertEqual(rules[0].find("Action").attrib.get("type"), "Direct")

    def test_registry_license(self):
        ok = inject_registry_license(lambda m: None)
        self.assertTrue(ok)

    def test_socket_check_closed_port(self):
        # Cổng 59999 chưa mở phải trả về False, không văng ngoại lệ
        alive = is_proxy_socket_alive(port=59999, timeout=0.2)
        self.assertFalse(alive)

    def test_is_proxy_socket_alive_validates_socks5_handshake(self):
        def serve(response_bytes, hang=False, split_reply=False):
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            received = {}
            done = threading.Event()

            def worker():
                try:
                    conn, _ = srv.accept()
                    with conn:
                        conn.settimeout(1.0)
                        try:
                            received["greeting"] = conn.recv(3)
                        except Exception:
                            received["greeting"] = b""
                        if hang:
                            done.wait(timeout=1.5)
                        elif split_reply:
                            conn.sendall(response_bytes[:1])
                            threading.Event().wait(0.03)
                            conn.sendall(response_bytes[1:])
                        else:
                            conn.sendall(response_bytes)
                finally:
                    srv.close()

            t = threading.Thread(target=worker, daemon=True)
            t.start()
            return port, received, done, t

        # Valid SOCKS5 NO-AUTH reply (including split 1+1 bytes)
        port, received, done, t = serve(b"\x05\x00", split_reply=True)
        try:
            self.assertTrue(is_proxy_socket_alive(port=port, timeout=0.8))
            t.join(timeout=1.0)
            self.assertEqual(received.get("greeting"), b"\x05\x01\x00")
        finally:
            done.set()

        # Hung/deadlocked socket accepting TCP without replying
        port, _received, done, t = serve(b"", hang=True)
        try:
            self.assertFalse(is_proxy_socket_alive(port=port, timeout=0.2))
        finally:
            done.set()
            t.join(timeout=1.0)

        # Wrong reply bytes
        port, _received, done, t = serve(b"\x05\xff")
        try:
            self.assertFalse(is_proxy_socket_alive(port=port, timeout=0.5))
            t.join(timeout=1.0)
        finally:
            done.set()

    def test_supervisor_initial_state(self):
        sup = RouteSupervisor()
        self.assertIsNone(sup.proxy_process)
        self.assertIsNone(sup.proxifier_process)
        self.assertFalse(sup.is_healthy())

    def test_is_healthy_requires_driver_running(self):
        sup = RouteSupervisor(proxy_port=10800)
        with patch("core.routing.supervisor.is_proxy_socket_alive", return_value=True), \
             patch("core.routing.supervisor.is_process_running", return_value=True), \
             patch("core.routing.supervisor.is_proxifier_driver_running", return_value=False):
            self.assertFalse(sup.is_healthy())

        with patch("core.routing.supervisor.is_proxy_socket_alive", return_value=True), \
             patch("core.routing.supervisor.is_process_running", return_value=True), \
             patch("core.routing.supervisor.is_proxifier_driver_running", return_value=True):
            self.assertTrue(sup.is_healthy())

    def test_start_routing_uses_passed_vpn_ip_without_adapter_poll(self):
        sup = RouteSupervisor(proxy_port=10800)
        log_cb = lambda m: None
        with patch("core.routing.supervisor.get_interface_ip") as mock_get_ip, \
             patch("core.routing.supervisor.start_3proxy", return_value=(False, None)) as mock_start_3proxy:
            ok = sup.start_routing("AutoKoreaVPN", ["msedge.exe"], log_cb=log_cb, vpn_ip="10.211.1.99")
        self.assertFalse(ok)
        mock_get_ip.assert_not_called()
        mock_start_3proxy.assert_called_once_with("10.211.1.99", port=10800, log_cb=log_cb)

    def test_start_routing_aborts_on_blocking_dialog(self):
        sup = RouteSupervisor(proxy_port=10800)
        logs = []
        mock_proxy_proc = MagicMock()
        mock_proxifier_proc = MagicMock()

        with tempfile.TemporaryDirectory() as tmp_home, \
             patch.dict(os.environ, {"USERPROFILE": tmp_home}, clear=False), \
             patch("core.routing.supervisor.start_3proxy", return_value=(True, mock_proxy_proc)), \
             patch("core.routing.supervisor.ensure_proxifier_ready", return_value=r"C:\Program Files\Proxifier\Proxifier.exe"), \
             patch("core.routing.supervisor.subprocess.Popen", return_value=mock_proxifier_proc), \
             patch("core.routing.supervisor.detect_proxifier_blocking_dialog", return_value="Proxifier Service Error"), \
             patch.object(sup, "stop_routing") as mock_stop:
            ok = sup.start_routing("AutoKoreaVPN", ["msedge.exe"], log_cb=logs.append, vpn_ip="10.211.1.99")

        self.assertFalse(ok)
        mock_stop.assert_called_once_with(logs.append)
        self.assertTrue(any("Proxifier Service Error" in m for m in logs))

    def test_stop_proxifier_skips_taskkill_when_not_running(self):
        with patch("core.routing.proxifier.is_process_running", return_value=False) as mock_running, \
             patch("core.routing.proxifier.subprocess.run") as mock_run:
            stop_proxifier()

        mock_run.assert_not_called()
        self.assertEqual(mock_running.call_count, 2)

    def test_stop_proxifier_graceful_exit_skips_taskkill(self):
        # Proxifier.exe: True (initial) -> True (poll 1) -> False (exited cleanly) -> False (check before fallback)
        # WinSystemHelper.exe: False
        running_sequence = iter([True, True, False, False, False])

        with patch("core.routing.proxifier.is_process_running", side_effect=lambda name: next(running_sequence)), \
             patch("core.routing.proxifier._write_direct_passthrough_profile", return_value=r"C:\tmp\direct_passthrough.ppx"), \
             patch("core.routing.proxifier._send_proxifier_graceful_exit", return_value=True) as mock_graceful, \
             patch("core.routing.proxifier.subprocess.run") as mock_run, \
             patch("core.routing.proxifier.time.sleep") as mock_sleep:
            stop_proxifier(proxifier_exe=r"C:\Program Files\Proxifier\Proxifier.exe")

        mock_graceful.assert_called_once()
        mock_sleep.assert_called_once_with(0.05)
        self.assertEqual(mock_run.call_count, 1)
        self.assertEqual(
            mock_run.call_args[0][0],
            [r"C:\Program Files\Proxifier\Proxifier.exe", r"C:\tmp\direct_passthrough.ppx", "silent-load"],
        )
        self.assertEqual(PROXIFIER_EXIT_CMD_ID, 32831)

    def test_stop_proxifier_falls_back_to_taskkill_when_hung(self):
        calls = []

        def fake_running(name):
            if name == "WinSystemHelper.exe":
                return False
            calls.append(name)
            # Stay running until taskkill has been executed
            return len(calls) < 100

        run_cmds = []
        def fake_run(cmd, **kwargs):
            run_cmds.append(cmd)
            if cmd[0] == "taskkill":
                calls.extend([name for name in ["Proxifier.exe"] * 100])
            return MagicMock(returncode=0)

        # Control perf_counter so graceful poll exits quickly after 2 iterations
        clock = [0.0]
        def fake_clock():
            val = clock[0]
            clock[0] += 1.2
            return val

        with patch("core.routing.proxifier.is_process_running", side_effect=fake_running), \
             patch("core.routing.proxifier._write_direct_passthrough_profile", return_value=r"C:\tmp\direct_passthrough.ppx"), \
             patch("core.routing.proxifier._send_proxifier_graceful_exit", return_value=True) as mock_graceful, \
             patch("core.routing.proxifier.subprocess.run", side_effect=fake_run), \
             patch("core.routing.proxifier.time.perf_counter", side_effect=fake_clock), \
             patch("core.routing.proxifier.time.sleep"):
            stop_proxifier(proxifier_exe=r"C:\Program Files\Proxifier\Proxifier.exe")

        mock_graceful.assert_called_once()
        self.assertTrue(any(cmd[0] == "taskkill" and "Proxifier.exe" in cmd for cmd in run_cmds))

    def test_stop_routing_order_and_preserves_user_profiles(self):
        sup = RouteSupervisor(proxy_port=10800)
        sup.proxifier_exe = r"C:\Program Files\Proxifier\Proxifier.exe"
        sup.proxy_process = MagicMock()
        sup.proxifier_process = MagicMock()
        order = []

        with tempfile.TemporaryDirectory() as tmp_root:
            tmp_home = os.path.join(tmp_root, "home")
            tmp_appdata = os.path.join(tmp_root, "appdata")
            tmp_temp = os.path.join(tmp_root, "temp")
            docs_dir = os.path.join(tmp_home, "Documents", "AutoKoreaVPN")
            bridge_dir = os.path.join(tmp_temp, "AutoKoreaVPN_Bridge")
            p4_dir = os.path.join(tmp_appdata, "Proxifier4", "Profiles")
            p_dir = os.path.join(tmp_appdata, "Proxifier", "Profiles")
            for d in (docs_dir, bridge_dir, p4_dir, p_dir):
                os.makedirs(d, exist_ok=True)

            docs_tr = os.path.join(docs_dir, "talesrunner.ppx")
            docs_dp = os.path.join(docs_dir, "direct_passthrough.ppx")
            temp_dp = os.path.join(bridge_dir, "direct_passthrough.ppx")
            p4_tr = os.path.join(p4_dir, "TalesRunner.ppx")
            p4_user = os.path.join(p4_dir, "custom_user.ppx")
            p_tr = os.path.join(p_dir, "talesrunner.ppx")
            p_user = os.path.join(p_dir, "work.ppx")
            for fp in (docs_tr, docs_dp, temp_dp, p4_tr, p4_user, p_tr, p_user):
                with open(fp, "w", encoding="utf-8") as f:
                    f.write("<x/>")

            with patch.dict(os.environ, {"USERPROFILE": tmp_home, "APPDATA": tmp_appdata}, clear=False), \
                 patch("core.routing.supervisor.tempfile.gettempdir", return_value=tmp_temp), \
                 patch("core.routing.supervisor.stop_proxifier", side_effect=lambda exe=None: order.append(("proxifier", exe))), \
                 patch("core.routing.supervisor.stop_3proxy", side_effect=lambda proc=None: order.append(("3proxy", proc))):
                sup.stop_routing(log_cb=lambda m: None)

            self.assertEqual(order[0][0], "proxifier")
            self.assertEqual(order[0][1], r"C:\Program Files\Proxifier\Proxifier.exe")
            self.assertEqual(order[1][0], "3proxy")
            self.assertIsNone(sup.proxy_process)
            self.assertIsNone(sup.proxifier_process)
            self.assertFalse(os.path.exists(docs_tr))
            self.assertFalse(os.path.exists(docs_dp))
            self.assertFalse(os.path.exists(temp_dp))
            self.assertFalse(os.path.exists(p4_tr))
            self.assertFalse(os.path.exists(p_tr))
            self.assertTrue(os.path.exists(p4_user))
            self.assertTrue(os.path.exists(p_user))

    def test_start_3proxy_fails_fast_on_early_exit(self):
        mock_proc = MagicMock()
        mock_proc.poll.return_value = 1
        mock_proc.stderr = io.BytesIO(b"bind error")

        with patch("core.routing.proxy.ensure_3proxy_ready", return_value=True), \
             patch("core.routing.proxy.stop_3proxy"), \
             patch("core.routing.proxy.subprocess.Popen", return_value=mock_proc), \
             patch("core.routing.proxy.is_proxy_socket_alive") as mock_alive:
            ok, proc = start_3proxy("10.211.1.99", port=10800, log_cb=lambda m: None)

        self.assertFalse(ok)
        self.assertIsNone(proc)
        mock_alive.assert_not_called()

    def test_start_3proxy_config_devnull_and_drains_stderr(self):
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        stderr_stream = io.BytesIO(b"x" * 8192)
        mock_proc.stderr = stderr_stream
        captured = {}

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            with open(cmd[1], "r", encoding="utf-8") as f:
                captured["cfg"] = f.read()
            return mock_proc

        with patch("core.routing.proxy.ensure_3proxy_ready", return_value=True), \
             patch("core.routing.proxy.stop_3proxy"), \
             patch("core.routing.proxy.subprocess.Popen", side_effect=fake_popen), \
             patch("core.routing.proxy.is_proxy_socket_alive", return_value=True) as mock_alive, \
             patch("core.routing.proxy.time.sleep") as mock_sleep:
            ok, proc = start_3proxy("10.211.1.99", port=10800, log_cb=lambda m: None)

        self.assertTrue(ok)
        self.assertIs(proc, mock_proc)
        mock_alive.assert_called_once_with(port=10800, timeout=0.3)
        mock_sleep.assert_not_called()
        cfg = captured["cfg"]
        self.assertIn("maxconn 2048", cfg)
        self.assertIn("timeouts 1 5 30 60 180 600 15 60", cfg)
        self.assertIn("allow *", cfg)
        self.assertLess(cfg.index("auth none"), cfg.index("allow *"))
        self.assertLess(cfg.index("allow *"), cfg.index("nolog"))
        self.assertEqual(captured["kwargs"].get("stdin"), subprocess.DEVNULL)
        self.assertEqual(captured["kwargs"].get("stdout"), subprocess.DEVNULL)
        self.assertEqual(captured["kwargs"].get("stderr"), subprocess.PIPE)

        # Wait briefly for daemon thread to drain and close stderr
        import time
        deadline = time.perf_counter() + 1.0
        while not stderr_stream.closed and time.perf_counter() < deadline:
            time.sleep(0.01)
        self.assertTrue(stderr_stream.closed)

    def test_start_3proxy_succeeds_immediately_when_socket_alive(self):
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        mock_proc.stderr = io.BytesIO(b"")

        with patch("core.routing.proxy.ensure_3proxy_ready", return_value=True), \
             patch("core.routing.proxy.stop_3proxy"), \
             patch("core.routing.proxy.subprocess.Popen", return_value=mock_proc), \
             patch("core.routing.proxy.is_proxy_socket_alive", return_value=True) as mock_alive, \
             patch("core.routing.proxy.time.sleep") as mock_sleep:
            ok, proc = start_3proxy("10.211.1.99", port=10800, log_cb=lambda m: None)

        self.assertTrue(ok)
        self.assertIs(proc, mock_proc)
        mock_alive.assert_called_once_with(port=10800, timeout=0.3)
        mock_sleep.assert_not_called()

    def test_stop_3proxy_terminates_proc_before_taskkill(self):
        mock_proc = MagicMock()
        mock_proc.poll.side_effect = [None, 0]
        with patch("core.routing.proxy.is_process_running", return_value=False), \
             patch("core.routing.proxy.subprocess.run") as mock_run:
            stop_3proxy(mock_proc)
        mock_proc.terminate.assert_called_once()
        mock_run.assert_not_called()

    def test_verify_proxifier_hook_active(self):
        # Matching KR IP
        ok_res = MagicMock(returncode=0, stdout=json.dumps({"ip": "1.2.3.4", "country": "KR"}))
        with patch("core.routing.proxifier._ensure_hook_probe_exe", return_value=r"C:\tmp\akvpn_hook_probe.exe"), \
             patch("core.routing.proxifier.subprocess.run", return_value=ok_res):
            ok, ip, cc, reason = verify_proxifier_hook_active(expected_kr_ip="1.2.3.4", timeout=3.0)
        self.assertTrue(ok)
        self.assertEqual((ip, cc), ("1.2.3.4", "KR"))

        # Non-KR leak
        leak_res = MagicMock(returncode=0, stdout=json.dumps({"ip": "8.8.8.8", "country_code": "VN"}))
        with patch("core.routing.proxifier._ensure_hook_probe_exe", return_value=r"C:\tmp\akvpn_hook_probe.exe"), \
             patch("core.routing.proxifier.subprocess.run", return_value=leak_res):
            ok, ip, cc, reason = verify_proxifier_hook_active(expected_kr_ip="1.2.3.4", timeout=3.0)
        self.assertFalse(ok)
        self.assertEqual((ip, cc), ("8.8.8.8", "VN"))
        self.assertIn("8.8.8.8/VN", reason)

        # Mismatched KR IP
        mismatch_res = MagicMock(returncode=0, stdout=json.dumps({"ip": "5.6.7.8", "countryCode": "KR"}))
        with patch("core.routing.proxifier._ensure_hook_probe_exe", return_value=r"C:\tmp\akvpn_hook_probe.exe"), \
             patch("core.routing.proxifier.subprocess.run", return_value=mismatch_res):
            ok, ip, cc, reason = verify_proxifier_hook_active(expected_kr_ip="1.2.3.4", timeout=3.0)
        self.assertFalse(ok)
        self.assertEqual((ip, cc), ("5.6.7.8", "KR"))
        self.assertIn("1.2.3.4", reason)

        # All endpoints timeout/error includes blocking dialog title
        err_res = MagicMock(returncode=28, stdout="", stderr="timeout")
        with patch("core.routing.proxifier._ensure_hook_probe_exe", return_value=r"C:\tmp\akvpn_hook_probe.exe"), \
             patch("core.routing.proxifier.subprocess.run", return_value=err_res), \
             patch("core.routing.proxifier.detect_proxifier_blocking_dialog", return_value="License Expired"):
            ok, ip, cc, reason = verify_proxifier_hook_active(expected_kr_ip="1.2.3.4", timeout=3.0)
        self.assertFalse(ok)
        self.assertIsNone(ip)
        self.assertIn("License Expired", reason)

    def test_verify_hook_end_to_end_self_heal_and_double_failure(self):
        sup = RouteSupervisor(proxy_port=10800)
        sup.proxifier_exe = r"C:\Program Files\Proxifier\Proxifier.exe"
        sup.last_target_browsers = ["msedge.exe"]

        # Attempt 1 fails, self-heal succeeds, attempt 2 passes
        with patch("core.routing.supervisor.verify_proxifier_hook_active", side_effect=[
                 (False, "8.8.8.8", "VN", "leak"),
                 (True, "1.2.3.4", "KR", "OK"),
             ]), \
             patch("core.routing.supervisor.stop_proxifier") as mock_stop_px, \
             patch("core.routing.supervisor.ensure_proxifier_driver_running", return_value=True), \
             patch("core.routing.supervisor.prepare_proxifier_registry", return_value=True), \
             patch("core.routing.supervisor.detect_proxifier_blocking_dialog", return_value=None), \
             patch("core.routing.supervisor.is_proxifier_driver_running", return_value=True), \
             patch.object(sup, "_write_and_launch_proxifier", return_value=(True, "")):
            ok, msg = sup.verify_hook_end_to_end(expected_kr_ip="1.2.3.4", log_cb=lambda m: None)
        self.assertTrue(ok)
        self.assertEqual(msg, "OK")
        mock_stop_px.assert_called_once_with(r"C:\Program Files\Proxifier\Proxifier.exe")

        # Both attempts fail -> diagnostic reason returned
        with patch("core.routing.supervisor.verify_proxifier_hook_active", side_effect=[
                 (False, None, None, "probe1 timeout"),
                 (False, "9.9.9.9", "US", "probe2 leak"),
             ]), \
             patch("core.routing.supervisor.stop_proxifier"), \
             patch("core.routing.supervisor.ensure_proxifier_driver_running", return_value=True), \
             patch("core.routing.supervisor.prepare_proxifier_registry", return_value=True), \
             patch("core.routing.supervisor.detect_proxifier_blocking_dialog", return_value="Trial Dialog"), \
             patch("core.routing.supervisor.is_proxifier_driver_running", return_value=False), \
             patch.object(sup, "_write_and_launch_proxifier", return_value=(True, "")):
            ok, msg = sup.verify_hook_end_to_end(expected_kr_ip="1.2.3.4", log_cb=lambda m: None)
        self.assertFalse(ok)
        self.assertIn("probe2 leak", msg)
        self.assertIn("Trial Dialog", msg)

    def test_verify_hook_end_to_end_aborts_without_mutating_when_cancelled_and_uses_lock(self):
        sup = RouteSupervisor(proxy_port=10800)
        sup.proxifier_exe = r"C:\Program Files\Proxifier\Proxifier.exe"
        sup.last_target_browsers = ["msedge.exe"]

        cancelled = {"flag": False}

        def cancel_after_probe1(**kwargs):
            cancelled["flag"] = True
            return (False, "8.8.8.8", "VN", "leak")

        with patch("core.routing.supervisor.verify_proxifier_hook_active", side_effect=cancel_after_probe1), \
             patch("core.routing.supervisor.stop_proxifier") as mock_stop_px, \
             patch.object(sup, "_write_and_launch_proxifier") as mock_launch:
            ok, msg = sup.verify_hook_end_to_end(
                expected_kr_ip="1.2.3.4",
                log_cb=lambda m: None,
                cancel_check=lambda: cancelled["flag"],
            )
        self.assertFalse(ok)
        self.assertEqual(msg, "Cancelled")
        mock_stop_px.assert_not_called()
        mock_launch.assert_not_called()

        # Verify recovery_lock is held during stop_proxifier / launch
        lock = threading.RLock()
        held = []

        def spy_stop(exe):
            def check():
                acq = lock.acquire(blocking=False)
                held.append(not acq)
                if acq:
                    lock.release()
            t = threading.Thread(target=check, daemon=True)
            t.start()
            t.join(timeout=1)

        with patch("core.routing.supervisor.verify_proxifier_hook_active", side_effect=[
                 (False, "8.8.8.8", "VN", "leak"),
                 (True, "1.2.3.4", "KR", "OK"),
             ]), \
             patch("core.routing.supervisor.stop_proxifier", side_effect=spy_stop), \
             patch("core.routing.supervisor.ensure_proxifier_driver_running", return_value=True), \
             patch("core.routing.supervisor.prepare_proxifier_registry", return_value=True), \
             patch("core.routing.supervisor.detect_proxifier_blocking_dialog", return_value=None), \
             patch("core.routing.supervisor.is_proxifier_driver_running", return_value=True), \
             patch.object(sup, "_write_and_launch_proxifier", return_value=(True, "")):
            ok, msg = sup.verify_hook_end_to_end(
                expected_kr_ip="1.2.3.4",
                log_cb=lambda m: None,
                cancel_check=lambda: False,
                recovery_lock=lock,
            )
        self.assertTrue(ok)
        self.assertEqual(msg, "OK")
        self.assertEqual(held, [True])

    def test_is_proxifier_driver_running_prefers_win32_and_falls_back_to_sc(self):
        from core.routing.proxifier import is_proxifier_driver_running

        with patch("core.routing.proxifier._is_proxifier_driver_running_win32", return_value=True), \
             patch("core.routing.proxifier.subprocess.run") as mock_run:
            self.assertTrue(is_proxifier_driver_running())
        mock_run.assert_not_called()

        with patch("core.routing.proxifier._is_proxifier_driver_running_win32", side_effect=OSError("scm fail")), \
             patch("core.routing.proxifier.subprocess.run", return_value=MagicMock(stdout="STATE : 4 RUNNING")) as mock_run:
            self.assertTrue(is_proxifier_driver_running())
        mock_run.assert_called_once()

    def test_restart_3proxy_only(self):
        sup = RouteSupervisor(proxy_port=10800)
        old_proc = MagicMock()
        new_proc = MagicMock()
        sup.proxy_process = old_proc

        with patch("core.routing.supervisor.stop_3proxy") as mock_stop, \
             patch("core.routing.supervisor.start_3proxy", return_value=(True, new_proc)) as mock_start, \
             patch("core.routing.supervisor.is_proxy_socket_alive", return_value=True):
            ok = sup.restart_3proxy_only("10.211.2.50", log_cb=lambda m: None)

        self.assertTrue(ok)
        mock_stop.assert_called_once_with(old_proc)
        mock_start.assert_called_once()
        self.assertEqual(mock_start.call_args[0][0], "10.211.2.50")
        self.assertIs(sup.proxy_process, new_proc)
        self.assertEqual(sup.last_vpn_ip, "10.211.2.50")


if __name__ == "__main__":
    unittest.main()

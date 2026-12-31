import base64
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.vpn.openvpn import (
    MGMT_PORT,
    build_ovpn_config_lines,
    check_vpn_status,
    clean_old_profiles,
    create_and_connect,
    query_openvpn_mgmt_state,
)
from core.vpn.egress import (
    EGRESS_ENDPOINTS,
    verify_direct_liveness,
    verify_socks5_kr_egress,
    verify_socks5_liveness,
)


class TestOpenVpnAndEgress(unittest.TestCase):
    def test_build_ovpn_config_lines_proxy_vs_global(self):
        sample_raw = "client\ndev tun\nproto tcp\nremote 1.2.3.4 995\n"

        proxy_lines = build_ovpn_config_lines(sample_raw, is_proxy_mode=True)
        proxy_text = "\n".join(proxy_lines)
        self.assertIn(f"management 127.0.0.1 {MGMT_PORT}", proxy_text)
        self.assertIn("remap-usr1 SIGTERM", proxy_text)
        self.assertIn("route-nopull", proxy_text)
        self.assertIn("block-ipv6", proxy_text)
        self.assertNotIn("redirect-gateway def1 bypass-dhcp", proxy_text)

        global_lines = build_ovpn_config_lines(sample_raw, is_proxy_mode=False)
        global_text = "\n".join(global_lines)
        self.assertIn("redirect-gateway def1 bypass-dhcp", global_text)
        self.assertIn("dhcp-option DNS 8.8.8.8", global_text)
        self.assertNotIn("route-nopull", global_text)

    def test_build_ovpn_config_lines_strips_conflicting_directives(self):
        sample_raw = (
            "# comment\n"
            "; another comment\n"
            "client\n"
            "dev tun\n"
            "windows-driver wintun\n"
            'dev-node "OldNode"\n'
            "management 127.0.0.1 9999\n"
            "route-nopull\n"
            "redirect-gateway def1\n"
            "remote 1.2.3.4 443\n"
        )
        global_lines = build_ovpn_config_lines(sample_raw, is_proxy_mode=False)
        self.assertNotIn("# comment", global_lines)
        self.assertNotIn("; another comment", global_lines)
        self.assertNotIn("dev tun", global_lines)
        self.assertNotIn("windows-driver wintun", global_lines)
        self.assertNotIn('dev-node "OldNode"', global_lines)
        self.assertNotIn("management 127.0.0.1 9999", global_lines)
        self.assertNotIn("route-nopull", global_lines)
        self.assertNotIn("redirect-gateway def1", global_lines)
        self.assertIn("remote 1.2.3.4 443", global_lines)
        self.assertIn("redirect-gateway def1 bypass-dhcp", global_lines)

    def test_clean_old_profiles_skips_when_not_running(self):
        with patch("core.vpn.openvpn.is_process_running", return_value=False), \
             patch("core.vpn.openvpn.socket.create_connection") as mock_sock, \
             patch("core.vpn.openvpn.subprocess.run") as mock_run:
            clean_old_profiles(log_cb=lambda m: None)
        mock_sock.assert_not_called()
        mock_run.assert_not_called()

    def test_clean_old_profiles_graceful_mgmt_shutdown(self):
        mock_conn = MagicMock()
        mock_ctx = MagicMock()
        mock_ctx.__enter__.return_value = mock_conn
        mock_ctx.__exit__.return_value = False

        with patch("core.vpn.openvpn.is_process_running", side_effect=[True, False]), \
             patch("core.vpn.openvpn.socket.create_connection", return_value=mock_ctx) as mock_sock, \
             patch("core.vpn.openvpn.flush_dns_cache") as mock_flush, \
             patch("core.vpn.openvpn.subprocess.run") as mock_run:
            clean_old_profiles(log_cb=lambda m: None)

        mock_sock.assert_called_once_with(("127.0.0.1", MGMT_PORT), timeout=0.4)
        mock_conn.sendall.assert_called_once_with(b"signal SIGTERM\n")
        mock_run.assert_not_called()
        mock_flush.assert_called_once()

    def test_clean_old_profiles_falls_back_to_taskkill_on_mgmt_error(self):
        with patch("core.vpn.openvpn.is_process_running", side_effect=[True, False]), \
             patch("core.vpn.openvpn.socket.create_connection", side_effect=OSError("refused")), \
             patch("core.vpn.openvpn.cleanup_stale_vpn_routes") as mock_cleanup, \
             patch("core.vpn.openvpn.flush_dns_cache") as mock_flush, \
             patch("core.vpn.openvpn.subprocess.run") as mock_run:
            clean_old_profiles(log_cb=lambda m: None)

        mock_run.assert_called_once()
        self.assertEqual(mock_run.call_args[0][0], ["taskkill", "/F", "/IM", "openvpn.exe"])
        mock_cleanup.assert_called_once()
        mock_flush.assert_called_once()

    def test_check_vpn_status_delegates_to_is_process_running(self):
        with patch("core.vpn.openvpn.is_process_running", return_value=True) as mock_chk:
            self.assertTrue(check_vpn_status())
        mock_chk.assert_called_once_with("openvpn.exe")

    def test_build_ovpn_config_lines_strips_keepalive_and_injects_pull_filters(self):
        raw = (
            "client\n"
            "persist-tun\n"
            "persist-key\n"
            "resolv-retry infinite\n"
            "keepalive 10 60\n"
            "ping 5\n"
            "ping-restart 120\n"
            "ping-exit 60\n"
            "inactive 300\n"
            "verb 5\n"
            "redirect-gateway def1\n"
            "dhcp-option DNS 1.1.1.1\n"
            "remote 1.2.3.4 443\n"
        )
        proxy_lines = build_ovpn_config_lines(raw, is_proxy_mode=True)
        for bad in (
            "persist-tun",
            "persist-key",
            "resolv-retry infinite",
            "keepalive 10 60",
            "ping 5",
            "ping-restart 120",
            "ping-exit 60",
            "inactive 300",
            "verb 5",
            "redirect-gateway def1",
            "dhcp-option DNS 1.1.1.1",
        ):
            self.assertNotIn(bad, proxy_lines)
        for good in (
            "resolv-retry 10",
            'pull-filter ignore "ping"',
            'pull-filter ignore "keepalive"',
            'pull-filter ignore "ping-restart"',
            "ping 10",
            "ping-exit 30",
            "verb 3",
        ):
            self.assertIn(good, proxy_lines)

        global_lines = build_ovpn_config_lines(raw, is_proxy_mode=False)
        self.assertNotIn("persist-tun", global_lines)
        self.assertNotIn("keepalive 10 60", global_lines)
        self.assertIn("resolv-retry 10", global_lines)
        self.assertIn("ping 10", global_lines)
        self.assertIn("ping-exit 30", global_lines)
        self.assertIn("dhcp-option DNS 8.8.8.8", global_lines)
        self.assertIn("route-metric 1", global_lines)

    def test_query_openvpn_mgmt_state(self):
        def _mock_sock(chunks):
            conn = MagicMock()
            conn.recv.side_effect = chunks
            ctx = MagicMock()
            ctx.__enter__.return_value = conn
            ctx.__exit__.return_value = False
            return ctx, conn

        ctx, conn = _mock_sock([b">INFO:OpenVPN\r\n1700000000,CONNECTED,", b"SUCCESS,10.211.1.11,1.2.3.4\r\nEND\r\n"])
        with patch("core.vpn.openvpn.socket.create_connection", return_value=ctx):
            self.assertEqual(query_openvpn_mgmt_state(timeout=0.3), "CONNECTED,SUCCESS")
        conn.sendall.assert_called_once_with(b"state\n")

        ctx, _ = _mock_sock([b"1700000000,RECONNECTING,ping-restart,,\r\nEND\r\n"])
        with patch("core.vpn.openvpn.socket.create_connection", return_value=ctx):
            self.assertEqual(query_openvpn_mgmt_state(), "RECONNECTING")

        ctx, _ = _mock_sock([b"1700000000,CONNECTED,ERROR,,\r\nEND\r\n"])
        with patch("core.vpn.openvpn.socket.create_connection", return_value=ctx):
            self.assertEqual(query_openvpn_mgmt_state(), "CONNECTED")

        with patch("core.vpn.openvpn.socket.create_connection", side_effect=OSError("refused")):
            self.assertIsNone(query_openvpn_mgmt_state())

    def test_check_vpn_status_deep(self):
        with patch("core.vpn.openvpn.is_process_running", return_value=False), \
             patch("core.vpn.openvpn.query_openvpn_mgmt_state") as mock_mgmt, \
             patch("core.vpn.openvpn.is_interface_connected") as mock_if:
            self.assertFalse(check_vpn_status("AutoKoreaVPN", deep=True))
            mock_mgmt.assert_not_called()
            mock_if.assert_not_called()

        with patch("core.vpn.openvpn.is_process_running", return_value=True), \
             patch("core.vpn.openvpn.query_openvpn_mgmt_state", return_value="RECONNECTING"), \
             patch("core.vpn.openvpn.is_interface_connected", return_value=True):
            self.assertFalse(check_vpn_status("AutoKoreaVPN", deep=True))

        with patch("core.vpn.openvpn.is_process_running", return_value=True), \
             patch("core.vpn.openvpn.query_openvpn_mgmt_state", return_value="CONNECTED,SUCCESS"), \
             patch("core.vpn.openvpn.is_interface_connected", return_value=False):
            self.assertFalse(check_vpn_status("AutoKoreaVPN", deep=True))

        with patch("core.vpn.openvpn.is_process_running", return_value=True), \
             patch("core.vpn.openvpn.query_openvpn_mgmt_state", return_value="CONNECTED,SUCCESS"), \
             patch("core.vpn.openvpn.is_interface_connected", return_value=True):
            self.assertTrue(check_vpn_status("AutoKoreaVPN", deep=True))

        with patch("core.vpn.openvpn.is_process_running", return_value=True), \
             patch("core.vpn.openvpn.query_openvpn_mgmt_state", return_value=None), \
             patch("core.vpn.openvpn.is_interface_connected", return_value=True):
            self.assertTrue(check_vpn_status("AutoKoreaVPN", deep=True))

    def test_clean_old_profiles_waits_3s_graceful_before_taskkill(self):
        clock = {"t": 0.0}

        def fake_perf():
            return clock["t"]

        def fake_sleep(dt):
            clock["t"] += dt

        def fake_running_exits_at_1_2s(name):
            return clock["t"] < 1.2

        mock_ctx = MagicMock()
        mock_ctx.__enter__.return_value = MagicMock()
        mock_ctx.__exit__.return_value = False

        with patch("core.vpn.openvpn.is_process_running", side_effect=fake_running_exits_at_1_2s), \
             patch("core.vpn.openvpn.time.perf_counter", side_effect=fake_perf), \
             patch("core.vpn.openvpn.time.sleep", side_effect=fake_sleep), \
             patch("core.vpn.openvpn.socket.create_connection", return_value=mock_ctx), \
             patch("core.vpn.openvpn.flush_dns_cache") as mock_flush, \
             patch("core.vpn.openvpn.cleanup_stale_vpn_routes") as mock_cleanup, \
             patch("core.vpn.openvpn.subprocess.run") as mock_run:
            clean_old_profiles(log_cb=lambda m: None)

        mock_run.assert_not_called()
        mock_cleanup.assert_not_called()
        mock_flush.assert_called_once()

        # Now process hangs past 3.0s -> taskkill + stale route cleanup + flush
        clock["t"] = 0.0
        with patch("core.vpn.openvpn.is_process_running", return_value=True), \
             patch("core.vpn.openvpn.time.perf_counter", side_effect=fake_perf), \
             patch("core.vpn.openvpn.time.sleep", side_effect=fake_sleep), \
             patch("core.vpn.openvpn.socket.create_connection", return_value=mock_ctx), \
             patch("core.vpn.openvpn.flush_dns_cache") as mock_flush, \
             patch("core.vpn.openvpn.cleanup_stale_vpn_routes") as mock_cleanup, \
             patch("core.vpn.openvpn.subprocess.run") as mock_run:
            clean_old_profiles(log_cb=lambda m: None)

        mock_run.assert_called_once()
        mock_cleanup.assert_called_once()
        mock_flush.assert_called_once()

    def test_create_and_connect_configures_tap_devnull_and_bounds_queue(self):
        events = []
        post_gate = threading.Event()
        drained = threading.Event()
        captured_queues = []
        real_queue = queue.Queue

        def track_queue(*args, **kwargs):
            q = real_queue(*args, **kwargs)
            captured_queues.append(q)
            return q

        class FakeStdout:
            def __init__(self):
                self._idx = 0

            def readline(self):
                if self._idx == 0:
                    self._idx += 1
                    return b"Initialization Sequence Completed\n"
                if self._idx == 1:
                    post_gate.wait(timeout=2.0)
                if self._idx <= 100:
                    self._idx += 1
                    return f"post line {self._idx}\n".encode()
                drained.set()
                return b""

            def close(self):
                pass

        fake_proc = MagicMock()
        fake_proc.stdout = FakeStdout()
        fake_proc.poll.return_value = None

        def fake_cfg(alias, proxy_mode=True, log_cb=print):
            events.append(("configure", alias, proxy_mode))
            return True

        def fake_popen(*args, **kwargs):
            events.append(("popen", kwargs.get("stdin")))
            return fake_proc

        ovpn_b64 = base64.b64encode(b"client\nremote 1.2.3.4 443\n").decode()
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch("core.vpn.openvpn.BIN_DIR", tmpdir), \
             patch("core.vpn.openvpn._CACHED_SERVERS", {"test-kr": ovpn_b64}), \
             patch("core.vpn.openvpn.clean_old_profiles"), \
             patch("core.vpn.openvpn.configure_tap_interface", side_effect=fake_cfg), \
             patch("core.vpn.openvpn.subprocess.Popen", side_effect=fake_popen), \
             patch("core.vpn.openvpn.queue.Queue", side_effect=track_queue), \
             patch("core.vpn.openvpn.set_last_connected") as mock_last:
            ok, iface = create_and_connect("test-kr", log_cb=lambda m: None, is_proxy_mode=True)
            post_gate.set()
            drained.wait(timeout=2.0)

        self.assertTrue(ok)
        self.assertEqual(iface, "AutoKoreaVPN")
        mock_last.assert_called_once_with("test-kr")
        self.assertEqual(events[0], ("configure", "AutoKoreaVPN", True))
        self.assertEqual(events[1], ("popen", subprocess.DEVNULL))
        self.assertEqual(len(captured_queues), 1)
        self.assertTrue(captured_queues[0].empty())

    def test_verify_socks5_kr_egress_accepts_kr_and_rejects_non_kr(self):
        kr_resp = MagicMock()
        kr_resp.status_code = 200
        kr_resp.json.return_value = {"ip": "218.52.95.131", "country": "KR"}

        with patch("core.vpn.egress.requests.get", return_value=kr_resp):
            ok, ip, cc, reason = verify_socks5_kr_egress(proxy_port=10800, log_cb=lambda m: None)
        self.assertTrue(ok)
        self.assertEqual(ip, "218.52.95.131")
        self.assertEqual(cc, "KR")

        jp_resp = MagicMock()
        jp_resp.status_code = 200
        jp_resp.json.return_value = {"ip": "126.1.2.3", "country": "JP"}

        with patch("core.vpn.egress.requests.get", return_value=jp_resp):
            ok_jp, _, cc_jp, _ = verify_socks5_kr_egress(proxy_port=10800, log_cb=lambda m: None)
        self.assertFalse(ok_jp)
        self.assertEqual(cc_jp, "JP")

    def test_verify_socks5_kr_egress_fallback_and_failure(self):
        bad_resp = MagicMock()
        bad_resp.status_code = 503

        good_resp = MagicMock()
        good_resp.status_code = 200
        good_resp.json.return_value = {"query": "211.1.2.3", "country_code": "kr"}

        with patch("core.vpn.egress.requests.get", side_effect=[bad_resp, good_resp]) as mock_get:
            ok, ip, cc, reason = verify_socks5_kr_egress(proxy_port=10801, timeout=3.0, log_cb=lambda m: None)
        self.assertTrue(ok)
        self.assertEqual(ip, "211.1.2.3")
        self.assertEqual(cc, "KR")
        self.assertEqual(reason, "OK")
        self.assertEqual(mock_get.call_count, 2)
        self.assertEqual(
            mock_get.call_args_list[0].kwargs["proxies"],
            {"http": "socks5h://127.0.0.1:10801", "https": "socks5h://127.0.0.1:10801"},
        )

        with patch("core.vpn.egress.requests.get", side_effect=RuntimeError("socks timeout")):
            ok_fail, ip_fail, cc_fail, reason_fail = verify_socks5_kr_egress(
                proxy_port=10800, log_cb=lambda m: None
            )
        self.assertFalse(ok_fail)
        self.assertIsNone(ip_fail)
        self.assertIsNone(cc_fail)
        self.assertIn("socks timeout", reason_fail)

    def test_verify_socks5_kr_egress_missing_country_falls_back_to_next_endpoint(self):
        no_cc_resp = MagicMock()
        no_cc_resp.status_code = 200
        no_cc_resp.json.return_value = {"ip": "218.52.95.131"}

        kr_resp = MagicMock()
        kr_resp.status_code = 200
        kr_resp.json.return_value = {"ip": "218.52.95.131", "country": "KR"}

        with patch("core.vpn.egress.requests.get", side_effect=[no_cc_resp, kr_resp]) as mock_get:
            ok, ip, cc, reason = verify_socks5_kr_egress(proxy_port=10800, log_cb=lambda m: None)
        self.assertTrue(ok)
        self.assertEqual(ip, "218.52.95.131")
        self.assertEqual(cc, "KR")
        self.assertEqual(reason, "OK")
        self.assertEqual(mock_get.call_count, 2)

        blank_cc_resp = MagicMock()
        blank_cc_resp.status_code = 200
        blank_cc_resp.json.return_value = {"ip": "218.52.95.131", "country": "  "}

        with patch("core.vpn.egress.requests.get", side_effect=[no_cc_resp, blank_cc_resp]):
            ok_all_missing, ip_all, cc_all, reason_all = verify_socks5_kr_egress(
                proxy_port=10800, log_cb=lambda m: None
            )
        self.assertFalse(ok_all_missing)
        self.assertIsNone(ip_all)
        self.assertIsNone(cc_all)
        self.assertIn("Thiếu mã quốc gia", reason_all)

    def test_verify_socks5_kr_egress_non_kr_invokes_log_cb(self):
        jp_resp = MagicMock()
        jp_resp.status_code = 200
        jp_resp.json.return_value = {"ip": "126.1.2.3", "country": "JP"}

        logs = []
        with patch("core.vpn.egress.requests.get", return_value=jp_resp):
            ok, ip, cc, reason = verify_socks5_kr_egress(proxy_port=10800, log_cb=logs.append)
        self.assertFalse(ok)
        self.assertEqual(ip, "126.1.2.3")
        self.assertEqual(cc, "JP")
        self.assertIn("JP", reason)
        self.assertTrue(any("JP" in msg for msg in logs))

    def test_verify_socks5_liveness_delegates_silently(self):
        with patch("core.vpn.egress.verify_socks5_kr_egress", return_value=(True, "1.2.3.4", "KR", "OK")) as mock_fn:
            res = verify_socks5_liveness(proxy_port=10802, timeout=2.5)
        self.assertEqual(res, (True, "1.2.3.4", "KR", "OK"))
        mock_fn.assert_called_once()
        self.assertEqual(mock_fn.call_args.kwargs["proxy_port"], 10802)
        self.assertEqual(mock_fn.call_args.kwargs["timeout"], 2.5)
        self.assertIsNone(mock_fn.call_args.kwargs["log_cb"]("should be silent"))

    def test_verify_direct_liveness(self):
        kr_resp = MagicMock()
        kr_resp.status_code = 200
        kr_resp.json.return_value = {"ip": "218.52.95.131", "country": "KR"}

        with patch("core.vpn.egress.requests.get", return_value=kr_resp) as mock_get:
            ok, ip, cc, reason = verify_direct_liveness(timeout=3.0)
        self.assertTrue(ok)
        self.assertEqual(ip, "218.52.95.131")
        self.assertEqual(cc, "KR")
        self.assertEqual(reason, "OK")
        self.assertNotIn("proxies", mock_get.call_args.kwargs)
        self.assertEqual(mock_get.call_args.kwargs["timeout"], 3.0)

        jp_resp = MagicMock()
        jp_resp.status_code = 200
        jp_resp.json.return_value = {"ip": "126.1.2.3", "country": "JP"}
        with patch("core.vpn.egress.requests.get", return_value=jp_resp):
            ok_jp, ip_jp, cc_jp, reason_jp = verify_direct_liveness()
        self.assertFalse(ok_jp)
        self.assertEqual(ip_jp, "126.1.2.3")
        self.assertEqual(cc_jp, "JP")
        self.assertIn("JP", reason_jp)

        bad_resp = MagicMock()
        bad_resp.status_code = 500
        with patch("core.vpn.egress.requests.get", side_effect=[bad_resp, kr_resp]) as mock_get:
            ok_fb, ip_fb, cc_fb, _ = verify_direct_liveness()
        self.assertTrue(ok_fb)
        self.assertEqual(ip_fb, "218.52.95.131")
        self.assertEqual(cc_fb, "KR")
        self.assertEqual(mock_get.call_count, len(EGRESS_ENDPOINTS))

        with patch("core.vpn.egress.requests.get", side_effect=RuntimeError("network down")):
            ok_err, ip_err, cc_err, reason_err = verify_direct_liveness()
        self.assertFalse(ok_err)
        self.assertIsNone(ip_err)
        self.assertIsNone(cc_err)
        self.assertIn("network down", reason_err)


if __name__ == "__main__":
    unittest.main()

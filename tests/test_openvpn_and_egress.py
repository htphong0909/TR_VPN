import os
import sys
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.vpn.openvpn import (
    build_ovpn_config_lines,
    clean_old_profiles,
    check_vpn_status,
    MGMT_PORT,
)
from core.vpn.egress import verify_socks5_kr_egress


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
             patch("core.vpn.openvpn.subprocess.run") as mock_run:
            clean_old_profiles(log_cb=lambda m: None)

        mock_sock.assert_called_once_with(("127.0.0.1", MGMT_PORT), timeout=0.4)
        mock_conn.sendall.assert_called_once_with(b"signal SIGTERM\n")
        mock_run.assert_not_called()

    def test_clean_old_profiles_falls_back_to_taskkill_on_mgmt_error(self):
        with patch("core.vpn.openvpn.is_process_running", side_effect=[True, False]), \
             patch("core.vpn.openvpn.socket.create_connection", side_effect=OSError("refused")), \
             patch("core.vpn.openvpn.subprocess.run") as mock_run:
            clean_old_profiles(log_cb=lambda m: None)

        mock_run.assert_called_once()
        self.assertEqual(mock_run.call_args[0][0], ["taskkill", "/F", "/IM", "openvpn.exe"])

    def test_check_vpn_status_delegates_to_is_process_running(self):
        with patch("core.vpn.openvpn.is_process_running", return_value=True) as mock_chk:
            self.assertTrue(check_vpn_status())
        mock_chk.assert_called_once_with("openvpn.exe")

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


if __name__ == "__main__":
    unittest.main()

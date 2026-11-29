import base64
import os
import socket
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.vpn.probe import (
    parse_ovpn_endpoint,
    probe_tcp_endpoint,
    probe_udp_icmp,
    calculate_real_server_score,
    probe_and_rank_servers,
)
from core.vpn import vpngate


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


class TestVpnProbe(unittest.TestCase):
    def test_parse_ovpn_endpoint_tcp_and_udp(self):
        tcp_b64 = _b64("client\nproto tcp\nremote 211.104.214.78 995\n")
        self.assertEqual(parse_ovpn_endpoint(tcp_b64), ("211.104.214.78", 995, "tcp"))

        udp_b64 = _b64("client\nproto udp\nremote 180.231.86.46 1532\n")
        self.assertEqual(parse_ovpn_endpoint(udp_b64), ("180.231.86.46", 1532, "udp"))

        self.assertEqual(parse_ovpn_endpoint("not-base64!!!"), (None, None, "tcp"))

    def test_calculate_real_server_score_prefers_reachable_low_rtt(self):
        fast_reachable = calculate_real_server_score(speed_mbps=40.0, rtt_ms=55.0, sessions=10, reachable=True, proto="tcp")
        slow_reachable = calculate_real_server_score(speed_mbps=40.0, rtt_ms=260.0, sessions=10, reachable=True, proto="tcp")
        dead_server = calculate_real_server_score(speed_mbps=200.0, rtt_ms=None, sessions=1, reachable=False, proto="tcp")

        self.assertGreater(fast_reachable, slow_reachable)
        self.assertGreater(slow_reachable, dead_server)
        self.assertLess(dead_server, 0)

    def test_probe_and_rank_servers_filters_and_sorts_by_real_rtt(self):
        servers = [
            {"hostname": "dead_tcp", "speed": 100.0, "ping": 10, "sessions": 1, "ip": "1.1.1.1"},
            {"hostname": "slow_tcp", "speed": 50.0, "ping": 20, "sessions": 5, "ip": "2.2.2.2"},
            {"hostname": "fast_tcp", "speed": 60.0, "ping": 80, "sessions": 8, "ip": "3.3.3.3"},
            {"hostname": "good_udp", "speed": 70.0, "ping": 30, "sessions": 4, "ip": "4.4.4.4"},
        ]
        b64_map = {
            "dead_tcp": _b64("proto tcp\nremote 1.1.1.1 995\n"),
            "slow_tcp": _b64("proto tcp\nremote 2.2.2.2 1333\n"),
            "fast_tcp": _b64("proto tcp\nremote 3.3.3.3 1630\n"),
            "good_udp": _b64("proto udp\nremote 4.4.4.4 1532\n"),
        }

        def fake_tcp(ip, port, timeout=1.5):
            if ip == "1.1.1.1":
                return False, None
            if ip == "2.2.2.2":
                return True, 240.0
            if ip == "3.3.3.3":
                return True, 55.0
            return False, None

        def fake_udp(ip, timeout_ms=1000):
            return True, 75.0

        with patch("core.vpn.probe.probe_tcp_endpoint", side_effect=fake_tcp), \
             patch("core.vpn.probe.probe_udp_icmp", side_effect=fake_udp):
            ranked = probe_and_rank_servers(servers, b64_map, log_cb=lambda m: None)

        self.assertEqual([s["hostname"] for s in ranked[:3]], ["fast_tcp", "good_udp", "slow_tcp"])
        self.assertFalse(ranked[-1]["reachable"])
        self.assertEqual(ranked[-1]["hostname"], "dead_tcp")
        self.assertEqual(ranked[0]["real_rtt_ms"], 55.0)
        self.assertEqual(ranked[0]["proto"], "tcp")

    def test_probe_tcp_endpoint_real_loopback_and_closed_port(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            ok, rtt = probe_tcp_endpoint("127.0.0.1", port, timeout=1.0)
            self.assertTrue(ok)
            self.assertIsNotNone(rtt)
            self.assertGreaterEqual(rtt, 0.0)

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as closed_sock:
            closed_sock.bind(("127.0.0.1", 0))
            closed_port = closed_sock.getsockname()[1]
        ok_closed, rtt_closed = probe_tcp_endpoint("127.0.0.1", closed_port, timeout=0.3)
        self.assertFalse(ok_closed)
        self.assertIsNone(rtt_closed)

    def test_probe_udp_icmp_parses_ping_output_and_failures(self):
        en_res = subprocess.CompletedProcess(["ping"], 0, stdout="Reply from 4.4.4.4: bytes=32 time=42ms TTL=55", stderr="")
        vi_res = subprocess.CompletedProcess(["ping"], 0, stdout="Trả lời từ 4.4.4.4: bytes=32 thời gian=35ms TTL=55", stderr="")
        fail_res = subprocess.CompletedProcess(["ping"], 1, stdout="Request timed out.", stderr="")

        with patch("core.vpn.probe.subprocess.run", return_value=en_res):
            self.assertEqual(probe_udp_icmp("4.4.4.4"), (True, 42.0))

        with patch("core.vpn.probe.subprocess.run", return_value=vi_res):
            self.assertEqual(probe_udp_icmp("4.4.4.4"), (True, 35.0))

        with patch("core.vpn.probe.subprocess.run", return_value=fail_res):
            self.assertEqual(probe_udp_icmp("4.4.4.4"), (False, None))

    def test_probe_and_rank_servers_empty_and_udp_icmp_fallback(self):
        self.assertEqual(probe_and_rank_servers([], {}, log_cb=lambda m: None), [])

        servers = [{"hostname": "udp_no_icmp", "speed": 50.0, "ping": 20, "sessions": 5, "ip": "5.5.5.5"}]
        b64_map = {"udp_no_icmp": _b64("proto udp\nremote 5.5.5.5 1194\n")}
        with patch("core.vpn.probe.probe_udp_icmp", return_value=(False, None)):
            ranked = probe_and_rank_servers(servers, b64_map, log_cb=lambda m: None)

        self.assertTrue(ranked[0]["reachable"])
        self.assertEqual(ranked[0]["real_rtt_ms"], 320.0)
        self.assertEqual(ranked[0]["proto"], "udp")
        self.assertEqual(ranked[0]["port"], 1194)

    def test_get_korea_servers_from_web_enriches_and_caches_servers(self):
        ovpn_tcp = _b64("client\nproto tcp\nremote 10.0.0.1 995\n")
        csv_body = "\n".join([
            "*vpn_servers",
            "#HostName,IP,Score,Ping,Speed,CountryLong,CountryShort,NumVpnSessions,Uptime,TotalUsers,TotalTraffic,LogType,Operator,Message,OpenVPN_ConfigData_Base64",
            f"kr-test-1,10.0.0.1,100000,80,52428800,Korea Republic of,KR,5,1000,10,1000,2wk,op,,{ovpn_tcp}",
            f"jp-skip,10.0.0.2,100000,10,52428800,Japan,JP,5,1000,10,1000,2wk,op,,{ovpn_tcp}",
        ])
        mock_resp = MagicMock(text=csv_body)
        mock_resp.raise_for_status = MagicMock()

        with patch("core.vpn.vpngate.requests.get", return_value=mock_resp), \
             patch("core.vpn.vpngate.load_config", return_value={"blacklist": {}}), \
             patch("core.vpn.probe.probe_tcp_endpoint", return_value=(True, 45.5)):
            servers = vpngate.get_korea_servers_from_web(lambda m: None)

        self.assertEqual(len(servers), 1)
        srv = servers[0]
        for key in ("hostname", "score", "speed", "ping", "sessions", "ip", "port", "proto", "reachable", "real_rtt_ms"):
            self.assertIn(key, srv)
        self.assertEqual(srv["hostname"], "kr-test-1")
        self.assertEqual(srv["port"], 995)
        self.assertEqual(srv["proto"], "tcp")
        self.assertTrue(srv["reachable"])
        self.assertEqual(srv["real_rtt_ms"], 45.5)
        self.assertIn("kr-test-1", vpngate._CACHED_SERVERS)


if __name__ == "__main__":
    unittest.main()

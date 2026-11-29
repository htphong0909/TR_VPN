import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests.benchmark_and_verify import (
    ProbeResult,
    DEFAULT_IP_URLS,
    build_browser_probe_cmd,
    benchmark_portal_browser_ms,
    is_waf_or_error_page,
    evaluate_portal_isolation,
    _start_sse_milestone_listener,
    parse_ip_from_text,
    parse_default_route_interface,
    evaluate_isolation_matrix,
    summarize_latencies,
    probe_process_ip_with_fallback,
)


class TestBenchmarkVerificationLogic(unittest.TestCase):
    def test_parse_ip_from_json_and_browser_dom(self):
        ip_api_raw = '{"status":"success","country":"South Korea","countryCode":"KR","query":"211.1.2.3"}'
        self.assertEqual(parse_ip_from_text(ip_api_raw), ("211.1.2.3", "KR"))

        ipinfo_dom = (
            '<html><head></head><body><pre>'
            '{"ip": "220.10.20.30", "country": "KR", "city": "Seoul"}'
            '</pre></body></html>'
        )
        self.assertEqual(parse_ip_from_text(ipinfo_dom), ("220.10.20.30", "KR"))

        ipify_raw = '{"ip":"14.161.22.33"}'
        self.assertEqual(parse_ip_from_text(ipify_raw), ("14.161.22.33", None))

        ipwhois_raw = '{"ip":"211.99.88.77","success":true,"country_code":"KR"}'
        self.assertEqual(parse_ip_from_text(ipwhois_raw), ("211.99.88.77", "KR"))

        self.assertEqual(parse_ip_from_text("<html>not json</html>"), (None, None))

    def test_probe_process_ip_falls_back_on_rate_limit_or_error(self):
        calls = []

        def fake_runner(url):
            calls.append(url)
            if "ip-api.com" in url:
                return False, "http=429", 50.0
            return True, '{"ip":"211.55.66.77","country":"KR"}', 120.0

        res = probe_process_ip_with_fallback(
            "Launcher.exe",
            "vpn_launcher",
            "vpn_kr",
            fake_runner,
            urls=["http://ip-api.com/json", "https://ipinfo.io/json"],
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.ip, "211.55.66.77")
        self.assertEqual(res.country_code, "KR")
        self.assertEqual(len(calls), 2)

    def test_parse_default_route_interface(self):
        ps_json = '[{"InterfaceAlias":"AutoKoreaVPN","RouteMetric":5},{"InterfaceAlias":"Wi-Fi","RouteMetric":25}]'
        self.assertEqual(parse_default_route_interface(ps_json), "AutoKoreaVPN")

        ps_single = '{"InterfaceAlias":"Wi-Fi","RouteMetric":25}'
        self.assertEqual(parse_default_route_interface(ps_single), "Wi-Fi")

    def test_isolation_matrix_passes_only_when_split_tunnel_is_strictly_valid(self):
        results = [
            ProbeResult("msedge.exe", "vpn_browser", "vpn_kr", "211.1.2.3", "KR", 420.0, True),
            ProbeResult("Launcher.exe", "vpn_launcher", "vpn_kr", "211.1.2.3", "KR", 380.0, True),
            ProbeResult("xldr_talesrunner_kr_loader_win32.exe", "vpn_launcher", "vpn_kr", "211.1.2.3", "KR", 390.0, True),
            ProbeResult("chrome.exe", "direct_browser", "direct", "14.161.22.33", "VN", 85.0, True),
            ProbeResult("trgame.exe", "direct_game", "direct", "14.161.22.33", "VN", 72.0, True),
            ProbeResult("unlisted_app.exe", "direct_unlisted", "direct", "14.161.22.33", "VN", 80.0, True),
        ]
        passed, failures = evaluate_isolation_matrix(
            baseline_ip="14.161.22.33",
            baseline_country="VN",
            default_route_iface="Wi-Fi",
            results=results,
            cross_verified_ip="211.1.2.3",
        )
        self.assertTrue(passed, f"Unexpected failures: {failures}")
        self.assertEqual(failures, [])

    def test_rejects_no_vpn_false_positive(self):
        # Lỗi cũ: browser & launcher chạy mạng bình thường (IP gốc VN), không qua VPN Hàn
        results = [
            ProbeResult("msedge.exe", "vpn_browser", "vpn_kr", "14.161.22.33", "VN", 90.0, True),
            ProbeResult("Launcher.exe", "vpn_launcher", "vpn_kr", "14.161.22.33", "VN", 95.0, True),
            ProbeResult("trgame.exe", "direct_game", "direct", "14.161.22.33", "VN", 70.0, True),
        ]
        passed, failures = evaluate_isolation_matrix(
            baseline_ip="14.161.22.33",
            baseline_country="VN",
            default_route_iface="Wi-Fi",
            results=results,
        )
        self.assertFalse(passed)
        self.assertTrue(any("msedge.exe" in f for f in failures))
        self.assertTrue(any("Launcher.exe" in f for f in failures))

    def test_rejects_whole_machine_vpn_hijack(self):
        # Lỗi cũ: VPN cho cả máy, trgame.exe và trình duyệt không chọn cũng bị dính IP Hàn
        results = [
            ProbeResult("msedge.exe", "vpn_browser", "vpn_kr", "211.1.2.3", "KR", 400.0, True),
            ProbeResult("Launcher.exe", "vpn_launcher", "vpn_kr", "211.1.2.3", "KR", 410.0, True),
            ProbeResult("chrome.exe", "direct_browser", "direct", "211.1.2.3", "KR", 390.0, True),
            ProbeResult("trgame.exe", "direct_game", "direct", "211.1.2.3", "KR", 380.0, True),
        ]
        passed, failures = evaluate_isolation_matrix(
            baseline_ip="14.161.22.33",
            baseline_country="VN",
            default_route_iface="AutoKoreaVPN",
            results=results,
        )
        self.assertFalse(passed)
        self.assertTrue(any("AutoKoreaVPN" in f for f in failures))
        self.assertTrue(any("trgame.exe" in f for f in failures))
        self.assertTrue(any("chrome.exe" in f for f in failures))

    def test_rejects_non_kr_vpn_or_cross_verify_mismatch(self):
        results = [
            ProbeResult("msedge.exe", "vpn_browser", "vpn_kr", "1.2.3.4", "JP", 300.0, True),
            ProbeResult("trgame.exe", "direct_game", "direct", "14.161.22.33", "VN", 70.0, True),
        ]
        passed, failures = evaluate_isolation_matrix(
            baseline_ip="14.161.22.33",
            baseline_country="VN",
            default_route_iface="Wi-Fi",
            results=results,
            cross_verified_ip="9.9.9.9",
        )
        self.assertFalse(passed)
        self.assertTrue(any("KR" in f for f in failures))
        self.assertTrue(any("cross" in f.lower() or "khớp" in f.lower() for f in failures))

    def test_summarize_latencies(self):
        stats = summarize_latencies([100.0, 200.0, 300.0, 400.0])
        self.assertEqual(stats["count"], 4)
        self.assertEqual(stats["min_ms"], 100.0)
        self.assertEqual(stats["max_ms"], 400.0)
        self.assertEqual(stats["avg_ms"], 250.0)
        self.assertGreaterEqual(stats["p95_ms"], 300.0)
        self.assertEqual(summarize_latencies([])["count"], 0)

    def test_browser_probe_cmd_disables_proxy_and_de_elevation(self):
        cmd = build_browser_probe_cmd(r"C:\Edge\msedge.exe", r"C:\Temp\prof", "https://ipinfo.io/json")
        self.assertIn("--do-not-de-elevate", cmd)
        self.assertIn("--no-proxy-server", cmd)
        self.assertIn("--headless=new", cmd)
        self.assertIn("--dump-dom", cmd)
        self.assertEqual(cmd[-1], "https://ipinfo.io/json")

    def test_default_ip_urls_prefer_https_ipv4_endpoints(self):
        self.assertTrue(DEFAULT_IP_URLS[0].startswith("https://"))
        self.assertTrue(DEFAULT_IP_URLS[1].startswith("https://"))
        self.assertNotIn("https://ipwho.is/", DEFAULT_IP_URLS)

    def test_benchmark_portal_browser_ms_returns_numeric_latency_for_summarize(self):
        from unittest.mock import patch

        fake_dom = "<html><body>" + ("x" * 400) + "</body></html>"
        with patch("tests.benchmark_and_verify.run_browser_probe", return_value=(True, fake_dom, 1234.5)):
            ms = benchmark_portal_browser_ms("msedge.exe", "https://tr.rhaon.co.kr/")
        self.assertIsInstance(ms, float)
        self.assertEqual(ms, 1234.5)
        stats = summarize_latencies([ms])
        self.assertEqual(stats["avg_ms"], 1234.5)

    def test_detects_rhaon_tencent_waf_block_page(self):
        waf_html = (
            '<!DOCTYPE html><html lang="en"><head><title>WAF Block Page</title></head>'
            '<body><p class="title">Your request has been interrupted</p>'
            '<script>https://api.waf-intl.qq.com/waf-attack-feedback/</script></body></html>'
        )
        self.assertIsNotNone(is_waf_or_error_page(waf_html))
        real_html = "<html><head><title>테일즈런너</title></head><body>" + ("a" * 500) + "</body></html>"
        self.assertIsNone(is_waf_or_error_page(real_html))

    def test_portal_isolation_rejects_waf_or_leaked_direct_access(self):
        ok, issues = evaluate_portal_isolation(
            baseline_rhaon_blocked=True,
            vpn_portal_checks={
                "Rhaon": {"browser_ok": True, "launcher_ok": True},
                "Hangame": {"browser_ok": True, "launcher_ok": True},
            },
            direct_rhaon_blocked={"trgame.exe": True, "chrome.exe": True},
        )
        self.assertTrue(ok, f"Unexpected issues: {issues}")

        # Nếu trgame.exe lại vào được Rhaon (không bị WAF chặn khi baseline bị chặn) -> tức là bị dính VPN toàn máy!
        ok_bad, issues_bad = evaluate_portal_isolation(
            baseline_rhaon_blocked=True,
            vpn_portal_checks={
                "Rhaon": {"browser_ok": True, "launcher_ok": True},
                "Hangame": {"browser_ok": True, "launcher_ok": True},
            },
            direct_rhaon_blocked={"trgame.exe": False, "chrome.exe": True},
        )
        self.assertFalse(ok_bad)
        self.assertTrue(any("trgame.exe" in i for i in issues_bad))

    def test_sse_milestone_listener_stops_without_blocking_on_idle_stream(self):
        import time
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        hold_open = threading.Event()

        class SseHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b"data: OpenVPN \xc4\x91\xc3\xa3 k\xe1\xba\xbft n\xe1\xbb\x91i th\xc3\xa0nh c\xc3\xb4ng\n\n")
                self.wfile.flush()
                hold_open.wait(timeout=10)

            def log_message(self, format, *args):
                pass

        srv = HTTPServer(("127.0.0.1", 0), SseHandler)
        port = srv.server_port
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            milestones = {}
            stop_sse = _start_sse_milestone_listener(f"http://127.0.0.1:{port}", milestones)
            for _ in range(20):
                if "ovpn_connected_t" in milestones:
                    break
                time.sleep(0.05)
            self.assertIn("ovpn_connected_t", milestones)

            t0 = time.perf_counter()
            stop_sse()
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 2.0, f"stop_sse blocked too long: {elapsed:.2f}s")
        finally:
            hold_open.set()
            srv.shutdown()
            srv.server_close()

    def test_sse_milestone_listener_matches_actual_openvpn_and_dhcp_logs(self):
        import time
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        for log_line in (
            "data: [05:00:00] 🎉 KẾT NỐI THÀNH CÔNG!\n\n".encode("utf-8"),
            "data: [05:00:00] ✅ Đã nhận IP ảo: 10.211.1.5\n\n".encode("utf-8"),
        ):
            with self.subTest(line=log_line):
                hold_open = threading.Event()

                class SseHandler(BaseHTTPRequestHandler):
                    def do_GET(self):
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.end_headers()
                        self.wfile.write(log_line)
                        self.wfile.flush()
                        hold_open.wait(timeout=10)

                    def log_message(self, format, *args):
                        pass

                srv = HTTPServer(("127.0.0.1", 0), SseHandler)
                port = srv.server_port
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    milestones = {}
                    stop_sse = _start_sse_milestone_listener(f"http://127.0.0.1:{port}", milestones)
                    for _ in range(20):
                        if "ovpn_connected_t" in milestones:
                            break
                        time.sleep(0.05)
                    self.assertIn("ovpn_connected_t", milestones)
                    stop_sse()
                finally:
                    hold_open.set()
                    srv.shutdown()
                    srv.server_close()


if __name__ == "__main__":
    unittest.main()

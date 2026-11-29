import argparse
import ctypes
import datetime
import http.client
import json
import os
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from typing import Callable, Optional
from urllib.parse import urlparse

import requests

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from core.common import CREATE_NO_WINDOW
from core.routing.proxy import is_proxy_socket_alive
from core.vpn.adapter import ensure_tap_interface
from web.backend.server import start_server_in_thread

IP_API_URL = "http://ip-api.com/json"
GEOJS_IPV4_URL = "https://ipv4.geojs.io/v1/ip/geo.json"
IPINFO_URL = "https://ipinfo.io/json"
DEFAULT_IP_URLS = [IPINFO_URL, GEOJS_IPV4_URL, IP_API_URL]
PORTAL_RHAON = "https://tr.rhaon.co.kr/"
PORTAL_HANGAME = "https://tr.hangame.com/"
SYSTEM_CURL = r"C:\Windows\System32\curl.exe"

TARGET_LAUNCHER_EXES = [
    "Launcher.exe",
    "xldr_talesrunner_kr_loader_win32.exe",
]
DIRECT_PROBE_EXES = [
    "trgame.exe",
    "unlisted_app.exe",
]

BROWSER_CANDIDATE_PATHS = {
    "msedge.exe": [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ],
    "chrome.exe": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ],
    "firefox.exe": [
        r"C:\Program Files\Mozilla Firefox\firefox.exe",
        r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
    ],
}


@dataclass
class ProbeResult:
    """Single process network probe outcome."""

    process_name: str
    role: str
    expected_mode: str  # "vpn_kr" or "direct"
    ip: Optional[str]
    country_code: Optional[str]
    elapsed_ms: float
    ok: bool
    error: str = ""


def _extract_json_objects(text: str) -> list[dict]:
    """Extract JSON dict objects from raw text or Chromium dump-dom HTML."""
    pre_match = re.search(r"<pre[^>]*>(.*?)</pre>", text, re.IGNORECASE | re.DOTALL)
    candidate = pre_match.group(1).strip() if pre_match else text

    decoder = json.JSONDecoder()
    found = []
    idx = 0
    while idx < len(candidate):
        brace = candidate.find("{", idx)
        if brace == -1:
            break
        try:
            obj, end = decoder.raw_decode(candidate, brace)
            if isinstance(obj, dict):
                found.append(obj)
            idx = end
        except json.JSONDecodeError:
            idx = brace + 1
    return found


def parse_ip_from_text(text: str) -> tuple[Optional[str], Optional[str]]:
    """Parse IP address and 2-letter country code from IP check JSON or HTML DOM."""
    if not text:
        return None, None
    for obj in _extract_json_objects(text):
        ip = obj.get("query") or obj.get("ip")
        country = obj.get("countryCode") or obj.get("country_code") or obj.get("country")
        if ip:
            country_norm = str(country).strip().upper() if country else None
            return str(ip).strip(), country_norm
    return None, None


def parse_default_route_interface(ps_output: str) -> Optional[str]:
    """Return the lowest-metric IPv4 default gateway InterfaceAlias from PowerShell JSON."""
    if not ps_output or not ps_output.strip():
        return None
    try:
        data = json.loads(ps_output.strip())
    except json.JSONDecodeError:
        return None

    routes = data if isinstance(data, list) else [data]
    valid = [r for r in routes if isinstance(r, dict) and r.get("InterfaceAlias")]
    if not valid:
        return None
    valid.sort(key=lambda r: int(r.get("RouteMetric", 99999)))
    return str(valid[0]["InterfaceAlias"]).strip()


def summarize_latencies(samples_ms: list[float]) -> dict:
    """Compute count, min, avg, p95, max summary metrics in milliseconds."""
    if not samples_ms:
        return {"count": 0, "min_ms": None, "avg_ms": None, "p95_ms": None, "max_ms": None}
    ordered = sorted(float(x) for x in samples_ms)
    p95_idx = min(len(ordered) - 1, max(0, int(round(0.95 * (len(ordered) - 1)))))
    return {
        "count": len(ordered),
        "min_ms": round(ordered[0], 1),
        "avg_ms": round(statistics.mean(ordered), 1),
        "p95_ms": round(ordered[p95_idx], 1),
        "max_ms": round(ordered[-1], 1),
    }


def evaluate_isolation_matrix(
    baseline_ip: Optional[str],
    baseline_country: Optional[str],
    default_route_iface: Optional[str],
    results: list[ProbeResult],
    cross_verified_ip: Optional[str] = None,
) -> tuple[bool, list[str]]:
    """
    Strictly validate split-tunneling isolation without false positives.
    Rejects no-VPN leaks, non-KR egress, cross-check mismatches, and global VPN hijacks.
    """
    failures: list[str] = []

    if not baseline_ip:
        failures.append("Thiếu baseline_ip để đối chứng (không thể xác minh chống false-positive).")
        return False, failures

    if baseline_country and baseline_country.upper() == "KR":
        failures.append(
            "Mạng baseline trước khi bật VPN đã là KR; không thể phân biệt VPN Hàn với mạng gốc."
        )

    if default_route_iface and default_route_iface.lower() == "autokoreavpn":
        failures.append(
            "Default route 0.0.0.0/0 bị chuyển sang AutoKoreaVPN (VPN toàn máy thay vì phân luồng)."
        )

    vpn_results = [r for r in results if r.expected_mode == "vpn_kr"]
    direct_results = [r for r in results if r.expected_mode == "direct"]
    if not vpn_results:
        failures.append("Không có bài kiểm tra tiến trình mục tiêu VPN nào được thực thi.")
    if not direct_results:
        failures.append("Không có bài kiểm tra tiến trình mạng gốc (Direct) nào được thực thi.")

    observed_vpn_ips: set[str] = set()
    for r in vpn_results:
        if not r.ok or not r.ip:
            failures.append(f"[VPN] {r.process_name} ({r.role}) thất bại khi kiểm tra IP: {r.error or 'no IP'}")
            continue
        if r.ip == baseline_ip:
            failures.append(
                f"[VPN] {r.process_name} vẫn ra IP gốc {baseline_ip} (KHÔNG dính VPN Hàn — No-VPN leak)."
            )
        if r.country_code != "KR":
            failures.append(
                f"[VPN] {r.process_name} ra quốc gia '{r.country_code}', bắt buộc phải là 'KR'."
            )
        observed_vpn_ips.add(r.ip)

    if cross_verified_ip is not None:
        if cross_verified_ip == baseline_ip:
            failures.append(
                f"IP đối chứng chéo (cross-verify) trùng với baseline_ip {baseline_ip}."
            )
        elif observed_vpn_ips and cross_verified_ip not in observed_vpn_ips:
            failures.append(
                f"IP đối chứng chéo {cross_verified_ip} không khớp với IP VPN đã ghi nhận {sorted(observed_vpn_ips)}."
            )

    for r in direct_results:
        if not r.ok or not r.ip:
            failures.append(f"[DIRECT] {r.process_name} ({r.role}) thất bại khi kiểm tra IP: {r.error or 'no IP'}")
            continue
        if r.ip != baseline_ip or r.ip in observed_vpn_ips:
            failures.append(
                f"[DIRECT] {r.process_name} ({r.role}) bị rò sang IP {r.ip} thay vì giữ IP gốc {baseline_ip}."
            )

    return len(failures) == 0, failures


def is_admin() -> bool:
    """Return True if the current process runs with Windows Administrator privileges."""
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def get_active_vpn_adapters() -> list[dict]:
    """List currently active tunnel/VPN network adapters that could affect baseline tests."""
    ps_cmd = (
        "Get-NetAdapter | Where-Object { $_.Status -eq 'Up' -and "
        "($_.Name -match 'WARP|Tailscale|WireGuard|TAP|Wintun|VPN|AutoKoreaVPN' -or "
        "$_.InterfaceDescription -match 'WARP|Tailscale|WireGuard|TAP|Wintun|VPN') } | "
        "Select-Object Name, InterfaceDescription, Status | ConvertTo-Json -Compress"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        creationflags=CREATE_NO_WINDOW,
    )
    raw = res.stdout.strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else [parsed]
    except json.JSONDecodeError:
        return []


def get_windows_default_route_iface() -> Optional[str]:
    """Query Windows IPv4 0.0.0.0/0 lowest-metric interface alias."""
    ps_cmd = (
        "Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | "
        "Sort-Object RouteMetric | Select-Object InterfaceAlias, RouteMetric | ConvertTo-Json -Compress"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        creationflags=CREATE_NO_WINDOW,
    )
    return parse_default_route_interface(res.stdout)


def find_browser_exe(browser_name: str) -> Optional[str]:
    """Locate an installed browser executable by image name."""
    for path in BROWSER_CANDIDATE_PATHS.get(browser_name, []):
        if os.path.exists(path):
            return path
    return None


def create_probe_executables(probe_dir: str, exe_names: list[str]) -> dict[str, str]:
    """Copy Windows curl.exe into probe_dir under exact target process names."""
    if not os.path.exists(SYSTEM_CURL):
        raise FileNotFoundError(f"Không tìm thấy {SYSTEM_CURL} để tạo probe.")
    os.makedirs(probe_dir, exist_ok=True)
    mapping = {}
    for name in exe_names:
        dst = os.path.join(probe_dir, name)
        shutil.copy2(SYSTEM_CURL, dst)
        mapping[name] = dst
    return mapping


def run_curl_probe(
    exe_path: str,
    url: str,
    timeout: float = 15.0,
    socks5_proxy: Optional[str] = None,
) -> tuple[bool, str, float, int]:
    """Run a renamed curl.exe probe without OS proxy unless socks5_proxy is explicitly given."""
    cmd = [exe_path, "-4", "-sS", "-L", "--max-time", str(int(timeout)), "-w", "\n__HTTP_CODE__:%{http_code}"]
    if socks5_proxy:
        cmd.extend(["--proxy", socks5_proxy])
    else:
        cmd.extend(["--noproxy", "*"])
    cmd.append(url)

    t0 = time.perf_counter()
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout + 3,
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return False, "Timeout", round((time.perf_counter() - t0) * 1000, 1), 0

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    marker = "\n__HTTP_CODE__:"
    body = res.stdout
    http_code = 0
    if marker in body:
        body, code_str = body.rsplit(marker, 1)
        try:
            http_code = int(code_str.strip())
        except ValueError:
            http_code = 0
    ok = res.returncode == 0 and 200 <= http_code < 400
    err = "" if ok else f"rc={res.returncode} http={http_code} {res.stderr.strip()}"
    return ok, body if ok else err, elapsed_ms, http_code


def build_browser_probe_cmd(browser_exe: str, user_data_dir: str, url: str) -> list[str]:
    """Build Chromium/Edge headless command that stays elevated and never reads OS proxy."""
    return [
        browser_exe,
        "--headless=new",
        "--do-not-de-elevate",
        "--no-sandbox",
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        "--disable-gpu",
        "--no-proxy-server",
        "--dump-dom",
        url,
    ]


def run_browser_probe(browser_exe: str, url: str, timeout: float = 25.0) -> tuple[bool, str, float]:
    """Run a real headless browser instance with --no-proxy-server so only Proxifier can hook it."""
    user_data_dir = tempfile.mkdtemp(prefix="akvpn_br_")
    cmd = build_browser_probe_cmd(browser_exe, user_data_dir, url)
    t0 = time.perf_counter()
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        ok = res.returncode == 0 and bool(res.stdout.strip())
        return ok, res.stdout if ok else f"rc={res.returncode} {res.stderr.strip()[:200]}", elapsed_ms
    except subprocess.TimeoutExpired:
        return False, "Browser timeout", round((time.perf_counter() - t0) * 1000, 1)
    finally:
        shutil.rmtree(user_data_dir, ignore_errors=True)


def probe_process_ip(
    process_name: str,
    role: str,
    expected_mode: str,
    runner: Callable[[str], tuple[bool, str, float]],
    ip_url: str = IP_API_URL,
) -> ProbeResult:
    """Invoke a runner against an IP echo endpoint and construct a ProbeResult."""
    ok, output, elapsed_ms = runner(ip_url)
    if not ok:
        return ProbeResult(process_name, role, expected_mode, None, None, elapsed_ms, False, output)
    ip, cc = parse_ip_from_text(output)
    if not ip:
        return ProbeResult(process_name, role, expected_mode, None, cc, elapsed_ms, False, f"Unparsed body: {output[:120]}")
    return ProbeResult(process_name, role, expected_mode, ip, cc, elapsed_ms, True)


def probe_process_ip_with_fallback(
    process_name: str,
    role: str,
    expected_mode: str,
    runner: Callable[[str], tuple[bool, str, float]],
    urls: Optional[list[str]] = None,
) -> ProbeResult:
    """Probe multiple independent IP endpoints until one returns a valid IP + country."""
    candidates = urls or DEFAULT_IP_URLS
    last_res = None
    for url in candidates:
        res = probe_process_ip(process_name, role, expected_mode, runner, ip_url=url)
        if res.ok and res.ip and res.country_code:
            return res
        last_res = res
    return last_res or ProbeResult(process_name, role, expected_mode, None, None, 0.0, False, "No IP URLs configured")


WAF_AND_ERROR_MARKERS = (
    "waf block page",
    "your request has been interrupted",
    "waf-attack-feedback",
    "err_name_not_resolved",
    "err_connection",
    "err_proxy",
    "err_timed_out",
    "err_tunnel_connection_failed",
)


def is_waf_or_error_page(text: str) -> Optional[str]:
    """Detect WAF geo-block pages (e.g. Tencent Cloud 403 WAF) or browser network errors."""
    if not text:
        return "empty response"
    lower = text.lower()
    for marker in WAF_AND_ERROR_MARKERS:
        if marker in lower:
            return marker
    return None


def evaluate_portal_isolation(
    baseline_rhaon_blocked: bool,
    vpn_portal_checks: dict,
    direct_rhaon_blocked: dict[str, bool],
) -> tuple[bool, list[str]]:
    """
    Verify both sides of portal isolation:
    1) Target browser & launcher bypass WAF/load Rhaon & Hangame cleanly.
    2) If baseline was blocked by Rhaon WAF, Direct processes (trgame.exe, non-selected browser)
       must STILL be blocked while VPN is connected.
    """
    issues: list[str] = []
    for portal_name, check in vpn_portal_checks.items():
        if not check.get("browser_ok"):
            issues.append(f"[PORTAL VPN] Browser mục tiêu tải {portal_name} thất bại: {check.get('browser_info', '')}")
        if not check.get("launcher_ok"):
            issues.append(f"[PORTAL VPN] Launcher tải {portal_name} thất bại: {check.get('launcher_info', '')}")

    if baseline_rhaon_blocked:
        for proc_name, was_blocked in direct_rhaon_blocked.items():
            if not was_blocked:
                issues.append(
                    f"[PORTAL ISOLATION] {proc_name} truy cập Rhaon KHÔNG bị WAF chặn như baseline (dấu hiệu bị dính VPN!)."
                )
    return len(issues) == 0, issues


def _check_portal_curl(exe_path: str, url: str) -> tuple[bool, float, str]:
    ok, body, elapsed_ms, code = run_curl_probe(exe_path, url, timeout=15.0)
    if not ok:
        return False, elapsed_ms, body
    waf_reason = is_waf_or_error_page(body)
    if waf_reason:
        return False, elapsed_ms, f"Bị WAF/lỗi chặn ({waf_reason})"
    if len(body.encode("utf-8", errors="ignore")) < 200:
        return False, elapsed_ms, f"Response body quá ngắn ({len(body)} chars)"
    return True, elapsed_ms, f"HTTP {code}, {len(body)} chars"


def _check_portal_browser(browser_exe: str, url: str, timeout: float = 40.0) -> tuple[bool, float, str]:
    ok, dom, elapsed_ms = run_browser_probe(browser_exe, url, timeout=timeout)
    if not ok:
        return False, elapsed_ms, dom
    waf_reason = is_waf_or_error_page(dom)
    if waf_reason:
        return False, elapsed_ms, f"Bị WAF/lỗi chặn ({waf_reason})"
    if len(dom) < 250:
        return False, elapsed_ms, f"Trang tải rỗng ({len(dom)} chars)"
    return True, elapsed_ms, f"DOM {len(dom)} chars"


def is_portal_blocked_via_curl(exe_path: str, url: str) -> tuple[bool, str]:
    """Return (True, reason) if curl hits HTTP 403 or WAF block markers."""
    ok, body, _, code = run_curl_probe(exe_path, url, timeout=15.0)
    if code == 403:
        return True, "HTTP 403 Forbidden"
    if ok:
        reason = is_waf_or_error_page(body)
        if reason:
            return True, f"WAF marker: {reason}"
    return False, f"HTTP {code} (not blocked)"


def is_portal_blocked_via_browser(browser_exe: str, url: str) -> tuple[bool, str]:
    """Return (True, reason) if browser DOM shows WAF block page."""
    ok, dom, _ = run_browser_probe(browser_exe, url, timeout=25.0)
    if not ok:
        return False, f"Browser error: {dom}"
    reason = is_waf_or_error_page(dom)
    if reason:
        return True, f"WAF marker: {reason}"
    return False, f"Loaded DOM ({len(dom)} chars, not blocked)"


def benchmark_portal_browser_ms(browser_exe: str, url: str, timeout: float = 40.0) -> Optional[float]:
    """Return elapsed browser DOM load time in ms if portal check succeeded, else None."""
    ok, elapsed_ms, _ = _check_portal_browser(browser_exe, url, timeout=timeout)
    return elapsed_ms if ok else None


def check_post_disconnect_clean() -> tuple[bool, list[str]]:
    """Verify VPN/routing processes stopped and temporary profile removed after disconnect."""
    issues: list[str] = []
    out = subprocess.run(
        ["tasklist"],
        capture_output=True,
        text=True,
        creationflags=CREATE_NO_WINDOW,
    ).stdout.lower()

    for proc in ("openvpn.exe", "3proxy.exe", "proxifier.exe"):
        if proc in out:
            issues.append(f"Tiến trình {proc} vẫn còn chạy sau disconnect.")

    ppx_path = os.path.join(os.environ.get("USERPROFILE", ""), "Documents", "AutoKoreaVPN", "talesrunner.ppx")
    if os.path.exists(ppx_path):
        issues.append(f"File profile tạm vẫn còn tồn tại: {ppx_path}")
    return len(issues) == 0, issues


def _start_sse_milestone_listener(api_url: str, milestones: dict) -> Callable[[], None]:
    """Record perf_counter timestamps as FastAPI SSE logs emit connection stages without blocking on stop."""
    stop_event = threading.Event()
    parsed = urlparse(api_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80
    conn_box: dict[str, Optional[http.client.HTTPConnection]] = {"conn": None}

    def listen():
        conn = None
        try:
            conn = http.client.HTTPConnection(host, port, timeout=65)
            conn_box["conn"] = conn
            conn.request("GET", "/api/logs/stream")
            resp = conn.getresponse()
            while not stop_event.is_set():
                raw_bytes = resp.readline()
                if not raw_bytes:
                    break
                raw = raw_bytes.decode("utf-8", errors="replace").strip()
                if not raw.startswith("data: "):
                    continue
                msg = raw[6:]
                now = time.perf_counter()
                if (
                    "KẾT NỐI THÀNH CÔNG" in msg
                    or "OpenVPN đã kết nối thành công" in msg
                    or "Đã nhận IP ảo" in msg
                ) and "ovpn_connected_t" not in milestones:
                    milestones["ovpn_connected_t"] = now
                elif "Cầu nối SOCKS5 nội bộ đã sẵn sàng" in msg and "proxy_ready_t" not in milestones:
                    milestones["proxy_ready_t"] = now
                elif "KẾT NỐI VÀ PHÂN LUỒNG HOÀN TẤT" in msg and "routing_done_t" not in milestones:
                    milestones["routing_done_t"] = now
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    thread = threading.Thread(target=listen, daemon=True)
    thread.start()

    def stop():
        stop_event.set()
        conn = conn_box.get("conn")
        if conn is not None and conn.sock is not None:
            try:
                conn.sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                conn.sock.close()
            except Exception:
                pass
        thread.join(timeout=1.5)

    return stop


def _print_probe_table(title: str, results: list[ProbeResult]):
    print(f"\n--- {title} ---")
    print(f"{'Tiến trình':<40} | {'Vai trò':<15} | {'Kỳ vọng':<8} | {'IP thực tế':<16} | {'Quốc gia':<8} | {'Time(ms)':<8} | {'Trạng thái'}")
    print("-" * 116)
    for r in results:
        status = "OK" if r.ok else f"ERR ({r.error[:24]})"
        print(
            f"{r.process_name:<40} | {r.role:<15} | {r.expected_mode:<8} | "
            f"{(r.ip or '-'):<16} | {(r.country_code or '-'):<8} | {r.elapsed_ms:<8.1f} | {status}"
        )


def _run_single_round(
    api_url: str,
    target_browser: str,
    other_browser: Optional[str],
    browser_paths: dict[str, str],
    probe_exes: dict[str, str],
    baseline_ip: str,
    baseline_country: Optional[str],
    baseline_rhaon_blocked: bool,
    host: Optional[str],
    bench_rounds: int,
) -> dict:
    """Execute one full Connect -> Isolation Matrix -> Portal Verify -> Benchmark -> Disconnect round."""
    milestones: dict[str, float] = {}
    stop_sse = _start_sse_milestone_listener(api_url, milestones)
    time.sleep(0.3)

    t_servers0 = time.perf_counter()
    servers = requests.get(f"{api_url}/api/servers", timeout=20).json()
    t_servers_ms = round((time.perf_counter() - t_servers0) * 1000, 1)
    if not servers:
        stop_sse()
        raise RuntimeError("Không lấy được danh sách server Hàn Quốc từ VPN Gate API.")

    t_connect0 = time.perf_counter()
    resp = requests.post(
        f"{api_url}/api/connect",
        json={"host": host, "mode": "proxy", "browser": target_browser},
        timeout=10,
    )
    if resp.status_code != 200:
        stop_sse()
        raise RuntimeError(f"/api/connect trả lỗi {resp.status_code}: {resp.text}")

    connected_host = None
    vpn_ip = None
    t_connected_ms = 0.0
    try:
        for _ in range(95):
            time.sleep(1.0)
            st = requests.get(f"{api_url}/api/status", timeout=5).json()
            if st["state"] == "CONNECTED":
                t_connected_ms = round((time.perf_counter() - t_connect0) * 1000, 1)
                connected_host = st.get("host")
                vpn_ip = st.get("vpn_ip")
                break
            if st["state"] == "DISCONNECTED":
                raise RuntimeError("Kết nối thất bại, backend quay về DISCONNECTED.")
        else:
            raise TimeoutError("Hết thời gian chờ kết nối VPN (95s).")
    finally:
        stop_sse()

    if not is_proxy_socket_alive(10800, timeout=2.0):
        raise RuntimeError("Cổng SOCKS5 127.0.0.1:10800 không mở sau khi CONNECTED.")

    def browser_runner(b_path: str):
        return lambda u: run_browser_probe(b_path, u, timeout=25.0)

    def curl_runner(exe_path: str):
        return lambda u: run_curl_probe(exe_path, u, timeout=15.0)[:3]

    # 1. Isolation Matrix (Zero manual proxy)
    probe_results: list[ProbeResult] = []
    target_browser_path = browser_paths[target_browser]
    probe_results.append(
        probe_process_ip_with_fallback(target_browser, "vpn_browser", "vpn_kr", browser_runner(target_browser_path))
    )

    for exe_name in TARGET_LAUNCHER_EXES:
        probe_results.append(
            probe_process_ip_with_fallback(exe_name, "vpn_launcher", "vpn_kr", curl_runner(probe_exes[exe_name]))
        )

    if other_browser and other_browser in browser_paths:
        probe_results.append(
            probe_process_ip_with_fallback(other_browser, "direct_browser", "direct", browser_runner(browser_paths[other_browser]))
        )

    for exe_name in DIRECT_PROBE_EXES:
        probe_results.append(
            probe_process_ip_with_fallback(exe_name, "direct_game" if exe_name == "trgame.exe" else "direct_unlisted", "direct", curl_runner(probe_exes[exe_name]))
        )

    # Cross-verify KR egress using independent second GeoIP endpoint through Launcher.exe (Proxifier hook)
    cross_res = probe_process_ip_with_fallback(
        "Launcher.exe",
        "cross_verify",
        "vpn_kr",
        curl_runner(probe_exes["Launcher.exe"]),
        urls=[GEOJS_IPV4_URL, IP_API_URL],
    )
    default_iface = get_windows_default_route_iface()

    _print_probe_table(f"MA TRẬN PHÂN LUỒNG (Browser mục tiêu: {target_browser})", probe_results)
    print(f"Cross-verify ({GEOJS_IPV4_URL} qua Launcher.exe): IP={cross_res.ip}, Country={cross_res.country_code}")
    print(f"Windows Default Route 0.0.0.0/0: {default_iface}")

    isolation_ok, isolation_failures = evaluate_isolation_matrix(
        baseline_ip=baseline_ip,
        baseline_country=baseline_country,
        default_route_iface=default_iface,
        results=probe_results,
        cross_verified_ip=cross_res.ip,
    )

    # 2. Portal verification (Rhaon + Hangame via real Browser & Launcher without manual proxy)
    portal_checks = {}
    for name, url in [("Rhaon", PORTAL_RHAON), ("Hangame", PORTAL_HANGAME)]:
        b_ok, b_ms, b_info = _check_portal_browser(target_browser_path, url)
        l_ok, l_ms, l_info = _check_portal_curl(probe_exes["Launcher.exe"], url)
        portal_checks[name] = {
            "browser_ok": b_ok, "browser_ms": b_ms, "browser_info": b_info,
            "launcher_ok": l_ok, "launcher_ms": l_ms, "launcher_info": l_info,
        }
        print(f"[Portal {name}] {target_browser}: ok={b_ok} ({b_ms}ms, {b_info}) | Launcher.exe: ok={l_ok} ({l_ms}ms, {l_info})")

    # 2b. Negative portal proof: Direct processes must STILL be blocked by Rhaon WAF while VPN is on
    direct_rhaon_blocked: dict[str, bool] = {}
    tr_blocked, tr_reason = is_portal_blocked_via_curl(probe_exes["trgame.exe"], PORTAL_RHAON)
    direct_rhaon_blocked["trgame.exe"] = tr_blocked
    print(f"[Negative Proof Rhaon] trgame.exe blocked={tr_blocked} ({tr_reason})")
    if other_browser and other_browser in browser_paths:
        ob_blocked, ob_reason = is_portal_blocked_via_browser(browser_paths[other_browser], PORTAL_RHAON)
        direct_rhaon_blocked[other_browser] = ob_blocked
        print(f"[Negative Proof Rhaon] {other_browser} blocked={ob_blocked} ({ob_reason})")

    portal_isolation_ok, portal_isolation_failures = evaluate_portal_isolation(
        baseline_rhaon_blocked=baseline_rhaon_blocked,
        vpn_portal_checks=portal_checks,
        direct_rhaon_blocked=direct_rhaon_blocked,
    )

    # 3. Latency Benchmark across N rounds
    lat_direct_game: list[float] = []
    lat_vpn_launcher: list[float] = []
    lat_vpn_browser: list[float] = []
    lat_raw_socks5: list[float] = []

    for _ in range(bench_rounds):
        _, _, ms_d, code_d = run_curl_probe(probe_exes["trgame.exe"], PORTAL_RHAON, timeout=15.0)
        if code_d > 0:
            lat_direct_game.append(ms_d)

        ok_l, _, ms_l, _ = run_curl_probe(probe_exes["Launcher.exe"], PORTAL_RHAON, timeout=15.0)
        if ok_l:
            lat_vpn_launcher.append(ms_l)

        ok_s, _, ms_s, _ = run_curl_probe(
            probe_exes["unlisted_app.exe"], PORTAL_RHAON, timeout=15.0, socks5_proxy="socks5h://127.0.0.1:10800"
        )
        if ok_s:
            lat_raw_socks5.append(ms_s)

        ms_b = benchmark_portal_browser_ms(target_browser_path, PORTAL_RHAON)
        if ms_b is not None:
            lat_vpn_browser.append(ms_b)

    # 4. Disconnect & post-cleanup check
    requests.post(f"{api_url}/api/disconnect", timeout=10)
    for _ in range(30):
        time.sleep(0.5)
        st = requests.get(f"{api_url}/api/status", timeout=5).json()
        if st["state"] == "DISCONNECTED":
            break

    clean_ok, clean_issues = check_post_disconnect_clean()
    post_browser_ip = probe_process_ip_with_fallback(target_browser, "post_disconnect", "direct", browser_runner(target_browser_path))
    if post_browser_ip.ip != baseline_ip:
        clean_ok = False
        clean_issues.append(f"Sau disconnect, {target_browser} không về IP gốc ({post_browser_ip.ip} != {baseline_ip}).")

    breakdown = {
        "servers_fetch_ms": t_servers_ms,
        "ovpn_handshake_ms": round((milestones["ovpn_connected_t"] - t_connect0) * 1000, 1) if "ovpn_connected_t" in milestones else None,
        "proxy_ready_ms": round((milestones["proxy_ready_t"] - t_connect0) * 1000, 1) if "proxy_ready_t" in milestones else None,
        "routing_done_ms": round((milestones["routing_done_t"] - t_connect0) * 1000, 1) if "routing_done_t" in milestones else None,
        "total_connect_ms": t_connected_ms,
        "first_browser_kr_ms": probe_results[0].elapsed_ms,
    }

    return {
        "target_browser": target_browser,
        "connected_host": connected_host,
        "vpn_interface_ip": vpn_ip,
        "default_route_iface": default_iface,
        "isolation_ok": isolation_ok,
        "isolation_failures": isolation_failures,
        "portal_isolation_ok": portal_isolation_ok,
        "portal_isolation_failures": portal_isolation_failures,
        "direct_rhaon_blocked": direct_rhaon_blocked,
        "cross_verify": asdict(cross_res),
        "probes": [asdict(r) for r in probe_results],
        "portal_checks": portal_checks,
        "connection_breakdown_ms": breakdown,
        "latency_benchmark": {
            "rounds": bench_rounds,
            "direct_trgame_rhaon": summarize_latencies(lat_direct_game),
            "vpn_launcher_rhaon": summarize_latencies(lat_vpn_launcher),
            "raw_socks5_3proxy_rhaon": summarize_latencies(lat_raw_socks5),
            "vpn_browser_rhaon_dom": summarize_latencies(lat_vpn_browser),
        },
        "post_disconnect_clean": clean_ok,
        "post_disconnect_issues": clean_issues,
    }


def run_benchmark_and_verify(
    browser: str = "msedge.exe",
    host: Optional[str] = None,
    rounds: int = 3,
    verify_switch: bool = False,
    port: int = 18091,
) -> int:
    """Run full live verification and benchmark harness; returns 0 only if all strict checks pass."""
    print("==========================================================================")
    print("  AUTO KOREA VPN - BENCHMARK & STRICT SPLIT-TUNNEL ISOLATION VERIFICATION")
    print("==========================================================================")

    if not is_admin():
        print("❌ LỖI: Cần chạy bằng quyền Administrator để OpenVPN mở TAP và Proxifier hook hệ thống.")
        return 2

    active_tunnels = get_active_vpn_adapters()
    if active_tunnels:
        print("⚠️ CẢNH BÁO: Phát hiện tunnel/VPN khác đang Up (có thể làm sai lệch IP gốc & latency):")
        for ad in active_tunnels:
            print(f"   - {ad.get('Name')}: {ad.get('InterfaceDescription')}")

    browser_paths = {}
    for b_name in ("msedge.exe", "chrome.exe", "firefox.exe"):
        found = find_browser_exe(b_name)
        if found:
            browser_paths[b_name] = found

    if browser not in browser_paths:
        print(f"❌ Không tìm thấy trình duyệt mục tiêu {browser} trên máy.")
        return 2

    other_browser = "chrome.exe" if browser == "msedge.exe" else "msedge.exe"
    if other_browser not in browser_paths:
        other_browser = None

    if not ensure_tap_interface(print):
        print("❌ Card mạng AutoKoreaVPN chưa sẵn sàng.")
        return 2

    probe_dir = tempfile.mkdtemp(prefix="akvpn_probes_")
    server = None
    thread = None

    try:
        probe_exes = create_probe_executables(probe_dir, TARGET_LAUNCHER_EXES + DIRECT_PROBE_EXES)
        print("\n--- PHASE 0: ĐO BASELINE TRƯỚC KHI BẬT VPN ---")
        base_curl = probe_process_ip_with_fallback("unlisted_app.exe", "baseline", "direct", lambda u: run_curl_probe(probe_exes["unlisted_app.exe"], u)[:3])
        base_browser = probe_process_ip_with_fallback(browser, "baseline_browser", "direct", lambda u: run_browser_probe(browser_paths[browser], u))
        base_route = get_windows_default_route_iface()
        baseline_rhaon_blocked, baseline_rhaon_reason = is_portal_blocked_via_curl(probe_exes["unlisted_app.exe"], PORTAL_RHAON)

        print(f"Baseline (curl direct): IP={base_curl.ip}, Country={base_curl.country_code}, RTT={base_curl.elapsed_ms}ms" + (f" err={base_curl.error}" if not base_curl.ok else ""))
        print(f"Baseline ({browser}): IP={base_browser.ip}, Country={base_browser.country_code}, RTT={base_browser.elapsed_ms}ms" + (f" err={base_browser.error}" if not base_browser.ok else ""))
        print(f"Baseline Default Route: {base_route}")
        print(f"Baseline Rhaon WAF block (without VPN): blocked={baseline_rhaon_blocked} ({baseline_rhaon_reason})")

        if not base_curl.ip or not base_browser.ip:
            print("❌ Không lấy được IP baseline (kiểm tra kết nối mạng).")
            return 1
        if base_curl.ip != base_browser.ip:
            print(f"⚠️ Lưu ý: IP curl ({base_curl.ip}) != IP {browser} ({base_browser.ip}) trước khi bật VPN.")

        api_url = f"http://127.0.0.1:{port}"
        server, thread = start_server_in_thread(port=port)
        time.sleep(1.2)

        round_reports = []
        r1 = _run_single_round(
            api_url=api_url,
            target_browser=browser,
            other_browser=other_browser,
            browser_paths=browser_paths,
            probe_exes=probe_exes,
            baseline_ip=base_curl.ip,
            baseline_country=base_curl.country_code,
            baseline_rhaon_blocked=baseline_rhaon_blocked,
            host=host,
            bench_rounds=rounds,
        )
        round_reports.append(r1)

        if verify_switch and other_browser:
            print(f"\n--- PHASE EXTRA: KIỂM CHỨNG ĐẢO TRÌNH DUYỆT SANG {other_browser} ---")
            r2 = _run_single_round(
                api_url=api_url,
                target_browser=other_browser,
                other_browser=browser,
                browser_paths=browser_paths,
                probe_exes=probe_exes,
                baseline_ip=base_curl.ip,
                baseline_country=base_curl.country_code,
                baseline_rhaon_blocked=baseline_rhaon_blocked,
                host=r1["connected_host"],
                bench_rounds=max(1, rounds // 2),
            )
            round_reports.append(r2)

        report_dir = os.path.join(tempfile.gettempdir(), "AutoKoreaVPN_Benchmarks")
        os.makedirs(report_dir, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        report_path = os.path.join(report_dir, f"benchmark_{stamp}.json")
        full_report = {
            "timestamp": stamp,
            "baseline": {
                "ip": base_curl.ip,
                "country": base_curl.country_code,
                "default_route_iface": base_route,
                "rhaon_blocked_without_vpn": baseline_rhaon_blocked,
                "active_other_vpns": active_tunnels,
            },
            "rounds": round_reports,
        }
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(full_report, f, indent=2, ensure_ascii=False)

        print("\n==========================================================================")
        print("  TỔNG KẾT BENCHMARK & KIỂM CHỨNG")
        print("==========================================================================")
        all_ok = True
        for idx, rr in enumerate(round_reports, 1):
            print(f"[Lượt {idx} - {rr['target_browser']} - Host: {rr['connected_host']}]")
            print(f"  Breakdown (ms): {rr['connection_breakdown_ms']}")
            print(f"  Latency Direct (trgame.exe):     {rr['latency_benchmark']['direct_trgame_rhaon']}")
            print(f"  Latency VPN (Launcher.exe):      {rr['latency_benchmark']['vpn_launcher_rhaon']}")
            print(f"  Latency Raw SOCKS5 (3proxy):     {rr['latency_benchmark']['raw_socks5_3proxy_rhaon']}")
            print(f"  Latency Browser DOM ({rr['target_browser']}): {rr['latency_benchmark']['vpn_browser_rhaon_dom']}")

            round_ok = rr["isolation_ok"] and rr["portal_isolation_ok"] and rr["post_disconnect_clean"]
            if not round_ok:
                all_ok = False
                print(f"  ❌ Lỗi cô lập IP: {rr['isolation_failures']}")
                print(f"  ❌ Lỗi cô lập Portal/WAF: {rr['portal_isolation_failures']}")
                print(f"  ❌ Lỗi cleanup: {rr['post_disconnect_issues']}")
            else:
                print("  ✅ PASS 100%: Cô lập chính xác (Browser chọn + Launcher -> KR & vào được Rhaon/Hangame | trgame.exe + Browser khác -> Direct & vẫn bị Rhaon WAF chặn).")

        print(f"\nBáo cáo JSON đã lưu tại: {report_path}")
        return 0 if all_ok else 1

    finally:
        try:
            requests.post(f"http://127.0.0.1:{port}/api/disconnect", timeout=3)
        except Exception:
            pass
        if server is not None:
            server.should_exit = True
        if thread is not None:
            thread.join(timeout=3)
        shutil.rmtree(probe_dir, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description="Auto Korea VPN Benchmark & Split-Tunnel Verification")
    parser.add_argument("--browser", default="msedge.exe", choices=["msedge.exe", "chrome.exe", "firefox.exe"])
    parser.add_argument("--host", default=None, help="Chỉ định hostname server cụ thể (mặc định auto-connect)")
    parser.add_argument("--rounds", type=int, default=3, help="Số vòng đo latency benchmark")
    parser.add_argument("--verify-switch", action="store_true", help="Chạy thêm lượt 2 đảo trình duyệt (Edge <-> Chrome)")
    parser.add_argument("--port", type=int, default=18091, help="Cổng FastAPI tạm để test")
    args = parser.parse_args()

    sys.exit(
        run_benchmark_and_verify(
            browser=args.browser,
            host=args.host,
            rounds=args.rounds,
            verify_switch=args.verify_switch,
            port=args.port,
        )
    )


if __name__ == "__main__":
    main()

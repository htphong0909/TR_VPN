# AUTO_VPN Performance, Stability & Reliability Optimization Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Tối ưu toàn diện `AUTO_VPN` theo 4 mục tiêu cốt lõi: tăng tốc kết nối VPN (pre-flight probe song song + Win32 IP lookup + loại sleep thừa), ổn định kết nối (verify tunnel KR thật + watchdog auto-failover), giảm latency (xếp hạng theo RTT đo thật từ máy user), và chống lỗi tối đa (thread-safe `ConnectionController`, kiểm tra card TAP khi khởi động v3.0, fix Global mode, chặn mở nhầm browser ngoài Proxifier).

**Architecture:** Giữ nguyên chuỗi định tuyến đã kiểm chứng (`OpenVPN TAP-Windows6 -> 3proxy SOCKS5 -> Proxifier Hook`) và tách rõ trách nhiệm qua 3 lớp: (1) `core/vpn/` bổ sung `probe.py` đo TCP/ICMP RTT song song và `egress.py` xác minh IP KR thật qua SOCKS5, kết hợp Win32 `iphlpapi` trong `adapter.py` và OpenVPN management port trong `openvpn.py`; (2) `core/routing/` nhận thẳng `vpn_ip`, bỏ `sleep` cứng và thay bằng condition-based polling; (3) `web/backend/controller.py` quản lý state bằng `threading.RLock` + `session_id` + Watchdog nền tự động failover và cập nhật UI `web/frontend/`.

**Tech Stack:** Python 3.12.9 (`runtime\python.exe`), `ctypes` Win32 (`iphlpapi.dll`, `kernel32.dll`), OpenVPN 2.6.19, `3proxy`, `Proxifier`, FastAPI, Uvicorn, Requests + PySocks, Vanilla JS/HTML5/CSS3.

**Spec:** [`docs/superpowers/specs/2026-11-27-vpn-optimization-design.md`](file:///c:/WORKSPACE/AUTO_VPN/docs/superpowers/specs/2026-11-27-vpn-optimization-design.md)

## Global Constraints
- Nền tảng Windows 10/11 x64; luôn chạy mọi lệnh Python bằng `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B`.
- Repository hiện không dùng Git (không chạy `git commit` trong các bước).
- Giữ tương thích đầy đủ các endpoint REST hiện có (`/api/status`, `/api/servers`, `/api/servers/reload`, `/api/connect`, `/api/disconnect`, `/api/blacklist`, `/api/blacklist/{host}`, `/api/launch-website`, `/api/logs/stream`).
- Tuyệt đối không thay đổi hành vi cô lập: `trgame.exe` và ứng dụng ngoài danh sách luôn đi `Direct`; chỉ trình duyệt chọn và launcher Tales Runner đi qua SOCKS5 `127.0.0.1:10800`.
- Sau khi chạy các unit test có ghi vào `config.json` (như `tests/test_unit_vpn.py`), luôn đưa `config.json` về `{"last_connected": null, "blacklist": {}}` nếu kiểm thử môi trường dev.

---

### Task 1: Pre-flight TCP/ICMP Probe & Real-RTT Ranking (`core/vpn/probe.py`, `core/vpn/vpngate.py`)

**Files:**
- Create: `core/vpn/probe.py`
- Modify: `core/vpn/vpngate.py:1-79`
- Create: `tests/test_vpn_probe.py`

**Interfaces:**
- Produces:
  - `core.vpn.probe.parse_ovpn_endpoint(ovpn_b64: str) -> tuple[str | None, int | None, str]`
  - `core.vpn.probe.probe_tcp_endpoint(ip: str, port: int, timeout: float = 1.5) -> tuple[bool, float | None]`
  - `core.vpn.probe.probe_udp_icmp(ip: str, timeout_ms: int = 1000) -> tuple[bool, float | None]`
  - `core.vpn.probe.calculate_real_server_score(speed_mbps: float, rtt_ms: float | None, sessions: int, reachable: bool, proto: str = "tcp") -> float`
  - `core.vpn.probe.probe_and_rank_servers(servers: list[dict], b64_map: dict[str, str], log_cb=print, max_workers: int = 16) -> list[dict]`
  - `core.vpn.vpngate.get_korea_servers_from_web(log_cb=print, probe: bool = True) -> list[dict]`

- [ ] **Step 1: Write failing unit tests in `tests/test_vpn_probe.py`**

```python
import base64
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.vpn.probe import (
    parse_ovpn_endpoint,
    calculate_real_server_score,
    probe_and_rank_servers,
)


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


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_vpn_probe -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'core.vpn.probe'`.

- [ ] **Step 3: Implement `core/vpn/probe.py` and integrate into `core/vpn/vpngate.py`**

Create `core/vpn/probe.py`:

```python
import base64
import re
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional
from core.common import CREATE_NO_WINDOW


def parse_ovpn_endpoint(ovpn_b64: str) -> tuple[Optional[str], Optional[int], str]:
    """Decode Base64 OVPN config and extract (remote_ip, port, proto)."""
    if not ovpn_b64:
        return None, None, "tcp"
    try:
        raw = base64.b64decode(ovpn_b64, validate=True).decode("utf-8", errors="ignore")
    except Exception:
        return None, None, "tcp"

    proto_match = re.search(r"^\s*proto\s+(\S+)", raw, re.IGNORECASE | re.MULTILINE)
    proto = proto_match.group(1).lower() if proto_match else "tcp"
    if proto.startswith("udp"):
        proto = "udp"
    else:
        proto = "tcp"

    remote_match = re.search(r"^\s*remote\s+(\S+)\s+(\d+)", raw, re.IGNORECASE | re.MULTILINE)
    if not remote_match:
        return None, None, proto

    return remote_match.group(1).strip(), int(remote_match.group(2)), proto


def probe_tcp_endpoint(ip: str, port: int, timeout: float = 1.5) -> tuple[bool, Optional[float]]:
    """Measure real TCP handshake RTT in ms to an OpenVPN TCP port."""
    t0 = time.perf_counter()
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True, round((time.perf_counter() - t0) * 1000, 1)
    except Exception:
        return False, None


def probe_udp_icmp(ip: str, timeout_ms: int = 1000) -> tuple[bool, Optional[float]]:
    """Measure ICMP ping RTT in ms for UDP servers where TCP connect is inapplicable."""
    try:
        res = subprocess.run(
            ["ping", "-n", "1", "-w", str(timeout_ms), ip],
            capture_output=True,
            text=True,
            timeout=(timeout_ms / 1000.0) + 1.5,
            creationflags=CREATE_NO_WINDOW,
        )
        if res.returncode != 0:
            return False, None
        m = re.search(r"(?:time|thời gian)[=<]\s*(\d+)\s*ms", res.stdout, re.IGNORECASE)
        if m:
            return True, float(m.group(1))
        return True, float(timeout_ms) * 0.5
    except Exception:
        return False, None


def calculate_real_server_score(
    speed_mbps: float,
    rtt_ms: Optional[float],
    sessions: int,
    reachable: bool,
    proto: str = "tcp",
) -> float:
    """Rank reachable servers primarily by measured RTT, speed, and low session load."""
    if not reachable:
        return -1000.0 + min(speed_mbps, 100.0) * 0.01

    effective_rtt = max(5.0, float(rtt_ms) if rtt_ms is not None else 350.0)
    rtt_score = 4000.0 / effective_rtt
    speed_score = min(float(speed_mbps), 300.0) * 0.6
    session_penalty = min(max(0, int(sessions)), 200) * 0.25
    proto_bonus = 8.0 if proto == "tcp" else 0.0
    return round(rtt_score + speed_score + proto_bonus - session_penalty, 2)


def _probe_single_server(server: dict, ovpn_b64: str) -> dict:
    ip, port, proto = parse_ovpn_endpoint(ovpn_b64)
    target_ip = ip or server.get("ip", "")
    reachable = False
    real_rtt_ms = None

    if target_ip and proto == "tcp" and port:
        reachable, real_rtt_ms = probe_tcp_endpoint(target_ip, port, timeout=1.5)
    elif target_ip and proto == "udp":
        reachable, real_rtt_ms = probe_udp_icmp(target_ip, timeout_ms=1000)
        if not reachable:
            # Some networks block ICMP while UDP OpenVPN still works; keep behind verified hosts
            reachable = True
            real_rtt_ms = 320.0

    enriched = dict(server)
    enriched["ip"] = target_ip
    enriched["port"] = port
    enriched["proto"] = proto
    enriched["reachable"] = reachable
    enriched["real_rtt_ms"] = real_rtt_ms
    enriched["score"] = calculate_real_server_score(
        speed_mbps=enriched.get("speed", 0.0),
        rtt_ms=real_rtt_ms,
        sessions=enriched.get("sessions", 0),
        reachable=reachable,
        proto=proto,
    )
    return enriched


def probe_and_rank_servers(
    servers: list[dict],
    b64_map: dict[str, str],
    log_cb=print,
    max_workers: int = 16,
) -> list[dict]:
    """Concurrently probe all candidate servers and sort by real-RTT score descending."""
    if not servers:
        return []

    with ThreadPoolExecutor(max_workers=min(max_workers, len(servers))) as pool:
        futures = [
            pool.submit(_probe_single_server, srv, b64_map.get(srv.get("hostname", ""), ""))
            for srv in servers
        ]
        ranked = [f.result() for f in futures]

    ranked.sort(key=lambda s: (s.get("reachable", False), s.get("score", -9999.0)), reverse=True)
    alive_count = sum(1 for s in ranked if s.get("reachable"))
    log_cb(f"📡 Đã đo RTT thực tế {len(ranked)} máy chủ ({alive_count} máy chủ phản hồi tốt).")
    return ranked
```

Update `core/vpn/vpngate.py` to call `probe_and_rank_servers` when `probe=True`:

```python
import csv
import io
import requests
from core.vpn.blacklist import load_config
from core.vpn.probe import probe_and_rank_servers

VPN_GATE_URL = "https://www.vpngate.net/api/iphone/"
_CACHED_SERVERS = {}


def calculate_server_score(speed_bytes, ping_ms, sessions):
    speed_mbps = speed_bytes / (1024 * 1024)
    ping_val = max(1, ping_ms)
    session_val = max(1, sessions)
    score = (speed_mbps * 2.0) + (1000.0 / ping_val * 3.0) + (500.0 / session_val)
    return round(score, 2)


def get_korea_servers_from_web(log_cb=print, probe=True):
    log_cb("⏳ Đang tải danh sách máy chủ từ VPN Gate qua HTTPS...")
    try:
        response = requests.get(VPN_GATE_URL, timeout=12)
        response.raise_for_status()
        csv_data = response.text
    except Exception as e:
        log_cb(f"❌ Lỗi kết nối máy chủ VPN Gate: {e}")
        return []

    lines = csv_data.splitlines()
    csv_lines = [l for l in lines if not l.startswith("*") and l.strip()]

    if len(csv_lines) < 2:
        log_cb("⚠️ Danh sách máy chủ phản hồi rỗng.")
        return []

    reader = csv.DictReader(io.StringIO("\n".join(csv_lines)))
    _CACHED_SERVERS.clear()
    servers = []
    config = load_config()
    blacklist = config.get("blacklist", {})

    for row in reader:
        cc = row.get("CountryShort", "").upper()
        if cc == "KR":
            host = row.get("#HostName") or row.get("HostName") or row.get("IP", "")
            host = host.strip()
            if not host or host in blacklist:
                continue

            try:
                speed_bytes = int(row.get("Speed", 0))
                speed_mbps = round(speed_bytes / (1024 * 1024), 2)
                ping_ms = int(row.get("Ping", 999))
                sessions = int(row.get("NumVpnSessions", 999))
                ovpn_b64 = row.get("OpenVPN_ConfigData_Base64", "")
            except ValueError:
                continue

            if not ovpn_b64:
                continue

            score = calculate_server_score(speed_bytes, ping_ms, sessions)
            _CACHED_SERVERS[host] = ovpn_b64

            servers.append({
                "score": score,
                "hostname": host,
                "speed": speed_mbps,
                "ping": ping_ms,
                "sessions": sessions,
                "ip": row.get("IP", ""),
            })

    if probe and servers:
        servers = probe_and_rank_servers(servers, _CACHED_SERVERS, log_cb=log_cb)
    else:
        servers.sort(key=lambda s: s["score"], reverse=True)

    log_cb(f"✅ Đã tải và tối ưu hóa danh sách {len(servers)} máy chủ.")
    return servers
```

- [ ] **Step 4: Run tests to verify pass**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_vpn_probe tests.test_unit_vpn -v`
Expected: PASS (all tests green; reset `config.json` after `test_unit_vpn`).

---

### Task 2: Fast Win32 Process Check & Win32 IP Helper (`core/common.py`, `core/vpn/adapter.py`)

**Files:**
- Modify: `core/common.py:1-35`
- Modify: `core/vpn/adapter.py:1-59`
- Create: `tests/test_unit_adapter.py`

**Interfaces:**
- Produces:
  - `core.common.is_process_running(exe_name: str) -> bool`
  - `core.vpn.adapter.parse_netsh_ipv4(output: str) -> str | None`
  - `core.vpn.adapter.get_interface_ip(alias: str = "AutoKoreaVPN") -> str | None`
  - `core.vpn.adapter.ensure_tap_interface(log_cb=print) -> bool`

- [ ] **Step 1: Write failing tests in `tests/test_unit_adapter.py`**

```python
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.common import is_process_running
from core.vpn.adapter import parse_netsh_ipv4, get_interface_ip


class TestUnitAdapter(unittest.TestCase):
    def test_is_process_running_detects_python_and_nonexistent(self):
        self.assertTrue(is_process_running("python.exe"))
        self.assertFalse(is_process_running("nonexistent_akvpn_xyz_999.exe"))

    def test_parse_netsh_ipv4_ignores_apipa_and_extracts_valid_ip(self):
        apipa_only = """
Configuration for interface "AutoKoreaVPN"
    DHCP enabled:                         Yes
    IP Address:                           169.254.12.34
"""
        self.assertIsNone(parse_netsh_ipv4(apipa_only))

        valid_out = """
Configuration for interface "AutoKoreaVPN"
    DHCP enabled:                         Yes
    IP Address:                           10.211.1.11
    Subnet Prefix:                        10.211.0.0/16 (mask 255.255.0.0)
"""
        self.assertEqual(parse_netsh_ipv4(valid_out), "10.211.1.11")

    def test_get_interface_ip_returns_none_for_missing_adapter(self):
        self.assertIsNone(get_interface_ip("NonExistentAdapter_9999"))


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_unit_adapter -v`
Expected: FAIL with `ImportError: cannot import name 'is_process_running' from 'core.common'`.

- [ ] **Step 3: Implement `is_process_running` in `core/common.py` and Win32 `iphlpapi` + `netsh` fallback in `core/vpn/adapter.py`**

Add `is_process_running` to `core/common.py`:

```python
import ctypes
import ctypes.wintypes as wt
import subprocess


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", wt.LONG),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


def is_process_running(exe_name: str) -> bool:
    """Fast Win32 snapshot check for a running process image name, with tasklist fallback."""
    target = exe_name.lower()
    try:
        TH32CS_SNAPPROCESS = 0x00000002
        kernel32 = ctypes.windll.kernel32
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap and snap != ctypes.c_void_p(-1).value:
            try:
                entry = _PROCESSENTRY32W()
                entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
                if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
                    while True:
                        if entry.szExeFile.lower() == target:
                            return True
                        if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                            break
                return False
            finally:
                kernel32.CloseHandle(snap)
    except Exception:
        pass

    try:
        out = subprocess.run(
            f'tasklist /FI "IMAGENAME eq {exe_name}"',
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        ).stdout
        return target in out.lower()
    except Exception:
        return False
```

Update `core/vpn/adapter.py`:

```python
import ctypes
import ctypes.wintypes as wt
import os
import re
import socket
import subprocess
import time
from typing import Optional
from core.common import DRIVERS_DIR, CREATE_NO_WINDOW


class _SOCKET_ADDRESS(ctypes.Structure):
    _fields_ = [("lpSockaddr", ctypes.c_void_p), ("iSockaddrLength", ctypes.c_int)]


class _IP_ADAPTER_UNICAST_ADDRESS(ctypes.Structure):
    pass


_IP_ADAPTER_UNICAST_ADDRESS._fields_ = [
    ("Length", wt.ULONG),
    ("Flags", wt.DWORD),
    ("Next", ctypes.POINTER(_IP_ADAPTER_UNICAST_ADDRESS)),
    ("Address", _SOCKET_ADDRESS),
]


class _IP_ADAPTER_ADDRESSES(ctypes.Structure):
    pass


_IP_ADAPTER_ADDRESSES._fields_ = [
    ("Length", wt.ULONG),
    ("IfIndex", wt.DWORD),
    ("Next", ctypes.POINTER(_IP_ADAPTER_ADDRESSES)),
    ("AdapterName", ctypes.c_char_p),
    ("FirstUnicastAddress", ctypes.POINTER(_IP_ADAPTER_UNICAST_ADDRESS)),
    ("FirstAnycastAddress", ctypes.c_void_p),
    ("FirstMulticastAddress", ctypes.c_void_p),
    ("FirstDnsServerAddress", ctypes.c_void_p),
    ("DnsSuffix", wt.LPWSTR),
    ("Description", wt.LPWSTR),
    ("FriendlyName", wt.LPWSTR),
]


def parse_netsh_ipv4(output: str) -> Optional[str]:
    """Parse first non-APIPA IPv4 address from `netsh interface ipv4 show addresses`."""
    if not output:
        return None
    for match in re.finditer(r"(\d{1,3}(?:\.\d{1,3}){3})", output):
        ip = match.group(1)
        if not ip.startswith("169.254.") and not ip.startswith("255."):
            return ip
    return None


def _get_interface_ip_win32(alias: str) -> Optional[str]:
    iphlpapi = ctypes.windll.iphlpapi
    size = wt.ULONG(16384)
    buf = ctypes.create_string_buffer(size.value)
    ret = iphlpapi.GetAdaptersAddresses(2, 0x10, None, buf, ctypes.byref(size))
    if ret == 111:
        buf = ctypes.create_string_buffer(size.value)
        ret = iphlpapi.GetAdaptersAddresses(2, 0x10, None, buf, ctypes.byref(size))
    if ret != 0:
        return None

    cur = ctypes.cast(buf, ctypes.POINTER(_IP_ADAPTER_ADDRESSES))
    while cur:
        adapter = cur.contents
        if adapter.FriendlyName == alias:
            u = adapter.FirstUnicastAddress
            while u:
                addr_ptr = u.contents.Address.lpSockaddr
                if addr_ptr:
                    raw = (ctypes.c_ubyte * 8).from_address(addr_ptr)
                    if raw[0] == 2 and raw[1] == 0:
                        ip = socket.inet_ntoa(bytes(raw[4:8]))
                        if not ip.startswith("169.254."):
                            return ip
                u = u.contents.Next
        cur = adapter.Next
    return None


def get_interface_ip(alias="AutoKoreaVPN"):
    """Fast IPv4 lookup for a named Windows network adapter via Win32 iphlpapi with netsh fallback."""
    try:
        ip = _get_interface_ip_win32(alias)
        if ip:
            return ip
    except Exception:
        pass

    try:
        res = subprocess.run(
            ["netsh", "interface", "ipv4", "show", "addresses", alias],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        if res.returncode == 0:
            return parse_netsh_ipv4(res.stdout)
    except Exception:
        pass
    return None
```

*(Keep existing `ensure_tap_interface(log_cb=print)` in `core/vpn/adapter.py` unchanged.)*

- [ ] **Step 4: Run tests to verify pass**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_unit_adapter -v`
Expected: PASS (3/3 tests).

---

### Task 3: OpenVPN Management Port, Global Mode Fix & Real KR Egress Verifier (`core/vpn/openvpn.py`, `core/vpn/egress.py`)

**Files:**
- Modify: `core/vpn/openvpn.py:1-173`
- Create: `core/vpn/egress.py`
- Create: `tests/test_openvpn_and_egress.py`

**Interfaces:**
- Produces:
  - `core.vpn.openvpn.MGMT_PORT = 7505`
  - `core.vpn.openvpn.build_ovpn_config_lines(raw_config: str, is_proxy_mode: bool = True) -> list[str]`
  - `core.vpn.openvpn.clean_old_profiles(log_cb=print) -> None`
  - `core.vpn.openvpn.check_vpn_status(vpn_name: str = "AutoKoreaVPN") -> bool`
  - `core.vpn.openvpn.create_and_connect(host, log_cb=print, cancel_check=lambda: False, is_proxy_mode=True, timeout_seconds=15) -> tuple[bool, str | None]`
  - `core.vpn.egress.verify_socks5_kr_egress(proxy_port: int = 10800, timeout: float = 4.0, log_cb=print) -> tuple[bool, str | None, str | None, str]`

- [ ] **Step 1: Write failing tests in `tests/test_openvpn_and_egress.py`**

```python
import os
import sys
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.vpn.openvpn import build_ovpn_config_lines, MGMT_PORT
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


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_openvpn_and_egress -v`
Expected: FAIL with `ImportError: cannot import name 'build_ovpn_config_lines' from 'core.vpn.openvpn'`.

- [ ] **Step 3: Implement `build_ovpn_config_lines`, graceful management shutdown & global directives in `core/vpn/openvpn.py` and create `core/vpn/egress.py`**

Update `core/vpn/openvpn.py`:

```python
import os
import time
import queue
import socket
import threading
import base64
import subprocess
from core.common import OPENVPN_EXE, BIN_DIR, CREATE_NO_WINDOW, is_process_running
from core.vpn.vpngate import _CACHED_SERVERS
from core.vpn.blacklist import add_to_blacklist, set_last_connected

MGMT_PORT = 7505


def clean_old_profiles(log_cb=print):
    log_cb("🧹 [Hệ thống] Đang dọn dẹp các phiên kết nối cũ...")
    if not is_process_running("openvpn.exe"):
        return

    try:
        with socket.create_connection(("127.0.0.1", MGMT_PORT), timeout=0.4) as s:
            s.sendall(b"signal SIGTERM\n")
        deadline = time.perf_counter() + 0.8
        while time.perf_counter() < deadline:
            if not is_process_running("openvpn.exe"):
                return
            time.sleep(0.1)
    except Exception:
        pass

    subprocess.run(["taskkill", "/F", "/IM", "openvpn.exe"], capture_output=True, creationflags=CREATE_NO_WINDOW)
    deadline = time.perf_counter() + 1.0
    while time.perf_counter() < deadline:
        if not is_process_running("openvpn.exe"):
            break
        time.sleep(0.05)


def check_vpn_status(vpn_name="AutoKoreaVPN"):
    return is_process_running("openvpn.exe")


def build_ovpn_config_lines(raw_config: str, is_proxy_mode: bool = True) -> list[str]:
    """Normalize decoded OVPN config lines for TAP adapter, management port, and routing mode."""
    config_lines = []
    for line in raw_config.splitlines():
        line_clean = line.strip()
        if not line_clean or line_clean.startswith("#") or line_clean.startswith(";"):
            continue
        if (
            line_clean.startswith("dev ")
            or line_clean.startswith("windows-driver")
            or line_clean.startswith("dev-node")
            or line_clean.startswith("management ")
        ):
            continue
        if not is_proxy_mode and (
            line_clean.startswith("route-nopull") or line_clean.startswith("redirect-gateway")
        ):
            continue
        config_lines.append(line_clean)

    config_lines.extend([
        "windows-driver tap-windows6",
        "dev tap",
        'dev-node "AutoKoreaVPN"',
        f"management 127.0.0.1 {MGMT_PORT}",
        "remap-usr1 SIGTERM",
        "connect-retry-max 1",
        "hand-window 12",
        "server-poll-timeout 8",
        "ping 10",
        "ping-exit 35",
        "block-ipv6",
        'pull-filter ignore "route-ipv6"',
        'pull-filter ignore "ifconfig-ipv6"',
    ])

    if is_proxy_mode:
        config_lines.extend([
            "route-nopull",
            'pull-filter ignore "route"',
            'pull-filter ignore "redirect-gateway"',
            'pull-filter ignore "dhcp-option DNS"',
        ])
    else:
        config_lines.extend([
            "redirect-gateway def1 bypass-dhcp",
            "dhcp-option DNS 8.8.8.8",
            "dhcp-option DNS 8.8.4.4",
            "route-metric 1",
        ])

    config_lines.append("verb 3")
    return config_lines


def create_and_connect(host, log_cb=print, cancel_check=lambda: False, is_proxy_mode=True, timeout_seconds=15):
    clean_old_profiles(log_cb)

    if not host or not str(host).strip():
        log_cb("❌ Tên máy chủ không hợp lệ (Rỗng).")
        return False, None

    host = str(host).strip()
    ovpn_b64 = _CACHED_SERVERS.get(host)
    if not ovpn_b64:
        log_cb(f"❌ Không tìm thấy dữ liệu cấu hình cho máy chủ: {host}")
        return False, None

    try:
        raw_config = base64.b64decode(ovpn_b64).decode("utf-8", errors="ignore")
    except Exception as e:
        log_cb(f"❌ Lỗi giải mã cấu hình máy chủ: {e}")
        return False, None

    config_lines = build_ovpn_config_lines(raw_config, is_proxy_mode=is_proxy_mode)
    log_cb(
        f"⚙️ Đang chuẩn bị cấu hình {'cách ly phân luồng' if is_proxy_mode else 'toàn cục'} cho máy chủ: {host}"
    )
    final_config = "\n".join(config_lines) + "\n"
    profile_path = os.path.join(BIN_DIR, "active_connection.ovpn")
    with open(profile_path, "w", encoding="utf-8") as f:
        f.write(final_config)

    log_cb(f"🚀 Đang khởi động OpenVPN Engine kết nối tới: {host} (Timeout: {timeout_seconds}s)...")
    cmd = [OPENVPN_EXE, "--config", profile_path]

    try:
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE,
            cwd=BIN_DIR,
            creationflags=CREATE_NO_WINDOW,
        )
        log_queue = queue.Queue()

        def stdout_reader():
            try:
                for line in iter(process.stdout.readline, b""):
                    log_queue.put(line)
            except Exception:
                pass
            finally:
                try:
                    process.stdout.close()
                except Exception:
                    pass

        threading.Thread(target=stdout_reader, daemon=True).start()
        connected = False
        recent_logs = []
        start_time = time.time()

        while True:
            if cancel_check():
                log_cb("⚠️ Hủy bỏ theo yêu cầu người dùng.")
                process.kill()
                clean_old_profiles(lambda x: None)
                return False, None

            if time.time() - start_time > timeout_seconds:
                log_cb(f"⏱️ Quá thời gian chờ kết nối OpenVPN ({timeout_seconds}s). Tự động ngắt để đổi máy chủ.")
                process.kill()
                clean_old_profiles(lambda x: None)
                add_to_blacklist(host, f"Connection Timeout ({timeout_seconds}s)")
                return False, None

            try:
                raw_line = log_queue.get(timeout=0.1)
            except queue.Empty:
                if process.poll() is not None:
                    break
                continue

            line_str = raw_line.decode("utf-8", errors="replace").strip()
            recent_logs.append(line_str)
            if len(recent_logs) > 15:
                recent_logs.pop(0)

            if any(x in line_str for x in ["TLS", "tap-windows6", "Sequence", "AUTH", "Fatal", "RESTART", "opened"]):
                log_cb(f"  > [OVPN] {line_str}")

            if "Initialization Sequence Completed" in line_str:
                connected = True
                break
            if any(x in line_str for x in ["AUTH_FAILED", "Fatal error", "SIGTERM"]):
                log_cb("❌ Lỗi giao thức máy chủ.")
                process.kill()
                clean_old_profiles(lambda x: None)
                add_to_blacklist(host, "Protocol Error")
                return False, None

        if connected:
            log_cb("🎉 KẾT NỐI THÀNH CÔNG!")
            set_last_connected(host)
            return True, "AutoKoreaVPN"

        log_cb(f"❌ OpenVPN kết thúc mà không thể kết nối tới {host}.")
        if recent_logs:
            log_cb("  [Chi tiết log OpenVPN gần nhất]:")
            for err_line in recent_logs[-5:]:
                log_cb(f"    ! {err_line}")
        process.kill()
        clean_old_profiles(lambda x: None)
        add_to_blacklist(host, "Connection Terminated")
        return False, None
    except Exception as e:
        log_cb(f"❌ Lỗi ngoại lệ khi khởi động: {e}")
        clean_old_profiles(lambda x: None)
        return False, None
```

Create `core/vpn/egress.py`:

```python
from typing import Optional
import requests

EGRESS_ENDPOINTS = (
    "https://ipinfo.io/json",
    "https://ipv4.geojs.io/v1/ip/geo.json",
)


def verify_socks5_kr_egress(
    proxy_port: int = 10800,
    timeout: float = 4.0,
    log_cb=print,
) -> tuple[bool, Optional[str], Optional[str], str]:
    """Verify actual internet egress and KR country code through local SOCKS5 proxy."""
    proxy_url = f"socks5h://127.0.0.1:{proxy_port}"
    proxies = {"http": proxy_url, "https": proxy_url}
    last_err = "Không nhận được phản hồi GeoIP"

    for url in EGRESS_ENDPOINTS:
        try:
            resp = requests.get(url, proxies=proxies, timeout=timeout)
            if resp.status_code != 200:
                last_err = f"HTTP {resp.status_code} từ {url}"
                continue
            data = resp.json()
            ip = data.get("ip") or data.get("query")
            cc = data.get("countryCode") or data.get("country_code") or data.get("country")
            cc_norm = str(cc).strip().upper() if cc else None
            if not ip:
                last_err = f"Thiếu trường IP từ {url}"
                continue
            if cc_norm == "KR":
                log_cb(f"✅ Xác minh tunnel KR thật qua SOCKS5: {ip} ({cc_norm})")
                return True, str(ip).strip(), cc_norm, "OK"
            last_err = f"IP {ip} thuộc quốc gia '{cc_norm}', không phải KR"
            return False, str(ip).strip(), cc_norm, last_err
        except Exception as e:
            last_err = str(e)

    log_cb(f"❌ Tunnel không thông mạng KR qua SOCKS5: {last_err}")
    return False, None, None, last_err
```

- [ ] **Step 4: Run tests to verify pass**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_openvpn_and_egress -v`
Expected: PASS (2/2 tests).

---

### Task 4: Fast Condition-Based Routing (`core/routing/proxy.py`, `proxifier.py`, `supervisor.py`)

**Files:**
- Modify: `core/routing/proxy.py:54-115`
- Modify: `core/routing/proxifier.py:66-85`
- Modify: `core/routing/supervisor.py:14-123`
- Modify: `tests/test_unit_routing.py:1-35`

**Interfaces:**
- Produces:
  - `core.routing.proxy.stop_3proxy() -> None`
  - `core.routing.proxy.start_3proxy(vpn_ip: str, port: int = 10800, log_cb=print) -> tuple[bool, subprocess.Popen | None]`
  - `core.routing.proxifier.stop_proxifier() -> None`
  - `core.routing.proxifier.ensure_proxifier_ready(log_cb=print) -> str | None`
  - `core.routing.supervisor.RouteSupervisor.start_routing(self, vpn_name: str = "AutoKoreaVPN", target_browsers=None, log_cb=print, vpn_ip: str | None = None) -> bool`

- [ ] **Step 1: Add failing test in `tests/test_unit_routing.py` for pre-resolved `vpn_ip` pass-through**

Append to `TestUnitRouting` in `tests/test_unit_routing.py`:

```python
    def test_start_routing_uses_passed_vpn_ip_without_adapter_poll(self):
        from unittest.mock import patch

        sup = RouteSupervisor(proxy_port=10800)
        with patch("core.routing.supervisor.get_interface_ip") as mock_get_ip, \
             patch("core.routing.supervisor.start_3proxy", return_value=(False, None)):
            ok = sup.start_routing("AutoKoreaVPN", ["msedge.exe"], log_cb=lambda m: None, vpn_ip="10.211.1.99")
        self.assertFalse(ok)
        mock_get_ip.assert_not_called()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_unit_routing -v`
Expected: FAIL with `TypeError: RouteSupervisor.start_routing() got an unexpected keyword argument 'vpn_ip'`.

- [ ] **Step 3: Implement fast condition-based polling in `proxy.py`, `proxifier.py`, and `supervisor.py`**

Update `core/routing/proxy.py` (`stop_3proxy` and `start_3proxy`):

```python
from core.common import PROXY_EXE, PROXY_PKG, BIN_DIR, CREATE_NO_WINDOW, is_process_running

def stop_3proxy():
    if not is_process_running("3proxy.exe"):
        return
    subprocess.run(["taskkill", "/F", "/IM", "3proxy.exe"], capture_output=True, creationflags=CREATE_NO_WINDOW)
    deadline = time.perf_counter() + 1.0
    while time.perf_counter() < deadline:
        if not is_process_running("3proxy.exe"):
            break
        time.sleep(0.05)


def start_3proxy(vpn_ip, port=10800, log_cb=print):
    if not ensure_3proxy_ready(log_cb):
        return False, None

    temp_dir = os.path.join(tempfile.gettempdir(), "AutoKoreaVPN_Bridge")
    os.makedirs(temp_dir, exist_ok=True)
    cfg_path = os.path.join(temp_dir, "3proxy.cfg")

    cfg_content = (
        "nserver 1.1.1.1\n"
        "nserver 8.8.8.8\n"
        "nserver 1.0.0.1\n"
        "nserver 8.8.4.4\n"
        "nscache 65536\n"
        "timeouts 1 5 30 60 180 1800 15 60\n"
        "auth none\n"
        "internal 127.0.0.1\n"
        f"external {vpn_ip}\n"
        f"socks -p{port}\n"
    )
    with open(cfg_path, "w", encoding="utf-8") as f:
        f.write(cfg_content)

    stop_3proxy()

    try:
        proc = subprocess.Popen(
            [PROXY_EXE, cfg_path],
            cwd=BIN_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW,
        )

        deadline = time.perf_counter() + 2.0
        while time.perf_counter() < deadline:
            exit_code = proc.poll()
            if exit_code is not None:
                err = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
                _safe_log(log_cb, f"[-] 3proxy thoát sớm với mã {exit_code}: {err.strip()}")
                return False, None
            if is_proxy_socket_alive(port=port, timeout=0.3):
                _safe_log(log_cb, f"[+] Cầu nối SOCKS5 nội bộ đã sẵn sàng tại 127.0.0.1:{port} (Gắn IP: {vpn_ip})")
                return True, proc
            time.sleep(0.1)

        _safe_log(log_cb, f"[-] 3proxy đang chạy nhưng cổng {port} không phản hồi socket.")
        proc.kill()
        return False, None

    except Exception as e:
        _safe_log(log_cb, f"[-] Lỗi khởi động 3proxy: {e}")
        return False, None
```

Update `core/routing/proxifier.py` (`stop_proxifier` and `ensure_proxifier_ready`):

```python
from core.common import DRIVERS_DIR, CREATE_NO_WINDOW, is_process_running

def stop_proxifier():
    for proc_name in ("Proxifier.exe", "WinSystemHelper.exe"):
        if is_process_running(proc_name):
            subprocess.run(["taskkill", "/F", "/IM", proc_name], capture_output=True, creationflags=CREATE_NO_WINDOW)


def ensure_proxifier_ready(log_cb=print):
    stop_proxifier()
    exe_path = find_proxifier_executable()
    if not exe_path:
        log_cb("💡 Chưa phát hiện Proxifier trên máy, đang tự động cài đặt...")
        if install_proxifier_silent(log_cb):
            exe_path = find_proxifier_executable()

    if exe_path:
        inject_registry_license(log_cb)
        return exe_path

    log_cb("❌ Không thể xác định đường dẫn Proxifier sau cài đặt.")
    return None
```

Update `core/routing/supervisor.py` (`is_healthy` and `start_routing`):

```python
from core.common import CREATE_NO_WINDOW, is_process_running

    def is_healthy(self):
        if not is_proxy_socket_alive(self.proxy_port, timeout=0.8):
            return False
        return is_process_running("Proxifier.exe")

    def start_routing(self, vpn_name="AutoKoreaVPN", target_browsers=None, log_cb=print, vpn_ip=None):
        if not vpn_ip:
            log_cb("⏳ Đang đồng bộ hóa địa chỉ mạng ảo VPN...")
            deadline = time.perf_counter() + 8.0
            while time.perf_counter() < deadline:
                vpn_ip = get_interface_ip(vpn_name)
                if vpn_ip:
                    break
                time.sleep(0.2)

        if not vpn_ip:
            log_cb("❌ Không thể lấy địa chỉ IP ảo từ card mạng OpenVPN.")
            return False

        log_cb(f"✅ Đã nhận IP ảo: {vpn_ip}. Khởi động cầu nối SOCKS5...")
        ok, proc = start_3proxy(vpn_ip, port=self.proxy_port, log_cb=log_cb)
        if not ok:
            return False
        self.proxy_process = proc

        proxifier_exe = ensure_proxifier_ready(log_cb)
        if not proxifier_exe:
            self.stop_routing(log_cb)
            return False

        docs_dir = os.path.join(os.environ.get("USERPROFILE", ""), "Documents", "AutoKoreaVPN")
        os.makedirs(docs_dir, exist_ok=True)
        ppx_path = os.path.join(docs_dir, "talesrunner.ppx")

        profile_xml = generate_proxifier_profile(self.proxy_port, target_browsers)
        with open(ppx_path, "w", encoding="utf-8") as f:
            f.write(profile_xml)

        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0

        try:
            self.proxifier_process = subprocess.Popen(
                [proxifier_exe, ppx_path, "silent-load"],
                creationflags=CREATE_NO_WINDOW,
                startupinfo=startupinfo,
            )
            deadline = time.perf_counter() + 2.5
            while time.perf_counter() < deadline:
                if self.is_healthy():
                    log_cb("✅ Đã kích hoạt Chế độ Phân luồng (Proxifier Hook) thành công.")
                    return True
                time.sleep(0.15)

            log_cb("❌ Kiểm tra sức khỏe phân luồng sau khởi động không đạt.")
            self.stop_routing(log_cb)
            return False
        except Exception as e:
            log_cb(f"❌ Lỗi nạp Proxifier: {e}")
            self.stop_routing(log_cb)
            return False
```

- [ ] **Step 4: Run tests to verify pass**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_unit_routing -v`
Expected: PASS (5/5 tests).

---

### Task 5: Thread-Safe `ConnectionController`, Auto-Failover Watchdog, Browser Safety & Startup TAP (`web/backend/controller.py`, `web/backend/api.py`, `main_app.py`)

**Files:**
- Create: `web/backend/controller.py`
- Modify: `web/backend/api.py:1-246`
- Modify: `main_app.py:48-103`
- Create: `tests/test_connection_controller.py`

**Interfaces:**
- Produces:
  - `web.backend.controller.AppState` (`DISCONNECTED`, `CONNECTING`, `CONNECTED`, `RECONNECTING`, `DISCONNECTING`)
  - `web.backend.controller.select_auto_connect_hosts(servers: list[dict], last_connected: str | None, blacklist: dict, limit: int = 4) -> list[str]`
  - `web.backend.controller.find_browser_executable(browser_name: str) -> str | None`
  - `web.backend.controller.ConnectionController`
  - `web.backend.api.controller` (module singleton used by FastAPI router)

- [ ] **Step 1: Write failing tests in `tests/test_connection_controller.py`**

```python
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
             patch("web.backend.controller.clean_old_profiles"), \
             patch("web.backend.controller.verify_socks5_kr_egress", side_effect=fake_verify), \
             patch("web.backend.controller.add_to_blacklist", side_effect=lambda h, r: blacklisted.append((h, r))), \
             patch("web.backend.controller.set_last_connected"):
            ctrl._run_connection_task(["zombie_kr", "healthy_kr"], "proxy", "msedge.exe", session_id=1)

        st = ctrl.get_status()
        self.assertEqual(st["state"], AppState.CONNECTED)
        self.assertEqual(st["host"], "healthy_kr")
        self.assertEqual(blacklisted, [("zombie_kr", "Tunnel no KR egress")])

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
             patch("web.backend.controller.clean_old_profiles"):
            sid = ctrl.begin_connect(["srv1"], "proxy", "msedge.exe")
            t = threading.Thread(target=ctrl._run_connection_task, args=(["srv1"], "proxy", "msedge.exe", sid), daemon=True)
            t.start()
            started.wait(timeout=2)
            ctrl.cancel_or_disconnect(async_mode=False)
            t.join(timeout=2)

        self.assertEqual(ctrl.get_status()["state"], AppState.DISCONNECTED)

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
             patch("web.backend.controller.clean_old_profiles"), \
             patch("web.backend.controller.verify_socks5_kr_egress", return_value=(True, "218.52.95.131", "KR", "OK")), \
             patch("web.backend.controller.set_last_connected"):
            ctrl.run_watchdog_step()

        st = ctrl.get_status()
        self.assertEqual(st["state"], AppState.CONNECTED)
        self.assertEqual(st["host"], "backup_kr")
        self.assertIn("dropped_kr", blacklisted)

    def test_launch_website_returns_400_when_selected_browser_missing(self):
        app = create_app()
        client = TestClient(app)
        with patch("web.backend.controller.find_browser_executable", return_value=None):
            resp = client.post("/api/launch-website", json={"url": "https://tr.rhaon.co.kr/", "browser": "firefox.exe"})
        self.assertEqual(resp.status_code, 400)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_connection_controller -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'web.backend.controller'`.

- [ ] **Step 3: Implement `web/backend/controller.py`, wire `web/backend/api.py`, and call `ensure_tap_interface` + watchdog in `main_app.py`**

Create `web/backend/controller.py`:

```python
import asyncio
import os
import subprocess
import threading
import time
from typing import Optional

from core.common import CREATE_NO_WINDOW
from core.routing.supervisor import default_supervisor
from core.vpn.adapter import ensure_tap_interface, get_interface_ip
from core.vpn.blacklist import add_to_blacklist, load_config, remove_from_blacklist, set_last_connected
from core.vpn.egress import verify_socks5_kr_egress
from core.vpn.openvpn import check_vpn_status, clean_old_profiles, create_and_connect
from core.vpn.vpngate import get_korea_servers_from_web

BROWSER_CANDIDATES = {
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


class AppState:
    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    RECONNECTING = "RECONNECTING"
    DISCONNECTING = "DISCONNECTING"


def find_browser_executable(browser_name: str) -> Optional[str]:
    """Return full executable path if the chosen browser is installed."""
    for path in BROWSER_CANDIDATES.get(browser_name, []):
        if os.path.exists(path):
            return path
    return None


def select_auto_connect_hosts(
    servers: list[dict],
    last_connected: Optional[str],
    blacklist: dict,
    limit: int = 4,
) -> list[str]:
    """Select candidate hostnames prioritizing a reachable non-blacklisted last_connected."""
    reachable = [
        s["hostname"]
        for s in servers
        if s.get("hostname") and s.get("reachable", True) and s["hostname"] not in blacklist
    ]
    if not reachable:
        reachable = [s["hostname"] for s in servers if s.get("hostname") and s["hostname"] not in blacklist]

    ordered: list[str] = []
    if last_connected and last_connected in reachable:
        ordered.append(last_connected)
    for host in reachable:
        if host not in ordered:
            ordered.append(host)
        if len(ordered) >= limit:
            break
    return ordered[:limit]


class ConnectionController:
    """Thread-safe orchestrator for VPN lifecycle, KR egress verification, and auto-failover watchdog."""

    def __init__(self):
        self._lock = threading.RLock()
        self._state = {
            "state": AppState.DISCONNECTED,
            "host": None,
            "vpn_ip": None,
            "direct_ip": None,
            "mode": "proxy",
            "browser": "msedge.exe",
            "healthy": True,
            "last_error": None,
        }
        self._session_id = 0
        self._desired_connected = False
        self.cached_servers: list[dict] = []
        self._log_subscribers: set[asyncio.Queue] = set()
        self._watchdog_stop = threading.Event()
        self._watchdog_thread: Optional[threading.Thread] = None

    def push_log(self, msg: str):
        timestamp = time.strftime("[%H:%M:%S] ")
        formatted = f"{timestamp}{msg}"
        print(formatted, flush=True)
        for q in list(self._log_subscribers):
            try:
                q.put_nowait(formatted)
            except Exception:
                self._log_subscribers.discard(q)

    def subscribe_logs(self, q: asyncio.Queue):
        self._log_subscribers.add(q)

    def unsubscribe_logs(self, q: asyncio.Queue):
        self._log_subscribers.discard(q)

    def _is_session_active(self, session_id: int) -> bool:
        with self._lock:
            return self._desired_connected and self._session_id == session_id

    def get_status(self) -> dict:
        with self._lock:
            if self._state["state"] == AppState.CONNECTED:
                vpn_alive = check_vpn_status()
                route_alive = default_supervisor.is_healthy() if self._state["mode"] == "proxy" else True
                self._state["healthy"] = vpn_alive and route_alive
            return dict(self._state)

    def get_servers(self) -> list[dict]:
        with self._lock:
            if self.cached_servers:
                return list(self.cached_servers)
        servers = get_korea_servers_from_web(self.push_log)
        with self._lock:
            self.cached_servers = servers
            return list(servers)

    def reload_servers(self) -> list[dict]:
        servers = get_korea_servers_from_web(self.push_log)
        with self._lock:
            self.cached_servers = servers
            return list(servers)

    def begin_connect(self, target_hosts: list[str], mode: str, browser: str, reconnecting: bool = False) -> int:
        with self._lock:
            if not reconnecting and self._state["state"] in (
                AppState.CONNECTING,
                AppState.CONNECTED,
                AppState.RECONNECTING,
            ):
                raise RuntimeError("Hệ thống đang kết nối hoặc đã kết nối.")
            self._session_id += 1
            self._desired_connected = True
            self._state["state"] = AppState.RECONNECTING if reconnecting else AppState.CONNECTING
            self._state["mode"] = mode
            self._state["browser"] = browser
            self._state["healthy"] = True
            self._state["last_error"] = None
            return self._session_id

    def _cleanup_network(self):
        default_supervisor.stop_routing(self.push_log)
        clean_old_profiles(self.push_log)

    def _run_connection_task(self, target_hosts: list[str], mode: str, browser: str, session_id: int):
        is_proxy = mode == "proxy"
        if not ensure_tap_interface(self.push_log):
            with self._lock:
                if self._session_id == session_id:
                    self._desired_connected = False
                    self._state.update({
                        "state": AppState.DISCONNECTED,
                        "host": None,
                        "vpn_ip": None,
                        "last_error": "Card mạng AutoKoreaVPN chưa sẵn sàng.",
                    })
            return

        connected_host = None
        connected_vpn_ip = None

        for attempt, host in enumerate(target_hosts, 1):
            if not self._is_session_active(session_id):
                self.push_log("⚠️ Hủy bỏ kết nối theo yêu cầu người dùng.")
                return

            with self._lock:
                if self._session_id == session_id:
                    self._state["host"] = host

            self.push_log(f"--- 🚀 Thử nghiệm kết nối ({attempt}/{len(target_hosts)}): {host} ---")
            if is_proxy:
                default_supervisor.stop_routing(lambda m: None)

            success, vpn_name = create_and_connect(
                host=host,
                log_cb=self.push_log,
                cancel_check=lambda: not self._is_session_active(session_id),
                is_proxy_mode=is_proxy,
                timeout_seconds=15,
            )
            if not success:
                continue

            if not self._is_session_active(session_id):
                self._cleanup_network()
                return

            vpn_ip = None
            deadline = time.perf_counter() + 8.0
            while time.perf_counter() < deadline:
                if not self._is_session_active(session_id):
                    self._cleanup_network()
                    return
                vpn_ip = get_interface_ip(vpn_name)
                if vpn_ip:
                    break
                time.sleep(0.2)

            if not vpn_ip:
                self.push_log(f"⚠️ {host} không nhận được IP ảo từ Windows DHCP.")
                add_to_blacklist(host, "No DHCP IP")
                self._cleanup_network()
                continue

            if is_proxy:
                if not default_supervisor.start_routing(vpn_name, [browser], self.push_log, vpn_ip=vpn_ip):
                    self.push_log(f"⚠️ Không thể dựng Proxifier/3proxy cho {host}.")
                    self._cleanup_network()
                    continue

                egress_ok, egress_ip, egress_cc, egress_reason = verify_socks5_kr_egress(
                    proxy_port=default_supervisor.proxy_port,
                    timeout=4.0,
                    log_cb=self.push_log,
                )
                if not egress_ok:
                    self.push_log(f"⚠️ {host} tunnel lỗi hoặc không ra IP Hàn ({egress_reason}). Đang đổi máy chủ...")
                    add_to_blacklist(host, "Tunnel no KR egress")
                    self._cleanup_network()
                    continue

            connected_host = host
            connected_vpn_ip = vpn_ip
            break

        with self._lock:
            if not self._is_session_active(session_id):
                self._cleanup_network()
                self._state.update({"state": AppState.DISCONNECTED, "host": None, "vpn_ip": None})
                return

            if not connected_host:
                self._desired_connected = False
                self._state.update({
                    "state": AppState.DISCONNECTED,
                    "host": None,
                    "vpn_ip": None,
                    "healthy": False,
                    "last_error": "Không thể kết nối tới bất kỳ máy chủ KR khả dụng nào.",
                })
                self.push_log("❌ Không thể kết nối tới bất kỳ máy chủ nào.")
                return

            self._state.update({
                "state": AppState.CONNECTED,
                "host": connected_host,
                "vpn_ip": connected_vpn_ip,
                "healthy": True,
                "last_error": None,
            })

        set_last_connected(connected_host)
        if is_proxy:
            self.push_log(f"✅ Phân luồng Proxifier Hook đã sẵn sàng cho {browser}.")
            self.push_log("🎮 Game trgame.exe và các ứng dụng khác sẽ chạy qua mạng gốc.")
        self.push_log(f"🎉 KẾT NỐI VÀ PHÂN LUỒNG HOÀN TẤT: {connected_host}")

    def cancel_or_disconnect(self, async_mode: bool = True) -> str:
        with self._lock:
            cur = self._state["state"]
            self._session_id += 1
            self._desired_connected = False
            if cur == AppState.DISCONNECTED:
                return AppState.DISCONNECTED
            self._state["state"] = AppState.DISCONNECTING

        def do_disc():
            self.push_log("--- 🛑 Đang ngắt kết nối và dọn dẹp hệ thống ---")
            self._cleanup_network()
            with self._lock:
                self._state.update({
                    "state": AppState.DISCONNECTED,
                    "host": None,
                    "vpn_ip": None,
                    "healthy": True,
                })
            self.push_log("✅ Đã ngắt kết nối an toàn. Môi trường mạng nguyên bản.")

        if async_mode:
            threading.Thread(target=do_disc, daemon=True).start()
            return AppState.DISCONNECTING
        do_disc()
        return AppState.DISCONNECTED

    def run_watchdog_step(self):
        """Check active connection health and trigger bounded auto-failover if dropped."""
        with self._lock:
            if self._state["state"] != AppState.CONNECTED or not self._desired_connected:
                return
            mode = self._state["mode"]
            browser = self._state["browser"]
            failed_host = self._state["host"]

        vpn_alive = check_vpn_status()
        route_alive = default_supervisor.is_healthy() if mode == "proxy" else True
        if vpn_alive and route_alive:
            return

        self.push_log(f"⚠️ Watchdog phát hiện rớt kết nối trên {failed_host}. Đang tự động chuyển server...")
        if failed_host:
            add_to_blacklist(failed_host, "Connection dropped")
        self._cleanup_network()

        servers = self.reload_servers()
        cfg = load_config()
        candidates = select_auto_connect_hosts(servers, last_connected=None, blacklist=cfg.get("blacklist", {}), limit=3)
        if not candidates:
            with self._lock:
                self._desired_connected = False
                self._state.update({
                    "state": AppState.DISCONNECTED,
                    "host": None,
                    "vpn_ip": None,
                    "healthy": False,
                    "last_error": "Mất kết nối VPN và không tìm thấy máy chủ dự phòng khả dụng.",
                })
            return

        sid = self.begin_connect(candidates, mode, browser, reconnecting=True)
        self._run_connection_task(candidates, mode, browser, sid)

    def start_watchdog(self):
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            return
        self._watchdog_stop.clear()

        def loop():
            while not self._watchdog_stop.wait(5.0):
                try:
                    self.run_watchdog_step()
                except Exception:
                    pass

        self._watchdog_thread = threading.Thread(target=loop, daemon=True)
        self._watchdog_thread.start()

    def stop_watchdog(self):
        self._watchdog_stop.set()

    def launch_website(self, url: str, browser: str) -> str:
        exe_path = find_browser_executable(browser)
        if not exe_path:
            msg = f"Không tìm thấy trình duyệt {browser} trên máy. Hãy cài đặt hoặc chọn trình duyệt khác trong mục Phân luồng."
            self.push_log(f"❌ {msg}")
            raise FileNotFoundError(msg)

        self.push_log(f"🌐 Mở website: {url} (Trình duyệt: {browser})")
        subprocess.Popen([exe_path, url], creationflags=CREATE_NO_WINDOW)
        return exe_path
```

Update `web/backend/api.py` to delegate cleanly to `controller = ConnectionController()`:

```python
import asyncio
from typing import Optional
from fastapi import APIRouter, BackgroundTasks, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from core.vpn.blacklist import load_config, remove_from_blacklist
from web.backend.controller import ConnectionController, select_auto_connect_hosts

router = APIRouter(prefix="/api")
controller = ConnectionController()


class ConnectRequest(BaseModel):
    host: Optional[str] = None
    mode: Optional[str] = "proxy"
    browser: Optional[str] = "msedge.exe"


class LaunchRequest(BaseModel):
    url: str
    browser: Optional[str] = "msedge.exe"


@router.get("/status")
def get_status():
    return controller.get_status()


@router.get("/servers")
def get_servers():
    return controller.get_servers()


@router.post("/servers/reload")
def reload_servers():
    return controller.reload_servers()


@router.post("/connect")
def connect_server(req: ConnectRequest, background_tasks: BackgroundTasks):
    mode = req.mode or "proxy"
    browser = req.browser or "msedge.exe"
    target_host = req.host

    if target_host and str(target_host).strip():
        hosts_to_try = [str(target_host).strip()]
    else:
        servers = controller.get_servers()
        cfg = load_config()
        hosts_to_try = select_auto_connect_hosts(
            servers,
            last_connected=cfg.get("last_connected"),
            blacklist=cfg.get("blacklist", {}),
            limit=4,
        )

    if not hosts_to_try:
        raise HTTPException(status_code=400, detail="Không tìm thấy máy chủ khả dụng.")

    try:
        sid = controller.begin_connect(hosts_to_try, mode, browser)
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))

    background_tasks.add_task(controller._run_connection_task, hosts_to_try, mode, browser, sid)
    return {"status": "CONNECTING", "target_hosts": hosts_to_try}


@router.post("/disconnect")
def disconnect_server():
    cur_status = controller.get_status()["state"]
    if cur_status == "CONNECTING" or cur_status == "RECONNECTING":
        controller.push_log("⚠️ Yêu cầu hủy kết nối từ người dùng.")
        new_state = controller.cancel_or_disconnect(async_mode=False)
        return {"status": new_state}
    new_state = controller.cancel_or_disconnect(async_mode=True)
    return {"status": new_state}


@router.get("/blacklist")
def get_blacklist():
    return load_config().get("blacklist", {})


@router.delete("/blacklist/{host}")
def delete_blacklist_item(host: str):
    remove_from_blacklist(host)
    controller.push_log(f"✅ Đã gỡ bỏ {host} khỏi danh sách hạn chế.")
    return {"status": "DELETED", "host": host}


@router.post("/launch-website")
def launch_website(req: LaunchRequest):
    browser = req.browser or "msedge.exe"
    try:
        controller.launch_website(req.url, browser)
        return {"status": "LAUNCHED", "url": req.url}
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/logs/stream")
async def stream_logs():
    q: asyncio.Queue = asyncio.Queue()
    controller.subscribe_logs(q)

    async def event_generator():
        try:
            yield "data: [Hệ thống] Kết nối luồng log thời gian thực thành công.\n\n"
            while True:
                msg = await q.get()
                yield f"data: {msg}\n\n"
        except asyncio.CancelledError:
            controller.unsubscribe_logs(q)

    return StreamingResponse(event_generator(), media_type="text/event-stream")
```

Update `main_app.py`:

```python
from core.vpn.adapter import ensure_tap_interface
from web.backend.api import controller

    # Inside main(), after ensure_3proxy_ready() and start_server_in_thread(port=PORT):
    try:
        ensure_tap_interface(controller.push_log)
    except Exception:
        pass
    controller.start_watchdog()

    # Inside finally:
    try:
        controller.stop_watchdog()
    finally:
        emergency_cleanup()
        server.should_exit = True
        os._exit(0)
```

- [ ] **Step 4: Run tests to verify pass**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_connection_controller tests.test_web_backend_api tests.test_standalone_shell -v`
Expected: PASS (all tests green).

---

### Task 6: Frontend Status Banner (`RECONNECTING`, `healthy`, `last_error`), Real RTT Display & Safe Launch Error (`web/frontend/`)

**Files:**
- Modify: `web/frontend/index.html:38-50`
- Modify: `web/frontend/style.css:118-145`
- Modify: `web/frontend/app.js:60-216`
- Modify: `tests/test_web_backend_api.py:26-43`

**Interfaces:**
- Consumes: `/api/status` (`state`, `host`, `vpn_ip`, `healthy`, `last_error`), `/api/servers` (`score`, `hostname`, `speed`, `ping`, `real_rtt_ms`, `proto`, `reachable`, `sessions`), `/api/launch-website` (HTTP 400 JSON `detail`).

- [ ] **Step 1: Add failing assertions to `tests/test_web_backend_api.py`**

Append assertions in `tests/test_web_backend_api.py`:

```python
    def test_frontend_supports_reconnecting_and_error_banner(self):
        html_resp = self.client.get("/")
        self.assertIn("statusErrorBanner", html_resp.text)

        js_resp = self.client.get("/app.js")
        self.assertIn("RECONNECTING", js_resp.text)
        self.assertIn("data.healthy", js_resp.text)
        self.assertIn("last_error", js_resp.text)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_web_backend_api -v`
Expected: FAIL with `AssertionError: 'statusErrorBanner' not found`.

- [ ] **Step 3: Update `web/frontend/index.html`, `style.css`, and `app.js`**

1. In `web/frontend/index.html`, right under `<h2 class="card-title">BẢNG ĐIỀU KHIỂN</h2>`:

```html
<div id="statusErrorBanner" class="error-banner" hidden></div>
```

2. In `web/frontend/style.css`, add styles for `.status-dot.reconnecting`, `.status-dot.degraded`, `.error-banner`, `.proto-tag`:

```css
.status-dot.reconnecting {
    background-color: var(--accent-orange);
    box-shadow: 0 0 12px var(--accent-orange);
    animation: pulse 0.8s infinite;
}

.status-dot.degraded {
    background-color: var(--accent-orange);
    box-shadow: 0 0 12px var(--accent-orange);
}

.error-banner {
    background: rgba(239, 68, 68, 0.14);
    border: 1px solid rgba(239, 68, 68, 0.4);
    color: #fca5a5;
    border-radius: 10px;
    padding: 8px 12px;
    font-size: 12px;
    margin-bottom: 10px;
}

.proto-tag {
    display: inline-block;
    font-size: 10px;
    font-family: var(--font-mono);
    padding: 1px 5px;
    border-radius: 4px;
    background: rgba(56, 189, 248, 0.15);
    color: #38bdf8;
    margin-left: 4px;
}
```

3. Update `web/frontend/app.js`:

```javascript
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
        btnDisc.textContent = "🛑 NGẮT KẾT NỐI AN TOÀN";
        badgeVpn.textContent = `VPN IP: ${data.vpn_ip || "10.211.x.x"}`;
        badgeVpn.style.color = degraded ? "#fbbf24" : "#34d399";
    } else if (data.state === "RECONNECTING") {
        dot.classList.add("reconnecting");
        label.textContent = `ĐANG TỰ ĐỘNG CHUYỂN SERVER... (${data.host || ""})`;
        btnAuto.disabled = true;
        btnDisc.disabled = false;
        btnDisc.textContent = "⚠️ HỦY KẾT NỐI";
        badgeVpn.textContent = "VPN: Đang phục hồi...";
        badgeVpn.style.color = "#fbbf24";
    } else if (data.state === "CONNECTING") {
        dot.classList.add("connecting");
        label.textContent = `ĐANG KẾT NỐI... (${data.host || ""})`;
        btnAuto.disabled = true;
        btnDisc.disabled = false;
        btnDisc.textContent = "⚠️ HỦY KẾT NỐI";
        badgeVpn.textContent = "VPN: Đang cấu hình...";
        badgeVpn.style.color = "#fbbf24";
    } else if (data.state === "DISCONNECTING") {
        dot.classList.add("connecting");
        label.textContent = "ĐANG NGẮT KẾT NỐI...";
        btnAuto.disabled = true;
        btnDisc.disabled = true;
        btnDisc.textContent = "⏳ Đang ngắt...";
        badgeVpn.textContent = "VPN: Đang dọn dẹp...";
    } else {
        label.textContent = "CHƯA KẾT NỐI";
        btnAuto.disabled = false;
        btnDisc.disabled = true;
        btnDisc.textContent = "🛑 NGẮT KẾT NỐI AN TOÀN";
        badgeVpn.textContent = "VPN: Chưa kết nối";
        badgeVpn.style.color = "#94a3b8";
    }
}

function renderServerTable(servers) {
    const tbody = document.getElementById("serverTableBody");
    if (!servers || servers.length === 0) {
        tbody.innerHTML = `<tr><td colspan="6" class="loading-cell">Không có máy chủ nào khả dụng.</td></tr>`;
        return;
    }

    tbody.innerHTML = "";
    servers.forEach((s) => {
        const tr = document.createElement("tr");
        if (s.reachable === false) {
            tr.style.opacity = "0.45";
        }
        const protoTag = s.proto ? `<span class="proto-tag">${String(s.proto).toUpperCase()}</span>` : "";
        const pingDisplay = s.real_rtt_ms != null ? `${s.real_rtt_ms} ms` : (s.reachable === false ? "Timeout" : `${s.ping} ms`);
        tr.innerHTML = `
            <td><span class="score-badge">${s.score}</span></td>
            <td><strong>${s.hostname}</strong>${protoTag}</td>
            <td><span class="speed-text">${s.speed} Mbps</span></td>
            <td>${pingDisplay}</td>
            <td>${s.sessions}</td>
            <td>
                <button class="btn-connect-row" onclick="handleManualConnect('${s.hostname}')">
                    Kết nối
                </button>
            </td>
        `;
        tbody.appendChild(tr);
    });
}

async function launchWebsite(url) {
    const { browser } = getSelectedOptions();
    try {
        const resp = await fetch(`${API_BASE}/api/launch-website`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ url, browser })
        });
        if (!resp.ok) {
            const err = await resp.json().catch(() => ({}));
            alert(err.detail || `Không thể mở bằng trình duyệt ${browser}.`);
        }
    } catch (e) {
        alert("Lỗi kết nối tới backend: " + e.message);
    }
}
```

- [ ] **Step 4: Run full offline suite & clean `config.json`**

Run:
`C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_vpn_probe tests.test_unit_adapter tests.test_openvpn_and_egress tests.test_unit_routing tests.test_connection_controller tests.test_web_backend_api tests.test_standalone_shell tests.test_binaries tests.test_launcher tests.test_unit_vpn tests.test_benchmark_logic -v`

Expected: ALL tests PASS (`OK`). Reset `config.json` back to `{"last_connected": null, "blacklist": {}}` and re-run `tests/benchmark_and_verify.py --verify-switch --rounds 3` as Administrator to compare real before/after connection speed and stability metrics.

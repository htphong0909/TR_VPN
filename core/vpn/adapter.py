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
    ("PrefixOrigin", wt.ULONG),
    ("SuffixOrigin", wt.ULONG),
    ("DadState", wt.ULONG),
    ("ValidLifetime", wt.ULONG),
    ("PreferredLifetime", wt.ULONG),
    ("LeaseLifetime", wt.ULONG),
    ("OnLinkPrefixLength", ctypes.c_ubyte),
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
    ("PhysicalAddress", ctypes.c_ubyte * 8),
    ("PhysicalAddressLength", wt.DWORD),
    ("Flags", wt.DWORD),
    ("Mtu", wt.DWORD),
    ("IfType", wt.DWORD),
    ("OperStatus", wt.ULONG),
]


def parse_netsh_ipv4(output: str) -> Optional[str]:
    """Parse first valid non-APIPA, non-zero IPv4 address from `netsh interface ipv4 show addresses`."""
    if not output:
        return None
    for match in re.finditer(r"(\d{1,3}(?:\.\d{1,3}){3})", output):
        ip = match.group(1)
        if ip != "0.0.0.0" and not ip.startswith("169.254.") and not ip.startswith("255."):
            return ip
    return None


def _get_interface_ip_win32(alias: str) -> Optional[str]:
    iphlpapi = ctypes.windll.iphlpapi
    iphlpapi.GetAdaptersAddresses.argtypes = [
        wt.ULONG,
        wt.ULONG,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(wt.ULONG),
    ]
    iphlpapi.GetAdaptersAddresses.restype = wt.ULONG

    size = wt.ULONG(16384)
    buf = ctypes.create_string_buffer(size.value)
    ret = iphlpapi.GetAdaptersAddresses(2, 0x10, None, buf, ctypes.byref(size))
    if ret == 111:
        buf = ctypes.create_string_buffer(size.value)
        ret = iphlpapi.GetAdaptersAddresses(2, 0x10, None, buf, ctypes.byref(size))
    if ret != 0:
        raise OSError(f"GetAdaptersAddresses failed with error code {ret}")

    cur = ctypes.cast(buf, ctypes.POINTER(_IP_ADAPTER_ADDRESSES))
    while cur:
        adapter = cur.contents
        if adapter.FriendlyName == alias and adapter.OperStatus == 1:
            u = adapter.FirstUnicastAddress
            while u:
                if u.contents.DadState == 4:
                    addr_ptr = u.contents.Address.lpSockaddr
                    if addr_ptr:
                        raw = (ctypes.c_ubyte * 8).from_address(addr_ptr)
                        if raw[0] == 2 and raw[1] == 0:
                            ip = socket.inet_ntoa(bytes(raw[4:8]))
                            if ip != "0.0.0.0" and not ip.startswith("169.254."):
                                return ip
                u = u.contents.Next
        cur = adapter.Next
    return None


def get_interface_ip(alias="AutoKoreaVPN"):
    """Fast IPv4 lookup for a named Windows network adapter via Win32 iphlpapi with netsh fallback."""
    try:
        return _get_interface_ip_win32(alias)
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


def is_interface_connected(alias="AutoKoreaVPN") -> bool:
    """Return True when the adapter is operationally up with a preferred valid IPv4 address."""
    return bool(get_interface_ip(alias))


def flush_dns_cache() -> bool:
    """Flush Windows DNS resolver cache via dnsapi, falling back to ipconfig /flushdns."""
    try:
        dnsapi = ctypes.windll.dnsapi
        dnsapi.DnsFlushResolverCache.restype = wt.BOOL
        if dnsapi.DnsFlushResolverCache():
            return True
    except Exception:
        pass

    try:
        res = subprocess.run(
            ["ipconfig", "/flushdns"],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        return res.returncode == 0
    except Exception:
        return False


def _set_ipv4_metric(alias: str, metric: int) -> bool:
    try:
        res = subprocess.run(
            ["netsh", "interface", "ipv4", "set", "interface", alias, f"metric={metric}"],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        if res.returncode == 0:
            return True
    except Exception:
        pass

    safe_alias = str(alias).replace("'", "''")
    ps_cmd = (
        f"Set-NetIPInterface -InterfaceAlias '{safe_alias}' -AddressFamily IPv4 "
        f"-InterfaceMetric {metric} -AutomaticMetric Disabled"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        return res.returncode == 0
    except Exception:
        return False


def configure_tap_interface(alias="AutoKoreaVPN", proxy_mode=True, log_cb=print) -> bool:
    """Configure TAP adapter metric and DNS for split-tunnel proxy mode or global VPN mode."""
    if proxy_mode:
        metric_ok = _set_ipv4_metric(alias, 9999)
        dns_ok = False
        try:
            res = subprocess.run(
                ["netsh", "interface", "ipv4", "set", "dnsservers", f"name={alias}", "source=static", "address=none"],
                capture_output=True,
                text=True,
                creationflags=CREATE_NO_WINDOW,
            )
            dns_ok = res.returncode == 0
        except Exception:
            dns_ok = False

        # Best-effort IPv6 deprioritization
        try:
            subprocess.run(
                ["netsh", "interface", "ipv6", "set", "interface", alias, "metric=9999"],
                capture_output=True,
                text=True,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception:
            pass

        if not (metric_ok and dns_ok):
            log_cb(f"⚠️ Cấu hình TAP '{alias}' (Proxy mode) chưa hoàn tất (metric={metric_ok}, dns={dns_ok}).")
        return metric_ok and dns_ok

    dns_ok = False
    try:
        res = subprocess.run(
            ["netsh", "interface", "ipv4", "set", "dnsservers", f"name={alias}", "source=dhcp"],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        dns_ok = res.returncode == 0
    except Exception:
        dns_ok = False

    metric_ok = _set_ipv4_metric(alias, 10)
    if not (metric_ok and dns_ok):
        log_cb(f"⚠️ Cấu hình TAP '{alias}' (Global mode) chưa hoàn tất (metric={metric_ok}, dns={dns_ok}).")
    return metric_ok and dns_ok


def cleanup_stale_vpn_routes(alias="AutoKoreaVPN", log_cb=print) -> None:
    """Remove orphaned OpenVPN split-default routes and restore high metric on disconnected TAP."""
    safe_alias = str(alias).replace("'", "''")
    ps_cmd = (
        f"Get-NetRoute -InterfaceAlias '{safe_alias}' -ErrorAction SilentlyContinue "
        "| Where-Object { $_.DestinationPrefix -in @('0.0.0.0/1','128.0.0.0/1') } "
        "| Remove-NetRoute -Confirm:$false -ErrorAction SilentlyContinue"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as e:
        log_cb(f"⚠️ Không thể xóa route OpenVPN cũ trên '{alias}': {e}")

    try:
        subprocess.run(
            ["netsh", "interface", "ipv4", "set", "interface", alias, "metric=9999"],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as e:
        log_cb(f"⚠️ Không thể khôi phục metric=9999 trên '{alias}': {e}")


def get_default_route_interface() -> Optional[str]:
    """Return the InterfaceAlias owning the lowest-metric IPv4 default route (0.0.0.0/0)."""
    ps_cmd = (
        "Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue "
        "| Sort-Object @{Expression={$_.RouteMetric + $_.InterfaceMetric}} "
        "| Select-Object -First 1 -ExpandProperty InterfaceAlias"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip().splitlines()[0].strip() or None
    except Exception:
        pass
    return None


def _enable_adapter(alias: str) -> None:
    safe_alias = str(alias).replace("'", "''")
    try:
        subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                f"Enable-NetAdapter -Name '{safe_alias}' -Confirm:$false -ErrorAction SilentlyContinue",
            ],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception:
        pass


def ensure_tap_interface(log_cb=print, _allow_install=True):
    """
    Kiểm tra và tự động cấu hình card mạng AutoKoreaVPN:
    1. Kiểm tra card AutoKoreaVPN có sẵn.
    2. Đổi tên card TAP gốc đầu tiên nếu chưa đổi.
    3. Chạy silent installer drivers/tap_setup.exe nếu máy hoàn toàn chưa có card mạng TAP.
    """
    log_cb("🔍 Đang kiểm tra cấu hình card mạng OpenVPN...")

    # 1. Kiểm tra card AutoKoreaVPN
    check_cmd = [
        "powershell",
        "-NoProfile",
        "-Command",
        "Get-NetAdapter -Name 'AutoKoreaVPN' -ErrorAction SilentlyContinue",
    ]
    res = subprocess.run(check_cmd, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
    if res.stdout.strip():
        _enable_adapter("AutoKoreaVPN")
        configure_tap_interface("AutoKoreaVPN", proxy_mode=True, log_cb=log_cb)
        log_cb("✅ Card mạng 'AutoKoreaVPN' đã sẵn sàng.")
        return True

    # 2. Tìm card TAP gốc đầu tiên chưa đổi tên
    find_tap_ps = (
        "Get-NetAdapter | Where-Object { $_.InterfaceDescription -match 'TAP-Windows Adapter V9' } "
        "| Select-Object -First 1 -ExpandProperty Name"
    )
    res_find = subprocess.run(
        ["powershell", "-NoProfile", "-Command", find_tap_ps],
        capture_output=True,
        text=True,
        creationflags=CREATE_NO_WINDOW,
    )
    lines = [ln.strip() for ln in res_find.stdout.splitlines() if ln.strip()]
    default_tap_name = lines[0] if lines else ""

    if default_tap_name:
        log_cb(f"⚙️ Đang đổi tên card '{default_tap_name}' thành 'AutoKoreaVPN'...")
        safe_tap = default_tap_name.replace("'", "''")
        rename_cmd = [
            "powershell",
            "-NoProfile",
            "-Command",
            f"Rename-NetAdapter -Name '{safe_tap}' -NewName 'AutoKoreaVPN'",
        ]
        subprocess.run(rename_cmd, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
        _enable_adapter("AutoKoreaVPN")
        configure_tap_interface("AutoKoreaVPN", proxy_mode=True, log_cb=log_cb)
        return True

    # 3. Tự động cài đặt card mạng bằng bộ cài siêu nhẹ drivers/tap_setup.exe (chỉ thử 1 lần)
    if not _allow_install:
        return False

    tap_setup = os.path.join(DRIVERS_DIR, "tap_setup.exe")
    if os.path.exists(tap_setup):
        log_cb("🚀 Máy mới chưa có card mạng TAP, đang tự động cài đặt ngầm (Silent)...")
        try:
            subprocess.run([tap_setup, "/S"], check=True, creationflags=CREATE_NO_WINDOW)
            time.sleep(3)
            return ensure_tap_interface(log_cb, _allow_install=False)
        except Exception as e:
            log_cb(f"❌ Lỗi tự động cài đặt card mạng TAP: {e}")
    else:
        log_cb(f"❌ Không tìm thấy file tap_setup.exe tại: {tap_setup}")

    return False

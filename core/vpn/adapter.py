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

def ensure_tap_interface(log_cb=print):
    """
    Kiểm tra và tự động cấu hình card mạng AutoKoreaVPN:
    1. Kiểm tra card AutoKoreaVPN có sẵn.
    2. Đổi tên card TAP gốc nếu chưa đổi.
    3. Chạy silent installer drivers/tap_setup.exe nếu máy hoàn toàn chưa có card mạng TAP.
    """
    log_cb("🔍 Đang kiểm tra cấu hình card mạng OpenVPN...")
    
    # 1. Kiểm tra card AutoKoreaVPN
    check_cmd = 'powershell -Command "Get-NetAdapter -Name \'AutoKoreaVPN\' -ErrorAction SilentlyContinue"'
    res = subprocess.run(check_cmd, capture_output=True, text=True, shell=True, creationflags=CREATE_NO_WINDOW)
    if res.stdout.strip():
        log_cb("✅ Card mạng 'AutoKoreaVPN' đã sẵn sàng.")
        return True

    # 2. Tìm card TAP gốc chưa đổi tên
    find_tap_ps = "Get-NetAdapter | Where-Object { $_.InterfaceDescription -match 'TAP-Windows Adapter V9' } | Select-Object -ExpandProperty Name"
    res_find = subprocess.run(f'powershell -Command "{find_tap_ps}"', capture_output=True, text=True, shell=True, creationflags=CREATE_NO_WINDOW)
    default_tap_name = res_find.stdout.strip()

    if default_tap_name:
        log_cb(f"⚙️ Đang đổi tên card '{default_tap_name}' thành 'AutoKoreaVPN'...")
        rename_cmd = f'powershell -Command "Rename-NetAdapter -Name \'{default_tap_name}\' -NewName \'AutoKoreaVPN\'"'
        subprocess.run(rename_cmd, shell=True, creationflags=CREATE_NO_WINDOW)
        return True

    # 3. Tự động cài đặt card mạng bằng bộ cài siêu nhẹ drivers/tap_setup.exe (nếu thiếu)
    tap_setup = os.path.join(DRIVERS_DIR, "tap_setup.exe")
    if os.path.exists(tap_setup):
        log_cb("🚀 Máy mới chưa có card mạng TAP, đang tự động cài đặt ngầm (Silent)...")
        try:
            subprocess.run([tap_setup, "/S"], check=True, creationflags=CREATE_NO_WINDOW)
            time.sleep(3)
            return ensure_tap_interface(log_cb)
        except Exception as e:
            log_cb(f"❌ Lỗi tự động cài đặt card mạng TAP: {e}")
    else:
        log_cb(f"❌ Không tìm thấy file tap_setup.exe tại: {tap_setup}")

    return False

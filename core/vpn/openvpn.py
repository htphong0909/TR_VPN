import base64
import collections
import os
import queue
import socket
import subprocess
import threading
import time
from typing import Optional
from core.common import OPENVPN_EXE, BIN_DIR, CREATE_NO_WINDOW, is_process_running
from core.vpn.adapter import (
    cleanup_stale_vpn_routes,
    configure_tap_interface,
    flush_dns_cache,
    is_interface_connected,
)
from core.vpn.vpngate import _CACHED_SERVERS
from core.vpn.blacklist import add_to_blacklist, set_last_connected

MGMT_PORT = 7505

_STRIP_PREFIXES = (
    "dev ",
    "windows-driver",
    "dev-node",
    "management ",
    "persist-tun",
    "persist-key",
    "resolv-retry",
    "keepalive",
    "ping ",
    "ping-restart",
    "ping-exit",
    "inactive",
    "verb ",
)


def clean_old_profiles(log_cb=print):
    """Terminate any running OpenVPN processes cleanly via management socket, falling back to taskkill."""
    log_cb("🧹 [Hệ thống] Đang dọn dẹp các phiên kết nối cũ...")
    if not is_process_running("openvpn.exe"):
        return

    try:
        with socket.create_connection(("127.0.0.1", MGMT_PORT), timeout=0.4) as s:
            s.sendall(b"signal SIGTERM\n")
        deadline = time.perf_counter() + 3.0
        while time.perf_counter() < deadline:
            if not is_process_running("openvpn.exe"):
                flush_dns_cache()
                return
            time.sleep(0.05)
    except Exception:
        pass

    subprocess.run(["taskkill", "/F", "/IM", "openvpn.exe"], capture_output=True, creationflags=CREATE_NO_WINDOW)
    deadline = time.perf_counter() + 1.5
    while time.perf_counter() < deadline:
        if not is_process_running("openvpn.exe"):
            break
        time.sleep(0.05)
    cleanup_stale_vpn_routes("AutoKoreaVPN", log_cb=lambda m: None)
    flush_dns_cache()


def query_openvpn_mgmt_state(timeout: float = 0.5) -> Optional[str]:
    """Query OpenVPN management socket state; returns 'CONNECTED,SUCCESS', state name, or None."""
    try:
        with socket.create_connection(("127.0.0.1", MGMT_PORT), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(b"state\n")
            chunks = []
            total = 0
            while total < 8192:
                data = s.recv(1024)
                if not data:
                    break
                chunks.append(data)
                total += len(data)
                decoded = b"".join(chunks).decode("utf-8", errors="ignore")
                if any(ln.strip() == "END" for ln in decoded.splitlines()):
                    break
            text = b"".join(chunks).decode("utf-8", errors="ignore")
            for line in text.splitlines():
                ln = line.strip()
                if (
                    not ln
                    or ln.startswith(">")
                    or ln == "END"
                    or ln.startswith("SUCCESS:")
                    or ln.startswith("ERROR:")
                ):
                    continue
                parts = ln.split(",")
                if len(parts) >= 2:
                    state = parts[1].strip()
                    status = parts[2].strip() if len(parts) >= 3 else ""
                    if state == "CONNECTED" and status == "SUCCESS":
                        return "CONNECTED,SUCCESS"
                    return state
            return None
    except Exception:
        return None


def check_vpn_status(vpn_name="AutoKoreaVPN", deep: bool = False) -> bool:
    """Return True when OpenVPN is running (and tunnel/mgmt healthy when deep=True)."""
    if not is_process_running("openvpn.exe"):
        return False
    if not deep:
        return True
    mgmt_state = query_openvpn_mgmt_state()
    if mgmt_state is not None and not mgmt_state.startswith("CONNECTED"):
        return False
    return is_interface_connected(vpn_name)


def build_ovpn_config_lines(raw_config: str, is_proxy_mode: bool = True) -> list[str]:
    """Normalize decoded OVPN config lines for TAP adapter, management port, and routing mode."""
    config_lines = []
    for line in raw_config.splitlines():
        line_clean = line.strip()
        if not line_clean or line_clean.startswith("#") or line_clean.startswith(";"):
            continue
        low = line_clean.lower()
        if any(low.startswith(prefix) for prefix in _STRIP_PREFIXES):
            continue
        if not is_proxy_mode and (
            low.startswith("route-nopull") or low.startswith("redirect-gateway")
        ):
            continue
        if is_proxy_mode and (
            low.startswith("redirect-gateway") or low.startswith("dhcp-option")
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
        "resolv-retry 10",
        "hand-window 12",
        "server-poll-timeout 8",
        'pull-filter ignore "ping"',
        'pull-filter ignore "keepalive"',
        'pull-filter ignore "ping-restart"',
        "ping 10",
        "ping-exit 30",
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


def _kill_process_safely(process) -> None:
    try:
        process.kill()
    except Exception:
        pass
    try:
        process.wait(timeout=1.0)
    except Exception:
        pass


def create_and_connect(host, log_cb=print, cancel_check=lambda: False, is_proxy_mode=True, timeout_seconds=15):
    """Build an OpenVPN profile for host, launch openvpn.exe, and wait for tunnel establishment."""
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

    configure_tap_interface("AutoKoreaVPN", proxy_mode=is_proxy_mode, log_cb=log_cb)
    log_cb(f"🚀 Đang khởi động OpenVPN Engine kết nối tới: {host} (Timeout: {timeout_seconds}s)...")
    cmd = [OPENVPN_EXE, "--config", profile_path]

    try:
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            cwd=BIN_DIR,
            creationflags=CREATE_NO_WINDOW,
        )
        log_queue = queue.Queue()
        handshake_done = threading.Event()
        recent_ring = collections.deque(maxlen=50)

        def stdout_reader():
            try:
                for line in iter(process.stdout.readline, b""):
                    if not handshake_done.is_set():
                        log_queue.put(line)
                    else:
                        recent_ring.append(line)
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

        try:
            while True:
                if cancel_check():
                    log_cb("⚠️ Hủy bỏ theo yêu cầu người dùng.")
                    _kill_process_safely(process)
                    clean_old_profiles(lambda x: None)
                    return False, None

                if time.time() - start_time > timeout_seconds:
                    log_cb(f"⏱️ Quá thời gian chờ kết nối OpenVPN ({timeout_seconds}s). Tự động ngắt để đổi máy chủ.")
                    _kill_process_safely(process)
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
                    _kill_process_safely(process)
                    clean_old_profiles(lambda x: None)
                    add_to_blacklist(host, "Protocol Error")
                    return False, None
        finally:
            handshake_done.set()

        if connected:
            log_cb("🎉 KẾT NỐI THÀNH CÔNG!")
            set_last_connected(host)
            return True, "AutoKoreaVPN"

        log_cb(f"❌ OpenVPN kết thúc mà không thể kết nối tới {host}.")
        if recent_logs:
            log_cb("  [Chi tiết log OpenVPN gần nhất]:")
            for err_line in recent_logs[-5:]:
                log_cb(f"    ! {err_line}")
        _kill_process_safely(process)
        clean_old_profiles(lambda x: None)
        add_to_blacklist(host, "Connection Terminated")
        return False, None
    except Exception as e:
        log_cb(f"❌ Lỗi ngoại lệ khi khởi động: {e}")
        clean_old_profiles(lambda x: None)
        return False, None

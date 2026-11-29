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
    """Terminate any running OpenVPN processes cleanly via management socket, falling back to taskkill."""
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
    """Return True when openvpn.exe is currently running."""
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

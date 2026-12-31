import os
import sys
import time
import ctypes
import tempfile
import atexit
import urllib.request

# Đảm bảo bảng mã UTF-8 trên console Windows
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

from core.updater.runner import run_startup_gate
from core.updater.splash import WinFormsSplash

PORT = 18080
SERVER_URL = f"http://127.0.0.1:{PORT}"


def emergency_cleanup():
    """Stop active routing and clean temporary OpenVPN profiles using lazy imports."""
    try:
        from core.routing.supervisor import default_supervisor
        from core.vpn.openvpn import clean_old_profiles

        default_supervisor.stop_routing(lambda m: None)
        clean_old_profiles(lambda m: None)
    except Exception:
        pass
    try:
        from core.vpn.adapter import cleanup_stale_vpn_routes

        cleanup_stale_vpn_routes("AutoKoreaVPN", log_cb=lambda m: None)
    except Exception:
        pass
    try:
        from core.vpn.adapter import flush_dns_cache

        flush_dns_cache()
    except Exception:
        pass


def check_single_instance():
    mutex_name = "AutoKoreaVPN_Standalone_v3_Mutex"
    kernel32 = ctypes.windll.kernel32
    mutex = kernel32.CreateMutexW(None, False, mutex_name)
    last_error = kernel32.GetLastError()
    ERROR_ALREADY_EXISTS = 183
    if last_error == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(mutex)
        try:
            req = urllib.request.Request(f"{SERVER_URL}/api/window/show", data=b"", method="POST")
            with urllib.request.urlopen(req, timeout=0.8) as resp:
                if getattr(resp, "status", 200) == 200:
                    return False
        except Exception:
            pass
        ctypes.windll.user32.MessageBoxW(0, "Ứng dụng Auto Korea VPN hiện đang chạy.", "Thông báo", 64)
        return False
    return True


def main():
    # 1. Yêu cầu quyền Administrator
    if not ctypes.windll.shell32.IsUserAnAdmin():
        ctypes.windll.user32.MessageBoxW(0, "Ứng dụng yêu cầu quyền Administrator để cấu hình mạng.", "Yêu cầu quyền hạn", 16)
        sys.exit(0)

    # 2. Kiểm tra toàn vẹn file + Auto-Update trước khi nạp giao diện/VPN
    base_dir = os.path.dirname(os.path.abspath(__file__))
    gate_res = run_startup_gate(
        base_dir,
        argv=sys.argv[1:],
        splash=WinFormsSplash(),
        on_before_swap=emergency_cleanup,
    )
    if gate_res.should_exit:
        sys.exit(gate_res.exit_code)

    # 3. Kiểm tra Single Instance
    if not check_single_instance():
        sys.exit(0)

    atexit.register(emergency_cleanup)

    import requests
    import webview
    from core.common import add_defender_exclusion, ensure_utf8_stdio
    ensure_utf8_stdio()
    from core.vpn.adapter import ensure_tap_interface
    from core.routing.proxy import ensure_3proxy_ready
    from web.backend.api import controller
    from web.backend.server import start_server_in_thread

    # Tự động đăng ký ngoại lệ Windows Defender và khôi phục 3proxy nếu thiếu
    try:
        add_defender_exclusion()
        ensure_3proxy_ready()
    except Exception:
        pass

    # 4. Đăng ký App ID cho Taskbar Windows
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('autokoreavpn.standalone.v3')
    except Exception:
        pass

    # 5. Khởi chạy FastAPI Backend Server trong luồng nền
    emergency_cleanup()
    server, server_thread = start_server_in_thread(port=PORT)

    # 6. Đợi Backend sẵn sàng
    for _ in range(30):
        try:
            r = requests.get(f"{SERVER_URL}/api/status", timeout=0.5)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.1)

    try:
        ensure_tap_interface(controller.push_log)
    except Exception:
        pass
    controller.start_watchdog()

    # 7. Khởi tạo Cửa Sổ Desktop Native Độc Lập bằng PyWebView
    storage_dir = os.path.join(tempfile.gettempdir(), "AutoKoreaVPN_WebViewData")
    os.makedirs(storage_dir, exist_ok=True)

    window = webview.create_window(
        title="Auto Korea VPN Manager - v3.1",
        url=f"{SERVER_URL}/",
        width=1040,
        height=780,
        min_size=(920, 680),
        background_color="#1b78d6"
    )

    from core.desktop.tray import WindowTrayManager
    from web.backend.api import register_window_actions

    tray_holder = {"mgr": None}

    def _shutdown_from_tray():
        try:
            controller.stop_watchdog()
        finally:
            try:
                controller.cancel_or_disconnect(async_mode=False)
            except Exception:
                pass
            emergency_cleanup()
            server.should_exit = True

    tray_mgr = WindowTrayManager(
        window=window,
        icon_path=os.path.join(base_dir, "icon_app.ico"),
        status_provider=controller.get_status,
        on_disconnect=lambda: controller.cancel_or_disconnect(async_mode=True),
        on_exit=_shutdown_from_tray,
    )
    tray_holder["mgr"] = tray_mgr
    register_window_actions(
        show_cb=tray_mgr.restore_from_tray,
        hide_cb=tray_mgr.hide_to_tray,
        minimize_cb=tray_mgr.minimize_to_taskbar,
        dispose_tray_cb=tray_mgr.dispose,
    )
    window.events.closing += tray_mgr.on_window_closing
    window.events.shown += lambda: tray_mgr.attach_winforms_tray()

    try:
        webview.start(storage_path=storage_dir)
    finally:
        try:
            if tray_holder["mgr"] is not None:
                tray_holder["mgr"].dispose()
            controller.stop_watchdog()
        finally:
            emergency_cleanup()
            server.should_exit = True
            os._exit(0)


if __name__ == "__main__":
    main()

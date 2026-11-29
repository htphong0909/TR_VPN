import os
import sys
import time
import ctypes
import tempfile
import atexit
import requests
import webview

# Đảm bảo bảng mã UTF-8 trên console Windows
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

from core.common import add_defender_exclusion
from core.vpn.adapter import ensure_tap_interface
from core.vpn.openvpn import clean_old_profiles
from core.routing.proxy import ensure_3proxy_ready
from core.routing.supervisor import default_supervisor
from web.backend.api import controller
from web.backend.server import start_server_in_thread

PORT = 18080
SERVER_URL = f"http://127.0.0.1:{PORT}"

def emergency_cleanup():
    try:
        default_supervisor.stop_routing(lambda m: None)
        clean_old_profiles(lambda m: None)
    except Exception:
        pass

atexit.register(emergency_cleanup)

def check_single_instance():
    mutex_name = "AutoKoreaVPN_Standalone_v3_Mutex"
    kernel32 = ctypes.windll.kernel32
    mutex = kernel32.CreateMutexW(None, False, mutex_name)
    last_error = kernel32.GetLastError()
    ERROR_ALREADY_EXISTS = 183
    if last_error == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(mutex)
        ctypes.windll.user32.MessageBoxW(0, "Ứng dụng Auto Korea VPN hiện đang chạy.", "Thông báo", 64)
        return False
    return True

def main():
    # 1. Yêu cầu quyền Administrator
    if not ctypes.windll.shell32.IsUserAnAdmin():
        ctypes.windll.user32.MessageBoxW(0, "Ứng dụng yêu cầu quyền Administrator để cấu hình mạng.", "Yêu cầu quyền hạn", 16)
        sys.exit(0)

    # Tự động đăng ký ngoại lệ Windows Defender và khôi phục 3proxy nếu thiếu
    try:
        add_defender_exclusion()
        ensure_3proxy_ready()
    except Exception:
        pass

    # 2. Kiểm tra Single Instance
    if not check_single_instance():
        sys.exit(0)

    # 3. Đăng ký App ID cho Taskbar Windows
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('autokoreavpn.standalone.v3')
    except Exception:
        pass

    # 4. Khởi chạy FastAPI Backend Server trong luồng nền
    emergency_cleanup()
    server, server_thread = start_server_in_thread(port=PORT)

    # 5. Đợi Backend sẵn sàng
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

    # 6. Khởi tạo Cửa Sổ Desktop Native Độc Lập bằng PyWebView
    storage_dir = os.path.join(tempfile.gettempdir(), "AutoKoreaVPN_WebViewData")
    os.makedirs(storage_dir, exist_ok=True)

    window = webview.create_window(
        title="Auto Korea VPN Manager - v3.0",
        url=f"{SERVER_URL}/",
        width=1040,
        height=780,
        min_size=(920, 680),
        background_color="#0a0f1d"
    )

    try:
        webview.start(storage_path=storage_dir)
    finally:
        try:
            controller.stop_watchdog()
        finally:
            emergency_cleanup()
            server.should_exit = True
            os._exit(0)

if __name__ == "__main__":
    main()

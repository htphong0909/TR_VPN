import os
import time
import subprocess
from core.common import CREATE_NO_WINDOW, is_process_running
from core.vpn.adapter import get_interface_ip
from core.routing.proxy import start_3proxy, stop_3proxy, is_proxy_socket_alive
from core.routing.proxifier import (
    ensure_proxifier_ready,
    generate_proxifier_profile,
    stop_proxifier,
)

class RouteSupervisor:
    def __init__(self, proxy_port=10800):
        self.proxy_port = proxy_port
        self.proxy_process = None
        self.proxifier_process = None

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

    def stop_routing(self, log_cb=print):
        stop_3proxy()
        stop_proxifier()
        self.proxy_process = None
        self.proxifier_process = None

        # Dọn dẹp profile tạm
        try:
            docs_dir = os.path.join(os.environ.get('USERPROFILE', ''), 'Documents', 'AutoKoreaVPN')
            ppx_path = os.path.join(docs_dir, "talesrunner.ppx")
            if os.path.exists(ppx_path):
                os.remove(ppx_path)
        except Exception:
            pass

        for folder in ['Proxifier4', 'Proxifier']:
            try:
                p_dir = os.path.join(os.environ.get('APPDATA', ''), folder, 'Profiles')
                if os.path.exists(p_dir):
                    for f in os.listdir(p_dir):
                        if f.lower().endswith(".ppx"):
                            f_path = os.path.join(p_dir, f)
                            subprocess.run(f'attrib -R "{f_path}"', shell=True, capture_output=True, creationflags=CREATE_NO_WINDOW)
                            os.remove(f_path)
            except Exception:
                pass

# Singleton instance
default_supervisor = RouteSupervisor()

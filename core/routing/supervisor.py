import contextlib
import os
import stat
import time
import tempfile
import subprocess
from core.common import CREATE_NO_WINDOW, is_process_running
from core.vpn.adapter import get_interface_ip
from core.routing.proxy import start_3proxy, stop_3proxy, is_proxy_socket_alive
from core.routing.proxifier import (
    detect_proxifier_blocking_dialog,
    ensure_proxifier_driver_running,
    ensure_proxifier_ready,
    generate_proxifier_profile,
    is_proxifier_driver_running,
    prepare_proxifier_registry,
    stop_proxifier,
    verify_proxifier_hook_active,
)


class RouteSupervisor:
    def __init__(self, proxy_port=10800):
        self.proxy_port = proxy_port
        self.proxy_process = None
        self.proxifier_process = None
        self.proxifier_exe = None
        self.last_target_browsers = None
        self.last_vpn_ip = None

    def is_healthy(self):
        if not is_proxy_socket_alive(self.proxy_port, timeout=1.0):
            return False
        if not is_process_running("Proxifier.exe"):
            return False
        return is_proxifier_driver_running()

    def _write_and_launch_proxifier(
        self, proxifier_exe, target_browsers, log_cb=print, cancel_check=None
    ) -> tuple[bool, str]:
        if cancel_check and cancel_check():
            return False, "Cancelled"

        docs_dir = os.path.join(os.environ.get("USERPROFILE", ""), "Documents", "AutoKoreaVPN")
        os.makedirs(docs_dir, exist_ok=True)
        ppx_path = os.path.join(docs_dir, "talesrunner.ppx")

        profile_xml = generate_proxifier_profile(self.proxy_port, target_browsers)
        with open(ppx_path, "w", encoding="utf-8") as f:
            f.write(profile_xml)

        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0

        self.proxifier_process = subprocess.Popen(
            [proxifier_exe, ppx_path, "silent-load"],
            creationflags=CREATE_NO_WINDOW,
            startupinfo=startupinfo,
        )
        deadline = time.perf_counter() + 3.5
        while time.perf_counter() < deadline:
            if cancel_check and cancel_check():
                return False, "Cancelled"
            dialog = detect_proxifier_blocking_dialog()
            if dialog:
                return False, f"Phát hiện hộp thoại chặn Proxifier: {dialog}"
            if self.is_healthy():
                return True, ""
            time.sleep(0.15)
        return False, "Kiểm tra sức khỏe phân luồng sau khởi động không đạt."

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
        self.last_vpn_ip = vpn_ip
        browsers = list(target_browsers) if target_browsers else ["msedge.exe"]
        self.last_target_browsers = browsers

        proxifier_exe = ensure_proxifier_ready(log_cb)
        if not proxifier_exe:
            self.stop_routing(log_cb)
            return False
        self.proxifier_exe = proxifier_exe

        try:
            launched, err = self._write_and_launch_proxifier(proxifier_exe, browsers, log_cb=log_cb)
            if launched:
                log_cb("✅ Đã kích hoạt Chế độ Phân luồng (Proxifier Hook) thành công.")
                return True

            log_cb(f"❌ {err}")
            self.stop_routing(log_cb)
            return False
        except Exception as e:
            log_cb(f"❌ Lỗi nạp Proxifier: {e}")
            self.stop_routing(log_cb)
            return False

    def restart_3proxy_only(self, vpn_ip: str, log_cb=print) -> bool:
        stop_3proxy(self.proxy_process)
        self.proxy_process = None
        ok, proc = start_3proxy(vpn_ip, port=self.proxy_port, log_cb=log_cb)
        if not ok:
            return False
        if not is_proxy_socket_alive(self.proxy_port, timeout=1.0):
            stop_3proxy(proc)
            return False
        self.proxy_process = proc
        self.last_vpn_ip = vpn_ip
        return True

    def verify_hook_end_to_end(
        self,
        expected_kr_ip=None,
        target_browsers=None,
        log_cb=print,
        cancel_check=None,
        recovery_lock=None,
    ) -> tuple[bool, str]:
        ok, _ip, _cc, reason = verify_proxifier_hook_active(
            expected_kr_ip=expected_kr_ip,
            timeout=5.0,
            log_cb=log_cb,
        )
        if ok:
            return True, "OK"

        if cancel_check and cancel_check():
            return False, "Cancelled"

        dialog = detect_proxifier_blocking_dialog()
        drv_ok = is_proxifier_driver_running()
        log_cb(f"⚠️ Kiểm tra hook lần 1 thất bại ({reason}) | driver={drv_ok} | dialog={dialog}. Đang tự phục hồi...")

        lock_ctx = recovery_lock if recovery_lock is not None else contextlib.nullcontext()
        with lock_ctx:
            if cancel_check and cancel_check():
                return False, "Cancelled"

            stop_proxifier(self.proxifier_exe)
            self.proxifier_process = None
            if not ensure_proxifier_driver_running(log_cb):
                return False, f"{reason} | Tự phục hồi thất bại: ProxifierDrv không chạy"
            prepare_proxifier_registry(log_cb)

            if cancel_check and cancel_check():
                return False, "Cancelled"

            proxifier_exe = self.proxifier_exe or ensure_proxifier_ready(log_cb)
            if not proxifier_exe:
                return False, f"{reason} | Tự phục hồi thất bại: không tìm thấy Proxifier.exe"
            self.proxifier_exe = proxifier_exe

            browsers = list(target_browsers) if target_browsers else (
                list(self.last_target_browsers) if self.last_target_browsers else ["msedge.exe"]
            )
            self.last_target_browsers = browsers

            try:
                launched, launch_err = self._write_and_launch_proxifier(
                    proxifier_exe, browsers, log_cb=log_cb, cancel_check=cancel_check
                )
            except Exception as e:
                launched, launch_err = False, str(e)
            if not launched:
                if launch_err == "Cancelled":
                    return False, "Cancelled"
                return False, f"{reason} | Tự phục hồi thất bại: {launch_err}"

        if cancel_check and cancel_check():
            return False, "Cancelled"

        ok2, _ip2, _cc2, reason2 = verify_proxifier_hook_active(
            expected_kr_ip=expected_kr_ip,
            timeout=5.0,
            log_cb=log_cb,
        )
        if cancel_check and cancel_check():
            return False, "Cancelled"
        if ok2:
            log_cb("✅ Tự phục hồi Proxifier hook thành công.")
            return True, "OK"

        dialog2 = detect_proxifier_blocking_dialog()
        drv_ok2 = is_proxifier_driver_running()
        return False, f"{reason2} | sau tự phục hồi: driver={drv_ok2}, dialog={dialog2}"

    def stop_routing(self, log_cb=print):
        # ORDER MATTERS: release Proxifier hooks before tearing down 3proxy
        stop_proxifier(self.proxifier_exe)
        stop_3proxy(self.proxy_process)
        self.proxy_process = None
        self.proxifier_process = None

        # Clean up ONLY AutoKoreaVPN's own temporary profile files
        own_files = [
            os.path.join(os.environ.get("USERPROFILE", ""), "Documents", "AutoKoreaVPN", "talesrunner.ppx"),
            os.path.join(os.environ.get("USERPROFILE", ""), "Documents", "AutoKoreaVPN", "direct_passthrough.ppx"),
            os.path.join(tempfile.gettempdir(), "AutoKoreaVPN_Bridge", "direct_passthrough.ppx"),
        ]
        for path in own_files:
            try:
                if path and os.path.exists(path):
                    os.chmod(path, stat.S_IWRITE)
                    os.remove(path)
            except Exception:
                pass

        for folder in ("Proxifier4", "Proxifier"):
            try:
                p_dir = os.path.join(os.environ.get("APPDATA", ""), folder, "Profiles")
                if os.path.exists(p_dir):
                    for f in os.listdir(p_dir):
                        if f.lower() == "talesrunner.ppx":
                            f_path = os.path.join(p_dir, f)
                            os.chmod(f_path, stat.S_IWRITE)
                            os.remove(f_path)
            except Exception:
                pass

        try:
            from core.vpn.adapter import flush_dns_cache
            flush_dns_cache()
        except Exception:
            pass


# Singleton instance
default_supervisor = RouteSupervisor()

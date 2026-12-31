import ctypes
import ctypes.wintypes as wt
import json
import os
import shutil
import subprocess
import tempfile
import time
import winreg
from typing import Optional
from xml.sax.saxutils import escape as xml_escape

from core.common import (
    CREATE_NO_WINDOW,
    DRIVERS_DIR,
    _PROCESSENTRY32W,
    is_process_running,
)

HOOK_PROBE_EXE_NAME = "akvpn_hook_probe.exe"
PROXIFIER_EXIT_CMD_ID = 32831
WM_COMMAND = 0x0111

DEFAULT_TARGET_APPS = [
    "ucsvc.exe", "upfile.exe", "xldr_talesrunner_kr_loader_win32.exe", 
    "xm.exe", "CefStoveRenderProcess.exe", "CrashSender1402.exe", 
    "sgup_auto.exe", "STOVE.exe", "Uninstall.exe", "Launcher.exe", 
    "LauncherUpdater.exe", "RestartAgent.exe", "unins000.exe"
]


def _get_pids_by_name(exe_name: str) -> set[int]:
    target = exe_name.lower()
    pids: set[int] = set()
    try:
        TH32CS_SNAPPROCESS = 0x00000002
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
        kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        kernel32.Process32FirstW.restype = wt.BOOL
        kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        kernel32.Process32NextW.restype = wt.BOOL
        kernel32.CloseHandle.argtypes = [wt.HANDLE]
        kernel32.CloseHandle.restype = wt.BOOL

        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        invalid_handle = ctypes.c_void_p(-1).value
        if snap and snap != invalid_handle:
            try:
                entry = _PROCESSENTRY32W()
                entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
                if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
                    while True:
                        if entry.szExeFile.lower() == target:
                            pids.add(int(entry.th32ProcessID))
                        if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                            break
            finally:
                kernel32.CloseHandle(snap)
    except Exception:
        pass
    return pids


def _enum_process_windows(pids: set[int]) -> list[int]:
    if not pids:
        return []
    hwnds: list[int] = []
    try:
        user32 = ctypes.windll.user32
        WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        user32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
        user32.EnumWindows.restype = wt.BOOL
        user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
        user32.GetWindowThreadProcessId.restype = wt.DWORD

        def _cb(hwnd, _lparam):
            pid = wt.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if int(pid.value) in pids:
                hwnds.append(hwnd)
            return True

        cb = WNDENUMPROC(_cb)
        user32.EnumWindows(cb, 0)
    except Exception:
        pass
    return hwnds


def _send_proxifier_graceful_exit() -> bool:
    pids = _get_pids_by_name("Proxifier.exe")
    hwnds = _enum_process_windows(pids)
    if not hwnds:
        return False
    posted = False
    try:
        user32 = ctypes.windll.user32
        user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user32.PostMessageW.restype = wt.BOOL
        for hwnd in hwnds:
            if user32.PostMessageW(hwnd, WM_COMMAND, PROXIFIER_EXIT_CMD_ID, 0):
                posted = True
    except Exception:
        pass
    return posted


def find_proxifier_executable():
    paths = [
        r"C:\Program Files\Proxifier\Proxifier.exe",
        r"C:\Program Files (x86)\Proxifier\Proxifier.exe",
    ]
    for p in paths:
        if os.path.exists(p):
            return p

    uninstall_roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, subkey_path in uninstall_roots:
        try:
            with winreg.OpenKey(hive, subkey_path) as root_key:
                idx = 0
                while True:
                    try:
                        child_name = winreg.EnumKey(root_key, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(root_key, child_name) as child_key:
                            display_name, _ = winreg.QueryValueEx(child_key, "DisplayName")
                            if "proxifier" not in str(display_name).lower():
                                continue
                            install_loc, _ = winreg.QueryValueEx(child_key, "InstallLocation")
                            install_loc = str(install_loc).strip().strip('"')
                            if install_loc:
                                candidate = os.path.join(install_loc, "Proxifier.exe")
                                if os.path.exists(candidate):
                                    return candidate
                    except OSError:
                        continue
        except OSError:
            continue
    return None


def install_proxifier_silent(log_cb=print):
    setup_path = os.path.join(DRIVERS_DIR, "ProxifierSetup.exe")
    if not os.path.exists(setup_path):
        log_cb("❌ Không tìm thấy bộ cài ProxifierSetup.exe trong thư mục drivers.")
        return False

    log_cb("[*] Đang tự động cài đặt Proxifier chính thức (Silent Mode)...")
    try:
        subprocess.run([setup_path, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], check=True, creationflags=CREATE_NO_WINDOW)
        time.sleep(2)
        log_cb("[+] Cài đặt Proxifier hoàn tất.")
        return True
    except Exception as e:
        log_cb(f"❌ Lỗi khi thực thi bộ cài Proxifier: {e}")
        return False


def inject_registry_license(log_cb=print):
    owner = "AutoKoreaVPN"
    key = "65Z2L-P36BY-YWJYC-TMJZL-YDZ2S"
    reg_paths = [
        r"Software\Initex\Proxifier\License",
        r"Software\Initex\Proxifier4\License"
    ]
    try:
        for path in reg_paths:
            winreg.CreateKey(winreg.HKEY_CURRENT_USER, path)
            key_handle = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_WRITE)
            winreg.SetValueEx(key_handle, "Owner", 0, winreg.REG_SZ, owner)
            winreg.SetValueEx(key_handle, "Key", 0, winreg.REG_SZ, key)
            winreg.CloseKey(key_handle)
        
        trial_path = os.path.join(os.environ.get('APPDATA', ''), "Proxifier4", "License.dat")
        if os.path.exists(trial_path):
            try:
                os.remove(trial_path)
            except Exception:
                pass
        return True
    except Exception as e:
        log_cb(f"⚠️ Cảnh báo nạp bản quyền: {e}")
        return False


def prepare_proxifier_registry(log_cb=print) -> bool:
    """Configure non-interactive Proxifier preference keys under HKCU."""
    entries = {
        r"Software\Initex\Proxifier\Status": {
            "FirstRun": 0,
            "SysTryIconMessageShown": 1,
        },
        r"Software\Initex\Proxifier\Settings": {
            "UpdateCheck": 0,
            "IgnoreLoadProfileErr": 1,
            "IgnoreWriteProfileError": 1,
            "LogLevelFile": 0,
            "SysTrayIcon": 1,
        },
    }
    try:
        for subkey_path, values in entries.items():
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, subkey_path, 0, winreg.KEY_WRITE) as key_handle:
                for name, value in values.items():
                    winreg.SetValueEx(key_handle, name, 0, winreg.REG_DWORD, value)
        return True
    except Exception as e:
        log_cb(f"⚠️ Cảnh báo cấu hình registry Proxifier: {e}")
        return False


class _SERVICE_STATUS(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", wt.DWORD),
        ("dwCurrentState", wt.DWORD),
        ("dwControlsAccepted", wt.DWORD),
        ("dwWin32ExitCode", wt.DWORD),
        ("dwServiceSpecificExitCode", wt.DWORD),
        ("dwCheckPoint", wt.DWORD),
        ("dwWaitHint", wt.DWORD),
    ]


def _is_proxifier_driver_running_win32() -> bool:
    SC_MANAGER_CONNECT = 0x0001
    SERVICE_QUERY_STATUS = 0x0004
    SERVICE_RUNNING = 4
    ERROR_SERVICE_DOES_NOT_EXIST = 1060

    advapi32 = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32
    advapi32.OpenSCManagerW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, wt.DWORD]
    advapi32.OpenSCManagerW.restype = wt.HANDLE
    advapi32.OpenServiceW.argtypes = [wt.HANDLE, wt.LPCWSTR, wt.DWORD]
    advapi32.OpenServiceW.restype = wt.HANDLE
    advapi32.QueryServiceStatus.argtypes = [wt.HANDLE, ctypes.POINTER(_SERVICE_STATUS)]
    advapi32.QueryServiceStatus.restype = wt.BOOL
    advapi32.CloseServiceHandle.argtypes = [wt.HANDLE]
    advapi32.CloseServiceHandle.restype = wt.BOOL

    scm = advapi32.OpenSCManagerW(None, None, SC_MANAGER_CONNECT)
    if not scm:
        raise OSError(f"OpenSCManagerW failed with error {kernel32.GetLastError()}")
    svc = None
    try:
        svc = advapi32.OpenServiceW(scm, "ProxifierDrv", SERVICE_QUERY_STATUS)
        if not svc:
            err = kernel32.GetLastError()
            if err == ERROR_SERVICE_DOES_NOT_EXIST:
                return False
            raise OSError(f"OpenServiceW failed with error {err}")
        status = _SERVICE_STATUS()
        if not advapi32.QueryServiceStatus(svc, ctypes.byref(status)):
            raise OSError(f"QueryServiceStatus failed with error {kernel32.GetLastError()}")
        return int(status.dwCurrentState) == SERVICE_RUNNING
    finally:
        if svc:
            advapi32.CloseServiceHandle(svc)
        advapi32.CloseServiceHandle(scm)


def is_proxifier_driver_running() -> bool:
    try:
        return _is_proxifier_driver_running_win32()
    except Exception:
        pass
    try:
        res = subprocess.run(
            ["sc", "query", "ProxifierDrv"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=CREATE_NO_WINDOW,
        )
        return "RUNNING" in (res.stdout or "").upper()
    except Exception:
        return False


def ensure_proxifier_driver_running(log_cb=print) -> bool:
    try:
        svc_res = subprocess.run(
            ["sc", "query", "ProxifierSvc"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=CREATE_NO_WINDOW,
        )
        if "RUNNING" in (svc_res.stdout or "").upper():
            log_cb("⚠️ Phát hiện ProxifierSvc đang chạy, đang dừng service để tránh xung đột...")
            subprocess.run(
                ["sc", "stop", "ProxifierSvc"],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=CREATE_NO_WINDOW,
            )
            svc_deadline = time.perf_counter() + 2.0
            while time.perf_counter() < svc_deadline:
                check_svc = subprocess.run(
                    ["sc", "query", "ProxifierSvc"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    creationflags=CREATE_NO_WINDOW,
                )
                if "RUNNING" not in (check_svc.stdout or "").upper():
                    break
                time.sleep(0.1)
    except Exception:
        pass

    if is_proxifier_driver_running():
        return True

    try:
        subprocess.run(
            ["sc", "config", "ProxifierDrv", "start=", "auto"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=CREATE_NO_WINDOW,
        )
        subprocess.run(
            ["sc", "start", "ProxifierDrv"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as e:
        log_cb(f"⚠️ Lỗi khởi động driver ProxifierDrv: {e}")
        return False

    deadline = time.perf_counter() + 3.0
    while time.perf_counter() < deadline:
        if is_proxifier_driver_running():
            return True
        time.sleep(0.15)
    return is_proxifier_driver_running()


def detect_proxifier_blocking_dialog() -> Optional[str]:
    pids = _get_pids_by_name("Proxifier.exe")
    if not pids:
        return None
    hwnds = _enum_process_windows(pids)
    if not hwnds:
        return None
    try:
        user32 = ctypes.windll.user32
        user32.IsWindowVisible.argtypes = [wt.HWND]
        user32.IsWindowVisible.restype = wt.BOOL
        user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int

        cls_buf = ctypes.create_unicode_buffer(256)
        text_buf = ctypes.create_unicode_buffer(512)
        for hwnd in hwnds:
            if not user32.IsWindowVisible(hwnd):
                continue
            cls_len = user32.GetClassNameW(hwnd, cls_buf, len(cls_buf))
            if cls_len > 0 and cls_buf.value == "#32770":
                user32.GetWindowTextW(hwnd, text_buf, len(text_buf))
                title = text_buf.value.strip()
                return title if title else "Proxifier dialog"
    except Exception:
        pass
    return None


def _write_direct_passthrough_profile() -> Optional[str]:
    profile_xml = generate_direct_passthrough_profile()
    candidates = []
    user_profile = os.environ.get("USERPROFILE", "")
    if user_profile:
        candidates.append(os.path.join(user_profile, "Documents", "AutoKoreaVPN", "direct_passthrough.ppx"))
    candidates.append(os.path.join(tempfile.gettempdir(), "AutoKoreaVPN_Bridge", "direct_passthrough.ppx"))

    for path in candidates:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(profile_xml)
            return path
        except Exception:
            continue
    return None


def stop_proxifier(proxifier_exe=None):
    if is_process_running("Proxifier.exe"):
        try:
            exe = proxifier_exe or find_proxifier_executable()
            direct_ppx = _write_direct_passthrough_profile()
            if exe and direct_ppx:
                subprocess.run(
                    [exe, direct_ppx, "silent-load"],
                    capture_output=True,
                    timeout=2.0,
                    creationflags=CREATE_NO_WINDOW,
                )
        except Exception:
            pass

        if _send_proxifier_graceful_exit():
            deadline = time.perf_counter() + 2.0
            while time.perf_counter() < deadline:
                if not is_process_running("Proxifier.exe"):
                    break
                time.sleep(0.05)

        if is_process_running("Proxifier.exe"):
            subprocess.run(
                ["taskkill", "/F", "/IM", "Proxifier.exe"],
                capture_output=True,
                creationflags=CREATE_NO_WINDOW,
            )
            deadline = time.perf_counter() + 1.5
            while time.perf_counter() < deadline:
                if not is_process_running("Proxifier.exe"):
                    break
                time.sleep(0.05)

    if is_process_running("WinSystemHelper.exe"):
        subprocess.run(
            ["taskkill", "/F", "/IM", "WinSystemHelper.exe"],
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
        )
        deadline = time.perf_counter() + 1.0
        while time.perf_counter() < deadline:
            if not is_process_running("WinSystemHelper.exe"):
                break
            time.sleep(0.05)


def ensure_proxifier_ready(log_cb=print):
    stop_proxifier()
    exe_path = find_proxifier_executable()
    if not exe_path:
        log_cb("💡 Chưa phát hiện Proxifier trên máy, đang tự động cài đặt...")
        if install_proxifier_silent(log_cb):
            exe_path = find_proxifier_executable()

    if not exe_path:
        log_cb("❌ Không thể xác định đường dẫn Proxifier sau cài đặt.")
        return None

    inject_registry_license(log_cb)
    prepare_proxifier_registry(log_cb)
    if not ensure_proxifier_driver_running(log_cb):
        log_cb("❌ Không thể khởi động driver ProxifierDrv.")
        return None
    return exe_path


def generate_proxifier_profile(proxy_port=10800, target_browsers=None):
    if target_browsers is None:
        target_browsers = ["msedge.exe"]

    all_target_apps = []
    seen = set()
    for app in list(DEFAULT_TARGET_APPS) + [HOOK_PROBE_EXE_NAME] + list(target_browsers):
        key = str(app).strip().lower()
        if key and key not in seen:
            seen.add(key)
            all_target_apps.append(str(app).strip())

    apps_str = xml_escape("; ".join(all_target_apps))
    game_exe = "trgame.exe"
    infrastructure_apps = (
        "openvpn.exe; 3proxy.exe; cmd.exe; conhost.exe; powershell.exe; "
        "python.exe; pythonw.exe; AutoKoreaVPN.exe; msedgewebview2.exe"
    )

    template = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<ProxifierProfile version="102" platform="Windows" product_id="0" product_minver="400" product_name="Proxifier">
  <Options>
    <Resolve>
      <AutoModeDetection enabled="false" />
      <ViaProxy enabled="true" />
      <ExclusionList OnlyFromListMode="false">%ComputerName%; localhost; *.local; 127.0.0.1</ExclusionList>
      <DnsUdpMode>0</DnsUdpMode>
    </Resolve>
    <ConnectionLoopDetection enabled="true" resolve="true" />
    <HandleDirectConnections enabled="false" />
    <ProcessOtherUsers enabled="true" />
    <ProcessServices enabled="false" />
    <Udp mode="mode_block_443" />
  </Options>
  <ProxyList>
    <Proxy id="100" type="SOCKS5"><Address>127.0.0.1</Address><Port>{proxy_port}</Port><Options>48</Options></Proxy>
  </ProxyList>
  <RuleList>
    <Rule enabled="true"><Name>Infrastructure_Bypass</Name><Applications>{infrastructure_apps}</Applications><Action type="Direct" /></Rule>
    <Rule enabled="true"><Name>STOVE_Isolation</Name><Applications>{apps_str}</Applications><Action type="Proxy">100</Action></Rule>
    <Rule enabled="true"><Name>Game_Direct</Name><Applications>{game_exe}</Applications><Action type="Direct" /></Rule>
    <Rule enabled="true"><Name>Default</Name><Action type="Direct" /></Rule>
  </RuleList>
</ProxifierProfile>"""
    return template


def generate_direct_passthrough_profile() -> str:
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<ProxifierProfile version="102" platform="Windows" product_id="0" product_minver="400" product_name="Proxifier">
  <Options>
    <Resolve>
      <AutoModeDetection enabled="false" />
      <ViaProxy enabled="false" />
    </Resolve>
    <HandleDirectConnections enabled="false" />
    <ProcessOtherUsers enabled="true" />
    <ProcessServices enabled="false" />
    <Udp mode="mode_bypass" />
  </Options>
  <ProxyList />
  <RuleList>
    <Rule enabled="true"><Name>Default</Name><Action type="Direct" /></Rule>
  </RuleList>
</ProxifierProfile>"""


def _ensure_hook_probe_exe() -> Optional[str]:
    src = r"C:\Windows\System32\curl.exe"
    if not os.path.exists(src):
        return None
    temp_dir = os.path.join(tempfile.gettempdir(), "AutoKoreaVPN_Bridge")
    os.makedirs(temp_dir, exist_ok=True)
    dst = os.path.join(temp_dir, HOOK_PROBE_EXE_NAME)
    if (not os.path.exists(dst)) or (os.path.getsize(dst) != os.path.getsize(src)):
        shutil.copy2(src, dst)
    return dst


def verify_proxifier_hook_active(
    expected_kr_ip=None,
    timeout=5.0,
    log_cb=print,
) -> tuple[bool, Optional[str], Optional[str], str]:
    try:
        probe_exe = _ensure_hook_probe_exe()
    except Exception as e:
        probe_exe = None
        log_cb(f"⚠️ Không thể chuẩn bị probe exe: {e}")

    if not probe_exe:
        dialog = detect_proxifier_blocking_dialog()
        if is_proxifier_driver_running() and is_process_running("Proxifier.exe") and dialog is None:
            return True, None, "KR", "OK (fallback: curl.exe không tồn tại)"
        reason = "Thiếu curl.exe và kiểm tra fallback Proxifier thất bại"
        if dialog:
            reason += f" (dialog: {dialog})"
        return False, None, None, reason

    endpoints = (
        "https://ipinfo.io/json",
        "https://ipv4.geojs.io/v1/ip/geo.json",
    )
    max_time_arg = str(max(2, int(timeout)))
    errors = []

    for url in endpoints:
        try:
            res = subprocess.run(
                [probe_exe, "-4", "-sS", "-L", "--noproxy", "*", "--max-time", max_time_arg, url],
                capture_output=True,
                text=True,
                timeout=timeout + 2,
                creationflags=CREATE_NO_WINDOW,
            )
            if res.returncode != 0 or not (res.stdout or "").strip():
                err_txt = (res.stderr or "").strip() or f"exit {res.returncode}"
                errors.append(f"{url}: {err_txt}")
                continue
            data = json.loads(res.stdout)
            ip = str(data.get("ip") or data.get("query") or "").strip() or None
            cc = str(data.get("countryCode") or data.get("country_code") or data.get("country") or "").strip().upper() or None
            if not ip or not cc:
                errors.append(f"{url}: dữ liệu IP/quốc gia không đầy đủ")
                continue
            if cc == "KR" and (expected_kr_ip is None or ip == expected_kr_ip):
                return True, ip, cc, "OK"
            return (
                False,
                ip,
                cc,
                f"Proxifier không thực sự hook lưu lượng (probe ra {ip}/{cc}, kỳ vọng KR/{expected_kr_ip})",
            )
        except Exception as e:
            errors.append(f"{url}: {e}")

    dialog = detect_proxifier_blocking_dialog()
    detail = "; ".join(errors) if errors else "không có phản hồi"
    if dialog:
        detail = f"{detail} | dialog: {dialog}"
    return False, None, None, f"Không thể xác minh hook Proxifier ({detail})"

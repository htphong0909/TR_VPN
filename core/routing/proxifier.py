import os
import time
import winreg
import subprocess
from core.common import DRIVERS_DIR, CREATE_NO_WINDOW, is_process_running

DEFAULT_TARGET_APPS = [
    "ucsvc.exe", "upfile.exe", "xldr_talesrunner_kr_loader_win32.exe", 
    "xm.exe", "CefStoveRenderProcess.exe", "CrashSender1402.exe", 
    "sgup_auto.exe", "STOVE.exe", "Uninstall.exe", "Launcher.exe", 
    "LauncherUpdater.exe", "RestartAgent.exe", "unins000.exe"
]

def find_proxifier_executable():
    paths = [
        r"C:\Program Files\Proxifier\Proxifier.exe",
        r"C:\Program Files (x86)\Proxifier\Proxifier.exe"
    ]
    for p in paths:
        if os.path.exists(p):
            return p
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

def stop_proxifier():
    for proc_name in ("Proxifier.exe", "WinSystemHelper.exe"):
        if not is_process_running(proc_name):
            continue
        subprocess.run(["taskkill", "/F", "/IM", proc_name], capture_output=True, creationflags=CREATE_NO_WINDOW)
        deadline = time.perf_counter() + 1.0
        while time.perf_counter() < deadline:
            if not is_process_running(proc_name):
                break
            time.sleep(0.05)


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

def generate_proxifier_profile(proxy_port=10800, target_browsers=None):
    if target_browsers is None:
        target_browsers = ["msedge.exe"]
    
    all_target_apps = list(DEFAULT_TARGET_APPS)
    for b in target_browsers:
        if b not in all_target_apps:
            all_target_apps.append(b)
            
    apps_str = "; ".join(all_target_apps)
    game_exe = "trgame.exe"
    infrastructure_apps = "openvpn.exe; 3proxy.exe; cmd.exe; conhost.exe; powershell.exe"

    template = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<ProxifierProfile version="102" platform="Windows" product_id="0" product_minver="3.10" product_name="Proxifier">
  <Options>
    <Resolve><AutoModeDetection enabled="false" /><ViaProxy enabled="true" /></Resolve>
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

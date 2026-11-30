import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import sys

CREATE_NO_WINDOW = 0x08000000


def ensure_utf8_stdio() -> None:
    """Ensure stdout and stderr are writable UTF-8 streams (including under pythonw.exe)."""
    for attr in ("stdout", "stderr"):
        stream = getattr(sys, attr, None)
        if stream is None:
            try:
                setattr(sys, attr, open(os.devnull, "w", encoding="utf-8", errors="replace"))
            except Exception:
                pass
            continue
        if sys.platform == "win32" and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", wt.LONG),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


def is_process_running(exe_name: str) -> bool:
    """Fast Win32 snapshot check for a running process image name, with tasklist fallback."""
    target = exe_name.lower()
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
                            return True
                        if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                            break
                return False
            finally:
                kernel32.CloseHandle(snap)
    except Exception:
        pass

    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {exe_name}"],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        ).stdout
        return target in out.lower()
    except Exception:
        return False

def get_resource_path(relative_path):
    try:
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    return os.path.abspath(os.path.join(base_path, relative_path))

BIN_DIR = get_resource_path("bin_ovpn")
DRIVERS_DIR = get_resource_path("drivers")
CONFIG_FILE = os.path.join(os.path.dirname(BIN_DIR), "config.json")
OPENVPN_EXE = os.path.join(BIN_DIR, "openvpn.exe")
PROXY_EXE = os.path.join(BIN_DIR, "3proxy.exe")
PROXY_PKG = os.path.join(BIN_DIR, "3proxy.pkg")

def add_defender_exclusion(log_cb=print):
    """
    Tự động thêm thư mục ứng dụng và tiến trình 3proxy.exe vào danh sách loại trừ (Exclusion)
    của Windows Defender để chống bị nhận diện nhầm và diệt tiến trình khi chạy lâu dài.
    """
    import subprocess
    try:
        app_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        ps_cmd = (
            f"Add-MpPreference -ExclusionPath '{app_dir}' -ErrorAction SilentlyContinue; "
            f"Add-MpPreference -ExclusionPath '{BIN_DIR}' -ErrorAction SilentlyContinue; "
            f"Add-MpPreference -ExclusionProcess '3proxy.exe' -ErrorAction SilentlyContinue"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, creationflags=CREATE_NO_WINDOW)
    except Exception:
        pass


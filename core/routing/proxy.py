import os
import time
import socket
import tempfile
import threading
import zlib
import subprocess
from core.common import PROXY_EXE, PROXY_PKG, BIN_DIR, CREATE_NO_WINDOW, is_process_running

_PROTECTION_KEY = b"AutoKoreaVPN_Protected_3proxy_Pack"


def _drain_stderr(stream):
    if stream is None:
        return
    try:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def _safe_log(log_cb, msg):
    try:
        log_cb(msg)
    except UnicodeEncodeError:
        try:
            log_cb(msg.encode("ascii", errors="replace").decode("ascii"))
        except Exception:
            pass
    except Exception:
        pass

def ensure_3proxy_ready(log_cb=print) -> bool:
    """
    Tự phục hồi và giải nén 3proxy.exe từ gói lưu trữ an toàn 3proxy.pkg nếu file bị thiếu hoặc bị diệt.
    """
    if os.path.exists(PROXY_EXE):
        return True

    if not os.path.exists(PROXY_PKG):
        _safe_log(log_cb, f"[-] Không tìm thấy gói lưu trữ 3proxy tại: {PROXY_PKG}")
        return False

    try:
        _safe_log(log_cb, "[*] Đang tự động giải nén 3proxy từ gói lưu trữ an toàn...")
        with open(PROXY_PKG, "rb") as f:
            compressed = f.read()
        xored = zlib.decompress(compressed)
        exe_data = bytes(b ^ _PROTECTION_KEY[i % len(_PROTECTION_KEY)] for i, b in enumerate(xored))
        with open(PROXY_EXE, "wb") as f:
            f.write(exe_data)
        _safe_log(log_cb, "[+] Đã tự động khôi phục 3proxy executable an toàn.")
        return True
    except Exception as e:
        _safe_log(log_cb, f"[-] Lỗi giải nén 3proxy: {e}")
        return False

def is_proxy_socket_alive(port=10800, timeout=1.0):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(b"\x05\x01\x00")
            resp = b""
            while len(resp) < 2:
                chunk = s.recv(2 - len(resp))
                if not chunk:
                    return False
                resp += chunk
            return resp == b"\x05\x00"
    except Exception:
        return False

def stop_3proxy(proc=None):
    if proc is not None:
        try:
            if proc.poll() is None:
                proc.terminate()
                deadline = time.perf_counter() + 0.5
                while time.perf_counter() < deadline:
                    if proc.poll() is not None:
                        break
                    time.sleep(0.05)
        except Exception:
            pass
    if not is_process_running("3proxy.exe"):
        return
    subprocess.run(["taskkill", "/F", "/IM", "3proxy.exe"], capture_output=True, creationflags=CREATE_NO_WINDOW)
    deadline = time.perf_counter() + 1.5
    while time.perf_counter() < deadline:
        if not is_process_running("3proxy.exe"):
            break
        time.sleep(0.05)


def start_3proxy(vpn_ip, port=10800, log_cb=print):
    if not ensure_3proxy_ready(log_cb):
        return False, None

    temp_dir = os.path.join(tempfile.gettempdir(), "AutoKoreaVPN_Bridge")
    os.makedirs(temp_dir, exist_ok=True)
    cfg_path = os.path.join(temp_dir, "3proxy.cfg")

    cfg_content = (
        "nserver 1.1.1.1\n"
        "nserver 8.8.8.8\n"
        "nserver 1.0.0.1\n"
        "nserver 8.8.4.4\n"
        "nscache 65536\n"
        "timeouts 1 5 30 60 180 600 15 60\n"
        "maxconn 2048\n"
        "auth none\n"
        "allow *\n"
        "nolog\n"
        "internal 127.0.0.1\n"
        f"external {vpn_ip}\n"
        f"socks -p{port}\n"
    )
    with open(cfg_path, "w", encoding="utf-8") as f:
        f.write(cfg_content)

    stop_3proxy()

    try:
        proc = subprocess.Popen(
            [PROXY_EXE, cfg_path],
            cwd=BIN_DIR,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW,
        )

        deadline = time.perf_counter() + 2.0
        while time.perf_counter() < deadline:
            exit_code = proc.poll()
            if exit_code is not None:
                err = ""
                if proc.stderr:
                    try:
                        err = proc.stderr.read().decode("utf-8", errors="replace")
                    finally:
                        try:
                            proc.stderr.close()
                        except Exception:
                            pass
                _safe_log(log_cb, f"[-] 3proxy thoát sớm với mã {exit_code}: {err.strip()}")
                return False, None
            if is_proxy_socket_alive(port=port, timeout=0.3):
                if proc.stderr is not None:
                    threading.Thread(
                        target=_drain_stderr,
                        args=(proc.stderr,),
                        daemon=True,
                    ).start()
                _safe_log(log_cb, f"[+] Cầu nối SOCKS5 nội bộ đã sẵn sàng tại 127.0.0.1:{port} (Gắn IP: {vpn_ip})")
                return True, proc
            time.sleep(0.1)

        _safe_log(log_cb, f"[-] 3proxy đang chạy nhưng cổng {port} không phản hồi socket.")
        proc.kill()
        if proc.stderr:
            try:
                proc.stderr.close()
            except Exception:
                pass
        return False, None

    except Exception as e:
        _safe_log(log_cb, f"[-] Lỗi khởi động 3proxy: {e}")
        return False, None


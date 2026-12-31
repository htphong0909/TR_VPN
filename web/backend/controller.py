import asyncio
import os
import subprocess
import sys
import threading
import time
from typing import Optional
from urllib.parse import urlparse

from core.common import CREATE_NO_WINDOW
from core.routing.supervisor import default_supervisor
from core.vpn import adapter as vpn_adapter
from core.vpn import egress as vpn_egress
from core.vpn import openvpn as vpn_openvpn
from core.vpn.adapter import ensure_tap_interface, get_interface_ip
from core.vpn.blacklist import add_to_blacklist, load_config, set_last_connected
from core.vpn.egress import verify_socks5_kr_egress
from core.vpn.openvpn import check_vpn_status, clean_old_profiles, create_and_connect
from core.vpn.vpngate import get_korea_servers_from_web

BROWSER_CANDIDATES = {
    "msedge.exe": [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ],
    "chrome.exe": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ],
    "firefox.exe": [
        r"C:\Program Files\Mozilla Firefox\firefox.exe",
        r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
    ],
}


class AppState:
    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    RECONNECTING = "RECONNECTING"
    DISCONNECTING = "DISCONNECTING"


def find_browser_executable(browser_name: str) -> Optional[str]:
    """Return full executable path if the chosen browser is installed."""
    for path in BROWSER_CANDIDATES.get(browser_name, []):
        if os.path.exists(path):
            return path
    return None


def select_auto_connect_hosts(
    servers: list[dict],
    last_connected: Optional[str],
    blacklist: dict,
    limit: int = 4,
) -> list[str]:
    """Select candidate hostnames prioritizing a reachable non-blacklisted last_connected."""
    reachable = [
        s["hostname"]
        for s in servers
        if s.get("hostname") and s.get("reachable", True) and s["hostname"] not in blacklist
    ]
    if not reachable:
        reachable = [s["hostname"] for s in servers if s.get("hostname") and s["hostname"] not in blacklist]

    ordered: list[str] = []
    if last_connected and last_connected in reachable:
        ordered.append(last_connected)
    for host in reachable:
        if host not in ordered:
            ordered.append(host)
        if len(ordered) >= limit:
            break
    return ordered[:limit]


def _enqueue_log_bounded(q: asyncio.Queue, msg: str) -> None:
    """Enqueue a log line without blocking, dropping oldest entry when full."""
    try:
        q.put_nowait(msg)
    except asyncio.QueueFull:
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
        try:
            q.put_nowait(msg)
        except asyncio.QueueFull:
            pass


class ConnectionController:
    """Thread-safe orchestrator for VPN lifecycle, KR egress verification, and auto-failover watchdog."""

    def __init__(self):
        self._lock = threading.RLock()
        self._network_lock = threading.RLock()
        self._servers_lock = threading.Lock()
        self._log_lock = threading.Lock()
        self._state = {
            "state": AppState.DISCONNECTED,
            "host": None,
            "vpn_ip": None,
            "egress_ip": None,
            "direct_ip": None,
            "mode": "proxy",
            "browser": "msedge.exe",
            "healthy": True,
            "last_error": None,
        }
        self._session_id = 0
        self._desired_connected = False
        self.cached_servers: list[dict] = []
        self._log_subscribers: set[asyncio.Queue] = set()
        self._log_loops: dict[asyncio.Queue, asyncio.AbstractEventLoop] = {}
        self._last_deep_check_ts: float = 0.0
        self._consecutive_deep_failures: int = 0
        self.deep_check_interval_sec: float = 30.0
        self._watchdog_stop = threading.Event()
        self._watchdog_thread: Optional[threading.Thread] = None

    def _safe_console_print(self, formatted: str) -> None:
        """Write log line to stdout without crashing on narrow encodings or broken streams."""
        try:
            print(formatted, flush=True)
        except UnicodeEncodeError:
            stream = sys.stdout
            if stream is None:
                return
            encoding = getattr(stream, "encoding", None) or "utf-8"
            safe_text = formatted.encode(encoding, errors="replace").decode(encoding, errors="replace")
            try:
                stream.write(safe_text + "\n")
                stream.flush()
            except Exception:
                pass
        except Exception:
            pass

    def push_log(self, msg: str):
        timestamp = time.strftime("[%H:%M:%S] ")
        formatted = f"{timestamp}{msg}"
        self._safe_console_print(formatted)
        with self._log_lock:
            subscribers = [(q, self._log_loops.get(q)) for q in list(self._log_subscribers)]

        for q, loop in subscribers:
            try:
                if loop is not None and loop.is_running():
                    loop.call_soon_threadsafe(_enqueue_log_bounded, q, formatted)
                else:
                    _enqueue_log_bounded(q, formatted)
            except Exception:
                self.unsubscribe_logs(q)

    def subscribe_logs(self, q: asyncio.Queue):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        with self._log_lock:
            self._log_subscribers.add(q)
            if loop is not None:
                self._log_loops[q] = loop

    def unsubscribe_logs(self, q: asyncio.Queue):
        with self._log_lock:
            self._log_subscribers.discard(q)
            self._log_loops.pop(q, None)

    def _is_session_active(self, session_id: int) -> bool:
        with self._lock:
            return self._desired_connected and self._session_id == session_id

    def get_status(self) -> dict:
        with self._lock:
            state = self._state["state"]
            mode = self._state["mode"]
            session_id = self._session_id
            if state != AppState.CONNECTED:
                return dict(self._state)

        vpn_alive = check_vpn_status()
        route_alive = default_supervisor.is_healthy() if mode == "proxy" else True

        with self._lock:
            if self._state["state"] == AppState.CONNECTED and self._session_id == session_id:
                self._state["healthy"] = (
                    vpn_alive and route_alive and self._consecutive_deep_failures == 0
                )
            return dict(self._state)

    def get_servers(self) -> list[dict]:
        with self._lock:
            if self.cached_servers:
                return list(self.cached_servers)
        with self._servers_lock:
            with self._lock:
                if self.cached_servers:
                    return list(self.cached_servers)
            servers = get_korea_servers_from_web(self.push_log)
            with self._lock:
                self.cached_servers = servers
                return list(servers)

    def reload_servers(self) -> list[dict]:
        with self._servers_lock:
            servers = get_korea_servers_from_web(self.push_log)
            with self._lock:
                self.cached_servers = servers
                return list(servers)

    def begin_connect(
        self,
        target_hosts: list[str],
        mode: str,
        browser: str,
        reconnecting: bool = False,
        expected_session_id: Optional[int] = None,
    ) -> int:
        with self._lock:
            if reconnecting:
                if not self._desired_connected:
                    raise RuntimeError("Reconnect aborted by user disconnect")
                if expected_session_id is not None and self._session_id != expected_session_id:
                    raise RuntimeError("Reconnect aborted by superseding session")
                if self._state["state"] not in (AppState.CONNECTED, AppState.RECONNECTING):
                    raise RuntimeError("Reconnect aborted due to invalid controller state")
            elif self._state["state"] in (
                AppState.CONNECTING,
                AppState.CONNECTED,
                AppState.RECONNECTING,
                AppState.DISCONNECTING,
            ):
                raise RuntimeError("Hệ thống đang kết nối hoặc đã kết nối.")
            self._session_id += 1
            self._desired_connected = True
            self._state["state"] = AppState.RECONNECTING if reconnecting else AppState.CONNECTING
            self._state["mode"] = mode
            self._state["browser"] = browser
            self._state["healthy"] = True
            self._state["last_error"] = None
            return self._session_id

    def _cleanup_network(self):
        with self._network_lock:
            for step in (
                lambda: default_supervisor.stop_routing(self.push_log),
                lambda: clean_old_profiles(self.push_log),
                lambda: vpn_adapter.cleanup_stale_vpn_routes("AutoKoreaVPN", log_cb=lambda m: None),
                lambda: vpn_adapter.flush_dns_cache(),
            ):
                try:
                    step()
                except Exception as exc:
                    self.push_log(f"⚠️ Lỗi khi dọn dẹp mạng: {exc}")

    def _finalize_aborted_session(self, session_id: int, cleanup_needed: bool):
        with self._lock:
            superseded = self._desired_connected and self._session_id != session_id
            disconnecting = self._state["state"] == AppState.DISCONNECTING
        if superseded:
            return
        if cleanup_needed and not disconnecting:
            self._cleanup_network()
        with self._lock:
            if not self._desired_connected and self._state["state"] != AppState.DISCONNECTING:
                self._state.update({
                    "state": AppState.DISCONNECTED,
                    "host": None,
                    "vpn_ip": None,
                    "egress_ip": None,
                })

    def _poll_vpn_ip(self, vpn_name: str, session_id: int) -> Optional[str]:
        """Poll Windows TAP adapter IPv4 address for up to 8s while the session remains active."""
        deadline = time.perf_counter() + 8.0
        while time.perf_counter() < deadline:
            if not self._is_session_active(session_id):
                return None
            vpn_ip = get_interface_ip(vpn_name)
            if vpn_ip:
                return vpn_ip
            time.sleep(0.2)
        return None

    def _run_connection_task(self, target_hosts: list[str], mode: str, browser: str, session_id: int):
        with self._lock:
            if (
                self._session_id == 0
                and not self._desired_connected
                and self._state["state"] == AppState.DISCONNECTED
                and session_id > 0
            ):
                self._session_id = session_id
                self._desired_connected = True
                self._state["state"] = AppState.CONNECTING
                self._state["mode"] = mode
                self._state["browser"] = browser

        is_proxy = mode == "proxy"
        if not ensure_tap_interface(self.push_log):
            with self._lock:
                if self._is_session_active(session_id):
                    self._desired_connected = False
                    self._state.update({
                        "state": AppState.DISCONNECTED,
                        "host": None,
                        "vpn_ip": None,
                        "egress_ip": None,
                        "healthy": False,
                        "last_error": "Card mạng AutoKoreaVPN chưa sẵn sàng.",
                    })
            return

        connected_host = None
        connected_vpn_ip = None
        connected_egress_ip = None
        hook_failure_error = None
        network_touched = False

        try:
            for attempt, host in enumerate(target_hosts, 1):
                if not self._is_session_active(session_id):
                    self.push_log("⚠️ Hủy bỏ kết nối theo yêu cầu người dùng.")
                    break

                with self._lock:
                    if self._is_session_active(session_id):
                        self._state["host"] = host

                self.push_log(f"--- 🚀 Thử nghiệm kết nối ({attempt}/{len(target_hosts)}): {host} ---")
                # Hold _network_lock across active-session check and create_and_connect;
                # cancel_or_disconnect only acquires _lock so cancel_check() never deadlocks.
                with self._network_lock:
                    if not self._is_session_active(session_id):
                        break
                    if is_proxy:
                        default_supervisor.stop_routing(lambda m: None)
                    network_touched = True
                    success, vpn_name = create_and_connect(
                        host=host,
                        log_cb=self.push_log,
                        cancel_check=lambda: not self._is_session_active(session_id),
                        is_proxy_mode=is_proxy,
                        timeout_seconds=15,
                    )
                if not success:
                    continue
                if not self._is_session_active(session_id):
                    break

                vpn_ip = self._poll_vpn_ip(vpn_name, session_id)
                if not self._is_session_active(session_id):
                    break
                if not vpn_ip:
                    self.push_log(f"⚠️ {host} không nhận được IP ảo từ Windows DHCP.")
                    add_to_blacklist(host, "No DHCP IP")
                    self._cleanup_network()
                    continue

                if is_proxy:
                    with self._network_lock:
                        if not self._is_session_active(session_id):
                            break
                        routing_ok = default_supervisor.start_routing(
                            vpn_name, [browser], self.push_log, vpn_ip=vpn_ip
                        )
                    if not routing_ok:
                        if not self._is_session_active(session_id):
                            break
                        self.push_log(f"⚠️ Không thể dựng Proxifier/3proxy cho {host}.")
                        self._cleanup_network()
                        continue

                    if not self._is_session_active(session_id):
                        break

                    egress_ok, kr_ip, _, egress_reason = verify_socks5_kr_egress(
                        proxy_port=default_supervisor.proxy_port,
                        timeout=4.0,
                        log_cb=self.push_log,
                    )
                    if not self._is_session_active(session_id):
                        break
                    if not egress_ok:
                        self.push_log(f"⚠️ {host} tunnel lỗi hoặc không ra IP Hàn ({egress_reason}). Đang đổi máy chủ...")
                        add_to_blacklist(host, "Tunnel no KR egress")
                        self._cleanup_network()
                        continue

                    default_iface = vpn_adapter.get_default_route_interface()
                    if default_iface is not None and default_iface.lower() == "autokoreavpn":
                        self.push_log("⚠️ Phát hiện default route bị chuyển sang AutoKoreaVPN ở chế độ Proxy. Đang khôi phục...")
                        with self._network_lock:
                            if not self._is_session_active(session_id):
                                break
                            vpn_adapter.configure_tap_interface("AutoKoreaVPN", proxy_mode=True, log_cb=self.push_log)

                    if not self._is_session_active(session_id):
                        break

                    hook_ok, hook_reason = default_supervisor.verify_hook_end_to_end(
                        expected_kr_ip=kr_ip,
                        target_browsers=[browser],
                        log_cb=self.push_log,
                        cancel_check=lambda: not self._is_session_active(session_id),
                        recovery_lock=self._network_lock,
                    )
                    if not self._is_session_active(session_id):
                        break
                    if not hook_ok:
                        self._cleanup_network()
                        hook_failure_error = f"Chế độ Hook (Proxifier) không hoạt động thực tế: {hook_reason}"
                        break

                    connected_egress_ip = kr_ip

                connected_host = host
                connected_vpn_ip = vpn_ip
                break
        except Exception as exc:
            self.push_log(f"❌ Lỗi ngoại lệ trong tiến trình kết nối: {exc}")
            if self._is_session_active(session_id):
                self._cleanup_network()
                with self._lock:
                    if self._is_session_active(session_id):
                        self._desired_connected = False
                        self._state.update({
                            "state": AppState.DISCONNECTED,
                            "host": None,
                            "vpn_ip": None,
                            "egress_ip": None,
                            "healthy": False,
                            "last_error": str(exc),
                        })
            else:
                self._finalize_aborted_session(session_id, cleanup_needed=network_touched)
            return

        if not self._is_session_active(session_id):
            self._finalize_aborted_session(session_id, cleanup_needed=network_touched)
            return

        if not connected_host:
            error_msg = hook_failure_error or "Không thể kết nối tới bất kỳ máy chủ KR khả dụng nào."
            with self._lock:
                if not self._is_session_active(session_id):
                    return
                self._desired_connected = False
                self._state.update({
                    "state": AppState.DISCONNECTED,
                    "host": None,
                    "vpn_ip": None,
                    "egress_ip": None,
                    "healthy": False,
                    "last_error": error_msg,
                })
            self.push_log(f"❌ {error_msg}")
            return

        with self._lock:
            if not self._is_session_active(session_id):
                aborted = True
            else:
                aborted = False
                self._consecutive_deep_failures = 0
                self._last_deep_check_ts = time.monotonic()
                self._state.update({
                    "state": AppState.CONNECTED,
                    "host": connected_host,
                    "vpn_ip": connected_vpn_ip,
                    "egress_ip": connected_egress_ip,
                    "healthy": True,
                    "last_error": None,
                })

        if aborted:
            self._finalize_aborted_session(session_id, cleanup_needed=True)
            return

        set_last_connected(connected_host)
        if is_proxy:
            self.push_log(f"✅ Phân luồng Proxifier Hook đã sẵn sàng cho {browser}.")
            self.push_log("🎮 Game trgame.exe và các ứng dụng khác sẽ chạy qua mạng gốc.")
        self.push_log(f"🎉 KẾT NỐI VÀ PHÂN LUỒNG HOÀN TẤT: {connected_host}")

    def cancel_or_disconnect(self, async_mode: bool = True) -> str:
        with self._lock:
            cur = self._state["state"]
            self._session_id += 1
            self._desired_connected = False
            if cur == AppState.DISCONNECTED:
                return AppState.DISCONNECTED
            if cur == AppState.DISCONNECTING:
                return AppState.DISCONNECTING
            self._state["state"] = AppState.DISCONNECTING
            disc_session_id = self._session_id

        def do_disc():
            cleanup_ok = False
            try:
                self.push_log("--- 🛑 Đang ngắt kết nối và dọn dẹp hệ thống ---")
                self._cleanup_network()
                cleanup_ok = True
            except Exception as exc:
                self.push_log(f"⚠️ Lỗi khi ngắt kết nối: {exc}")
            finally:
                with self._lock:
                    if not self._desired_connected and (
                        self._session_id == disc_session_id or self._state["state"] == AppState.DISCONNECTING
                    ):
                        self._state.update({
                            "state": AppState.DISCONNECTED,
                            "host": None,
                            "vpn_ip": None,
                            "egress_ip": None,
                            "healthy": True,
                        })
            if cleanup_ok:
                self.push_log("✅ Đã ngắt kết nối an toàn. Môi trường mạng nguyên bản.")

        if async_mode:
            threading.Thread(target=do_disc, daemon=True).start()
            return AppState.DISCONNECTING
        do_disc()
        return AppState.DISCONNECTED

    def run_watchdog_step(self):
        """Check active connection health and trigger bounded auto-failover if dropped."""
        with self._lock:
            if self._state["state"] != AppState.CONNECTED or not self._desired_connected:
                return
            mode = self._state["mode"]
            browser = self._state["browser"]
            failed_host = self._state["host"]
            session_id = self._session_id
            current_vpn_ip = self._state.get("vpn_ip")
            last_deep = self._last_deep_check_ts
            consecutive_deep_failures = self._consecutive_deep_failures

        vpn_alive = check_vpn_status()
        route_alive = default_supervisor.is_healthy() if mode == "proxy" else True
        fail_reason = "Connection dropped"

        if vpn_alive and route_alive:
            mgmt_state = vpn_openvpn.query_openvpn_mgmt_state()
            if mgmt_state is not None and not mgmt_state.startswith("CONNECTED"):
                vpn_alive = False
                fail_reason = f"OpenVPN state: {mgmt_state}"

            if vpn_alive and route_alive and current_vpn_ip:
                live_ip = get_interface_ip("AutoKoreaVPN")
                if live_ip is None:
                    vpn_alive = False
                    fail_reason = "TAP interface disconnected"
                elif mode == "proxy" and live_ip != current_vpn_ip:
                    self.push_log(
                        f"⚠️ Phát hiện TAP DHCP đổi IP ({current_vpn_ip} -> {live_ip}). Đang khởi động lại 3proxy..."
                    )
                    restarted = False
                    session_still_active = False
                    with self._network_lock:
                        if self._is_session_active(session_id):
                            session_still_active = True
                            restarted = default_supervisor.restart_3proxy_only(live_ip, self.push_log)
                    if not session_still_active:
                        return
                    if restarted:
                        with self._lock:
                            if self._is_session_active(session_id) and self._state["state"] == AppState.CONNECTED:
                                self._state["vpn_ip"] = live_ip
                    else:
                        route_alive = False
                        fail_reason = "3proxy restart failed after IP drift"

        if vpn_alive and route_alive:
            interval = 10.0 if consecutive_deep_failures > 0 else self.deep_check_interval_sec
            now = time.monotonic()
            if now - last_deep >= interval:
                with self._lock:
                    if not self._is_session_active(session_id) or self._state["state"] != AppState.CONNECTED:
                        return
                    self._last_deep_check_ts = now
                if mode == "proxy":
                    ok, _, _, reason = vpn_egress.verify_socks5_liveness(
                        proxy_port=default_supervisor.proxy_port,
                        timeout=4.0,
                    )
                else:
                    ok, _, _, reason = vpn_egress.verify_direct_liveness(timeout=4.0)

                if ok:
                    with self._lock:
                        if self._is_session_active(session_id) and self._state["state"] == AppState.CONNECTED:
                            self._consecutive_deep_failures = 0
                            self._state["healthy"] = True
                    return

                with self._lock:
                    if not self._is_session_active(session_id) or self._state["state"] != AppState.CONNECTED:
                        return
                    self._consecutive_deep_failures += 1
                    fail_count = self._consecutive_deep_failures
                    if fail_count < 2:
                        self._state["healthy"] = False
                if fail_count < 2:
                    self.push_log(f"⚠️ Kiểm tra dữ liệu tunnel lỗi tạm thời ({fail_count}/2): {reason}")
                    return
                self.push_log(f"⚠️ Phát hiện zombie tunnel trên {failed_host}: {reason}. Đang tự động chuyển server...")
                fail_reason = "Tunnel stalled / zombie"
                with self._lock:
                    self._consecutive_deep_failures = 0
            else:
                return

        with self._lock:
            if (
                not self._desired_connected
                or self._session_id != session_id
                or self._state["state"] != AppState.CONNECTED
            ):
                return
            self._state["state"] = AppState.RECONNECTING
            self._state["healthy"] = False

        try:
            self.push_log(f"⚠️ Watchdog phát hiện rớt kết nối trên {failed_host} ({fail_reason}). Đang tự động chuyển server...")
            if failed_host:
                add_to_blacklist(failed_host, fail_reason)
            if not self._is_session_active(session_id):
                return
            self._cleanup_network()

            if not self._is_session_active(session_id):
                return

            servers = self.reload_servers()
            if not self._is_session_active(session_id):
                return

            cfg = load_config()
            blacklist = dict(cfg.get("blacklist", {}))
            if failed_host:
                blacklist[failed_host] = {"reason": fail_reason}
            candidates = select_auto_connect_hosts(servers, last_connected=None, blacklist=blacklist, limit=3)

            with self._lock:
                if not self._desired_connected or self._session_id != session_id:
                    return
                if not candidates:
                    self._desired_connected = False
                    self._state.update({
                        "state": AppState.DISCONNECTED,
                        "host": None,
                        "vpn_ip": None,
                        "egress_ip": None,
                        "healthy": False,
                        "last_error": "Mất kết nối VPN và không tìm thấy máy chủ dự phòng khả dụng.",
                    })
                    return
                sid = self.begin_connect(
                    candidates,
                    mode,
                    browser,
                    reconnecting=True,
                    expected_session_id=session_id,
                )
        except Exception as exc:
            self.push_log(f"❌ Lỗi watchdog khi tự động kết nối lại: {exc}")
            with self._lock:
                if self._desired_connected and self._session_id == session_id:
                    self._desired_connected = False
                    self._state.update({
                        "state": AppState.DISCONNECTED,
                        "host": None,
                        "vpn_ip": None,
                        "egress_ip": None,
                        "healthy": False,
                        "last_error": f"Lỗi tự động kết nối lại: {exc}",
                    })
            return

        self._run_connection_task(candidates, mode, browser, sid)

    def start_watchdog(self):
        if self._watchdog_thread and self._watchdog_thread.is_alive():
            return
        self._watchdog_stop.clear()

        def loop():
            while not self._watchdog_stop.wait(5.0):
                try:
                    self.run_watchdog_step()
                except Exception:
                    pass

        self._watchdog_thread = threading.Thread(target=loop, daemon=True)
        self._watchdog_thread.start()

    def stop_watchdog(self):
        self._watchdog_stop.set()

    def launch_website(self, url: str, browser: str) -> str:
        raw_url = url if isinstance(url, str) else ""
        stripped = raw_url.strip()
        parsed = urlparse(stripped) if stripped else None
        if (
            not stripped
            or raw_url.startswith("-")
            or stripped.startswith("-")
            or parsed is None
            or parsed.scheme not in ("http", "https")
            or not parsed.netloc
        ):
            msg = "URL không hợp lệ: chỉ hỗ trợ liên kết http/https."
            self.push_log(f"❌ {msg}")
            raise ValueError(msg)

        exe_path = find_browser_executable(browser)
        if not exe_path:
            msg = f"Không tìm thấy trình duyệt {browser} trên máy. Hãy cài đặt hoặc chọn trình duyệt khác trong mục Phân luồng."
            self.push_log(f"❌ {msg}")
            raise FileNotFoundError(msg)

        self.push_log(f"🌐 Mở website: {stripped} (Trình duyệt: {browser})")
        subprocess.Popen([exe_path, stripped], creationflags=CREATE_NO_WINDOW)
        return exe_path

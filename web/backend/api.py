import asyncio
import os
import time
from typing import Optional
from fastapi import APIRouter, BackgroundTasks, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from core.updater.runner import run_startup_gate, trigger_staged_swap
from core.updater.state import (
    DEFAULT_VERSION,
    load_manifest,
    load_update_state,
    save_update_state,
    set_failed_cooldown,
)
from core.vpn.blacklist import (
    SUPPORTED_BROWSERS,
    SUPPORTED_MODES,
    get_preferences,
    load_config,
    remove_from_blacklist,
    update_preferences,
)
from web.backend.controller import AppState, ConnectionController, select_auto_connect_hosts

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ACTIVE_CONNECTION_STATES = (
    AppState.CONNECTING,
    AppState.CONNECTED,
    AppState.RECONNECTING,
    AppState.DISCONNECTING,
)

router = APIRouter(prefix="/api")
controller = ConnectionController()


def _noop():
    return None


_window_actions = {
    "show": _noop,
    "hide": _noop,
    "minimize": _noop,
    "dispose_tray": _noop,
}


def register_window_actions(
    show_cb=None,
    hide_cb=None,
    minimize_cb=None,
    dispose_tray_cb=None,
) -> None:
    """Register native desktop window and tray callbacks for HTTP routes."""
    _window_actions["show"] = show_cb or _noop
    _window_actions["hide"] = hide_cb or _noop
    _window_actions["minimize"] = minimize_cb or _noop
    _window_actions["dispose_tray"] = dispose_tray_cb or _noop


class PreferencesRequest(BaseModel):
    browser: Optional[str] = None
    mode: Optional[str] = None


class ConnectRequest(BaseModel):
    host: Optional[str] = None
    mode: Optional[str] = "proxy"
    browser: Optional[str] = "msedge.exe"


class LaunchRequest(BaseModel):
    url: str
    browser: Optional[str] = "msedge.exe"


@router.get("/status")
def get_status():
    return controller.get_status()


@router.get("/servers")
def get_servers():
    return controller.get_servers()


@router.post("/servers/reload")
def reload_servers():
    return controller.reload_servers()


@router.post("/connect")
def connect_server(req: ConnectRequest, background_tasks: BackgroundTasks):
    if controller.get_status()["state"] in ACTIVE_CONNECTION_STATES:
        raise HTTPException(status_code=400, detail="Hệ thống đang kết nối hoặc đã kết nối.")

    mode = req.mode or "proxy"
    browser = req.browser or "msedge.exe"
    if browser in SUPPORTED_BROWSERS or mode in SUPPORTED_MODES:
        try:
            update_preferences(
                browser=browser if browser in SUPPORTED_BROWSERS else None,
                mode=mode if mode in SUPPORTED_MODES else None,
            )
        except Exception:
            pass
    target_host = req.host

    if target_host and str(target_host).strip():
        hosts_to_try = [str(target_host).strip()]
    else:
        servers = controller.get_servers()
        cfg = load_config()
        hosts_to_try = select_auto_connect_hosts(
            servers,
            last_connected=cfg.get("last_connected"),
            blacklist=cfg.get("blacklist", {}),
            limit=4,
        )

    if not hosts_to_try:
        raise HTTPException(status_code=400, detail="Không tìm thấy máy chủ khả dụng.")

    try:
        sid = controller.begin_connect(hosts_to_try, mode, browser)
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))

    background_tasks.add_task(controller._run_connection_task, hosts_to_try, mode, browser, sid)
    return {"status": "CONNECTING", "target_hosts": hosts_to_try}


@router.post("/disconnect")
def disconnect_server():
    cur_status = controller.get_status()["state"]
    if cur_status in (AppState.CONNECTING, AppState.RECONNECTING):
        controller.push_log("⚠️ Yêu cầu hủy kết nối từ người dùng.")
        new_state = controller.cancel_or_disconnect(async_mode=False)
        return {"status": new_state}
    new_state = controller.cancel_or_disconnect(async_mode=True)
    return {"status": new_state}


@router.get("/blacklist")
def get_blacklist():
    return load_config().get("blacklist", {})


@router.delete("/blacklist/{host}")
def delete_blacklist_item(host: str):
    remove_from_blacklist(host)
    controller.push_log(f"✅ Đã gỡ bỏ {host} khỏi danh sách hạn chế.")
    return {"status": "DELETED", "host": host}


@router.post("/launch-website")
def launch_website(req: LaunchRequest):
    browser = req.browser or "msedge.exe"
    try:
        controller.launch_website(req.url, browser)
        return {"status": "LAUNCHED", "url": req.url}
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/preferences")
def api_get_preferences():
    return get_preferences()


@router.put("/preferences")
def api_update_preferences(req: PreferencesRequest):
    if controller.get_status()["state"] in ACTIVE_CONNECTION_STATES:
        raise HTTPException(
            status_code=409,
            detail="Không thể thay đổi phân luồng hoặc trình duyệt khi đang kết nối VPN.",
        )
    try:
        return update_preferences(browser=req.browser, mode=req.mode)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/window/show")
def window_show():
    _window_actions["show"]()
    return {"status": "OK"}


@router.post("/window/hide")
def window_hide():
    _window_actions["hide"]()
    return {"status": "OK"}


@router.post("/window/minimize")
def window_minimize():
    _window_actions["minimize"]()
    return {"status": "OK"}


@router.get("/logs/stream")
async def stream_logs():
    q: asyncio.Queue = asyncio.Queue(maxsize=500)
    controller.subscribe_logs(q)

    async def event_generator():
        try:
            yield "data: [Hệ thống] Kết nối luồng log thời gian thực thành công.\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=20.0)
                    yield f"data: {msg}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            controller.unsubscribe_logs(q)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.get("/update/status")
def get_update_status():
    manifest = load_manifest(BASE_DIR) or {}
    state = load_update_state(BASE_DIR)
    commit = state.get("installed_commit")
    return {
        "version": manifest.get("version") or DEFAULT_VERSION,
        "installed_commit": commit,
        "short_commit": commit[:7] if isinstance(commit, str) and commit else None,
        "last_check_status": state.get("last_check_status", "never"),
        "last_checked_at": state.get("last_checked_at", 0.0),
        "last_error": state.get("last_error"),
    }


@router.post("/update/check")
def check_for_updates(background_tasks: BackgroundTasks):
    if controller.get_status()["state"] != AppState.DISCONNECTED:
        raise HTTPException(status_code=400, detail="Hãy ngắt kết nối VPN trước khi kiểm tra/cập nhật.")

    manifest = load_manifest(BASE_DIR)
    res = run_startup_gate(
        BASE_DIR,
        argv=[],
        apply_on_update=False,
    )
    if res.blocked_reason:
        raise HTTPException(status_code=500, detail=res.blocked_reason)
    if res.status == "update_staged" and res.staged_update is not None:
        def _delayed_swap():
            time.sleep(0.35)
            try:
                def _before_swap():
                    controller.cancel_or_disconnect(async_mode=False)
                    _window_actions["dispose_tray"]()

                trigger_staged_swap(
                    BASE_DIR,
                    res.staged_update,
                    manifest,
                    on_before_swap=_before_swap,
                )
            except Exception as e:
                controller.push_log(f"❌ Lỗi áp dụng cập nhật: {e}")
                try:
                    state = load_update_state(BASE_DIR)
                    set_failed_cooldown(state, res.staged_commit, str(e))
                    save_update_state(BASE_DIR, state)
                except Exception:
                    pass
        background_tasks.add_task(_delayed_swap)
        return {"status": "updating", "staged_commit": res.staged_commit}
    return {"status": res.status, "staged_commit": res.staged_commit}

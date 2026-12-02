import importlib.util
import os
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from core.updater.apply import build_swap_plan, launch_apply_helper
from core.updater.github_client import (
    GitHubUnavailableError,
    download_and_verify_zip_to_staging,
    evaluate_sync_needed,
    fetch_remote_tree,
)
from core.updater.integrity import (
    IntegrityReport,
    verify_manifest_integrity,
    verify_runtime_health,
)
from core.updater.splash import NullSplash
from core.updater.state import (
    DEFAULT_BRANCH,
    DEFAULT_REPO,
    load_manifest,
    load_update_state,
    save_update_state,
    set_failed_cooldown,
)


@dataclass
class StartupResult:
    """Outcome of the two-tier integrity check and GitHub update startup gate."""

    proceed: bool
    should_exit: bool = False
    exit_code: int = 0
    status: str = "up_to_date"
    report: Optional[IntegrityReport] = None
    blocked_reason: Optional[str] = None
    staged_commit: Optional[str] = None
    staged_update: Any = None


def _default_relaunch_cmd(base_dir: str) -> list[str]:
    exe_path = os.path.join(base_dir, "AutoKoreaVPN.exe")
    if os.path.isfile(exe_path):
        return [exe_path, "--post-update"]
    pyw = os.path.join(base_dir, "runtime", "pythonw.exe")
    return [pyw, os.path.join(base_dir, "main_app.py"), "--post-update"]


def _format_broken_files_msg(
    report: IntegrityReport,
    rt_error: Optional[str] = None,
    *,
    offline: bool = True,
) -> str:
    header = (
        "Phat hien tep ung dung bi thieu hoac hong va khong the tu phuc hoi khi offline:"
        if offline
        else "Phat hien tep ung dung hoac moi truong runtime bi loi:"
    )
    lines = [header]
    if report.missing_files:
        lines.append("- Thieu tep: " + ", ".join(report.missing_files[:10]))
    if report.corrupted_files:
        lines.append("- Hong / sai SHA-256: " + ", ".join(report.corrupted_files[:10]))
    if rt_error:
        lines.append("- Moi truong runtime: " + rt_error)
    lines.append(
        "\nVui long ket noi Internet va mo lai ung dung de tu sua chua."
        if offline
        else "\nVui long kiem tra lai moi truong cai dat hoac thu cap nhat lai."
    )
    return "\n".join(lines)


def _block_corrupt(
    ui: Any,
    report: IntegrityReport,
    title: str,
    status: str,
    rt_error: Optional[str] = None,
) -> StartupResult:
    msg = _format_broken_files_msg(report, rt_error, offline=(status == "corrupt_offline"))
    ui.show_error(title, msg)
    return StartupResult(
        proceed=False,
        should_exit=True,
        exit_code=1,
        status=status,
        report=report,
        blocked_reason=msg,
    )


def run_startup_gate(
    base_dir: str,
    argv: Optional[list[str]] = None,
    env: Optional[dict[str, str]] = None,
    splash: Any = None,
    on_before_swap: Optional[Callable[[], None]] = None,
    apply_on_update: bool = True,
    now_fn: Callable[[], float] = time.time,
    exit_fn: Callable[[int], None] = os._exit,
    tree_fetcher: Callable[..., Any] = fetch_remote_tree,
    zip_stager: Callable[..., Any] = download_and_verify_zip_to_staging,
    helper_launcher: Callable[..., Any] = launch_apply_helper,
    relaunch_cmd: Optional[list[str]] = None,
    runtime_finder: Callable[[str], Any] = importlib.util.find_spec,
) -> StartupResult:
    """Run Tier-1 integrity/runtime checks and Tier-2 GitHub sync/self-heal."""
    args = sys.argv[1:] if argv is None else argv
    environ = os.environ if env is None else env
    ui = splash if splash is not None else NullSplash()

    if "--no-update" in args or str(environ.get("AUTOVPN_SKIP_UPDATE", "")).strip() == "1":
        return StartupResult(proceed=True, status="skipped")

    manifest = load_manifest(base_dir)
    state = load_update_state(base_dir)

    # Tầng 1: Kiểm tra toàn vẹn file ứng dụng & sức khỏe runtime
    rep = verify_manifest_integrity(base_dir, manifest, repair_3proxy=True)
    prev_req_sha = state.get("requirements_sha256")
    rt = verify_runtime_health(base_dir, state, repair_pip=True, finder=runtime_finder)
    if rt.pip_repaired or state.get("requirements_sha256") != prev_req_sha:
        save_update_state(base_dir, state)
    local_ok = rep.ok and rt.ok

    # Nếu vừa khởi động lại sau swap và Tầng 1 sạch, tiêu thụ cờ để không check lặp
    is_post_update = ("--post-update" in args) or bool(state.get("pending_post_update"))
    if state.get("pending_post_update"):
        state["pending_post_update"] = False
        save_update_state(base_dir, state)

    if is_post_update and local_ok:
        ui.close()
        return StartupResult(proceed=True, status=state.get("last_check_status") or "updated", report=rep)

    repo = (manifest or {}).get("repo") or DEFAULT_REPO
    branch = (manifest or {}).get("branch") or DEFAULT_BRANCH
    if not repo:
        ui.close()
        if local_ok:
            return StartupResult(proceed=True, status="unconfigured", report=rep)
        return _block_corrupt(ui, rep, "Auto Korea VPN - Loi toan ven tep", "corrupt", rt.error)

    # Tầng 2: Kiểm tra nhánh main trên GitHub (bỏ qua ETag nếu local đang lỗi để lấy đủ tree/SHA sửa chữa)
    etag_to_send = state.get("etag") if local_ok else None
    try:
        tree = tree_fetcher(repo, branch=branch, etag=etag_to_send)
    except GitHubUnavailableError as e:
        state["last_checked_at"] = now_fn()
        if local_ok:
            state["last_check_status"] = "offline"
            save_update_state(base_dir, state)
            ui.close()
            return StartupResult(proceed=True, status="offline", report=rep)

        set_failed_cooldown(state, None, str(e), now=now_fn())
        save_update_state(base_dir, state)
        return _block_corrupt(ui, rep, "Auto Korea VPN - Thieu / Hong tep", "corrupt_offline", rt.error)

    needs_sync, reason = evaluate_sync_needed(base_dir, manifest, state, rep, tree, now=now_fn())
    if not needs_sync:
        state["last_checked_at"] = now_fn()
        if not local_ok:
            state["last_check_status"] = "error"
            state["last_error"] = rt.error or "Runtime error"
            save_update_state(base_dir, state)
            return _block_corrupt(ui, rep, "Auto Korea VPN - Loi moi truong", "corrupt", rt.error)
        state["last_check_status"] = "cooldown" if reason == "cooldown" else "up_to_date"
        if reason != "cooldown":
            if tree.etag:
                state["etag"] = tree.etag
            if not state.get("installed_commit") and tree.commit_sha:
                state["installed_commit"] = tree.commit_sha
        save_update_state(base_dir, state)
        ui.close()
        return StartupResult(proceed=True, status=state["last_check_status"], report=rep)

    # Có bản mới hoặc cần sửa file từ GitHub -> tải ZIP + xác thực 4 lớp trong staging
    ui.set_status("Dang tai va kiem tra goi cap nhat tu GitHub...")
    ui.set_progress(35)
    try:
        staged = zip_stager(
            repo,
            tree.commit_sha,
            tree,
            os.path.join(base_dir, ".update_staging"),
        )
    except Exception as e:
        set_failed_cooldown(state, tree.commit_sha, str(e), now=now_fn())
        save_update_state(base_dir, state)
        if local_ok:
            ui.close()
            return StartupResult(proceed=True, status="update_error_fallback", report=rep)
        detail = f"{rt.error or ''} ({e})".strip()
        return _block_corrupt(ui, rep, "Auto Korea VPN - Loi sua chua tep", "error", detail)

    if not apply_on_update:
        ui.close()
        return StartupResult(
            proceed=True,
            status="update_staged",
            report=rep,
            staged_commit=staged.commit_sha,
            staged_update=staged,
        )

    try:
        trigger_staged_swap(
            base_dir,
            staged,
            manifest,
            splash=ui,
            on_before_swap=on_before_swap,
            helper_launcher=helper_launcher,
            relaunch_cmd=relaunch_cmd,
            exit_fn=exit_fn,
        )
    except Exception as e:
        set_failed_cooldown(state, staged.commit_sha, str(e), now=now_fn())
        save_update_state(base_dir, state)
        if local_ok:
            ui.close()
            return StartupResult(proceed=True, status="update_error_fallback", report=rep)
        detail = f"{rt.error or ''} ({e})".strip()
        return _block_corrupt(ui, rep, "Auto Korea VPN - Loi ap dung cap nhat", "error", detail)

    return StartupResult(
        proceed=False,
        should_exit=True,
        exit_code=0,
        status="applying",
        report=rep,
        staged_commit=staged.commit_sha,
        staged_update=staged,
    )


def trigger_staged_swap(
    base_dir: str,
    staged: Any,
    manifest: Optional[dict[str, Any]],
    splash: Any = None,
    on_before_swap: Optional[Callable[[], None]] = None,
    helper_launcher: Callable[..., Any] = launch_apply_helper,
    relaunch_cmd: Optional[list[str]] = None,
    exit_fn: Callable[[int], None] = os._exit,
) -> None:
    """Invoke pre-swap cleanup, launch detached PowerShell apply helper, and exit."""
    ui = splash if splash is not None else NullSplash()
    ui.set_status("Dang chuan bi cap nhat va khoi dong lai...")
    ui.set_progress(85)
    if on_before_swap is not None:
        try:
            on_before_swap()
        except Exception:
            pass

    try:
        cmd = relaunch_cmd if relaunch_cmd is not None else _default_relaunch_cmd(base_dir)
        plan = build_swap_plan(base_dir, staged, manifest, relaunch_cmd=cmd)
        helper_launcher(plan)
    except Exception:
        ui.close()
        raise
    ui.close()
    exit_fn(0)

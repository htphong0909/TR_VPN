import json
import os
import time
from typing import Any, Optional

DEFAULT_REPO = "htphong0909/TR_VPN"
DEFAULT_BRANCH = "main"
DEFAULT_VERSION = "3.1.0"

MANIFEST_FILENAME = "update_manifest.json"
STATE_FILENAME = "update_state.json"

PROTECTED_PREFIXES = (
    "config.json",
    "update_state.json",
    "runtime",
    "bin_ovpn/active_connection.ovpn",
    ".git",
    ".update_staging",
    ".update_backup",
    ".agents",
    ".superpowers",
)

IGNORED_DEV_FILES = (
    "AGENTS.md",
    "GEMINI.md",
)


def normalize_rel_path(rel_path: str) -> str:
    cleaned = rel_path.replace("\\", "/").strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.strip("/")


def is_protected_path(rel_path: str) -> bool:
    norm = normalize_rel_path(rel_path)
    if not norm:
        return True
    low = norm.lower()
    for prefix in PROTECTED_PREFIXES:
        p = prefix.lower()
        if low == p or low.startswith(p + "/"):
            return True
    return False


def is_repo_ignored_path(rel_path: str) -> bool:
    norm = normalize_rel_path(rel_path)
    if is_protected_path(norm):
        return True
    low = norm.lower()
    parts = low.split("/")
    if "__pycache__" in parts or low.endswith((".pyc", ".pyo", ".log")):
        return True
    if low in tuple(x.lower() for x in IGNORED_DEV_FILES):
        return True
    return False


def default_update_state() -> dict[str, Any]:
    return {
        "installed_commit": None,
        "etag": None,
        "last_checked_at": 0.0,
        "last_check_status": "never",
        "requirements_sha256": None,
        "pending_post_update": False,
        "last_error": None,
        "failed_commit_cooldown": {"commit": None, "until": 0.0},
    }


def load_update_state(base_dir: str) -> dict[str, Any]:
    path = os.path.join(base_dir, STATE_FILENAME)
    base = default_update_state()
    if not os.path.exists(path):
        return base
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        if isinstance(data, dict):
            base.update(data)
            if not isinstance(base.get("failed_commit_cooldown"), dict):
                base["failed_commit_cooldown"] = {"commit": None, "until": 0.0}
        return base
    except Exception:
        return base


def save_update_state(base_dir: str, state: dict[str, Any]) -> None:
    path = os.path.join(base_dir, STATE_FILENAME)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, path)


def load_manifest(base_dir: str) -> Optional[dict[str, Any]]:
    path = os.path.join(base_dir, MANIFEST_FILENAME)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
            return None
        return data
    except Exception:
        return None


def is_in_cooldown(state: dict[str, Any], commit_sha: str, now: Optional[float] = None) -> bool:
    if not commit_sha:
        return False
    cd = state.get("failed_commit_cooldown") or {}
    if cd.get("commit") != commit_sha:
        return False
    cur = time.time() if now is None else now
    try:
        return float(cd.get("until", 0.0)) > cur
    except (TypeError, ValueError):
        return False


def set_failed_cooldown(
    state: dict[str, Any],
    commit_sha: Optional[str],
    reason: str,
    ttl_seconds: int = 3600,
    now: Optional[float] = None,
) -> dict[str, Any]:
    cur = time.time() if now is None else now
    state["last_error"] = reason
    state["last_check_status"] = "error"
    if commit_sha:
        state["failed_commit_cooldown"] = {"commit": commit_sha, "until": cur + ttl_seconds}
    return state

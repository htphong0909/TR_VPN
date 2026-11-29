# GitHub Auto-Update & Startup Integrity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a startup file-integrity gate (`SHA-256` + `size` + `runtime/` health + `3proxy.pkg` offline self-repair), automatic GitHub `main`-branch ZIP update pipeline (`ETag` + 4-layer staging verification + out-of-process PowerShell atomic swap & auto-rollback), Web UI status/manual check endpoints, and connect/push the repository cleanly to `https://github.com/htphong0909/TR_VPN.git`.

**Architecture:** `launcher.cs` checks bootstrap files and forwards CLI flags (`--post-update`, `--no-update`) to `main_app.py`. Immediately at startup—before importing `fastapi`, `uvicorn`, `webview`, or `core.vpn`—`core/updater/runner.py` validates local files against `update_manifest.json` (`integrity.py`), checks `https://api.github.com/repos/htphong0909/TR_VPN/git/trees/main?recursive=1` with `If-None-Match` (`github_client.py`), downloads and 4-layer-verifies the `codeload` commit ZIP in `.update_staging/`, and delegates replacement + rollback verification to a detached `%TEMP%\AutoKoreaVPN_Updater\apply_update.ps1` helper (`apply.py`).

**Tech Stack:** Python 3.12.9 Embedded (`runtime\python.exe -B`), Python stdlib (`hashlib`, `zipfile`, `urllib.request`, `json`, `subprocess`, `importlib.util`), `pythonnet` (`System.Windows.Forms` lightweight splash), Windows PowerShell 5.1 (`apply_update.ps1`), C# (`csc.exe` v4.0.30319 for `AutoKoreaVPN.exe`), FastAPI + Vanilla JS/CSS UI, `unittest`.

**Spec:** [2026-11-29-github-auto-update-design.md](file:///C:/WORKSPACE/AUTO_VPN/docs/superpowers/specs/2026-11-29-github-auto-update-design.md)

## Global Constraints

- Repository GitHub mục tiêu: `https://github.com/htphong0909/TR_VPN` (`htphong0909/TR_VPN`), nhánh `main` (Public); giữ lại commit `LICENSE` (`e8fa19a81bfc20ec16f9d71a7f141680533c9ddc`) đã có trên `origin/main`.
- Line endings chuẩn via `.gitattributes`: `* text=auto eol=lf`, `*.bat -text`, `*.exe binary`, `*.dll binary`, `*.ico binary`, `*.pkg binary`, `*.zip binary` — byte trên đĩa Windows, Git blob và GitHub ZIP phải khớp 100%.
- `PROTECTED_PATHS` không bao giờ bị updater xóa hoặc ghi đè: `config.json`, `update_state.json`, `runtime/`, `bin_ovpn/active_connection.ovpn`, `.git/`, `.update_staging/`, `.update_backup/`, `.agents/`.
- `core/updater/` Tầng 1–3 (`state.py`, `integrity.py`, `github_client.py`, `apply.py`, `runner.py`) chỉ dùng Python stdlib (+ giải nén `3proxy.pkg` bằng cùng `_PROTECTION_KEY = b"AutoKoreaVPN_Protected_3proxy_Pack"` không import `fastapi`/`uvicorn`/`webview`) để vẫn tự sửa được ngay cả khi `web/` hoặc `site-packages/` bị hỏng.
- Xác thực 4 lớp trong staging trước khi chạm vào file thật: (1) tải theo `remote_sha` vào `.part` kiểm `Content-Length` + retry tối đa 3 lần, (2) `ZipFile.testzip()` CRC-32 + chặn Zip-Slip, (3) khớp `size` + `git_blob_sha1` mọi file với Git Tree API, (4) khớp `size` + `sha256` với `update_manifest.json` trong gói mới nếu có.
- Rollback tự động về `.update_backup/<timestamp>/` và đặt `failed_commit_cooldown` (`3600s`) nếu bước chép hoặc kiểm tra lại `SHA-256` sau chép thất bại.
- Offline với Tầng 1 `ok == True` → cho vào app bình thường; offline với Tầng 1 `ok == False` → chặn khởi động lỗi ngầm và báo rõ file thiếu/hỏng.
- Hỗ trợ `--no-update` và `AUTOVPN_SKIP_UPDATE=1` cho chế độ dev/test; hỗ trợ `--post-update` và `pending_post_update` để tránh vòng lặp sau khi vừa cập nhật.
- Luôn chạy Python bằng `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B` (tránh tạo `__pycache__`) và giữ `C:\WORKSPACE\AUTO_VPN\config.json` sạch (`{"last_connected": null, "blacklist": {}}`) sau test.

---

### Task 1: Git Repo Hygiene, Local State & Offline Integrity Validator

**Files:**
- Create: `C:\WORKSPACE\AUTO_VPN\.gitignore`
- Create: `C:\WORKSPACE\AUTO_VPN\.gitattributes`
- Create: `C:\WORKSPACE\AUTO_VPN\core\updater\__init__.py`
- Create: `C:\WORKSPACE\AUTO_VPN\core\updater\state.py`
- Create: `C:\WORKSPACE\AUTO_VPN\core\updater\integrity.py`
- Test: `C:\WORKSPACE\AUTO_VPN\tests\test_updater_integrity.py`

**Interfaces:**
- Consumes: `core/common.py` (`CREATE_NO_WINDOW`), `bin_ovpn/3proxy.pkg` format (`zlib.compress(xor(data, b"AutoKoreaVPN_Protected_3proxy_Pack"))`).
- Produces:
  - `core/updater/state.py`:
    - `DEFAULT_REPO = "htphong0909/TR_VPN"`
    - `DEFAULT_BRANCH = "main"`
    - `DEFAULT_VERSION = "3.1.0"`
    - `PROTECTED_PREFIXES = ("config.json", "update_state.json", "runtime", "bin_ovpn/active_connection.ovpn", ".git", ".update_staging", ".update_backup", ".agents")`
    - `is_protected_path(rel_path: str) -> bool`
    - `normalize_rel_path(rel_path: str) -> str`
    - `load_update_state(base_dir: str) -> dict`
    - `save_update_state(base_dir: str, state: dict) -> None`
    - `load_manifest(base_dir: str) -> dict | None`
    - `is_in_cooldown(state: dict, commit_sha: str, now: float | None = None) -> bool`
    - `set_failed_cooldown(state: dict, commit_sha: str, reason: str, ttl_seconds: int = 3600, now: float | None = None) -> dict`
  - `core/updater/integrity.py`:
    - `IntegrityReport` dataclass (`ok`, `manifest_missing`, `missing_files`, `corrupted_files`, `recovered_files`, `errors`)
    - `RuntimeHealthReport` dataclass (`ok`, `missing_runtime_files`, `missing_packages`, `pip_repaired`, `error`)
    - `compute_sha256(file_path: str) -> str`
    - `compute_git_blob_sha1(file_path: str) -> str`
    - `recover_3proxy_from_pkg(base_dir: str, pkg_expected_sha256: str | None = None) -> bool`
    - `verify_manifest_integrity(base_dir: str, manifest: dict | None, repair_3proxy: bool = True) -> IntegrityReport`
    - `verify_runtime_health(base_dir: str, state: dict, repair_pip: bool = True, runner=subprocess.run, finder=importlib.util.find_spec) -> RuntimeHealthReport`

- [ ] **Step 1: Initialize Git repo on `main`, preserve `LICENSE` from `origin/main`, create `.gitignore` & `.gitattributes`, and normalize line endings**

Create `.gitignore`:

```gitignore
# Portable Python runtime & packages (large; restored via setup_embed_env.py)
runtime/

# Local user config & updater runtime state
config.json
update_state.json
bin_ovpn/active_connection.ovpn

# Updater staging & backups
.update_staging/
.update_backup/

# Python caches
__pycache__/
*.py[cod]
*$py.class

# Local AI/agent tooling & temp files
.agents/
AGENTS.md
GEMINI.md
.superpowers/
*.log
```

Create `.gitattributes`:

```gitattributes
* text=auto eol=lf
*.bat -text
*.exe binary
*.dll binary
*.ico binary
*.pkg binary
*.zip binary
```

Run in PowerShell to link `origin` (`htphong0909/TR_VPN`), preserve `LICENSE` from `origin/main` without overwriting local files, and normalize text file line endings to LF (keeping `*.bat` CRLF):

```powershell
git init -b main
git config core.autocrlf false
git config core.eol lf
git remote add origin https://github.com/htphong0909/TR_VPN.git
$env:GIT_TERMINAL_PROMPT='0'; git fetch origin main
git update-ref refs/heads/main refs/remotes/origin/main
git checkout origin/main -- LICENSE
if (Test-Path 'C:\WORKSPACE\AUTO_VPN\bin_ovpn\active_connection.ovpn') { Remove-Item 'C:\WORKSPACE\AUTO_VPN\bin_ovpn\active_connection.ovpn' -Force }
@'
import os
ROOT = r"C:\WORKSPACE\AUTO_VPN"
TEXT_EXTS = {".py", ".js", ".html", ".css", ".md", ".cs", ".manifest", ".txt", ".json", ".yml", ".yaml", ".ppx"}
EXACT_NAMES = {".gitignore", ".gitattributes", "LICENSE"}
SKIP_DIRS = {".git", "runtime", ".agents", "__pycache__", ".update_staging", ".update_backup"}
for cur, dirs, files in os.walk(ROOT):
    dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
    for fn in files:
        ext = os.path.splitext(fn)[1].lower()
        if ext in TEXT_EXTS or fn in EXACT_NAMES:
            p = os.path.join(cur, fn)
            raw = open(p, "rb").read()
            if b"\r\n" in raw:
                with open(p, "wb") as f:
                    f.write(raw.replace(b"\r\n", b"\n"))
'@ | C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -
```

- [ ] **Step 2: Write the failing tests in `tests/test_updater_integrity.py`**

```python
import hashlib
import json
import os
import sys
import tempfile
import unittest
import zlib
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.updater.state import (
    PROTECTED_PREFIXES,
    is_in_cooldown,
    is_protected_path,
    load_update_state,
    save_update_state,
    set_failed_cooldown,
)
from core.updater.integrity import (
    compute_git_blob_sha1,
    compute_sha256,
    verify_manifest_integrity,
    verify_runtime_health,
)


def _make_3proxy_pkg(exe_bytes: bytes) -> bytes:
    key = b"AutoKoreaVPN_Protected_3proxy_Pack"
    xored = bytes(b ^ key[i % len(key)] for i, b in enumerate(exe_bytes))
    return zlib.compress(xored)


class TestUpdaterIntegrity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base_dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _write_file(self, rel_path: str, data: bytes) -> dict:
        full = os.path.join(self.base_dir, *rel_path.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(data)
        return {
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }

    def test_protected_paths_and_cooldown_state(self):
        self.assertIn("config.json", PROTECTED_PREFIXES)
        self.assertTrue(is_protected_path("config.json"))
        self.assertTrue(is_protected_path("runtime\\Lib\\site-packages\\x.py"))
        self.assertTrue(is_protected_path("bin_ovpn/active_connection.ovpn"))
        self.assertTrue(is_protected_path(".git/HEAD"))
        self.assertFalse(is_protected_path("core/updater/integrity.py"))

        state = load_update_state(self.base_dir)
        self.assertIsNone(state["installed_commit"])
        set_failed_cooldown(state, "abc123", "disk full", ttl_seconds=600, now=1000.0)
        save_update_state(self.base_dir, state)

        reloaded = load_update_state(self.base_dir)
        self.assertTrue(is_in_cooldown(reloaded, "abc123", now=1200.0))
        self.assertFalse(is_in_cooldown(reloaded, "abc123", now=1700.0))
        self.assertFalse(is_in_cooldown(reloaded, "other_sha", now=1200.0))

    def test_hashes_and_integrity_pass_and_detect_missing_and_corrupt(self):
        meta_app = self._write_file("main_app.py", b"print('ok')\n")
        meta_core = self._write_file("core/common.py", b"X = 1\n")
        manifest = {
            "schema_version": 1,
            "repo": "htphong0909/TR_VPN",
            "branch": "main",
            "files": {
                "main_app.py": meta_app,
                "core/common.py": meta_core,
            },
        }

        main_path = os.path.join(self.base_dir, "main_app.py")
        expected_blob = hashlib.sha1(b"blob 12\0print('ok')\n").hexdigest()
        self.assertEqual(compute_sha256(main_path), meta_app["sha256"])
        self.assertEqual(compute_git_blob_sha1(main_path), expected_blob)

        ok_report = verify_manifest_integrity(self.base_dir, manifest)
        self.assertTrue(ok_report.ok)
        self.assertEqual(ok_report.missing_files, [])
        self.assertEqual(ok_report.corrupted_files, [])

        # Delete one file, corrupt another
        os.remove(main_path)
        with open(os.path.join(self.base_dir, "core", "common.py"), "wb") as f:
            f.write(b"X = 2\n")

        bad_report = verify_manifest_integrity(self.base_dir, manifest)
        self.assertFalse(bad_report.ok)
        self.assertEqual(bad_report.missing_files, ["main_app.py"])
        self.assertEqual(bad_report.corrupted_files, ["core/common.py"])

    def test_recovers_missing_or_corrupt_3proxy_exe_from_valid_pkg(self):
        real_exe = b"MZ-dummy-3proxy-executable-payload"
        pkg_bytes = _make_3proxy_pkg(real_exe)
        meta_pkg = self._write_file("bin_ovpn/3proxy.pkg", pkg_bytes)
        meta_exe = self._write_file("bin_ovpn/3proxy.exe", real_exe)
        manifest = {
            "schema_version": 1,
            "repo": "htphong0909/TR_VPN",
            "branch": "main",
            "files": {
                "bin_ovpn/3proxy.pkg": meta_pkg,
                "bin_ovpn/3proxy.exe": meta_exe,
            },
        }

        exe_path = os.path.join(self.base_dir, "bin_ovpn", "3proxy.exe")
        os.remove(exe_path)
        rep1 = verify_manifest_integrity(self.base_dir, manifest, repair_3proxy=True)
        self.assertTrue(rep1.ok)
        self.assertIn("bin_ovpn/3proxy.exe", rep1.recovered_files)
        self.assertEqual(open(exe_path, "rb").read(), real_exe)

        # Corrupt 3proxy.pkg as well -> cannot self-recover locally
        with open(os.path.join(self.base_dir, "bin_ovpn", "3proxy.pkg"), "wb") as f:
            f.write(b"tampered")
        os.remove(exe_path)
        rep2 = verify_manifest_integrity(self.base_dir, manifest, repair_3proxy=True)
        self.assertFalse(rep2.ok)
        self.assertIn("bin_ovpn/3proxy.pkg", rep2.corrupted_files)
        self.assertIn("bin_ovpn/3proxy.exe", rep2.missing_files)

    def test_verify_runtime_health_checks_files_and_triggers_pip_repair_on_requirements_change(self):
        for rel in ("runtime/python.exe", "runtime/pythonw.exe", "runtime/python312.dll", "runtime/python312._pth"):
            self._write_file(rel, b"dummy")
        req_meta = self._write_file("requirements.txt", b"fastapi>=0.115.0\n")

        state = {"requirements_sha256": "old_hash"}
        runner = MagicMock(return_value=MagicMock(returncode=0, stderr=""))
        rep = verify_runtime_health(
            self.base_dir,
            state,
            repair_pip=True,
            runner=runner,
            finder=lambda name: object(),
        )
        self.assertTrue(rep.ok)
        self.assertTrue(rep.pip_repaired)
        self.assertEqual(state["requirements_sha256"], req_meta["sha256"])
        runner.assert_called_once()

        # Missing core runtime binary fails cleanly without running pip
        os.remove(os.path.join(self.base_dir, "runtime", "pythonw.exe"))
        rep_bad = verify_runtime_health(self.base_dir, state, repair_pip=True, runner=MagicMock(), finder=lambda _: object())
        self.assertFalse(rep_bad.ok)
        self.assertIn("runtime/pythonw.exe", rep_bad.missing_runtime_files)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 3: Run test to verify it fails**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_updater_integrity -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'core.updater'`

- [ ] **Step 4: Implement `core/updater/__init__.py`, `core/updater/state.py`, and `core/updater/integrity.py`**

Create `C:\WORKSPACE\AUTO_VPN\core\updater\__init__.py`:

```python
"""GitHub auto-update and startup file integrity modules."""
```

Create `C:\WORKSPACE\AUTO_VPN\core\updater\state.py`:

```python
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
```

Create `C:\WORKSPACE\AUTO_VPN\core\updater\integrity.py`:

```python
import hashlib
import importlib.util
import os
import subprocess
import zlib
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from core.common import CREATE_NO_WINDOW
from core.updater.state import normalize_rel_path

_CHUNK_SIZE = 65536
_3PROXY_PROTECTION_KEY = b"AutoKoreaVPN_Protected_3proxy_Pack"

CRITICAL_RUNTIME_FILES = (
    "runtime/python.exe",
    "runtime/pythonw.exe",
    "runtime/python312.dll",
    "runtime/python312._pth",
)

REQUIRED_IMPORT_MODULES = (
    "fastapi",
    "uvicorn",
    "webview",
    "requests",
    "clr",
    "win32api",
    "socks",
    "httpx",
)


@dataclass
class IntegrityReport:
    ok: bool
    manifest_missing: bool = False
    missing_files: list[str] = field(default_factory=list)
    corrupted_files: list[str] = field(default_factory=list)
    recovered_files: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class RuntimeHealthReport:
    ok: bool
    missing_runtime_files: list[str] = field(default_factory=list)
    missing_packages: list[str] = field(default_factory=list)
    pip_repaired: bool = False
    error: Optional[str] = None


def compute_sha256(file_path: str) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(_CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def compute_git_blob_sha1(file_path: str) -> str:
    size = os.path.getsize(file_path)
    h = hashlib.sha1()
    h.update(f"blob {size}\0".encode("ascii"))
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(_CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def recover_3proxy_from_pkg(base_dir: str, pkg_expected_sha256: Optional[str] = None) -> bool:
    pkg_path = os.path.join(base_dir, "bin_ovpn", "3proxy.pkg")
    exe_path = os.path.join(base_dir, "bin_ovpn", "3proxy.exe")
    if not os.path.isfile(pkg_path):
        return False
    if pkg_expected_sha256 and compute_sha256(pkg_path) != pkg_expected_sha256:
        return False
    try:
        with open(pkg_path, "rb") as f:
            compressed = f.read()
        xored = zlib.decompress(compressed)
        exe_data = bytes(b ^ _3PROXY_PROTECTION_KEY[i % len(_3PROXY_PROTECTION_KEY)] for i, b in enumerate(xored))
        os.makedirs(os.path.dirname(exe_path), exist_ok=True)
        tmp_path = exe_path + ".tmp"
        with open(tmp_path, "wb") as f:
            f.write(exe_data)
        os.replace(tmp_path, exe_path)
        return True
    except Exception:
        return False


def _file_matches_meta(file_path: str, meta: dict[str, Any]) -> bool:
    try:
        expected_size = int(meta["size"])
        expected_sha = str(meta["sha256"]).lower()
    except (KeyError, TypeError, ValueError):
        return False
    if os.path.getsize(file_path) != expected_size:
        return False
    return compute_sha256(file_path) == expected_sha


def verify_manifest_integrity(
    base_dir: str,
    manifest: Optional[dict[str, Any]],
    repair_3proxy: bool = True,
) -> IntegrityReport:
    if not manifest or not isinstance(manifest.get("files"), dict) or not manifest["files"]:
        return IntegrityReport(
            ok=False,
            manifest_missing=True,
            missing_files=["update_manifest.json"],
            errors=["Thiếu hoặc hỏng tệp update_manifest.json."],
        )

    files_map = manifest["files"]
    missing: list[str] = []
    corrupted: list[str] = []
    recovered: list[str] = []

    proxy_rel = "bin_ovpn/3proxy.exe"
    pkg_rel = "bin_ovpn/3proxy.pkg"

    for raw_rel, meta in sorted(files_map.items()):
        rel = normalize_rel_path(raw_rel)
        full = os.path.join(base_dir, *rel.split("/"))
        if not os.path.isfile(full):
            missing.append(rel)
            continue
        if not _file_matches_meta(full, meta):
            corrupted.append(rel)

    if repair_3proxy and (proxy_rel in missing or proxy_rel in corrupted) and proxy_rel in files_map:
        pkg_meta = files_map.get(pkg_rel)
        pkg_sha = pkg_meta.get("sha256") if isinstance(pkg_meta, dict) else None
        if pkg_rel not in missing and pkg_rel not in corrupted:
            if recover_3proxy_from_pkg(base_dir, pkg_expected_sha256=pkg_sha):
                proxy_full = os.path.join(base_dir, *proxy_rel.split("/"))
                if os.path.isfile(proxy_full) and _file_matches_meta(proxy_full, files_map[proxy_rel]):
                    if proxy_rel in missing:
                        missing.remove(proxy_rel)
                    if proxy_rel in corrupted:
                        corrupted.remove(proxy_rel)
                    recovered.append(proxy_rel)

    ok = not missing and not corrupted
    return IntegrityReport(
        ok=ok,
        manifest_missing=False,
        missing_files=missing,
        corrupted_files=corrupted,
        recovered_files=recovered,
    )


def verify_runtime_health(
    base_dir: str,
    state: dict[str, Any],
    repair_pip: bool = True,
    runner: Callable[..., Any] = subprocess.run,
    finder: Callable[[str], Any] = importlib.util.find_spec,
) -> RuntimeHealthReport:
    missing_rt: list[str] = []
    for rel in CRITICAL_RUNTIME_FILES:
        full = os.path.join(base_dir, *rel.split("/"))
        if not os.path.isfile(full) or os.path.getsize(full) <= 0:
            missing_rt.append(rel)

    if missing_rt:
        return RuntimeHealthReport(
            ok=False,
            missing_runtime_files=missing_rt,
            error="Thiếu tệp cốt lõi của runtime Python portable.",
        )

    missing_pkgs: list[str] = []
    for mod in REQUIRED_IMPORT_MODULES:
        try:
            if finder(mod) is None:
                missing_pkgs.append(mod)
        except Exception:
            missing_pkgs.append(mod)

    req_path = os.path.join(base_dir, "requirements.txt")
    req_sha = compute_sha256(req_path) if os.path.isfile(req_path) else None
    req_changed = bool(req_sha and state.get("requirements_sha256") != req_sha)

    if (missing_pkgs or req_changed) and repair_pip and os.path.isfile(req_path):
        py_exe = os.path.join(base_dir, "runtime", "python.exe")
        try:
            proc = runner(
                [py_exe, "-m", "pip", "install", "-r", req_path, "--no-warn-script-location"],
                capture_output=True,
                text=True,
                cwd=base_dir,
                creationflags=CREATE_NO_WINDOW,
                timeout=120,
            )
            if getattr(proc, "returncode", 1) == 0:
                missing_after = [m for m in REQUIRED_IMPORT_MODULES if finder(m) is None]
                if not missing_after:
                    if req_sha:
                        state["requirements_sha256"] = req_sha
                    return RuntimeHealthReport(ok=True, pip_repaired=True)
                return RuntimeHealthReport(
                    ok=False,
                    missing_packages=missing_after,
                    pip_repaired=True,
                    error=f"Thiếu thư viện Python sau khi cài đặt: {', '.join(missing_after)}",
                )
            stderr_msg = (getattr(proc, "stderr", "") or "").strip()
            return RuntimeHealthReport(
                ok=False,
                missing_packages=missing_pkgs,
                error=f"Cài đặt thư viện thất bại: {stderr_msg or 'pip error'}",
            )
        except Exception as e:
            return RuntimeHealthReport(
                ok=False,
                missing_packages=missing_pkgs,
                error=f"Lỗi đồng bộ requirements.txt: {e}",
            )

    if missing_pkgs:
        return RuntimeHealthReport(
            ok=False,
            missing_packages=missing_pkgs,
            error=f"Thiếu thư viện Python: {', '.join(missing_pkgs)}",
        )

    return RuntimeHealthReport(ok=True)
```

- [ ] **Step 5: Run test to verify it passes**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_updater_integrity -v`
Expected: `Ran 4 tests ... OK`

- [ ] **Step 6: Commit Task 1 cleanly**

```powershell
git add .gitignore .gitattributes LICENSE core/updater/__init__.py core/updater/state.py core/updater/integrity.py tests/test_updater_integrity.py
git commit -m "feat(updater): initialize TR_VPN repo hygiene and offline integrity verifier"
```

---

### Task 2: Manifest Builder CLI (`tools/build_manifest.py`)

**Files:**
- Create: `C:\WORKSPACE\AUTO_VPN\tools\__init__.py`
- Create: `C:\WORKSPACE\AUTO_VPN\tools\build_manifest.py`
- Test: `C:\WORKSPACE\AUTO_VPN\tests\test_build_manifest.py`

**Interfaces:**
- Consumes: `core/updater/state.py` (`DEFAULT_REPO`, `DEFAULT_BRANCH`, `DEFAULT_VERSION`, `MANIFEST_FILENAME`, `is_repo_ignored_path`, `normalize_rel_path`), `core/updater/integrity.py` (`compute_sha256`).
- Produces:
  - `iter_manifest_files(base_dir: str) -> list[str]` (sorted POSIX relative paths)
  - `build_manifest(base_dir: str, repo: str = DEFAULT_REPO, branch: str = DEFAULT_BRANCH, version: str = DEFAULT_VERSION) -> dict`
  - `write_manifest(base_dir: str, output_path: str | None = None, repo: str = DEFAULT_REPO, branch: str = DEFAULT_BRANCH, version: str = DEFAULT_VERSION) -> dict`

- [ ] **Step 1: Write the failing test in `tests/test_build_manifest.py`**

```python
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.updater.integrity import verify_manifest_integrity
from tools.build_manifest import build_manifest, write_manifest


class TestBuildManifest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base_dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _touch(self, rel_path: str, data: bytes):
        full = os.path.join(self.base_dir, *rel_path.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(data)

    def test_build_and_write_manifest_excludes_protected_paths_and_verifies_cleanly(self):
        self._touch("main_app.py", b"print('hi')\n")
        self._touch("requirements.txt", b"fastapi>=0.115.0\n")
        self._touch("core/common.py", b"A = 1\n")
        # Protected / ignored files that MUST NOT enter manifest
        self._touch("config.json", b'{"last_connected": "kr1"}\n')
        self._touch("update_state.json", b"{}\n")
        self._touch("runtime/python.exe", b"MZ")
        self._touch("bin_ovpn/active_connection.ovpn", b"client\n")
        self._touch(".agents/secret.txt", b"ignored\n")
        self._touch("update_manifest.json", b'{"old": true}\n')

        manifest = write_manifest(self.base_dir, repo="htphong0909/TR_VPN", branch="main", version="3.1.0")
        files = manifest["files"]

        self.assertEqual(manifest["repo"], "htphong0909/TR_VPN")
        self.assertEqual(manifest["branch"], "main")
        self.assertEqual(sorted(files.keys()), ["core/common.py", "main_app.py", "requirements.txt"])
        self.assertEqual(manifest["requirements_sha256"], files["requirements.txt"]["sha256"])

        manifest_path = os.path.join(self.base_dir, "update_manifest.json")
        loaded = json.load(open(manifest_path, "r", encoding="utf-8"))
        self.assertEqual(loaded, manifest)

        report = verify_manifest_integrity(self.base_dir, loaded, repair_3proxy=False)
        self.assertTrue(report.ok)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_build_manifest -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'tools'`

- [ ] **Step 3: Implement `tools/__init__.py` and `tools/build_manifest.py`**

Create `C:\WORKSPACE\AUTO_VPN\tools\__init__.py`:

```python
"""Repository tooling utilities."""
```

Create `C:\WORKSPACE\AUTO_VPN\tools\build_manifest.py`:

```python
import argparse
import json
import os
import sys
from typing import Any, Optional

if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.updater.integrity import compute_sha256
from core.updater.state import (
    DEFAULT_BRANCH,
    DEFAULT_REPO,
    DEFAULT_VERSION,
    MANIFEST_FILENAME,
    is_repo_ignored_path,
    normalize_rel_path,
)

_PRUNE_DIRS = {".git", "runtime", "__pycache__", ".update_staging", ".update_backup", ".agents", ".superpowers"}


def iter_manifest_files(base_dir: str) -> list[str]:
    result: list[str] = []
    for root, dirs, files in os.walk(base_dir):
        dirs[:] = sorted(d for d in dirs if d not in _PRUNE_DIRS)
        for fn in sorted(files):
            full = os.path.join(root, fn)
            rel = normalize_rel_path(os.path.relpath(full, base_dir))
            if rel == MANIFEST_FILENAME or is_repo_ignored_path(rel):
                continue
            result.append(rel)
    return sorted(result)


def build_manifest(
    base_dir: str,
    repo: str = DEFAULT_REPO,
    branch: str = DEFAULT_BRANCH,
    version: str = DEFAULT_VERSION,
) -> dict[str, Any]:
    files_map: dict[str, dict[str, Any]] = {}
    for rel in iter_manifest_files(base_dir):
        full = os.path.join(base_dir, *rel.split("/"))
        files_map[rel] = {
            "size": os.path.getsize(full),
            "sha256": compute_sha256(full),
        }

    req_meta = files_map.get("requirements.txt")
    return {
        "schema_version": 1,
        "repo": repo,
        "branch": branch,
        "version": version,
        "requirements_sha256": req_meta["sha256"] if req_meta else None,
        "files": files_map,
    }


def write_manifest(
    base_dir: str,
    output_path: Optional[str] = None,
    repo: str = DEFAULT_REPO,
    branch: str = DEFAULT_BRANCH,
    version: str = DEFAULT_VERSION,
) -> dict[str, Any]:
    manifest = build_manifest(base_dir, repo=repo, branch=branch, version=version)
    target = output_path or os.path.join(base_dir, MANIFEST_FILENAME)
    tmp_path = target + ".tmp"
    text = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
    with open(tmp_path, "wb") as f:
        f.write(text.encode("utf-8"))
    os.replace(tmp_path, target)
    return manifest


def main():
    parser = argparse.ArgumentParser(description="Build update_manifest.json for TR_VPN")
    parser.add_argument("--base-dir", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--branch", default=DEFAULT_BRANCH)
    parser.add_argument("--version", default=DEFAULT_VERSION)
    args = parser.parse_args()

    manifest = write_manifest(args.base_dir, repo=args.repo, branch=args.branch, version=args.version)
    print(f"Wrote {MANIFEST_FILENAME}: {len(manifest['files'])} files for {manifest['repo']}@{manifest['branch']}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_build_manifest -v`
Expected: `Ran 1 test ... OK`

- [ ] **Step 5: Commit Task 2 cleanly**

```powershell
git add tools/__init__.py tools/build_manifest.py tests/test_build_manifest.py
git commit -m "feat(updater): add update_manifest.json builder tool"
```

---

### Task 3: GitHub Tree Sync (`ETag`) & 4-Layer ZIP Staging Verifier

**Files:**
- Create: `C:\WORKSPACE\AUTO_VPN\core\updater\github_client.py`
- Test: `C:\WORKSPACE\AUTO_VPN\tests\test_updater_github_client.py`

**Interfaces:**
- Consumes: `core/updater/state.py` (`is_in_cooldown`, `is_protected_path`, `is_repo_ignored_path`, `normalize_rel_path`), `core/updater/integrity.py` (`IntegrityReport`, `compute_git_blob_sha1`, `compute_sha256`, `verify_manifest_integrity`).
- Produces:
  - `GitHubUnavailableError` (exception)
  - `StagingVerificationError` (exception)
  - `GitTreeResult` dataclass (`status`, `commit_sha`, `etag`, `blobs`) where `status` is `"not_modified" | "ok"` and `blobs` maps `rel_path -> {"sha": git_blob_sha1, "size": int}`
  - `StagedUpdate` dataclass (`commit_sha`, `etag`, `staging_dir`, `extracted_dir`, `copy_files`, `new_manifest`) where `copy_files` is `list[dict[str, Any]]` (`[{"path": str, "size": int, "sha256": str}]`)
  - `fetch_remote_tree(repo: str, branch: str = "main", etag: str | None = None, timeout: float = 6.0, opener=None) -> GitTreeResult`
  - `evaluate_sync_needed(base_dir: str, manifest: dict | None, state: dict, integrity_report: IntegrityReport, remote_tree: GitTreeResult, now: float | None = None) -> tuple[bool, str]`
  - `download_and_verify_zip_to_staging(repo: str, commit_sha: str, remote_tree: GitTreeResult, staging_root: str, opener=None, timeout: float = 15.0, max_retries: int = 3) -> StagedUpdate`

- [ ] **Step 1: Write the failing tests in `tests/test_updater_github_client.py`**

```python
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.updater.github_client import (
    GitHubUnavailableError,
    GitTreeResult,
    StagingVerificationError,
    download_and_verify_zip_to_staging,
    evaluate_sync_needed,
    fetch_remote_tree,
)
from core.updater.integrity import IntegrityReport


def _git_blob_sha1(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode("ascii") + data).hexdigest()


def _make_github_zip(prefix: str, file_map: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, data in file_map.items():
            zf.writestr(f"{prefix}/{rel}" if prefix else rel, data)
    return buf.getvalue()


class _FakeResp:
    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None):
        self._bio = io.BytesIO(body)
        self.status = status
        self.headers = headers or {}

    def read(self, n: int = -1) -> bytes:
        return self._bio.read(n)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestUpdaterGitHubClient(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base_dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_fetch_remote_tree_handles_304_not_modified_and_200_ok(self):
        def opener_304(req, timeout=0):
            self.assertEqual(req.get_header("If-none-match"), '"etag-1"')
            raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", {}, None)

        res304 = fetch_remote_tree("htphong0909/TR_VPN", etag='"etag-1"', opener=opener_304)
        self.assertEqual(res304.status, "not_modified")

        payload = json.dumps({
            "sha": "commit123",
            "truncated": False,
            "tree": [
                {"path": "main_app.py", "type": "blob", "sha": "abc", "size": 10},
                {"path": "config.json", "type": "blob", "sha": "def", "size": 5},
                {"path": "core", "type": "tree", "sha": "999"},
            ],
        }).encode("utf-8")
        res200 = fetch_remote_tree(
            "htphong0909/TR_VPN",
            opener=lambda req, timeout=0: _FakeResp(payload, headers={"ETag": '"etag-2"'}),
        )
        self.assertEqual(res200.status, "ok")
        self.assertEqual(res200.commit_sha, "commit123")
        self.assertEqual(res200.etag, '"etag-2"')
        self.assertIn("main_app.py", res200.blobs)
        self.assertNotIn("config.json", res200.blobs)

        def opener_fail(req, timeout=0):
            raise urllib.error.URLError("offline")

        with self.assertRaises(GitHubUnavailableError):
            fetch_remote_tree("htphong0909/TR_VPN", opener=opener_fail)

    def test_evaluate_sync_needed_respects_local_corruption_cooldown_and_blob_diff(self):
        data = b"print('v1')\n"
        with open(os.path.join(self.base_dir, "main_app.py"), "wb") as f:
            f.write(data)
        blob = _git_blob_sha1(data)
        tree = GitTreeResult(status="ok", commit_sha="sha_v1", etag='"e1"', blobs={"main_app.py": {"sha": blob, "size": len(data)}})
        state = {"installed_commit": "sha_v1", "failed_commit_cooldown": {"commit": None, "until": 0.0}}
        manifest = {"files": {"main_app.py": {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}}}

        self.assertEqual(evaluate_sync_needed(self.base_dir, manifest, state, IntegrityReport(ok=True), tree)[0], False)

        # New commit on remote triggers update unless cooled down (when local is healthy)
        tree_v2 = GitTreeResult(status="ok", commit_sha="sha_v2", etag='"e2"', blobs=tree.blobs)
        self.assertTrue(evaluate_sync_needed(self.base_dir, manifest, state, IntegrityReport(ok=True), tree_v2)[0])
        cooled_state = {"installed_commit": "sha_v1", "failed_commit_cooldown": {"commit": "sha_v2", "until": 9999999999.0}}
        self.assertFalse(evaluate_sync_needed(self.base_dir, manifest, cooled_state, IntegrityReport(ok=True), tree_v2, now=1000.0)[0])
        # Local integrity broken overrides cooldown for self-repair
        self.assertTrue(evaluate_sync_needed(self.base_dir, manifest, cooled_state, IntegrityReport(ok=False, missing_files=["main_app.py"]), tree_v2, now=1000.0)[0])

    def test_download_and_verify_zip_accepts_valid_and_rejects_corruption_or_zip_slip(self):
        app_bytes = b"print('v2')\n"
        manifest_obj = {
            "schema_version": 1,
            "repo": "htphong0909/TR_VPN",
            "branch": "main",
            "files": {"main_app.py": {"size": len(app_bytes), "sha256": hashlib.sha256(app_bytes).hexdigest()}},
        }
        manifest_bytes = json.dumps(manifest_obj).encode("utf-8")
        files = {
            "main_app.py": app_bytes,
            "update_manifest.json": manifest_bytes,
        }
        zip_bytes = _make_github_zip("TR_VPN-sha_v2", files)
        tree = GitTreeResult(
            status="ok",
            commit_sha="sha_v2",
            etag='"e2"',
            blobs={rel: {"sha": _git_blob_sha1(val), "size": len(val)} for rel, val in files.items()},
        )

        # Flaky attempt #1 fails truncated, attempt #2 succeeds cleanly
        attempts = {"n": 0}
        def flaky_opener(req, timeout=0):
            attempts["n"] += 1
            if attempts["n"] == 1:
                return _FakeResp(zip_bytes[:20], headers={"Content-Length": str(len(zip_bytes))})
            return _FakeResp(zip_bytes, headers={"Content-Length": str(len(zip_bytes))})

        staging_root = os.path.join(self.base_dir, ".update_staging")
        staged = download_and_verify_zip_to_staging("htphong0909/TR_VPN", "sha_v2", tree, staging_root, opener=flaky_opener)
        self.assertEqual(staged.commit_sha, "sha_v2")
        self.assertEqual(len(staged.copy_files), 2)
        self.assertTrue(os.path.isfile(os.path.join(staged.extracted_dir, "main_app.py")))

        # Corrupt git blob hash inside ZIP fails verification and removes staging dir
        bad_zip = _make_github_zip("TR_VPN-sha_bad", {
            "main_app.py": b"print('EVIL')!\n",
            "update_manifest.json": manifest_bytes,
        })
        bad_tree = GitTreeResult(status="ok", commit_sha="sha_bad", etag='"e3"', blobs=tree.blobs)
        with self.assertRaises(StagingVerificationError):
            download_and_verify_zip_to_staging(
                "htphong0909/TR_VPN", "sha_bad", bad_tree, staging_root,
                opener=lambda req, timeout=0: _FakeResp(bad_zip), max_retries=1,
            )
        self.assertFalse(os.path.exists(os.path.join(staging_root, "sha_bad")))

        # Zip-slip path traversal rejected
        slip_zip = _make_github_zip("TR_VPN-sha_slip", {"../evil.txt": b"boom"})
        with self.assertRaises(StagingVerificationError):
            download_and_verify_zip_to_staging(
                "htphong0909/TR_VPN", "sha_slip", bad_tree, staging_root,
                opener=lambda req, timeout=0: _FakeResp(slip_zip), max_retries=1,
            )


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_updater_github_client -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'core.updater.github_client'`

- [ ] **Step 3: Implement `core/updater/github_client.py`**

```python
import json
import os
import shutil
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from typing import Any, Callable, Optional

from core.updater.integrity import IntegrityReport, compute_git_blob_sha1, compute_sha256, verify_manifest_integrity
from core.updater.state import is_in_cooldown, is_protected_path, is_repo_ignored_path, normalize_rel_path

_USER_AGENT = "AutoKoreaVPN-Updater/3.1"


class GitHubUnavailableError(RuntimeError):
    pass


class StagingVerificationError(RuntimeError):
    pass


@dataclass
class GitTreeResult:
    status: str  # "not_modified" | "ok"
    commit_sha: Optional[str] = None
    etag: Optional[str] = None
    blobs: dict[str, dict[str, Any]] | None = None


@dataclass
class StagedUpdate:
    commit_sha: str
    etag: Optional[str]
    staging_dir: str
    extracted_dir: str
    copy_files: list[dict[str, Any]]
    new_manifest: Optional[dict[str, Any]]


def fetch_remote_tree(
    repo: str,
    branch: str = "main",
    etag: Optional[str] = None,
    timeout: float = 6.0,
    opener: Optional[Callable[..., Any]] = None,
) -> GitTreeResult:
    open_fn = opener or urllib.request.urlopen
    url = f"https://api.github.com/repos/{repo}/git/trees/{branch}?recursive=1"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": _USER_AGENT,
    }
    if etag:
        headers["If-None-Match"] = etag

    req = urllib.request.Request(url, headers=headers)
    try:
        with open_fn(req, timeout=timeout) as resp:
            raw = resp.read()
            new_etag = None
            if hasattr(resp, "headers") and resp.headers is not None:
                new_etag = resp.headers.get("ETag") or resp.headers.get("etag")
            data = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return GitTreeResult(status="not_modified", etag=etag)
        raise GitHubUnavailableError(f"GitHub API HTTP {e.code}: {e.reason}") from e
    except Exception as e:
        raise GitHubUnavailableError(f"Không kết nối được GitHub API: {e}") from e

    if not isinstance(data, dict) or not data.get("sha") or not isinstance(data.get("tree"), list):
        raise GitHubUnavailableError("Phản hồi GitHub Git Tree không hợp lệ.")
    if data.get("truncated"):
        raise GitHubUnavailableError("GitHub Git Tree bị cắt cụt (truncated).")

    blobs: dict[str, dict[str, Any]] = {}
    for entry in data["tree"]:
        if entry.get("type") != "blob":
            continue
        rel = normalize_rel_path(entry.get("path", ""))
        if not rel or is_repo_ignored_path(rel):
            continue
        blobs[rel] = {
            "sha": str(entry.get("sha", "")).lower(),
            "size": int(entry.get("size", -1)),
        }

    return GitTreeResult(
        status="ok",
        commit_sha=str(data["sha"]),
        etag=new_etag,
        blobs=blobs,
    )


def evaluate_sync_needed(
    base_dir: str,
    manifest: Optional[dict[str, Any]],
    state: dict[str, Any],
    integrity_report: IntegrityReport,
    remote_tree: GitTreeResult,
    now: Optional[float] = None,
) -> tuple[bool, str]:
    if not integrity_report.ok:
        return True, "local_repair"

    if remote_tree.status == "not_modified":
        return False, "up_to_date"

    remote_sha = remote_tree.commit_sha or ""
    if is_in_cooldown(state, remote_sha, now=now):
        return False, "cooldown"

    if remote_sha and state.get("installed_commit") != remote_sha:
        return True, "new_commit"

    blobs = remote_tree.blobs or {}
    tracked_keys = set((manifest or {}).get("files", {}).keys()) | set(blobs.keys())
    for raw_rel in sorted(tracked_keys):
        rel = normalize_rel_path(raw_rel)
        if is_protected_path(rel):
            continue
        full = os.path.join(base_dir, *rel.split("/"))
        expected = blobs.get(rel)
        if not expected:
            continue
        if not os.path.isfile(full):
            return True, f"missing_blob:{rel}"
        if os.path.getsize(full) != expected["size"] or compute_git_blob_sha1(full) != expected["sha"]:
            return True, f"blob_mismatch:{rel}"

    return False, "up_to_date"


def _download_zip_with_retry(
    url: str,
    part_path: str,
    zip_path: str,
    opener: Callable[..., Any],
    timeout: float,
    max_retries: int,
) -> None:
    last_err: Optional[Exception] = None
    for attempt in range(max(1, max_retries)):
        if os.path.exists(part_path):
            os.remove(part_path)
        req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
        try:
            with opener(req, timeout=timeout) as resp:
                hdr_len = None
                if hasattr(resp, "headers") and resp.headers is not None:
                    raw_len = resp.headers.get("Content-Length") or resp.headers.get("content-length")
                    if raw_len and str(raw_len).isdigit():
                        hdr_len = int(raw_len)
                written = 0
                with open(part_path, "wb") as f:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        f.write(chunk)
                        written += len(chunk)
                if hdr_len is not None and written != hdr_len:
                    raise StagingVerificationError(f"Tải ZIP thiếu dung lượng ({written}/{hdr_len} bytes).")
            os.replace(part_path, zip_path)
            return
        except Exception as e:
            last_err = e
            if attempt + 1 < max_retries:
                time.sleep(0.25 * (attempt + 1))
    raise StagingVerificationError(f"Tải gói ZIP thất bại sau {max_retries} lần thử: {last_err}")


def _safe_extract_github_zip(zip_path: str, extracted_dir: str) -> None:
    if not zipfile.is_zipfile(zip_path):
        raise StagingVerificationError("Tệp tải về không phải gói ZIP hợp lệ.")
    with zipfile.ZipFile(zip_path, "r") as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            raise StagingVerificationError(f"Gói ZIP bị hỏng CRC tại: {bad_member}")

        infos = [info for info in zf.infolist() if not info.is_dir()]
        if not infos:
            raise StagingVerificationError("Gói ZIP trống.")

        first_segments = {info.filename.replace("\\", "/").split("/", 1)[0] for info in infos}
        strip_prefix = len(first_segments) == 1 and all("/" in info.filename.replace("\\", "/") for info in infos)

        real_root = os.path.realpath(extracted_dir)
        os.makedirs(real_root, exist_ok=True)
        for info in infos:
            raw_name = info.filename.replace("\\", "/")
            if raw_name.startswith("/") or ":" in raw_name.split("/")[0]:
                raise StagingVerificationError(f"Đường dẫn ZIP không hợp lệ: {info.filename}")
            parts = raw_name.split("/")
            if ".." in parts:
                raise StagingVerificationError(f"Phát hiện Zip-Slip traversal: {info.filename}")
            rel = raw_name.split("/", 1)[1] if strip_prefix else raw_name
            rel = normalize_rel_path(rel)
            if not rel or is_protected_path(rel) or is_repo_ignored_path(rel):
                continue
            target = os.path.realpath(os.path.join(real_root, *rel.split("/")))
            if target != real_root and not target.startswith(real_root + os.sep):
                raise StagingVerificationError(f"Đường dẫn vượt khỏi thư mục staging: {info.filename}")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info, "r") as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, length=65536)


def download_and_verify_zip_to_staging(
    repo: str,
    commit_sha: str,
    remote_tree: GitTreeResult,
    staging_root: str,
    opener: Optional[Callable[..., Any]] = None,
    timeout: float = 15.0,
    max_retries: int = 3,
) -> StagedUpdate:
    open_fn = opener or urllib.request.urlopen
    staging_dir = os.path.join(staging_root, commit_sha)
    if os.path.exists(staging_dir):
        shutil.rmtree(staging_dir, ignore_errors=True)
    os.makedirs(staging_dir, exist_ok=True)

    part_path = os.path.join(staging_dir, "repo.zip.part")
    zip_path = os.path.join(staging_dir, "repo.zip")
    extracted_dir = os.path.join(staging_dir, "extracted")
    url = f"https://codeload.github.com/{repo}/zip/{commit_sha}"

    try:
        # Lớp 1: Tải ZIP theo commit SHA
        _download_zip_with_retry(url, part_path, zip_path, open_fn, timeout=timeout, max_retries=max_retries)

        # Lớp 2: Kiểm tra CRC-32 + chống Zip-Slip + giải nén
        _safe_extract_github_zip(zip_path, extracted_dir)

        # Lớp 3: Đối chiếu 100% file giải nén với Git Tree API
        blobs = remote_tree.blobs or {}
        if not blobs:
            raise StagingVerificationError("Cây GitHub không có tệp hợp lệ.")

        copy_files: list[dict[str, Any]] = []
        for rel, meta in sorted(blobs.items()):
            if is_protected_path(rel):
                continue
            fpath = os.path.join(extracted_dir, *rel.split("/"))
            if not os.path.isfile(fpath):
                raise StagingVerificationError(f"Thiếu tệp sau giải nén: {rel}")
            actual_size = os.path.getsize(fpath)
            if actual_size != meta["size"]:
                raise StagingVerificationError(f"Lệch dung lượng {rel}: {actual_size} != {meta['size']}")
            actual_blob = compute_git_blob_sha1(fpath)
            if actual_blob != meta["sha"]:
                raise StagingVerificationError(f"Lệch Git blob hash {rel}")
            copy_files.append({
                "path": rel,
                "size": actual_size,
                "sha256": compute_sha256(fpath),
            })

        # Lớp 4: Nếu có update_manifest.json trong gói mới thì kiểm tra tiếp SHA-256
        new_manifest_path = os.path.join(extracted_dir, "update_manifest.json")
        new_manifest: Optional[dict[str, Any]] = None
        if os.path.isfile(new_manifest_path):
            try:
                with open(new_manifest_path, "r", encoding="utf-8-sig") as f:
                    new_manifest = json.load(f)
            except Exception as e:
                raise StagingVerificationError(f"update_manifest.json trong gói mới bị lỗi: {e}") from e
            man_rep = verify_manifest_integrity(extracted_dir, new_manifest, repair_3proxy=False)
            if not man_rep.ok:
                raise StagingVerificationError(
                    f"Gói mới không khớp update_manifest.json: missing={man_rep.missing_files}, corrupt={man_rep.corrupted_files}"
                )

        return StagedUpdate(
            commit_sha=commit_sha,
            etag=remote_tree.etag,
            staging_dir=staging_dir,
            extracted_dir=extracted_dir,
            copy_files=copy_files,
            new_manifest=new_manifest,
        )
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise
```

- [ ] **Step 4: Run test to verify it passes**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_updater_github_client -v`
Expected: `Ran 3 tests ... OK`

- [ ] **Step 5: Commit Task 3 cleanly**

```powershell
git add core/updater/github_client.py tests/test_updater_github_client.py
git commit -m "feat(updater): add ETag GitHub Tree check and 4-layer ZIP staging verification"
```

---

### Task 4: Out-of-Process Atomic Swap & Auto-Rollback (`core/updater/apply.py`)

**Files:**
- Create: `C:\WORKSPACE\AUTO_VPN\core\updater\apply.py`
- Test: `C:\WORKSPACE\AUTO_VPN\tests\test_updater_apply.py`

**Interfaces:**
- Consumes: `core/common.py` (`CREATE_NO_WINDOW`), `core/updater/state.py` (`STATE_FILENAME`, `PROTECTED_PREFIXES`, `is_protected_path`, `normalize_rel_path`), `core/updater/github_client.py` (`StagedUpdate`).
- Produces:
  - `build_swap_plan(base_dir: str, staged: StagedUpdate, old_manifest: dict | None, relaunch_cmd: list[str] | None = None, parent_pid: int | None = None, backup_tag: str | None = None) -> dict`
  - `render_apply_script() -> str`
  - `launch_apply_helper(plan: dict, helper_dir: str | None = None, spawn=subprocess.Popen) -> tuple[str, str]` (writes `swap_plan.json` + `apply_update.ps1` and launches detached `powershell.exe`)

- [ ] **Step 1: Write the failing tests in `tests/test_updater_apply.py`**

```python
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.updater.apply import build_swap_plan, render_apply_script
from core.updater.github_client import StagedUpdate


class TestUpdaterApply(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.app_dir = os.path.join(self.root, "app")
        self.staging_dir = os.path.join(self.app_dir, ".update_staging", "commit_v2")
        self.extracted_dir = os.path.join(self.staging_dir, "extracted")
        os.makedirs(self.extracted_dir, exist_ok=True)
        os.makedirs(os.path.join(self.app_dir, "runtime"), exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, root: str, rel: str, data: bytes) -> dict:
        full = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(data)
        return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    def test_powershell_swap_preserves_protected_files_deletes_stale_and_updates_state(self):
        self._write(self.app_dir, "main_app.py", b"old_app\n")
        self._write(self.app_dir, "obsolete.py", b"remove_me\n")
        cfg_bytes = b'{"last_connected": "kr-saved", "blacklist": {}}\n'
        self._write(self.app_dir, "config.json", cfg_bytes)
        self._write(self.app_dir, "runtime/python.exe", b"KEEP_RUNTIME")

        new_app = self._write(self.extracted_dir, "main_app.py", b"new_app_v2\n")
        new_mod = self._write(self.extracted_dir, "core/new_mod.py", b"X = 2\n")
        staged = StagedUpdate(
            commit_sha="commit_v2",
            etag='"etag-2"',
            staging_dir=self.staging_dir,
            extracted_dir=self.extracted_dir,
            copy_files=[
                {"path": "main_app.py", **new_app},
                {"path": "core/new_mod.py", **new_mod},
            ],
            new_manifest=None,
        )
        old_manifest = {
            "files": {
                "main_app.py": {"size": 8, "sha256": "x"},
                "obsolete.py": {"size": 10, "sha256": "y"},
            }
        }
        plan = build_swap_plan(
            self.app_dir,
            staged,
            old_manifest,
            relaunch_cmd=None,
            parent_pid=0,
            backup_tag="20261129_210000",
        )
        self.assertEqual(plan["delete_files"], ["obsolete.py"])

        helper_dir = os.path.join(self.root, "helper")
        os.makedirs(helper_dir, exist_ok=True)
        plan_path = os.path.join(helper_dir, "swap_plan.json")
        ps1_path = os.path.join(helper_dir, "apply_update.ps1")
        with open(plan_path, "w", encoding="utf-8") as f:
            json.dump(plan, f, indent=2)
        with open(ps1_path, "w", encoding="utf-8") as f:
            f.write(render_apply_script())

        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps1_path, "-PlanPath", plan_path],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + "\n" + proc.stderr)
        self.assertEqual(open(os.path.join(self.app_dir, "main_app.py"), "rb").read(), b"new_app_v2\n")
        self.assertEqual(open(os.path.join(self.app_dir, "core", "new_mod.py"), "rb").read(), b"X = 2\n")
        self.assertFalse(os.path.exists(os.path.join(self.app_dir, "obsolete.py")))
        self.assertEqual(open(os.path.join(self.app_dir, "config.json"), "rb").read(), cfg_bytes)
        self.assertEqual(open(os.path.join(self.app_dir, "runtime", "python.exe"), "rb").read(), b"KEEP_RUNTIME")
        self.assertFalse(os.path.exists(self.staging_dir))

        state = json.load(open(os.path.join(self.app_dir, "update_state.json"), "r", encoding="utf-8-sig"))
        self.assertEqual(state["installed_commit"], "commit_v2")
        self.assertTrue(state["pending_post_update"])
        self.assertIsNone(state["last_error"])

    def test_powershell_swap_auto_rolls_back_and_sets_cooldown_on_post_copy_mismatch(self):
        self._write(self.app_dir, "main_app.py", b"original_safe_app\n")
        self._write(self.app_dir, "obsolete.py", b"still_needed_on_rollback\n")
        self._write(self.extracted_dir, "main_app.py", b"corrupt_replacement\n")
        self._write(self.extracted_dir, "brand_new.py", b"remove_on_rollback\n")

        staged = StagedUpdate(
            commit_sha="commit_bad",
            etag='"etag-bad"',
            staging_dir=self.staging_dir,
            extracted_dir=self.extracted_dir,
            copy_files=[
                {"path": "main_app.py", "size": 999, "sha256": "0" * 64},
                {"path": "brand_new.py", "size": 19, "sha256": hashlib.sha256(b"remove_on_rollback\n").hexdigest()},
            ],
            new_manifest=None,
        )
        old_manifest = {"files": {"main_app.py": {}, "obsolete.py": {}}}
        plan = build_swap_plan(
            self.app_dir,
            staged,
            old_manifest,
            relaunch_cmd=None,
            parent_pid=0,
            backup_tag="20261129_210001",
        )

        helper_dir = os.path.join(self.root, "helper_fail")
        os.makedirs(helper_dir, exist_ok=True)
        plan_path = os.path.join(helper_dir, "swap_plan.json")
        ps1_path = os.path.join(helper_dir, "apply_update.ps1")
        with open(plan_path, "w", encoding="utf-8") as f:
            json.dump(plan, f, indent=2)
        with open(ps1_path, "w", encoding="utf-8") as f:
            f.write(render_apply_script())

        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps1_path, "-PlanPath", plan_path],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(proc.returncode, 0)
        # Rolled back cleanly
        self.assertEqual(open(os.path.join(self.app_dir, "main_app.py"), "rb").read(), b"original_safe_app\n")
        self.assertEqual(open(os.path.join(self.app_dir, "obsolete.py"), "rb").read(), b"still_needed_on_rollback\n")
        self.assertFalse(os.path.exists(os.path.join(self.app_dir, "brand_new.py")))

        state = json.load(open(os.path.join(self.app_dir, "update_state.json"), "r", encoding="utf-8-sig"))
        self.assertEqual(state["failed_commit_cooldown"]["commit"], "commit_bad")
        self.assertGreater(state["failed_commit_cooldown"]["until"], 0)
        self.assertTrue(bool(state["last_error"]))


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_updater_apply -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'core.updater.apply'`

- [ ] **Step 3: Implement `core/updater/apply.py`**

```python
import json
import os
import subprocess
import tempfile
import time
from typing import Any, Callable, Optional

from core.common import CREATE_NO_WINDOW
from core.updater.github_client import StagedUpdate
from core.updater.state import STATE_FILENAME, is_protected_path, normalize_rel_path


def build_swap_plan(
    base_dir: str,
    staged: StagedUpdate,
    old_manifest: Optional[dict[str, Any]],
    relaunch_cmd: Optional[list[str]] = None,
    parent_pid: Optional[int] = None,
    backup_tag: Optional[str] = None,
) -> dict[str, Any]:
    copy_files = [item for item in staged.copy_files if not is_protected_path(item["path"])]
    new_paths = {normalize_rel_path(item["path"]) for item in copy_files}

    old_paths = {normalize_rel_path(p) for p in ((old_manifest or {}).get("files") or {}).keys()}
    delete_files = sorted(
        p for p in old_paths - new_paths
        if p and not is_protected_path(p)
    )

    tag = backup_tag or time.strftime("%Y%m%d_%H%M%S")
    backup_root = os.path.join(base_dir, ".update_backup")
    backup_dir = os.path.join(backup_root, tag)

    return {
        "parent_pid": int(os.getpid() if parent_pid is None else parent_pid),
        "app_dir": os.path.abspath(base_dir),
        "extracted_dir": os.path.abspath(staged.extracted_dir),
        "staging_dir": os.path.abspath(staged.staging_dir),
        "backup_root": os.path.abspath(backup_root),
        "backup_dir": os.path.abspath(backup_dir),
        "state_path": os.path.abspath(os.path.join(base_dir, STATE_FILENAME)),
        "commit_sha": staged.commit_sha,
        "etag": staged.etag,
        "copy_files": copy_files,
        "delete_files": delete_files,
        "relaunch_exe": relaunch_cmd[0] if relaunch_cmd else None,
        "relaunch_args": relaunch_cmd[1:] if relaunch_cmd and len(relaunch_cmd) > 1 else [],
        "cooldown_seconds": 3600,
    }


def render_apply_script() -> str:
    return r"""param(
    [Parameter(Mandatory=$true)][string]$PlanPath
)

$ErrorActionPreference = 'Stop'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Read-JsonFile([string]$p) {
    $raw = [System.IO.File]::ReadAllText($p, [System.Text.Encoding]::UTF8)
    return ($raw | ConvertFrom-Json)
}

function Write-JsonFile([string]$p, $obj) {
    $json = $obj | ConvertTo-Json -Depth 6
    [System.IO.File]::WriteAllText($p, $json, $utf8NoBom)
}

function Join-RelPath([string]$root, [string]$rel) {
    $parts = $rel.Split('/')
    $cur = $root
    foreach ($part in $parts) {
        $cur = Join-Path $cur $part
    }
    return $cur
}

$plan = Read-JsonFile $PlanPath

if ([int]$plan.parent_pid -gt 0) {
    $deadline = (Get-Date).AddSeconds(15)
    while ((Get-Date) -lt $deadline) {
        $proc = Get-Process -Id ([int]$plan.parent_pid) -ErrorAction SilentlyContinue
        if (-not $proc) { break }
        Start-Sleep -Milliseconds 100
    }
}

$appDir = [string]$plan.app_dir
$extractedDir = [string]$plan.extracted_dir
$backupDir = [string]$plan.backup_dir
$statePath = [string]$plan.state_path

$backedUp = New-Object System.Collections.Generic.List[string]
$createdNew = New-Object System.Collections.Generic.List[string]

try {
    New-Item -ItemType Directory -Path $backupDir -Force | Out-Null

    $backedUp = New-Object System.Collections.Generic.List[string]
    $createdNew = New-Object System.Collections.Generic.List[string]
    $backedSet = New-Object System.Collections.Generic.HashSet[string]([System.StringComparer]::OrdinalIgnoreCase)

    foreach ($item in $plan.copy_files) {
        $rel = [string]$item.path
        $dst = Join-RelPath $appDir $rel
        if (Test-Path -LiteralPath $dst) {
            if ($backedSet.Add($rel)) {
                $bak = Join-RelPath $backupDir $rel
                New-Item -ItemType Directory -Path (Split-Path -Parent $bak) -Force | Out-Null
                Copy-Item -LiteralPath $dst -Destination $bak -Force
                [void]$backedUp.Add($rel)
            }
        } else {
            [void]$createdNew.Add($rel)
        }
    }

    foreach ($del in $plan.delete_files) {
        $rel = [string]$del
        $dst = Join-RelPath $appDir $rel
        if ((Test-Path -LiteralPath $dst) -and $backedSet.Add($rel)) {
            $bak = Join-RelPath $backupDir $rel
            New-Item -ItemType Directory -Path (Split-Path -Parent $bak) -Force | Out-Null
            Copy-Item -LiteralPath $dst -Destination $bak -Force
            [void]$backedUp.Add($rel)
        }
    }

    foreach ($item in $plan.copy_files) {
        $rel = [string]$item.path
        $src = Join-RelPath $extractedDir $rel
        $dst = Join-RelPath $appDir $rel
        New-Item -ItemType Directory -Path (Split-Path -Parent $dst) -Force | Out-Null
        Copy-Item -LiteralPath $src -Destination $dst -Force

        $fi = Get-Item -LiteralPath $dst
        if ($fi.Length -ne [int64]$item.size) {
            throw "Size mismatch after copy for ${rel}: $($fi.Length) != $($item.size)"
        }
        $actualHash = (Get-FileHash -LiteralPath $dst -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualHash -ne ([string]$item.sha256).ToLowerInvariant()) {
            throw "SHA256 mismatch after copy for ${rel}"
        }
    }

    foreach ($del in $plan.delete_files) {
        $targetDel = Join-RelPath $appDir ([string]$del)
        if (Test-Path -LiteralPath $targetDel) {
            Remove-Item -LiteralPath $targetDel -Force
        }
    }

    $stateObj = @{
        installed_commit = [string]$plan.commit_sha
        etag = $plan.etag
        last_checked_at = [double]([DateTimeOffset]::UtcNow.ToUnixTimeSeconds())
        last_check_status = "updated"
        requirements_sha256 = $null
        pending_post_update = $true
        last_error = $null
        failed_commit_cooldown = @{ commit = $null; until = 0.0 }
    }
    if (Test-Path -LiteralPath $statePath) {
        $oldState = Read-JsonFile $statePath
        if ($oldState.PSObject.Properties.Name -contains 'requirements_sha256') {
            $stateObj.requirements_sha256 = $oldState.requirements_sha256
        }
    }
    Write-JsonFile $statePath $stateObj

    if (Test-Path -LiteralPath ([string]$plan.staging_dir)) {
        Remove-Item -LiteralPath ([string]$plan.staging_dir) -Recurse -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath ([string]$plan.backup_root)) {
        $oldBackups = Get-ChildItem -LiteralPath ([string]$plan.backup_root) -Directory | Sort-Object Name -Descending | Select-Object -Skip 1
        foreach ($ob in $oldBackups) {
            Remove-Item -LiteralPath $ob.FullName -Recurse -Force -ErrorAction SilentlyContinue
        }
    }

    if ($plan.relaunch_exe) {
        $argList = @()
        if ($plan.relaunch_args) {
            foreach ($a in $plan.relaunch_args) { $argList += [string]$a }
        }
        if ($argList.Count -gt 0) {
            Start-Process -FilePath ([string]$plan.relaunch_exe) -ArgumentList $argList -WorkingDirectory $appDir
        } else {
            Start-Process -FilePath ([string]$plan.relaunch_exe) -WorkingDirectory $appDir
        }
    }
    exit 0
}
catch {
    $errMsg = $_.Exception.Message
    foreach ($rel in $createdNew) {
        $dst = Join-RelPath $appDir $rel
        if (Test-Path -LiteralPath $dst) {
            Remove-Item -LiteralPath $dst -Force -ErrorAction SilentlyContinue
        }
    }
    foreach ($rel in $backedUp) {
        $bak = Join-RelPath $backupDir $rel
        $dst = Join-RelPath $appDir $rel
        if (Test-Path -LiteralPath $bak) {
            New-Item -ItemType Directory -Path (Split-Path -Parent $dst) -Force | Out-Null
            Copy-Item -LiteralPath $bak -Destination $dst -Force -ErrorAction SilentlyContinue
        }
    }

    $failState = @{
        installed_commit = $null
        etag = $null
        last_checked_at = [double]([DateTimeOffset]::UtcNow.ToUnixTimeSeconds())
        last_check_status = "error"
        requirements_sha256 = $null
        pending_post_update = $false
        last_error = "Rollback sau loi cap nhat: $errMsg"
        failed_commit_cooldown = @{
            commit = [string]$plan.commit_sha
            until = [double]([DateTimeOffset]::UtcNow.ToUnixTimeSeconds() + [int]$plan.cooldown_seconds)
        }
    }
    if (Test-Path -LiteralPath $statePath) {
        try {
            $prev = Read-JsonFile $statePath
            if ($prev.installed_commit) { $failState.installed_commit = $prev.installed_commit }
            if ($prev.etag) { $failState.etag = $prev.etag }
            if ($prev.requirements_sha256) { $failState.requirements_sha256 = $prev.requirements_sha256 }
        } catch {}
    }
    Write-JsonFile $statePath $failState
    [Console]::Error.WriteLine($errMsg)
    exit 1
}
"""


def launch_apply_helper(
    plan: dict[str, Any],
    helper_dir: Optional[str] = None,
    spawn: Callable[..., Any] = subprocess.Popen,
) -> tuple[str, str]:
    target_dir = helper_dir or os.path.join(tempfile.gettempdir(), "AutoKoreaVPN_Updater")
    os.makedirs(target_dir, exist_ok=True)
    plan_path = os.path.join(target_dir, "swap_plan.json")
    script_path = os.path.join(target_dir, "apply_update.ps1")

    with open(plan_path, "w", encoding="utf-8") as f:
        json.dump(plan, f, indent=2, ensure_ascii=False)
    with open(script_path, "w", encoding="utf-8") as f:
        f.write(render_apply_script())

    spawn(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", script_path, "-PlanPath", plan_path],
        cwd=target_dir,
        creationflags=CREATE_NO_WINDOW,
    )
    return plan_path, script_path
```

- [ ] **Step 4: Run test to verify it passes**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_updater_apply -v`
Expected: `Ran 2 tests ... OK`

- [ ] **Step 5: Commit Task 4 cleanly**

```powershell
git add core/updater/apply.py tests/test_updater_apply.py
git commit -m "feat(updater): add out-of-process PowerShell atomic swap and auto-rollback"
```

---

### Task 5: Launcher Arg Forwarding, Splash UI, Startup Gate & `main_app.py` Integration

**Files:**
- Modify: `C:\WORKSPACE\AUTO_VPN\launcher.cs:8-84`
- Rebuild: `C:\WORKSPACE\AUTO_VPN\AutoKoreaVPN.exe` (via `csc.exe`)
- Create: `C:\WORKSPACE\AUTO_VPN\core\updater\splash.py`
- Create: `C:\WORKSPACE\AUTO_VPN\core\updater\runner.py`
- Modify: `C:\WORKSPACE\AUTO_VPN\main_app.py:1-116`
- Modify: `C:\WORKSPACE\AUTO_VPN\tests\test_launcher.py`
- Create: `C:\WORKSPACE\AUTO_VPN\tests\test_updater_runner.py`

**Interfaces:**
- Consumes: `core/updater/state.py`, `core/updater/integrity.py`, `core/updater/github_client.py`, `core/updater/apply.py`.
- Produces:
  - `core/updater/splash.py`: `NullSplash`, `WinFormsSplash` (`set_status(msg)`, `set_progress(pct)`, `show_error(title, msg)`, `close()`)
  - `core/updater/runner.py`:
    - `StartupResult` dataclass (`proceed`, `should_exit`, `exit_code`, `status`, `report`, `blocked_reason`, `staged_commit`)
    - `run_startup_gate(base_dir: str, argv: list[str] | None = None, env: dict[str, str] | None = None, splash: Any = None, on_before_swap: Callable[[], None] | None = None, apply_on_update: bool = True, now_fn=time.time, exit_fn=os._exit, tree_fetcher=None, zip_stager=None, helper_launcher=None, relaunch_cmd=None) -> StartupResult`
  - `launcher.cs`: `Main(string[] args)` validates `main_app.py`, `runtime\pythonw.exe`, and `core\updater\__init__.py` exist before spawning, and forwards CLI args cleanly.

- [ ] **Step 1: Write failing tests in `tests/test_updater_runner.py` and extend `tests/test_launcher.py`**

Create `C:\WORKSPACE\AUTO_VPN\tests\test_updater_runner.py`:

```python
import hashlib
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.updater.github_client import GitHubUnavailableError, GitTreeResult, StagedUpdate
from core.updater.runner import run_startup_gate
from core.updater.splash import NullSplash
from core.updater.state import load_update_state, save_update_state


class TestUpdaterRunner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base_dir = self.tmp.name
        for rel in ("runtime/python.exe", "runtime/pythonw.exe", "runtime/python312.dll", "runtime/python312._pth"):
            self._write(rel, b"py")
        req_meta = self._write("requirements.txt", b"fastapi>=0.115.0\n")
        app_meta = self._write("main_app.py", b"print('ok')\n")
        manifest = {
            "schema_version": 1,
            "repo": "htphong0909/TR_VPN",
            "branch": "main",
            "version": "3.1.0",
            "requirements_sha256": req_meta["sha256"],
            "files": {"main_app.py": app_meta, "requirements.txt": req_meta},
        }
        self._write("update_manifest.json", json.dumps(manifest).encode("utf-8"))
        save_update_state(
            self.base_dir,
            {
                "installed_commit": "commit_1",
                "etag": '"e1"',
                "last_checked_at": 0.0,
                "last_check_status": "up_to_date",
                "requirements_sha256": req_meta["sha256"],
                "pending_post_update": False,
                "last_error": None,
                "failed_commit_cooldown": {"commit": None, "until": 0.0},
            },
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, rel: str, data: bytes) -> dict:
        full = os.path.join(self.base_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(data)
        return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    def test_skip_update_flag_allows_dev_bypass(self):
        fetcher = MagicMock()
        res = run_startup_gate(
            self.base_dir,
            argv=["--no-update"],
            env={},
            splash=NullSplash(),
            tree_fetcher=fetcher,
            runtime_finder=lambda _: object(),
        )
        self.assertTrue(res.proceed)
        self.assertEqual(res.status, "skipped")
        fetcher.assert_not_called()

    def test_offline_allows_launch_when_local_ok_and_blocks_when_corrupt(self):
        def offline_fetcher(*args, **kwargs):
            raise GitHubUnavailableError("no internet")

        res_ok = run_startup_gate(
            self.base_dir, argv=[], env={}, splash=NullSplash(),
            tree_fetcher=offline_fetcher, runtime_finder=lambda _: object(),
        )
        self.assertTrue(res_ok.proceed)
        self.assertEqual(res_ok.status, "offline")

        # Delete main_app.py while offline -> blocks startup clearly
        os.remove(os.path.join(self.base_dir, "main_app.py"))
        splash = MagicMock()
        res_bad = run_startup_gate(
            self.base_dir, argv=[], env={}, splash=splash,
            tree_fetcher=offline_fetcher, runtime_finder=lambda _: object(),
        )
        self.assertFalse(res_bad.proceed)
        self.assertTrue(res_bad.should_exit)
        self.assertEqual(res_bad.exit_code, 1)
        self.assertIn("main_app.py", res_bad.blocked_reason)
        splash.show_error.assert_called_once()

    def test_new_commit_stages_and_triggers_helper_and_exit_hook(self):
        tree = GitTreeResult(status="ok", commit_sha="commit_2", etag='"e2"', blobs={"main_app.py": {"sha": "abc", "size": 10}})
        staged = StagedUpdate(
            commit_sha="commit_2",
            etag='"e2"',
            staging_dir=os.path.join(self.base_dir, ".update_staging", "commit_2"),
            extracted_dir=os.path.join(self.base_dir, ".update_staging", "commit_2", "extracted"),
            copy_files=[{"path": "main_app.py", "size": 10, "sha256": "0" * 64}],
            new_manifest=None,
        )
        on_cleanup = MagicMock()
        launcher = MagicMock()
        exited = []

        res = run_startup_gate(
            self.base_dir,
            argv=[],
            env={},
            splash=NullSplash(),
            on_before_swap=on_cleanup,
            tree_fetcher=lambda *a, **kw: tree,
            zip_stager=lambda *a, **kw: staged,
            helper_launcher=launcher,
            exit_fn=lambda code: exited.append(code),
            runtime_finder=lambda _: object(),
        )
        on_cleanup.assert_called_once()
        launcher.assert_called_once()
        self.assertEqual(exited, [0])
        self.assertTrue(res.should_exit)
        self.assertEqual(res.staged_commit, "commit_2")

    def test_post_update_flag_clears_pending_flag_and_skips_redundant_network_sync(self):
        st = load_update_state(self.base_dir)
        st["pending_post_update"] = True
        save_update_state(self.base_dir, st)

        fetcher = MagicMock()
        res = run_startup_gate(
            self.base_dir, argv=["--post-update"], env={}, splash=NullSplash(),
            tree_fetcher=fetcher, runtime_finder=lambda _: object(),
        )
        self.assertTrue(res.proceed)
        fetcher.assert_not_called()
        self.assertFalse(load_update_state(self.base_dir)["pending_post_update"])


if __name__ == "__main__":
    unittest.main()
```

Update `C:\WORKSPACE\AUTO_VPN\tests\test_launcher.py`:

```python
import unittest
import os


class TestLauncher(unittest.TestCase):
    def test_launcher_exe_exists(self):
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        exe_path = os.path.join(base_dir, "AutoKoreaVPN.exe")
        self.assertTrue(os.path.exists(exe_path), "File AutoKoreaVPN.exe không tồn tại")
        self.assertGreater(os.path.getsize(exe_path), 50000, "File .exe quá nhỏ hoặc rỗng")

    def test_launcher_cs_validates_updater_and_forwards_args(self):
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cs_path = os.path.join(base_dir, "launcher.cs")
        src = open(cs_path, "r", encoding="utf-8").read()
        self.assertIn("Main(string[] args)", src)
        self.assertIn("core", src)
        self.assertIn("updater", src)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_updater_runner tests.test_launcher -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'core.updater.runner'` and missing `Main(string[] args)` in `launcher.cs`)

- [ ] **Step 3: Implement `core/updater/splash.py`, `core/updater/runner.py`, update `launcher.cs`, rebuild `AutoKoreaVPN.exe`, and integrate into `main_app.py`**

Create `C:\WORKSPACE\AUTO_VPN\core\updater\splash.py`:

```python
import ctypes
from typing import Optional


class NullSplash:
    def set_status(self, text: str) -> None:
        pass

    def set_progress(self, percent: Optional[int]) -> None:
        pass

    def show_error(self, title: str, message: str) -> None:
        pass

    def close(self) -> None:
        pass


class WinFormsSplash(NullSplash):
    """Lightweight startup progress dialog using pythonnet WinForms without web/fastapi deps."""

    def __init__(self, title: str = "Auto Korea VPN - Kiem tra cap nhat"):
        self._form = None
        self._label = None
        self._bar = None
        self._wf = None
        self._title = title

    def _ensure_ui(self) -> None:
        if self._form is not None:
            return
        try:
            import clr
            clr.AddReference("System.Windows.Forms")
            clr.AddReference("System.Drawing")
            import System.Windows.Forms as WinForms
            import System.Drawing as Drawing

            self._wf = WinForms
            form = WinForms.Form()
            form.Text = self._title
            form.Size = Drawing.Size(440, 145)
            form.FormBorderStyle = WinForms.FormBorderStyle.FixedDialog
            form.MaximizeBox = False
            form.MinimizeBox = False
            form.StartPosition = WinForms.FormStartPosition.CenterScreen
            form.BackColor = Drawing.Color.FromArgb(15, 23, 42)
            form.ForeColor = Drawing.Color.White

            lbl = WinForms.Label()
            lbl.Text = "Dang kiem tra toan ven tep ung dung..."
            lbl.Location = Drawing.Point(20, 20)
            lbl.Size = Drawing.Size(390, 32)
            lbl.Font = Drawing.Font("Segoe UI", 9.5)

            bar = WinForms.ProgressBar()
            bar.Location = Drawing.Point(20, 62)
            bar.Size = Drawing.Size(390, 22)
            bar.Style = WinForms.ProgressBarStyle.Marquee

            form.Controls.Add(lbl)
            form.Controls.Add(bar)
            form.Show()
            WinForms.Application.DoEvents()

            self._form = form
            self._label = lbl
            self._bar = bar
        except Exception:
            self._form = None

    def set_status(self, text: str) -> None:
        self._ensure_ui()
        if self._form is not None and self._label is not None and self._wf is not None:
            try:
                self._label.Text = text
                self._wf.Application.DoEvents()
            except Exception:
                pass

    def set_progress(self, percent: Optional[int]) -> None:
        self._ensure_ui()
        if self._form is not None and self._bar is not None and self._wf is not None:
            try:
                if percent is None:
                    self._bar.Style = self._wf.ProgressBarStyle.Marquee
                else:
                    self._bar.Style = self._wf.ProgressBarStyle.Continuous
                    self._bar.Value = max(0, min(100, int(percent)))
                self._wf.Application.DoEvents()
            except Exception:
                pass

    def show_error(self, title: str, message: str) -> None:
        self.close()
        try:
            ctypes.windll.user32.MessageBoxW(0, message, title, 16)
        except Exception:
            pass

    def close(self) -> None:
        if self._form is not None:
            try:
                self._form.Close()
                self._form.Dispose()
            except Exception:
                pass
            self._form = None
```

Create `C:\WORKSPACE\AUTO_VPN\core\updater\runner.py`:

```python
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
from core.updater.splash import NullSplash, WinFormsSplash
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


def _format_broken_files_msg(report: IntegrityReport, rt_error: Optional[str] = None) -> str:
    lines = ["Phat hien tep ung dung bi thieu hoac hong va khong the tu phuc hoi khi offline:"]
    if report.missing_files:
        lines.append("- Thieu tep: " + ", ".join(report.missing_files[:10]))
    if report.corrupted_files:
        lines.append("- Hong / sai SHA-256: " + ", ".join(report.corrupted_files[:10]))
    if rt_error:
        lines.append("- Moi truong runtime: " + rt_error)
    lines.append("\nVui long ket noi Internet va mo lai ung dung de tu sua chua.")
    return "\n".join(lines)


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
    args = sys.argv[1:] if argv is None else argv
    environ = os.environ if env is None else env
    ui = splash if splash is not None else NullSplash()

    if "--no-update" in args or str(environ.get("AUTOVPN_SKIP_UPDATE", "")).strip() == "1":
        return StartupResult(proceed=True, status="skipped")

    manifest = load_manifest(base_dir)
    state = load_update_state(base_dir)

    # Tầng 1: Kiểm tra toàn vẹn file ứng dụng & sức khỏe runtime
    rep = verify_manifest_integrity(base_dir, manifest, repair_3proxy=True)
    rt = verify_runtime_health(base_dir, state, repair_pip=True, finder=runtime_finder)
    if rt.pip_repaired:
        save_update_state(base_dir, state)
    local_ok = rep.ok and rt.ok

    # Nếu vừa khởi động lại sau swap và Tầng 1 sạch, tiêu thụ cờ để không check lặp
    is_post_update = ("--post-update" in args) or bool(state.get("pending_post_update"))
    if state.get("pending_post_update"):
        state["pending_post_update"] = False
        save_update_state(base_dir, state)

    if is_post_update and local_ok:
        ui.close()
        return StartupResult(proceed=True, status=state.get("last_check_status", "updated"), report=rep)

    repo = (manifest or {}).get("repo") or DEFAULT_REPO
    branch = (manifest or {}).get("branch") or DEFAULT_BRANCH
    if not repo:
        ui.close()
        if local_ok:
            return StartupResult(proceed=True, status="unconfigured", report=rep)
        msg = _format_broken_files_msg(rep, rt.error)
        ui.show_error("Auto Korea VPN - Loi toan ven tep", msg)
        return StartupResult(proceed=False, should_exit=True, exit_code=1, status="corrupt", report=rep, blocked_reason=msg)

    # Tầng 2: Kiểm tra nhánh main trên GitHub (ETag)
    try:
        tree = tree_fetcher(repo, branch=branch, etag=state.get("etag"))
    except GitHubUnavailableError as e:
        state["last_checked_at"] = now_fn()
        if local_ok:
            state["last_check_status"] = "offline"
            save_update_state(base_dir, state)
            ui.close()
            return StartupResult(proceed=True, status="offline", report=rep)

        set_failed_cooldown(state, None, str(e), now=now_fn())
        save_update_state(base_dir, state)
        msg = _format_broken_files_msg(rep, rt.error)
        ui.show_error("Auto Korea VPN - Thieu / Hong tep", msg)
        return StartupResult(proceed=False, should_exit=True, exit_code=1, status="corrupt_offline", report=rep, blocked_reason=msg)

    needs_sync, reason = evaluate_sync_needed(base_dir, manifest, state, rep, tree, now=now_fn())
    if not needs_sync:
        state["last_checked_at"] = now_fn()
        if tree.etag:
            state["etag"] = tree.etag
        state["last_check_status"] = "cooldown" if reason == "cooldown" else "up_to_date"
        if not state.get("installed_commit") and tree.commit_sha and local_ok:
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
        msg = _format_broken_files_msg(rep, f"{rt.error or ''} ({e})".strip())
        ui.show_error("Auto Korea VPN - Loi sua chua tep", msg)
        return StartupResult(proceed=False, should_exit=True, exit_code=1, status="error", report=rep, blocked_reason=msg)

    if not apply_on_update:
        ui.close()
        return StartupResult(
            proceed=True,
            status="update_staged",
            report=rep,
            staged_commit=staged.commit_sha,
            staged_update=staged,
        )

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
    ui = splash if splash is not None else NullSplash()
    ui.set_status("Dang chuan bi cap nhat va khoi dong lai...")
    ui.set_progress(85)
    if on_before_swap is not None:
        try:
            on_before_swap()
        except Exception:
            pass

    cmd = relaunch_cmd if relaunch_cmd is not None else _default_relaunch_cmd(base_dir)
    plan = build_swap_plan(base_dir, staged, manifest, relaunch_cmd=cmd)
    helper_launcher(plan)
    ui.close()
    exit_fn(0)
```

Update `C:\WORKSPACE\AUTO_VPN\launcher.cs`:

```csharp
using System;
using System.IO;
using System.Diagnostics;
using System.Text;
using System.Windows.Forms;

namespace AutoKoreaVPNLauncher
{
    static class Program
    {
        static string QuoteArg(string arg)
        {
            if (string.IsNullOrEmpty(arg)) return "\"\"";
            if (arg.IndexOfAny(new char[] { ' ', '\t', '"' }) < 0) return arg;
            return "\"" + arg.Replace("\"", "\\\"") + "\"";
        }

        [STAThread]
        static void Main(string[] args)
        {
            string baseDir = AppDomain.CurrentDomain.BaseDirectory;

            string localMainApp = Path.Combine(baseDir, "main_app.py");
            string localPythonw = Path.Combine(baseDir, "runtime", "pythonw.exe");
            string subDir = Path.Combine(baseDir, "AUTO_VPN");
            string subMainApp = Path.Combine(subDir, "main_app.py");
            string subPythonw = Path.Combine(subDir, "runtime", "pythonw.exe");

            string targetDir = null;
            string pythonExe = null;
            string scriptPath = null;

            if (File.Exists(localMainApp) && File.Exists(localPythonw))
            {
                targetDir = baseDir;
                pythonExe = localPythonw;
                scriptPath = localMainApp;
            }
            else if (File.Exists(subMainApp) && File.Exists(subPythonw))
            {
                targetDir = subDir;
                pythonExe = subPythonw;
                scriptPath = subMainApp;
            }
            else
            {
                try
                {
                    foreach (string dir in Directory.GetDirectories(baseDir))
                    {
                        string checkApp = Path.Combine(dir, "main_app.py");
                        string checkPy = Path.Combine(dir, "runtime", "pythonw.exe");
                        if (File.Exists(checkApp) && File.Exists(checkPy))
                        {
                            targetDir = dir;
                            pythonExe = checkPy;
                            scriptPath = checkApp;
                            break;
                        }
                    }
                }
                catch { }
            }

            if (targetDir == null)
            {
                MessageBox.Show(
                    "Khong tim thay thu muc ung dung AUTO_VPN chua 'main_app.py' va 'runtime\\pythonw.exe'.\n\n" +
                    "Vui long dat file AutoKoreaVPN.exe cung cap hoac ngay ben trong thu muc AUTO_VPN.",
                    "Auto Korea VPN - Khong tim thay thu muc ung dung",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return;
            }

            string updaterInit = Path.Combine(targetDir, "core", "updater", "__init__.py");
            if (!File.Exists(updaterInit))
            {
                MessageBox.Show(
                    "Thieu tep he thong bat buoc: core\\updater\\__init__.py.\n\n" +
                    "Vui long khoi phuc hoac tai lai ban cai dat day du tu GitHub TR_VPN.",
                    "Auto Korea VPN - Thieu thanh phan cap nhat",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return;
            }

            StringBuilder argBuilder = new StringBuilder();
            argBuilder.Append(QuoteArg(scriptPath));
            if (args != null)
            {
                foreach (string arg in args)
                {
                    argBuilder.Append(" ");
                    argBuilder.Append(QuoteArg(arg));
                }
            }

            try
            {
                ProcessStartInfo psi = new ProcessStartInfo();
                psi.FileName = pythonExe;
                psi.Arguments = argBuilder.ToString();
                psi.WorkingDirectory = targetDir;
                psi.UseShellExecute = true;
                psi.Verb = "runas";

                Process.Start(psi);
            }
            catch (Exception ex)
            {
                if (!ex.Message.Contains("canceled by the user") && !ex.Message.Contains("bị hủy bỏ"))
                {
                    MessageBox.Show(
                        "Loi khoi chay ung dung: " + ex.Message,
                        "Loi",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error
                    );
                }
            }
        }
    }
}
```

Recompile `AutoKoreaVPN.exe`:

```powershell
& 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe' /nologo /target:winexe /win32icon:C:\WORKSPACE\AUTO_VPN\icon_app.ico /win32manifest:C:\WORKSPACE\AUTO_VPN\app.manifest /reference:System.Windows.Forms.dll /out:C:\WORKSPACE\AUTO_VPN\AutoKoreaVPN.exe C:\WORKSPACE\AUTO_VPN\launcher.cs
```

Update `C:\WORKSPACE\AUTO_VPN\main_app.py`: run `run_startup_gate` right after Admin check and BEFORE importing `core.common`, `core.vpn`, `core.routing`, `web.backend`, `requests`, or `webview`:

```python
import os
import sys
import time
import ctypes
import tempfile
import atexit

# Đảm bảo bảng mã UTF-8 trên console Windows
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

from core.updater.runner import run_startup_gate
from core.updater.splash import WinFormsSplash


def main():
    # 1. Yêu cầu quyền Administrator
    if not ctypes.windll.shell32.IsUserAnAdmin():
        ctypes.windll.user32.MessageBoxW(0, "Ứng dụng yêu cầu quyền Administrator để cấu hình mạng.", "Yêu cầu quyền hạn", 16)
        sys.exit(0)

    # 2. Kiểm tra toàn vẹn file + Auto-Update trước khi nạp giao diện/VPN
    base_dir = os.path.dirname(os.path.abspath(__file__))

    def _cleanup_before_swap():
        try:
            from core.routing.supervisor import default_supervisor
            from core.vpn.openvpn import clean_old_profiles
            default_supervisor.stop_routing(lambda m: None)
            clean_old_profiles(lambda m: None)
        except Exception:
            pass

    gate_res = run_startup_gate(
        base_dir,
        argv=sys.argv[1:],
        splash=WinFormsSplash(),
        on_before_swap=_cleanup_before_swap,
    )
    if gate_res.should_exit:
        sys.exit(gate_res.exit_code)

    import requests
    import webview
    from core.common import add_defender_exclusion
    from core.vpn.adapter import ensure_tap_interface
    from core.vpn.openvpn import clean_old_profiles
    from core.routing.proxy import ensure_3proxy_ready
    from core.routing.supervisor import default_supervisor
    from web.backend.api import controller
    from web.backend.server import start_server_in_thread

    PORT = 18080
    SERVER_URL = f"http://127.0.0.1:{PORT}"

    def emergency_cleanup():
        try:
            default_supervisor.stop_routing(lambda m: None)
            clean_old_profiles(lambda m: None)
        except Exception:
            pass

    atexit.register(emergency_cleanup)

    def check_single_instance():
        mutex_name = "AutoKoreaVPN_Standalone_v3_Mutex"
        kernel32 = ctypes.windll.kernel32
        mutex = kernel32.CreateMutexW(None, False, mutex_name)
        last_error = kernel32.GetLastError()
        ERROR_ALREADY_EXISTS = 183
        if last_error == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(mutex)
            ctypes.windll.user32.MessageBoxW(0, "Ứng dụng Auto Korea VPN hiện đang chạy.", "Thông báo", 64)
            return False
        return True

    # Tự động đăng ký ngoại lệ Windows Defender và khôi phục 3proxy nếu thiếu
    try:
        add_defender_exclusion()
        ensure_3proxy_ready()
    except Exception:
        pass

    # 3. Kiểm tra Single Instance
    if not check_single_instance():
        sys.exit(0)

    # 4. Đăng ký App ID cho Taskbar Windows
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('autokoreavpn.standalone.v3')
    except Exception:
        pass

    # 5. Khởi chạy FastAPI Backend Server trong luồng nền
    emergency_cleanup()
    server, server_thread = start_server_in_thread(port=PORT)

    # 6. Đợi Backend sẵn sàng
    for _ in range(30):
        try:
            r = requests.get(f"{SERVER_URL}/api/status", timeout=0.5)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.1)

    try:
        ensure_tap_interface(controller.push_log)
    except Exception:
        pass
    controller.start_watchdog()

    # 7. Khởi tạo Cửa Sổ Desktop Native Độc Lập bằng PyWebView
    storage_dir = os.path.join(tempfile.gettempdir(), "AutoKoreaVPN_WebViewData")
    os.makedirs(storage_dir, exist_ok=True)

    window = webview.create_window(
        title="Auto Korea VPN Manager - v3.0",
        url=f"{SERVER_URL}/",
        width=1040,
        height=780,
        min_size=(920, 680),
        background_color="#0a0f1d"
    )

    try:
        webview.start(storage_path=storage_dir)
    finally:
        try:
            controller.stop_watchdog()
        finally:
            emergency_cleanup()
            server.should_exit = True
            os._exit(0)


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_updater_runner tests.test_launcher -v`
Expected: `Ran 6 tests ... OK`

- [ ] **Step 5: Commit Task 5 cleanly**

```powershell
git add launcher.cs AutoKoreaVPN.exe main_app.py core/updater/splash.py core/updater/runner.py tests/test_updater_runner.py tests/test_launcher.py
git commit -m "feat(updater): integrate startup gate, splash UI, and launcher arg forwarding"
```

---

### Task 6: Web API/UI Update Indicator, CI Workflow, Full Manifest & Push to `htphong0909/TR_VPN`

**Files:**
- Modify: `C:\WORKSPACE\AUTO_VPN\web\backend\api.py:1-127`
- Modify: `C:\WORKSPACE\AUTO_VPN\web\frontend\index.html:15-32`
- Modify: `C:\WORKSPACE\AUTO_VPN\web\frontend\style.css:85-160`
- Modify: `C:\WORKSPACE\AUTO_VPN\web\frontend\app.js:1-125,260-284`
- Modify: `C:\WORKSPACE\AUTO_VPN\tests\test_web_backend_api.py:1-71`
- Create: `C:\WORKSPACE\AUTO_VPN\.github\workflows\update-manifest.yml`
- Create: `C:\WORKSPACE\AUTO_VPN\README.md`
- Generate: `C:\WORKSPACE\AUTO_VPN\update_manifest.json`

**Interfaces:**
- Consumes: `core/updater/state.py` (`load_manifest`, `load_update_state`), `core/updater/runner.py` (`run_startup_gate`), `tools/build_manifest.py`.
- Produces:
  - `GET /api/update/status` -> `{"version": str, "installed_commit": str | None, "short_commit": str | None, "last_check_status": str, "last_checked_at": float, "last_error": str | None}`
  - `POST /api/update/check` -> HTTP `400` if `controller.get_status()["state"] != AppState.DISCONNECTED`; otherwise checks via `run_startup_gate(base_dir, argv=[], apply_on_update=True, ...)` returning `{"status": str, "staged_commit": str | None}`.

- [ ] **Step 1: Write failing API & UI tests in `tests/test_web_backend_api.py`**

Append to `TestWebBackendApi` in `C:\WORKSPACE\AUTO_VPN\tests\test_web_backend_api.py`:

```python
    def test_update_status_and_check_endpoints(self):
        from unittest.mock import patch
        from core.updater.runner import StartupResult
        from web.backend import api as web_api

        resp = self.client.get("/api/update/status")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("version", body)
        self.assertIn("last_check_status", body)

        with patch.object(web_api.controller, "get_status", return_value={"state": "CONNECTED"}):
            blocked = self.client.post("/api/update/check")
            self.assertEqual(blocked.status_code, 400)

        with patch.object(web_api.controller, "get_status", return_value={"state": "DISCONNECTED"}):
            with patch("web.backend.api.run_startup_gate", return_value=StartupResult(proceed=True, status="up_to_date")):
                ok_resp = self.client.post("/api/update/check")
                self.assertEqual(ok_resp.status_code, 200)
                self.assertEqual(ok_resp.json()["status"], "up_to_date")

            dummy_staged = object()
            with patch("web.backend.api.run_startup_gate", return_value=StartupResult(proceed=True, status="update_staged", staged_commit="abc1234", staged_update=dummy_staged)):
                with patch("web.backend.api.trigger_staged_swap"):
                    upd_resp = self.client.post("/api/update/check")
                    self.assertEqual(upd_resp.status_code, 200)
                    self.assertEqual(upd_resp.json()["status"], "updating")
                    self.assertEqual(upd_resp.json()["staged_commit"], "abc1234")

        html_resp = self.client.get("/")
        self.assertIn("btnCheckUpdate", html_resp.text)
        self.assertIn("versionTag", html_resp.text)
        js_resp = self.client.get("/app.js")
        self.assertIn("/api/update/status", js_resp.text)
        self.assertIn("/api/update/check", js_resp.text)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_web_backend_api -v`
Expected: FAIL (`404 != 200` on `/api/update/status`)

- [ ] **Step 3: Implement backend endpoints, frontend indicator, CI workflow & `README.md`**

In `C:\WORKSPACE\AUTO_VPN\web\backend\api.py`, update top imports (lines 1–12) and append the `/update/*` routes:

```python
import asyncio
import os
import time
from typing import Optional
from fastapi import APIRouter, BackgroundTasks, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from core.updater.runner import run_startup_gate, trigger_staged_swap
from core.updater.state import DEFAULT_VERSION, load_manifest, load_update_state
from core.vpn.blacklist import load_config, remove_from_blacklist
from web.backend.controller import AppState, ConnectionController, select_auto_connect_hosts

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
```

Append routes to `router`:

```python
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
            trigger_staged_swap(
                BASE_DIR,
                res.staged_update,
                manifest,
                on_before_swap=lambda: controller.cancel_or_disconnect(async_mode=False),
            )
        background_tasks.add_task(_delayed_swap)
        return {"status": "updating", "staged_commit": res.staged_commit}
    return {"status": res.status, "staged_commit": res.staged_commit}
```

In `C:\WORKSPACE\AUTO_VPN\web\frontend\index.html`:
Replace lines 18-21 (`<div class="brand-text">...</div>`) with:

```html
                <div class="brand-text">
                    <h1>AUTO KOREA VPN</h1>
                    <div class="version-bar">
                        <span class="version-tag" id="versionTag">v3.1 Standalone Engine</span>
                        <button class="btn-update-mini" id="btnCheckUpdate" type="button">Kiểm tra cập nhật</button>
                    </div>
                </div>
```

In `C:\WORKSPACE\AUTO_VPN\web\frontend\style.css`, add styles for `.version-bar` and `.btn-update-mini`:

```css
.version-bar {
    display: flex;
    align-items: center;
    gap: 10px;
}

.btn-update-mini {
    background: rgba(56, 189, 248, 0.12);
    border: 1px solid rgba(56, 189, 248, 0.3);
    color: var(--accent-cyan);
    font-family: var(--font-ui);
    font-size: 10px;
    font-weight: 600;
    padding: 2px 8px;
    border-radius: 999px;
    cursor: pointer;
    transition: all 0.2s ease;
}

.btn-update-mini:hover:not(:disabled) {
    background: rgba(56, 189, 248, 0.24);
}

.btn-update-mini:disabled {
    opacity: 0.45;
    cursor: not-allowed;
}
```

In `C:\WORKSPACE\AUTO_VPN\web\frontend\app.js`:

1. Update `DOMContentLoaded` (lines 5–9) to bind `loadUpdateStatus()` and `btnCheckUpdate` via `addEventListener` (no inline `onclick=`):

```javascript
document.addEventListener("DOMContentLoaded", () => {
    initLogStream();
    startStatusPolling();
    loadServers();
    loadUpdateStatus();
    const btnUpdate = document.getElementById("btnCheckUpdate");
    if (btnUpdate) {
        btnUpdate.addEventListener("click", handleCheckUpdate);
    }
});
```

2. Append `loadUpdateStatus()` and `handleCheckUpdate()` at the end of `C:\WORKSPACE\AUTO_VPN\web\frontend\app.js`:

```javascript
async function loadUpdateStatus() {
    const tag = document.getElementById("versionTag");
    if (!tag) return;
    try {
        const resp = await fetch(`${API_BASE}/api/update/status`);
        if (!resp.ok) return;
        const data = await resp.json();
        const ver = data.version || "3.1";
        const commitPart = data.short_commit ? ` (${data.short_commit})` : "";
        const offlineNote = data.last_check_status === "offline" ? " • Offline" : "";
        tag.textContent = `v${ver}${commitPart}${offlineNote}`;
    } catch (e) {
        console.error("Load update status failed:", e);
    }
}

async function handleCheckUpdate() {
    const btn = document.getElementById("btnCheckUpdate");
    if (!btn) return;
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Đang kiểm tra...";
    try {
        const resp = await fetch(`${API_BASE}/api/update/check`, { method: "POST" });
        const body = await resp.json().catch(() => ({}));
        if (!resp.ok) {
            alert(body.detail || "Không thể kiểm tra cập nhật.");
            return;
        }
        if (body.status === "updating") {
            btn.textContent = "Đang cập nhật & khởi động lại...";
            return;
        }
        await loadUpdateStatus();
        if (body.status === "up_to_date") {
            btn.textContent = "Đã là bản mới nhất";
            setTimeout(() => { btn.textContent = orig; }, 2500);
            return;
        }
    } catch (e) {
        alert("Lỗi kiểm tra cập nhật: " + e.message);
    } finally {
        if (btn.textContent !== "Đang cập nhật & khởi động lại...") {
            btn.disabled = false;
            if (btn.textContent === "Đang kiểm tra...") {
                btn.textContent = orig;
            }
        }
    }
}
```

Create `C:\WORKSPACE\AUTO_VPN\.github\workflows\update-manifest.yml`:

```yaml
name: Update Manifest

on:
  push:
    branches:
      - main

permissions:
  contents: write

jobs:
  build-manifest:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: Rebuild update_manifest.json
        run: python -B tools/build_manifest.py
      - name: Commit updated manifest if changed
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "github-actions[bot]@users.noreply.github.com"
          if [ -n "$(git status --porcelain update_manifest.json)" ]; then
            git add update_manifest.json
            git commit -m "chore: refresh update_manifest.json [skip ci]"
            git push
          fi
```

Create `C:\WORKSPACE\AUTO_VPN\README.md`:

````markdown
# Auto Korea VPN (`TR_VPN`)

Ứng dụng VPN Hàn Quốc (VPNGate) tối ưu phân luồng riêng cho trình duyệt + Launcher Tales Runner qua **OpenVPN (`tap-windows6`) + `3proxy` SOCKS5 (`127.0.0.1:10800`) + `Proxifier`**, giữ nguyên IP gốc cho `trgame.exe` và các ứng dụng khác.

## Tính năng chính
- **Pre-flight Probe & Xếp hạng RTT thực:** Đo TCP/ICMP thực tế từ máy người dùng trước khi chọn server Hàn Quốc, ưu tiên `last_connected` khỏe và tự lọc server chết.
- **Tự động xác minh IP Hàn Quốc & Watchdog Auto-Failover:** Kiểm tra egress SOCKS5 thực tế qua IP Hàn và tự chuyển server nếu tunnel rớt giữa chừng.
- **Kiểm tra toàn vẹn & Auto-Update từ GitHub `main`:**
  - Mọi file cốt lõi được đối chiếu `size` + `SHA-256` theo `update_manifest.json` mỗi lần khởi động; tự khôi phục `bin_ovpn/3proxy.exe` từ `3proxy.pkg` và đồng bộ `requirements.txt` nếu cần.
  - Kiểm tra thay đổi trên `htphong0909/TR_VPN` (`ETag`), tải gói ZIP theo `commit_sha`, xác thực 4 lớp trong thư mục staging trước khi hoán đổi ngoài tiến trình và tự động rollback nếu có lỗi.

## Khởi chạy
- **Người dùng:** Chạy `AutoKoreaVPN.exe` (tự yêu cầu quyền Administrator qua UAC).
- **Cài mới từ source (chưa có `runtime/`):** Chạy `Run_AutoVPN.bat` bằng quyền Administrator để `setup_embed_env.py` tự cài Python 3.12.9 Portable và `requirements.txt`.
- **Chế độ dev (bỏ qua auto-update):** `runtime\python.exe -B main_app.py --no-update` hoặc đặt `AUTOVPN_SKIP_UPDATE=1`.
- **Tạo lại `update_manifest.json`:** `runtime\python.exe -B tools\build_manifest.py`.

## Kiểm thử offline
```powershell
C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_build_manifest tests.test_updater_integrity tests.test_updater_github_client tests.test_updater_apply tests.test_updater_runner tests.test_vpn_probe tests.test_unit_adapter tests.test_openvpn_and_egress tests.test_unit_routing tests.test_connection_controller tests.test_web_backend_api tests.test_standalone_shell tests.test_binaries tests.test_launcher tests.test_unit_vpn tests.test_benchmark_logic -v
```
````

- [ ] **Step 4: Run `tests.test_web_backend_api` and full offline suite to verify green**

```powershell
C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_web_backend_api -v
```
Expected: PASS

- [ ] **Step 5: Generate final `update_manifest.json`, verify full offline suite, reset `config.json`, verify clean tree & push to `origin/main`**

```powershell
C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B C:\WORKSPACE\AUTO_VPN\tools\build_manifest.py
C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_build_manifest tests.test_updater_integrity tests.test_updater_github_client tests.test_updater_apply tests.test_updater_runner tests.test_vpn_probe tests.test_unit_adapter tests.test_openvpn_and_egress tests.test_unit_routing tests.test_connection_controller tests.test_web_backend_api tests.test_standalone_shell tests.test_binaries tests.test_launcher tests.test_unit_vpn tests.test_benchmark_logic -v
Set-Content -Path 'C:\WORKSPACE\AUTO_VPN\config.json' -Value '{"last_connected": null, "blacklist": {}}' -NoNewline -Encoding UTF8
```

Then verify zero `__pycache__` outside `runtime/`, remove `update_state.json` if created by tests, check `git status`, commit Task 6 + `update_manifest.json`, and push to `origin/main`:

```powershell
git add web/backend/api.py web/frontend/index.html web/frontend/style.css web/frontend/app.js tests/test_web_backend_api.py .github/workflows/update-manifest.yml README.md update_manifest.json docs/
git commit -m "feat(updater): add web UI update controls, CI manifest workflow, and TR_VPN manifest"
git push -u origin main
```

*(Lưu ý: nếu `git push` chưa có token đăng nhập GitHub sẵn trong phiên non-interactive, hoàn tất xác thực Git Credential Manager / `gh auth login` và chạy `git push -u origin main`.)*

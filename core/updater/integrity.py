import hashlib
import importlib
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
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


def _is_module_available(finder: Callable[[str], Any], mod: str) -> bool:
    """Return True if finder locates mod, handling loaded modules whose __spec__ is None (e.g. clr)."""
    try:
        return finder(mod) is not None
    except ValueError:
        if finder is importlib.util.find_spec:
            return (
                sys.modules.get(mod) is not None
                or importlib.machinery.PathFinder.find_spec(mod) is not None
            )
        return False
    except Exception:
        return False


def verify_runtime_health(
    base_dir: str,
    state: dict[str, Any],
    repair_pip: bool = True,
    runner: Optional[Callable[..., Any]] = None,
    finder: Callable[[str], Any] = importlib.util.find_spec,
) -> RuntimeHealthReport:
    run_cmd = runner or subprocess.run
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

    missing_pkgs = [mod for mod in REQUIRED_IMPORT_MODULES if not _is_module_available(finder, mod)]

    req_path = os.path.join(base_dir, "requirements.txt")
    req_sha = compute_sha256(req_path) if os.path.isfile(req_path) else None
    recorded_sha = state.get("requirements_sha256")
    req_changed = bool(req_sha and recorded_sha is not None and recorded_sha != req_sha)

    if (missing_pkgs or req_changed) and repair_pip and os.path.isfile(req_path):
        py_exe = os.path.join(base_dir, "runtime", "python.exe")
        try:
            proc = run_cmd(
                [py_exe, "-m", "pip", "install", "-r", req_path, "--no-warn-script-location"],
                capture_output=True,
                text=True,
                cwd=base_dir,
                creationflags=CREATE_NO_WINDOW,
                timeout=120,
            )
            if getattr(proc, "returncode", 1) == 0:
                importlib.invalidate_caches()
                missing_after = [m for m in REQUIRED_IMPORT_MODULES if not _is_module_available(finder, m)]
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

    if req_sha and recorded_sha is None:
        state["requirements_sha256"] = req_sha

    return RuntimeHealthReport(ok=True)

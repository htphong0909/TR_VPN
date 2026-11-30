import json
import os
import re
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
_COMMIT_SHA_RE = re.compile(r"^[A-Za-z0-9._-]+$")
CRITICAL_RELEASE_FILES = ("main_app.py", "core/updater/__init__.py", "update_manifest.json")


class GitHubUnavailableError(RuntimeError):
    """Raised when GitHub API cannot be reached or returns an invalid tree payload."""


class StagingVerificationError(RuntimeError):
    """Raised when downloading, extracting, or verifying a staged update fails."""


@dataclass
class GitTreeResult:
    """Result of querying the GitHub Git Tree API with optional ETag."""

    status: str  # "not_modified" | "ok"
    commit_sha: Optional[str] = None
    etag: Optional[str] = None
    blobs: dict[str, dict[str, Any]] | None = None


@dataclass
class StagedUpdate:
    """Verified update payload extracted into staging and ready to apply."""

    commit_sha: str
    etag: Optional[str]
    staging_dir: str
    extracted_dir: str
    copy_files: list[dict[str, Any]]
    new_manifest: Optional[dict[str, Any]]


def _validate_commit_sha(commit_sha: Any, exc_cls: type[Exception] = StagingVerificationError) -> str:
    """Validate commit_sha is a safe single path token before using it in URLs or paths."""
    if not isinstance(commit_sha, str) or not commit_sha or commit_sha in (".", ".."):
        raise exc_cls(f"commit_sha không hợp lệ: {commit_sha!r}")
    if "/" in commit_sha or "\\" in commit_sha or ":" in commit_sha or not _COMMIT_SHA_RE.fullmatch(commit_sha):
        raise exc_cls(f"commit_sha chứa ký tự không an toàn: {commit_sha!r}")
    return commit_sha


def _validate_safe_rel_path(rel: str, exc_cls: type[Exception], source_label: str) -> None:
    """Reject traversal, drive letters, and absolute or dot-only relative paths."""
    if rel == "." or ".." in rel.split("/") or ":" in rel or os.path.isabs(rel):
        raise exc_cls(f"Đường dẫn {source_label} không hợp lệ: {rel}")


def fetch_remote_tree(
    repo: str,
    branch: str = "main",
    etag: Optional[str] = None,
    timeout: float = 6.0,
    opener: Optional[Callable[..., Any]] = None,
) -> GitTreeResult:
    """Fetch recursive Git Tree metadata from GitHub using If-None-Match ETag."""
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
        try:
            if e.code == 304:
                return GitTreeResult(status="not_modified", etag=etag)
            raise GitHubUnavailableError(f"GitHub API HTTP {e.code}: {e.reason}") from e
        finally:
            try:
                e.close()
            except Exception:
                pass
    except Exception as e:
        raise GitHubUnavailableError(f"Không kết nối được GitHub API: {e}") from e

    if not isinstance(data, dict) or not data.get("sha") or not isinstance(data.get("tree"), list):
        raise GitHubUnavailableError("Phản hồi GitHub Git Tree không hợp lệ.")
    if data.get("truncated"):
        raise GitHubUnavailableError("GitHub Git Tree bị cắt cụt (truncated).")

    commit_sha = _validate_commit_sha(data.get("sha"), exc_cls=GitHubUnavailableError)

    blobs: dict[str, dict[str, Any]] = {}
    for entry in data["tree"]:
        if not isinstance(entry, dict):
            raise GitHubUnavailableError("Mục trong GitHub Git Tree không phải object.")
        if entry.get("type") != "blob":
            continue
        raw_path = entry.get("path")
        if not isinstance(raw_path, str):
            raise GitHubUnavailableError("Đường dẫn blob trong GitHub Git Tree không hợp lệ.")
        raw_norm = raw_path.replace("\\", "/")
        if raw_norm.startswith("/") or ":" in raw_norm or ".." in raw_norm.split("/"):
            raise GitHubUnavailableError(f"Đường dẫn blob không an toàn: {raw_path}")
        rel = normalize_rel_path(raw_path)
        if not rel or is_repo_ignored_path(rel):
            continue
        _validate_safe_rel_path(rel, GitHubUnavailableError, "GitHub Git Tree")

        raw_size = entry.get("size")
        if isinstance(raw_size, bool) or raw_size is None:
            raise GitHubUnavailableError(f"Thiếu hoặc sai kiểu kích thước blob tại {rel}.")
        try:
            size_int = int(raw_size)
        except (TypeError, ValueError) as e:
            raise GitHubUnavailableError(f"Kích thước blob không hợp lệ tại {rel}.") from e
        if size_int < 0:
            raise GitHubUnavailableError(f"Kích thước blob âm tại {rel}.")

        sha_val = entry.get("sha")
        if not isinstance(sha_val, str) or not sha_val.strip():
            raise GitHubUnavailableError(f"Thiếu SHA blob tại {rel}.")

        blobs[rel] = {
            "sha": sha_val.lower(),
            "size": size_int,
        }

    return GitTreeResult(
        status="ok",
        commit_sha=commit_sha,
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
    """Determine whether local repair or remote update sync is required."""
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
    raw_files = (manifest or {}).get("files") if isinstance(manifest, dict) else None
    manifest_files = raw_files if isinstance(raw_files, dict) else {}
    tracked_keys = set(manifest_files.keys()) | set(blobs.keys())
    for raw_rel in sorted(tracked_keys):
        rel = normalize_rel_path(raw_rel)
        if not rel or rel == "." or ".." in rel.split("/") or ":" in rel or os.path.isabs(rel) or is_protected_path(rel):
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
    """Layer 1: Download ZIP into a .part file with Content-Length check and retries."""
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


def _safe_extract_github_zip(zip_path: str, extracted_dir: str) -> set[str]:
    """Layer 2: Verify ZIP CRC-32 integrity, block Zip-Slip traversal, and extract safely."""
    if not zipfile.is_zipfile(zip_path):
        raise StagingVerificationError("Tệp tải về không phải gói ZIP hợp lệ.")

    extracted_paths: set[str] = set()
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                raise StagingVerificationError(f"Gói ZIP bị hỏng CRC tại: {bad_member}")

            infos = [
                info
                for info in zf.infolist()
                if not info.is_dir() and not info.filename.replace("\\", "/").endswith("/")
            ]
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
                if ".." in raw_name.split("/"):
                    raise StagingVerificationError(f"Phát hiện Zip-Slip traversal: {info.filename}")
                rel = raw_name.split("/", 1)[1] if strip_prefix else raw_name
                rel = normalize_rel_path(rel)
                if not rel:
                    continue
                _validate_safe_rel_path(rel, StagingVerificationError, "ZIP")
                if is_protected_path(rel) or is_repo_ignored_path(rel):
                    continue
                target = os.path.realpath(os.path.join(real_root, *rel.split("/")))
                if target != real_root and not target.startswith(real_root + os.sep):
                    raise StagingVerificationError(f"Đường dẫn vượt khỏi thư mục staging: {info.filename}")
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(info, "r") as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=65536)
                extracted_paths.add(rel)
    except StagingVerificationError:
        raise
    except Exception as e:
        raise StagingVerificationError(f"Giải nén gói ZIP thất bại: {e}") from e

    return extracted_paths


def download_and_verify_zip_to_staging(
    repo: str,
    commit_sha: str,
    remote_tree: GitTreeResult,
    staging_root: str,
    opener: Optional[Callable[..., Any]] = None,
    timeout: float = 15.0,
    max_retries: int = 3,
    required_files: tuple[str, ...] = CRITICAL_RELEASE_FILES,
) -> StagedUpdate:
    """Download commit ZIP into staging_root/<commit_sha> and run 4-layer verification."""
    safe_sha = _validate_commit_sha(commit_sha, exc_cls=StagingVerificationError)

    blobs = remote_tree.blobs or {}
    if not blobs:
        raise StagingVerificationError("Cây GitHub không có tệp hợp lệ.")

    expected_blobs: dict[str, dict[str, Any]] = {}
    for raw_rel, meta in blobs.items():
        rel = normalize_rel_path(raw_rel)
        if not rel or is_protected_path(rel) or is_repo_ignored_path(rel):
            continue
        _validate_safe_rel_path(rel, StagingVerificationError, "GitHub Git Tree")
        expected_blobs[rel] = meta

    if not expected_blobs:
        raise StagingVerificationError("Cây GitHub không có tệp hợp lệ.")

    norm_required = [normalize_rel_path(r) for r in (required_files or ()) if normalize_rel_path(r)]
    missing_required = [r for r in norm_required if r not in expected_blobs]
    if missing_required:
        raise StagingVerificationError(
            f"Gói trên GitHub chưa đầy đủ (thiếu tệp phát hành bắt buộc: {', '.join(missing_required)})."
        )

    real_staging_root = os.path.realpath(staging_root)
    staging_dir = os.path.realpath(os.path.join(real_staging_root, safe_sha))
    if not staging_dir.startswith(real_staging_root + os.sep):
        raise StagingVerificationError(f"Đường dẫn staging không hợp lệ: {commit_sha}")

    open_fn = opener or urllib.request.urlopen
    if os.path.exists(staging_dir):
        shutil.rmtree(staging_dir, ignore_errors=True)
    os.makedirs(staging_dir, exist_ok=True)

    part_path = os.path.join(staging_dir, "repo.zip.part")
    zip_path = os.path.join(staging_dir, "repo.zip")
    extracted_dir = os.path.join(staging_dir, "extracted")
    url = f"https://codeload.github.com/{repo}/zip/{safe_sha}"

    try:
        # Lớp 1: Tải ZIP theo commit SHA
        _download_zip_with_retry(url, part_path, zip_path, open_fn, timeout=timeout, max_retries=max_retries)

        # Lớp 2: Kiểm tra CRC-32 + chống Zip-Slip + giải nén
        extracted_paths = _safe_extract_github_zip(zip_path, extracted_dir)

        # Lớp 3: Đối chiếu 100% file giải nén với Git Tree API (không thừa, không thiếu, khớp hash)
        extra = extracted_paths - set(expected_blobs.keys())
        if extra:
            raise StagingVerificationError(f"Gói ZIP chứa tệp lạ không có trong cây GitHub: {sorted(extra)[:5]}")

        copy_files: list[dict[str, Any]] = []
        for rel, meta in sorted(expected_blobs.items()):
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

        # Lớp 4: Kiểm tra SHA-256 trong update_manifest.json của gói mới
        new_manifest_path = os.path.join(extracted_dir, "update_manifest.json")
        new_manifest: Optional[dict[str, Any]] = None
        if "update_manifest.json" in norm_required and not os.path.isfile(new_manifest_path):
            raise StagingVerificationError("Gói cập nhật thiếu update_manifest.json.")
        if os.path.isfile(new_manifest_path):
            try:
                with open(new_manifest_path, "r", encoding="utf-8-sig") as f:
                    new_manifest = json.load(f)
            except Exception as e:
                raise StagingVerificationError(f"update_manifest.json trong gói mới bị lỗi: {e}") from e
            if not isinstance(new_manifest, dict):
                raise StagingVerificationError("update_manifest.json trong gói mới phải là JSON object.")
            man_rep = verify_manifest_integrity(extracted_dir, new_manifest, repair_3proxy=False)
            if not man_rep.ok:
                raise StagingVerificationError(
                    f"Gói mới không khớp update_manifest.json: missing={man_rep.missing_files}, corrupt={man_rep.corrupted_files}"
                )

        return StagedUpdate(
            commit_sha=safe_sha,
            etag=remote_tree.etag,
            staging_dir=staging_dir,
            extracted_dir=extracted_dir,
            copy_files=copy_files,
            new_manifest=new_manifest,
        )
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

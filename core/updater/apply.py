import json
import os
import re
import subprocess
import tempfile
import time
from typing import Any, Callable, Optional

from core.common import CREATE_NO_WINDOW
from core.updater.github_client import StagedUpdate
from core.updater.state import PROTECTED_PREFIXES, STATE_FILENAME, is_protected_path, normalize_rel_path

_BACKUP_TAG_RE = re.compile(r"^[A-Za-z0-9._-]+$")
CRITICAL_BOOTSTRAP_FILES = (
    "main_app.py",
    "AutoKoreaVPN.exe",
    "core/updater/__init__.py",
    "core/updater/runner.py",
    "core/updater/apply.py",
    "update_manifest.json",
)
_CRITICAL_DELETE_BLOCKSET = frozenset(p.lower() for p in CRITICAL_BOOTSTRAP_FILES)


def _validate_backup_tag(tag: str) -> str:
    """Validate backup directory tag is a safe single path component."""
    if not isinstance(tag, str) or not tag or tag in (".", "..") or not _BACKUP_TAG_RE.fullmatch(tag):
        raise ValueError(f"backup_tag không hợp lệ: {tag!r}")
    return tag


def _validate_rel_path(
    raw_path: Any,
    base_dir: str,
    label: str,
    reject_protected: bool = False,
) -> str:
    """Validate and normalize a relative path, rejecting traversal, absolute, or protected paths."""
    if not isinstance(raw_path, str) or "\x00" in raw_path:
        raise ValueError(f"Đường dẫn không hợp lệ trong {label}: {raw_path!r}")

    raw_norm = raw_path.replace("\\", "/").strip()
    if not raw_norm or raw_norm.startswith("/") or ":" in raw_norm or os.path.isabs(raw_path):
        raise ValueError(f"Đường dẫn tuyệt đối hoặc ổ đĩa không được phép trong {label}: {raw_path!r}")

    norm = normalize_rel_path(raw_norm)
    if not norm or norm == "." or any(part in ("", ".", "..") for part in norm.split("/")):
        raise ValueError(f"Đường dẫn vượt cấp hoặc không hợp lệ trong {label}: {raw_path!r}")

    real_base = os.path.realpath(base_dir)
    target = os.path.realpath(os.path.join(real_base, *norm.split("/")))
    if target == real_base or os.path.commonpath([real_base, target]) != real_base:
        raise ValueError(f"Đường dẫn thoát khỏi thư mục gốc trong {label}: {raw_path!r}")

    if reject_protected and is_protected_path(norm):
        raise ValueError(f"Đường dẫn được bảo vệ không được phép trong {label}: {raw_path!r}")

    return norm


def build_swap_plan(
    base_dir: str,
    staged: StagedUpdate,
    old_manifest: Optional[dict[str, Any]],
    relaunch_cmd: Optional[list[str]] = None,
    parent_pid: Optional[int] = None,
    backup_tag: Optional[str] = None,
) -> dict[str, Any]:
    """Build a validated swap plan dict for the out-of-process PowerShell updater."""
    app_dir = os.path.abspath(base_dir)

    copy_files: list[dict[str, Any]] = []
    for item in staged.copy_files:
        if not isinstance(item, dict) or "path" not in item:
            raise ValueError(f"Mục copy_files không hợp lệ: {item!r}")
        norm = _validate_rel_path(item["path"], app_dir, "copy_files")
        if is_protected_path(norm):
            continue
        size = item.get("size")
        sha256 = item.get("sha256")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ValueError(f"Kích thước tệp không hợp lệ cho {norm}: {size!r}")
        if not isinstance(sha256, str) or not sha256:
            raise ValueError(f"SHA-256 không hợp lệ cho {norm}: {sha256!r}")
        copy_files.append({**item, "path": norm})

    new_paths = {item["path"] for item in copy_files}

    old_files = (old_manifest or {}).get("files") or {}
    if not isinstance(old_files, dict):
        raise ValueError("old_manifest.files phải là JSON object.")

    old_paths = {_validate_rel_path(p, app_dir, "old_manifest") for p in old_files.keys()}
    delete_files = sorted(
        p for p in old_paths - new_paths
        if p and not is_protected_path(p)
    )
    forbidden_deletes = [p for p in delete_files if p.lower() in _CRITICAL_DELETE_BLOCKSET]
    if forbidden_deletes:
        raise ValueError(f"Kế hoạch cập nhật không được phép xóa tệp khởi động cốt lõi: {', '.join(forbidden_deletes)}")

    tag = _validate_backup_tag(backup_tag) if backup_tag is not None else time.strftime("%Y%m%d_%H%M%S")
    backup_root = os.path.join(app_dir, ".update_backup")
    backup_dir = os.path.join(backup_root, tag)

    relaunch_exe: Optional[str] = None
    relaunch_args: list[str] = []
    if relaunch_cmd:
        exe = relaunch_cmd[0]
        if not os.path.isabs(exe) and ("/" in exe or "\\" in exe):
            exe = os.path.abspath(os.path.join(app_dir, exe))
        relaunch_exe = exe
        if len(relaunch_cmd) > 1:
            relaunch_args = list(relaunch_cmd[1:])

    return {
        "parent_pid": int(os.getpid() if parent_pid is None else parent_pid),
        "app_dir": app_dir,
        "extracted_dir": os.path.abspath(staged.extracted_dir),
        "staging_dir": os.path.abspath(staged.staging_dir),
        "backup_root": os.path.abspath(backup_root),
        "backup_dir": os.path.abspath(backup_dir),
        "state_path": os.path.abspath(os.path.join(app_dir, STATE_FILENAME)),
        "commit_sha": staged.commit_sha,
        "etag": staged.etag,
        "copy_files": copy_files,
        "delete_files": delete_files,
        "relaunch_exe": relaunch_exe,
        "relaunch_args": relaunch_args,
        "cooldown_seconds": 3600,
    }


def render_apply_script() -> str:
    """Render the detached PowerShell 5.1 atomic swap and rollback script (pure ASCII)."""
    ps_protected = ", ".join("'" + p.replace("'", "''") + "'" for p in PROTECTED_PREFIXES)
    ps_critical = ", ".join("'" + p.lower().replace("'", "''") + "'" for p in CRITICAL_BOOTSTRAP_FILES)
    return (
        r"""param(
    [Parameter(Mandatory=$true)][string]$PlanPath
)

$ErrorActionPreference = 'Stop'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$protectedPrefixes = @("""
        + ps_protected
        + r""")
$criticalDeleteFiles = @("""
        + ps_critical
        + r""")

function Read-JsonFile([string]$p) {
    $raw = [System.IO.File]::ReadAllText($p, [System.Text.Encoding]::UTF8)
    return ($raw | ConvertFrom-Json)
}

function Write-JsonFile([string]$p, $obj) {
    $parent = Split-Path -Parent $p
    if ($parent -and -not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $json = $obj | ConvertTo-Json -Depth 6
    $tmp = "$p.tmp"
    [System.IO.File]::WriteAllText($tmp, $json, $utf8NoBom)
    Move-Item -LiteralPath $tmp -Destination $p -Force
}

function Join-RelPath([string]$root, [string]$rel) {
    $parts = $rel.Split('/')
    $cur = $root
    foreach ($part in $parts) {
        $cur = Join-Path $cur $part
    }
    return $cur
}

function Assert-SafeRelPath([string]$root, [string]$rawRel, [string]$label) {
    if ([string]::IsNullOrWhiteSpace($rawRel) -or ($rawRel.IndexOf([char]0) -ge 0)) {
        throw "Invalid empty path in $label"
    }
    $norm = $rawRel.Replace('\', '/').Trim()
    if ($norm.StartsWith('/') -or $norm.Contains(':') -or [System.IO.Path]::IsPathRooted($rawRel)) {
        throw "Unsafe absolute or drive path in ${label}: $rawRel"
    }
    while ($norm.StartsWith('./')) {
        $norm = $norm.Substring(2)
    }
    $norm = $norm.TrimEnd('/')
    if ([string]::IsNullOrEmpty($norm) -or $norm -eq '.') {
        throw "Invalid relative path in ${label}: $rawRel"
    }
    foreach ($seg in $norm.Split('/')) {
        if ([string]::IsNullOrEmpty($seg) -or $seg -eq '.' -or $seg -eq '..') {
            throw "Path traversal or empty segment in ${label}: $rawRel"
        }
    }
    $low = $norm.ToLowerInvariant()
    foreach ($prefix in $protectedPrefixes) {
        $p = $prefix.ToLowerInvariant()
        if ($low -eq $p -or $low.StartsWith("$p/")) {
            throw "Protected path rejected in ${label}: $rawRel"
        }
    }
    $rootFull = [System.IO.Path]::GetFullPath($root).TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
    $relNative = $norm.Replace('/', [System.IO.Path]::DirectorySeparatorChar)
    $combined = [System.IO.Path]::GetFullPath((Join-Path $root $relNative))
    if (-not $combined.StartsWith($rootFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Path escapes root in ${label}: $rawRel"
    }
    return $norm
}

$plan = Read-JsonFile $PlanPath

if ($plan.parent_pid -and [int]$plan.parent_pid -gt 0) {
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

$prevInstalledCommit = $null
$prevEtag = $null
$prevRequirementsSha256 = $null
if ($statePath -and (Test-Path -LiteralPath $statePath)) {
    try {
        $prev = Read-JsonFile $statePath
        if ($prev.PSObject.Properties.Name -contains 'installed_commit') { $prevInstalledCommit = $prev.installed_commit }
        if ($prev.PSObject.Properties.Name -contains 'etag') { $prevEtag = $prev.etag }
        if ($prev.PSObject.Properties.Name -contains 'requirements_sha256') { $prevRequirementsSha256 = $prev.requirements_sha256 }
    } catch {}
}

$stateObj = $null
try {
    $validatedCopyItems = New-Object System.Collections.Generic.List[object]
    if ($null -ne $plan.copy_files) {
        foreach ($item in @($plan.copy_files)) {
            if ($null -eq $item) { continue }
            $safeRel = Assert-SafeRelPath $appDir ([string]$item.path) "copy_files"
            [void]$validatedCopyItems.Add(@{
                rel = $safeRel
                size = [int64]$item.size
                sha256 = [string]$item.sha256
            })
        }
    }

    $validatedDeletes = New-Object System.Collections.Generic.List[string]
    if ($null -ne $plan.delete_files) {
        foreach ($del in @($plan.delete_files)) {
            if ($null -eq $del) { continue }
            $safeDel = Assert-SafeRelPath $appDir ([string]$del) "delete_files"
            if ($criticalDeleteFiles -contains $safeDel.ToLowerInvariant()) {
                throw "Refusing to delete critical bootstrap file: $safeDel"
            }
            [void]$validatedDeletes.Add($safeDel)
        }
    }

    New-Item -ItemType Directory -Path $backupDir -Force | Out-Null

    $backedSet = New-Object System.Collections.Generic.HashSet[string]([System.StringComparer]::OrdinalIgnoreCase)

    foreach ($item in $validatedCopyItems) {
        $rel = $item.rel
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

    foreach ($rel in $validatedDeletes) {
        $dst = Join-RelPath $appDir $rel
        if ((Test-Path -LiteralPath $dst) -and $backedSet.Add($rel)) {
            $bak = Join-RelPath $backupDir $rel
            New-Item -ItemType Directory -Path (Split-Path -Parent $bak) -Force | Out-Null
            Copy-Item -LiteralPath $dst -Destination $bak -Force
            [void]$backedUp.Add($rel)
        }
    }

    foreach ($item in $validatedCopyItems) {
        $rel = $item.rel
        $src = Join-RelPath $extractedDir $rel
        $dst = Join-RelPath $appDir $rel
        New-Item -ItemType Directory -Path (Split-Path -Parent $dst) -Force | Out-Null
        Copy-Item -LiteralPath $src -Destination $dst -Force

        $fi = Get-Item -LiteralPath $dst -Force
        if ($fi.Length -ne $item.size) {
            throw "Size mismatch after copy for ${rel}: $($fi.Length) != $($item.size)"
        }
        $actualHash = (Get-FileHash -LiteralPath $dst -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualHash -ne $item.sha256.ToLowerInvariant()) {
            throw "SHA256 mismatch after copy for ${rel}"
        }
    }

    foreach ($rel in $validatedDeletes) {
        $targetDel = Join-RelPath $appDir $rel
        if (Test-Path -LiteralPath $targetDel) {
            Remove-Item -LiteralPath $targetDel -Force
        }
    }

    $stateObj = @{
        installed_commit = [string]$plan.commit_sha
        etag = $plan.etag
        last_checked_at = [double]([DateTimeOffset]::UtcNow.ToUnixTimeSeconds())
        last_check_status = "updated"
        requirements_sha256 = $prevRequirementsSha256
        pending_post_update = $true
        last_error = $null
        failed_commit_cooldown = @{ commit = $null; until = 0.0 }
    }
    Write-JsonFile $statePath $stateObj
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

    $cooldownSec = 3600
    if ($plan.cooldown_seconds) { $cooldownSec = [int]$plan.cooldown_seconds }
    $failState = @{
        installed_commit = $prevInstalledCommit
        etag = $prevEtag
        last_checked_at = [double]([DateTimeOffset]::UtcNow.ToUnixTimeSeconds())
        last_check_status = "error"
        requirements_sha256 = $prevRequirementsSha256
        pending_post_update = $false
        last_error = "Rollback sau loi cap nhat: $errMsg"
        failed_commit_cooldown = @{
            commit = [string]$plan.commit_sha
            until = [double]([DateTimeOffset]::UtcNow.ToUnixTimeSeconds() + $cooldownSec)
        }
    }
    Write-JsonFile $statePath $failState
    [Console]::Error.WriteLine($errMsg)
    exit 1
}

if ($plan.staging_dir -and (Test-Path -LiteralPath ([string]$plan.staging_dir))) {
    Remove-Item -LiteralPath ([string]$plan.staging_dir) -Recurse -Force -ErrorAction SilentlyContinue
}
if ($plan.backup_root -and (Test-Path -LiteralPath ([string]$plan.backup_root))) {
    $backupDirNorm = [System.IO.Path]::GetFullPath($backupDir).TrimEnd('\', '/')
    $oldBackups = Get-ChildItem -LiteralPath ([string]$plan.backup_root) -Directory |
        Where-Object { [System.IO.Path]::GetFullPath($_.FullName).TrimEnd('\', '/') -ine $backupDirNorm } |
        Sort-Object Name -Descending
    foreach ($ob in $oldBackups) {
        if ($ob -and $ob.FullName) {
            Remove-Item -LiteralPath $ob.FullName -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

if ($plan.relaunch_exe) {
    try {
        $argList = @()
        if ($plan.relaunch_args) {
            foreach ($a in @($plan.relaunch_args)) {
                $s = [string]$a
                if ($s -match '[\s"]') {
                    $s = '"' + $s.Replace('"', '\"') + '"'
                }
                $argList += $s
            }
        }
        if ($argList.Count -gt 0) {
            Start-Process -FilePath ([string]$plan.relaunch_exe) -ArgumentList $argList -WorkingDirectory $appDir
        } else {
            Start-Process -FilePath ([string]$plan.relaunch_exe) -WorkingDirectory $appDir
        }
    }
    catch {
        $relaunchErr = $_.Exception.Message
        $stateObj.last_checked_at = [double]([DateTimeOffset]::UtcNow.ToUnixTimeSeconds())
        $stateObj.last_error = "Khong khoi dong lai duoc ung dung sau cap nhat: $relaunchErr"
        Write-JsonFile $statePath $stateObj
        [Console]::Error.WriteLine($relaunchErr)
        exit 1
    }
}
exit 0
"""
    )


def _validate_plan_for_launch(plan: dict[str, Any]) -> None:
    """Validate swap plan entries before writing swap_plan.json or spawning PowerShell."""
    if not isinstance(plan, dict):
        raise ValueError("plan phải là dict.")
    app_dir = plan.get("app_dir")
    if not isinstance(app_dir, str) or not app_dir.strip():
        raise ValueError("plan.app_dir không hợp lệ.")

    copy_files = plan.get("copy_files") or []
    if not isinstance(copy_files, list):
        raise ValueError("plan.copy_files phải là list.")
    for item in copy_files:
        if not isinstance(item, dict) or "path" not in item:
            raise ValueError(f"Mục copy_files không hợp lệ: {item!r}")
        _validate_rel_path(item["path"], app_dir, "copy_files", reject_protected=True)

    delete_files = plan.get("delete_files") or []
    if not isinstance(delete_files, list):
        raise ValueError("plan.delete_files phải là list.")
    for rel in delete_files:
        norm_del = _validate_rel_path(rel, app_dir, "delete_files", reject_protected=True)
        if norm_del.lower() in _CRITICAL_DELETE_BLOCKSET:
            raise ValueError(f"Kế hoạch cập nhật không được phép xóa tệp khởi động cốt lõi: {norm_del}")


def launch_apply_helper(
    plan: dict[str, Any],
    helper_dir: Optional[str] = None,
    spawn: Callable[..., Any] = subprocess.Popen,
) -> tuple[str, str]:
    """Write swap_plan.json and apply_update.ps1 to temp dir and spawn detached PowerShell."""
    _validate_plan_for_launch(plan)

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

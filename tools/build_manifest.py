import argparse
import json
import os
import subprocess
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
    if os.path.exists(os.path.join(base_dir, ".git")):
        try:
            proc = subprocess.run(
                ["git", "-C", base_dir, "ls-files", "-z"],
                capture_output=True,
                check=True,
            )
            tracked: list[str] = []
            for raw in proc.stdout.decode("utf-8", errors="surrogateescape").split("\0"):
                if not raw:
                    continue
                rel = normalize_rel_path(raw)
                if not rel or rel == MANIFEST_FILENAME or is_repo_ignored_path(rel):
                    continue
                full = os.path.join(base_dir, *rel.split("/"))
                if os.path.isfile(full):
                    tracked.append(rel)
            return sorted(set(tracked))
        except Exception:
            pass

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

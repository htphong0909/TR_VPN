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
        self._bio.close()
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
        self.assertFalse(os.path.exists(os.path.join(staging_root, "sha_slip")))


if __name__ == "__main__":
    unittest.main()

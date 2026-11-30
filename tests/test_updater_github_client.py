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

    def test_fetch_remote_tree_rejects_malformed_tree_entries(self):
        bad_payloads = [
            {"sha": "commit123", "truncated": False, "tree": [{"path": "main_app.py", "type": "blob", "sha": "abc", "size": None}]},
            {"sha": "commit123", "truncated": False, "tree": ["not-a-dict"]},
            {"sha": "commit123", "truncated": False, "tree": [{"path": "main_app.py", "type": "blob", "sha": "abc", "size": -1}]},
            {"sha": "commit123", "truncated": False, "tree": [{"path": "../evil.py", "type": "blob", "sha": "abc", "size": 5}]},
            {"sha": "../evil_commit", "truncated": False, "tree": []},
        ]
        for body in bad_payloads:
            raw = json.dumps(body).encode("utf-8")
            with self.assertRaises(GitHubUnavailableError):
                fetch_remote_tree(
                    "htphong0909/TR_VPN",
                    opener=lambda req, timeout=0, raw=raw: _FakeResp(raw),
                )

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

    def test_evaluate_sync_needed_detects_missing_and_mismatched_blobs_on_same_commit(self):
        data = b"print('v1')\n"
        blob = _git_blob_sha1(data)
        tree = GitTreeResult(status="ok", commit_sha="sha_v1", etag='"e1"', blobs={"main_app.py": {"sha": blob, "size": len(data)}})
        state = {"installed_commit": "sha_v1", "failed_commit_cooldown": {"commit": None, "until": 0.0}}
        manifest_null_files = {"files": None}

        needed, reason = evaluate_sync_needed(self.base_dir, manifest_null_files, state, IntegrityReport(ok=True), tree)
        self.assertTrue(needed)
        self.assertEqual(reason, "missing_blob:main_app.py")

        with open(os.path.join(self.base_dir, "main_app.py"), "wb") as f:
            f.write(b"print('vx')\n")
        needed2, reason2 = evaluate_sync_needed(self.base_dir, manifest_null_files, state, IntegrityReport(ok=True), tree)
        self.assertTrue(needed2)
        self.assertEqual(reason2, "blob_mismatch:main_app.py")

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
        staged = download_and_verify_zip_to_staging(
            "htphong0909/TR_VPN",
            "sha_v2",
            tree,
            staging_root,
            opener=flaky_opener,
            required_files=("main_app.py", "update_manifest.json"),
        )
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
                required_files=("main_app.py", "update_manifest.json"),
            )
        self.assertFalse(os.path.exists(os.path.join(staging_root, "sha_bad")))

        # Zip-slip path traversal rejected
        slip_zip = _make_github_zip("TR_VPN-sha_slip", {"../evil.txt": b"boom"})
        with self.assertRaises(StagingVerificationError):
            download_and_verify_zip_to_staging(
                "htphong0909/TR_VPN", "sha_slip", bad_tree, staging_root,
                opener=lambda req, timeout=0: _FakeResp(slip_zip), max_retries=1,
                required_files=("main_app.py", "update_manifest.json"),
            )
        self.assertFalse(os.path.exists(os.path.join(staging_root, "sha_slip")))

    def test_download_rejects_layer4_manifest_mismatch_and_non_dict_manifest(self):
        app_bytes = b"print('v2')\n"
        staging_root = os.path.join(self.base_dir, ".update_staging")

        bad_manifest = json.dumps({
            "schema_version": 1,
            "files": {"main_app.py": {"size": len(app_bytes), "sha256": "0" * 64}},
        }).encode("utf-8")
        files_mismatch = {"main_app.py": app_bytes, "update_manifest.json": bad_manifest}
        tree_mismatch = GitTreeResult(
            status="ok",
            commit_sha="sha_l4_bad",
            etag='"e4"',
            blobs={rel: {"sha": _git_blob_sha1(val), "size": len(val)} for rel, val in files_mismatch.items()},
        )
        zip_mismatch = _make_github_zip("TR_VPN-sha_l4_bad", files_mismatch)
        with self.assertRaises(StagingVerificationError):
            download_and_verify_zip_to_staging(
                "htphong0909/TR_VPN", "sha_l4_bad", tree_mismatch, staging_root,
                opener=lambda req, timeout=0: _FakeResp(zip_mismatch), max_retries=1,
                required_files=("main_app.py", "update_manifest.json"),
            )
        self.assertFalse(os.path.exists(os.path.join(staging_root, "sha_l4_bad")))

        list_manifest = b"[1, 2]"
        files_list = {"main_app.py": app_bytes, "update_manifest.json": list_manifest}
        tree_list = GitTreeResult(
            status="ok",
            commit_sha="sha_l4_list",
            etag='"e5"',
            blobs={rel: {"sha": _git_blob_sha1(val), "size": len(val)} for rel, val in files_list.items()},
        )
        zip_list = _make_github_zip("TR_VPN-sha_l4_list", files_list)
        with self.assertRaises(StagingVerificationError):
            download_and_verify_zip_to_staging(
                "htphong0909/TR_VPN", "sha_l4_list", tree_list, staging_root,
                opener=lambda req, timeout=0: _FakeResp(zip_list), max_retries=1,
                required_files=("main_app.py", "update_manifest.json"),
            )
        self.assertFalse(os.path.exists(os.path.join(staging_root, "sha_l4_list")))

    def test_download_fails_fast_when_remote_blobs_empty_and_ignores_backslash_dirs(self):
        staging_root = os.path.join(self.base_dir, ".update_staging")
        called = {"n": 0}
        def fail_if_called(req, timeout=0):
            called["n"] += 1
            return _FakeResp(b"")

        empty_tree = GitTreeResult(status="ok", commit_sha="sha_empty", etag='"e0"', blobs={})
        with self.assertRaises(StagingVerificationError):
            download_and_verify_zip_to_staging(
                "htphong0909/TR_VPN", "sha_empty", empty_tree, staging_root,
                opener=fail_if_called, max_retries=1,
            )
        self.assertEqual(called["n"], 0)

        # Windows backslash directory entry in ZIP is ignored cleanly
        app_bytes = b"print('ok')\n"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("TR_VPN-sha_dir\\sub\\", b"")
            zf.writestr("TR_VPN-sha_dir/sub/mod.py", app_bytes)
        tree_dir = GitTreeResult(
            status="ok",
            commit_sha="sha_dir",
            etag='"ed"',
            blobs={"sub/mod.py": {"sha": _git_blob_sha1(app_bytes), "size": len(app_bytes)}},
        )
        staged = download_and_verify_zip_to_staging(
            "htphong0909/TR_VPN", "sha_dir", tree_dir, staging_root,
            opener=lambda req, timeout=0: _FakeResp(buf.getvalue()), max_retries=1,
            required_files=(),
        )
        self.assertTrue(os.path.isfile(os.path.join(staged.extracted_dir, "sub", "mod.py")))

    def test_download_rejects_extra_unverified_file_not_in_tree_blobs(self):
        app_bytes = b"print('v2')\n"
        tree = GitTreeResult(
            status="ok",
            commit_sha="sha_extra",
            etag='"e6"',
            blobs={"main_app.py": {"sha": _git_blob_sha1(app_bytes), "size": len(app_bytes)}},
        )
        zip_with_extra = _make_github_zip("TR_VPN-sha_extra", {
            "main_app.py": app_bytes,
            "extra_evil.py": b"import os\n",
        })
        staging_root = os.path.join(self.base_dir, ".update_staging")
        with self.assertRaises(StagingVerificationError):
            download_and_verify_zip_to_staging(
                "htphong0909/TR_VPN", "sha_extra", tree, staging_root,
                opener=lambda req, timeout=0: _FakeResp(zip_with_extra), max_retries=1,
                required_files=("main_app.py",),
            )
        self.assertFalse(os.path.exists(os.path.join(staging_root, "sha_extra")))

    def test_download_rejects_unsafe_commit_sha_without_touching_outside_dir(self):
        outside_dir = os.path.join(self.base_dir, "outside")
        os.makedirs(outside_dir, exist_ok=True)
        sentinel = os.path.join(outside_dir, "keep.txt")
        with open(sentinel, "wb") as f:
            f.write(b"important")

        staging_root = os.path.join(self.base_dir, ".update_staging")
        app_bytes = b"print('v2')\n"
        tree = GitTreeResult(
            status="ok",
            commit_sha="sha_v2",
            etag='"e2"',
            blobs={"main_app.py": {"sha": _git_blob_sha1(app_bytes), "size": len(app_bytes)}},
        )

        for bad_sha in ("../outside", "..", ".", "a/b", "a:b", ""):
            with self.assertRaises(StagingVerificationError):
                download_and_verify_zip_to_staging(
                    "htphong0909/TR_VPN", bad_sha, tree, staging_root,
                    opener=lambda req, timeout=0: _FakeResp(b""), max_retries=1,
                )
        self.assertTrue(os.path.isfile(sentinel))

    def test_download_rejects_retry_exhaustion_crc_failure_and_non_zip(self):
        app_bytes = b"print('v2')\n" * 20
        zip_bytes = _make_github_zip("TR_VPN-sha_v2", {"main_app.py": app_bytes})
        tree = GitTreeResult(
            status="ok",
            commit_sha="sha_retry",
            etag='"e7"',
            blobs={"main_app.py": {"sha": _git_blob_sha1(app_bytes), "size": len(app_bytes)}},
        )
        staging_root = os.path.join(self.base_dir, ".update_staging")

        attempts = {"n": 0}
        def always_truncated(req, timeout=0):
            attempts["n"] += 1
            return _FakeResp(zip_bytes[:10], headers={"Content-Length": str(len(zip_bytes))})

        with self.assertRaises(StagingVerificationError):
            download_and_verify_zip_to_staging(
                "htphong0909/TR_VPN", "sha_retry", tree, staging_root,
                opener=always_truncated, max_retries=2,
                required_files=("main_app.py",),
            )
        self.assertEqual(attempts["n"], 2)

        # Non-ZIP payload
        with self.assertRaises(StagingVerificationError):
            download_and_verify_zip_to_staging(
                "htphong0909/TR_VPN", "sha_nonzip", tree, staging_root,
                opener=lambda req, timeout=0: _FakeResp(b"not a zip archive"), max_retries=1,
                required_files=("main_app.py",),
            )

        # Corrupt CRC-32 inside a stored ZIP entry
        raw_buf = io.BytesIO()
        with zipfile.ZipFile(raw_buf, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("TR_VPN-sha_crc/main_app.py", b"hello-world-payload")
        corrupt_zip = bytearray(raw_buf.getvalue())
        idx = corrupt_zip.index(b"hello-world-payload")
        corrupt_zip[idx] ^= 0xFF
        with self.assertRaises(StagingVerificationError):
            download_and_verify_zip_to_staging(
                "htphong0909/TR_VPN", "sha_crc", tree, staging_root,
                opener=lambda req, timeout=0: _FakeResp(bytes(corrupt_zip)), max_retries=1,
                required_files=("main_app.py",),
            )

    def test_download_rejects_incomplete_remote_repo_like_license_only(self):
        staging_root = os.path.join(self.base_dir, ".update_staging")
        license_bytes = b"Apache License 2.0\n"
        license_only_tree = GitTreeResult(
            status="ok",
            commit_sha="e8fa19a81bfc20ec16f9d71a7f141680533c9ddc",
            etag='"e-license"',
            blobs={"LICENSE": {"sha": _git_blob_sha1(license_bytes), "size": len(license_bytes)}},
        )
        downloads = {"n": 0}
        def count_opener(req, timeout=0):
            downloads["n"] += 1
            return _FakeResp(_make_github_zip("TR_VPN-e8fa", {"LICENSE": license_bytes}))

        with self.assertRaises(StagingVerificationError):
            download_and_verify_zip_to_staging(
                "htphong0909/TR_VPN",
                license_only_tree.commit_sha,
                license_only_tree,
                staging_root,
                opener=count_opener,
                max_retries=1,
            )
        self.assertEqual(downloads["n"], 0)


if __name__ == "__main__":
    unittest.main()

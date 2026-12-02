import hashlib
import json
import os
import sys
import tempfile
import unittest
import zlib
from unittest.mock import MagicMock, patch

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
        with open(exe_path, "rb") as f:
            self.assertEqual(f.read(), real_exe)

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

    def test_verify_runtime_health_fresh_none_state_records_sha_without_pip(self):
        for rel in ("runtime/python.exe", "runtime/pythonw.exe", "runtime/python312.dll", "runtime/python312._pth"):
            self._write_file(rel, b"dummy")
        req_meta = self._write_file("requirements.txt", b"fastapi>=0.115.0\n")

        state = {"requirements_sha256": None}
        runner = MagicMock()
        rep = verify_runtime_health(
            self.base_dir,
            state,
            repair_pip=True,
            runner=runner,
            finder=lambda _: object(),
        )
        self.assertTrue(rep.ok)
        self.assertFalse(rep.pip_repaired)
        self.assertEqual(state["requirements_sha256"], req_meta["sha256"])
        runner.assert_not_called()

    def test_verify_runtime_health_invalidates_import_caches_before_post_pip_recheck(self):
        for rel in ("runtime/python.exe", "runtime/pythonw.exe", "runtime/python312.dll", "runtime/python312._pth"):
            self._write_file(rel, b"dummy")
        req_meta = self._write_file("requirements.txt", b"fastapi>=0.115.0\n")

        state = {"requirements_sha256": req_meta["sha256"]}
        httpx_calls = 0

        with patch("importlib.invalidate_caches") as mock_invalidate:
            def fake_finder(mod: str):
                nonlocal httpx_calls
                if mod == "httpx":
                    httpx_calls += 1
                    if httpx_calls == 1:
                        return None
                    self.assertEqual(mock_invalidate.call_count, 1)
                return object()

            runner = MagicMock(return_value=MagicMock(returncode=0, stderr=""))
            rep = verify_runtime_health(
                self.base_dir,
                state,
                repair_pip=True,
                runner=runner,
                finder=fake_finder,
            )

        self.assertTrue(rep.ok)
        self.assertTrue(rep.pip_repaired)
        self.assertEqual(httpx_calls, 2)
        runner.assert_called_once()
        mock_invalidate.assert_called_once()

    def test_verify_runtime_health_handles_loaded_module_with_none_spec_like_clr(self):
        import importlib.util
        import sys
        import types

        for rel in ("runtime/python.exe", "runtime/pythonw.exe", "runtime/python312.dll", "runtime/python312._pth"):
            self._write_file(rel, b"dummy")
        req_meta = self._write_file("requirements.txt", b"pythonnet>=3.0.3\n")
        state = {"requirements_sha256": req_meta["sha256"]}

        fake_clr = types.ModuleType("clr")
        fake_clr.__spec__ = None
        loaded_ok = types.ModuleType("fastapi")
        loaded_ok.__spec__ = None

        runner = MagicMock()
        with patch.dict(sys.modules, {"clr": fake_clr}), \
             patch("core.updater.integrity.REQUIRED_IMPORT_MODULES", ("clr", "fastapi")), \
             patch.object(sys, "modules", {**sys.modules, "clr": fake_clr, "fastapi": loaded_ok}):
            rep = verify_runtime_health(
                self.base_dir,
                state,
                repair_pip=True,
                runner=runner,
                finder=importlib.util.find_spec,
            )
        self.assertTrue(rep.ok, f"Unexpected runtime failure: {rep}")
        self.assertEqual(rep.missing_packages, [])
        runner.assert_not_called()

        # Genuine missing module not in sys.modules and not on sys.path still fails
        runner_missing = MagicMock()
        with patch("core.updater.integrity.REQUIRED_IMPORT_MODULES", ("definitely_missing_xyz_pkg",)):
            rep_missing = verify_runtime_health(
                self.base_dir,
                state,
                repair_pip=False,
                runner=runner_missing,
                finder=importlib.util.find_spec,
            )
        self.assertFalse(rep_missing.ok)
        self.assertEqual(rep_missing.missing_packages, ["definitely_missing_xyz_pkg"])


if __name__ == "__main__":
    unittest.main()

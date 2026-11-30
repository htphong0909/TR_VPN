import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.common import CREATE_NO_WINDOW
from core.updater.apply import build_swap_plan, launch_apply_helper, render_apply_script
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

    def _read_bytes(self, root: str, rel: str) -> bytes:
        full = os.path.join(root, *rel.split("/"))
        with open(full, "rb") as f:
            return f.read()

    def _read_json(self, root: str, rel: str) -> dict:
        full = os.path.join(root, *rel.split("/"))
        with open(full, "r", encoding="utf-8-sig") as f:
            return json.load(f)

    def test_powershell_swap_preserves_protected_files_deletes_stale_and_updates_state(self):
        self._write(self.app_dir, "main_app.py", b"old_app\n")
        self._write(self.app_dir, "obsolete.py", b"remove_me\n")
        cfg_bytes = b'{"last_connected": "kr-saved", "blacklist": {}}\n'
        self._write(self.app_dir, "config.json", cfg_bytes)
        self._write(self.app_dir, "runtime/python.exe", b"KEEP_RUNTIME")
        self._write(self.app_dir, "bin_ovpn/active_connection.ovpn", b"client\n")
        self._write(self.app_dir, ".update_backup/20261128_000000/old.txt", b"stale_bak")
        self._write(
            self.app_dir,
            "update_state.json",
            json.dumps({
                "installed_commit": "commit_v1",
                "etag": '"etag-1"',
                "requirements_sha256": "reqhash123",
            }).encode("utf-8"),
        )

        new_app = self._write(self.extracted_dir, "main_app.py", b"new_app_v2\n")
        new_init = self._write(self.extracted_dir, "core/__init__.py", b"")
        new_mod = self._write(self.extracted_dir, "core/new_mod.py", b"X = 2\n")
        staged = StagedUpdate(
            commit_sha="commit_v2",
            etag='"etag-2"',
            staging_dir=self.staging_dir,
            extracted_dir=self.extracted_dir,
            copy_files=[
                {"path": "main_app.py", **new_app},
                {"path": "core/__init__.py", **new_init},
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
        self.assertEqual(self._read_bytes(self.app_dir, "main_app.py"), b"new_app_v2\n")
        self.assertEqual(self._read_bytes(self.app_dir, "core/__init__.py"), b"")
        self.assertEqual(self._read_bytes(self.app_dir, "core/new_mod.py"), b"X = 2\n")
        self.assertFalse(os.path.exists(os.path.join(self.app_dir, "obsolete.py")))
        self.assertEqual(self._read_bytes(self.app_dir, "config.json"), cfg_bytes)
        self.assertEqual(self._read_bytes(self.app_dir, "runtime/python.exe"), b"KEEP_RUNTIME")
        self.assertEqual(self._read_bytes(self.app_dir, "bin_ovpn/active_connection.ovpn"), b"client\n")
        self.assertFalse(os.path.exists(self.staging_dir))
        self.assertFalse(os.path.exists(os.path.join(self.app_dir, ".update_backup", "20261128_000000")))
        self.assertTrue(os.path.isdir(os.path.join(self.app_dir, ".update_backup", "20261129_210000")))

        state_bytes = self._read_bytes(self.app_dir, "update_state.json")
        self.assertFalse(state_bytes.startswith(b"\xef\xbb\xbf"))
        state = json.loads(state_bytes.decode("utf-8"))
        self.assertEqual(state["installed_commit"], "commit_v2")
        self.assertEqual(state["etag"], '"etag-2"')
        self.assertEqual(state["last_check_status"], "updated")
        self.assertEqual(state["requirements_sha256"], "reqhash123")
        self.assertTrue(state["pending_post_update"])
        self.assertIsNone(state["last_error"])
        self.assertEqual(state["failed_commit_cooldown"], {"commit": None, "until": 0})

    def test_powershell_swap_auto_rolls_back_and_sets_cooldown_on_post_copy_mismatch(self):
        self._write(self.app_dir, "main_app.py", b"original_safe_app\n")
        self._write(self.app_dir, "obsolete.py", b"still_needed_on_rollback\n")
        self._write(
            self.app_dir,
            "update_state.json",
            json.dumps({
                "installed_commit": "commit_v1",
                "etag": '"etag-1"',
                "requirements_sha256": "req-keep",
            }).encode("utf-8"),
        )
        self._write(self.extracted_dir, "main_app.py", b"corrupt_replacement\n")
        brand_new_bytes = b"remove_on_rollback\n"
        self._write(self.extracted_dir, "brand_new.py", brand_new_bytes)

        staged = StagedUpdate(
            commit_sha="commit_bad",
            etag='"etag-bad"',
            staging_dir=self.staging_dir,
            extracted_dir=self.extracted_dir,
            copy_files=[
                {"path": "brand_new.py", "size": len(brand_new_bytes), "sha256": hashlib.sha256(brand_new_bytes).hexdigest()},
                {"path": "main_app.py", "size": 999, "sha256": "0" * 64},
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
        self.assertEqual(self._read_bytes(self.app_dir, "main_app.py"), b"original_safe_app\n")
        self.assertEqual(self._read_bytes(self.app_dir, "obsolete.py"), b"still_needed_on_rollback\n")
        self.assertFalse(os.path.exists(os.path.join(self.app_dir, "brand_new.py")))

        state_bytes = self._read_bytes(self.app_dir, "update_state.json")
        self.assertFalse(state_bytes.startswith(b"\xef\xbb\xbf"))
        state = json.loads(state_bytes.decode("utf-8"))
        self.assertEqual(state["installed_commit"], "commit_v1")
        self.assertEqual(state["etag"], '"etag-1"')
        self.assertEqual(state["requirements_sha256"], "req-keep")
        self.assertEqual(state["last_check_status"], "error")
        self.assertFalse(state["pending_post_update"])
        self.assertEqual(state["failed_commit_cooldown"]["commit"], "commit_bad")
        self.assertGreater(state["failed_commit_cooldown"]["until"], 0)
        self.assertTrue(bool(state["last_error"]))

    def test_build_swap_plan_filters_protected_paths_and_rejects_unsafe_paths(self):
        new_app = self._write(self.extracted_dir, "main_app.py", b"v2\n")
        staged = StagedUpdate(
            commit_sha="commit_v2",
            etag='"e2"',
            staging_dir=self.staging_dir,
            extracted_dir=self.extracted_dir,
            copy_files=[
                {"path": "./main_app.py", **new_app},
                {"path": "config.json", "size": 2, "sha256": "a" * 64},
                {"path": "runtime/python.exe", "size": 2, "sha256": "b" * 64},
            ],
            new_manifest=None,
        )
        old_manifest = {
            "files": {
                "main_app.py": {},
                "stale.py": {},
                "config.json": {},
                "update_state.json": {},
                "runtime/python.exe": {},
                "bin_ovpn/active_connection.ovpn": {},
                ".git/HEAD": {},
            }
        }
        plan = build_swap_plan(
            self.app_dir,
            staged,
            old_manifest,
            relaunch_cmd=["runtime/pythonw.exe", "main_app.py"],
            parent_pid=1234,
            backup_tag="tag_ok",
        )
        self.assertEqual([c["path"] for c in plan["copy_files"]], ["main_app.py"])
        self.assertEqual(plan["delete_files"], ["stale.py"])
        self.assertEqual(
            plan["relaunch_exe"],
            os.path.join(os.path.abspath(self.app_dir), "runtime", "pythonw.exe"),
        )
        self.assertEqual(plan["relaunch_args"], ["main_app.py"])
        self.assertEqual(plan["parent_pid"], 1234)

        bare_plan = build_swap_plan(
            self.app_dir,
            staged,
            old_manifest,
            relaunch_cmd=["pythonw.exe", "main_app.py"],
            parent_pid=0,
            backup_tag="tag_bare",
        )
        self.assertEqual(bare_plan["relaunch_exe"], "pythonw.exe")

        for bad_path in ("../evil.py", "a/../../evil.py", "/etc/passwd", "\\\\srv\\share\\x", "C:/evil.py", "C:rel.py", ".", ""):
            bad_staged = StagedUpdate(
                commit_sha="commit_v2",
                etag='"e2"',
                staging_dir=self.staging_dir,
                extracted_dir=self.extracted_dir,
                copy_files=[{"path": bad_path, "size": 1, "sha256": "a" * 64}],
                new_manifest=None,
            )
            with self.assertRaises(ValueError, msg=f"copy_files accepted {bad_path!r}"):
                build_swap_plan(self.app_dir, bad_staged, None, parent_pid=0)

            ok_staged = StagedUpdate(
                commit_sha="commit_v2",
                etag='"e2"',
                staging_dir=self.staging_dir,
                extracted_dir=self.extracted_dir,
                copy_files=[{"path": "main_app.py", **new_app}],
                new_manifest=None,
            )
            with self.assertRaises(ValueError, msg=f"old_manifest accepted {bad_path!r}"):
                build_swap_plan(self.app_dir, ok_staged, {"files": {bad_path: {}}}, parent_pid=0)

        for bad_tag in ("../outside", "a/b", "a\\b", "..", "."):
            with self.assertRaises(ValueError, msg=f"backup_tag accepted {bad_tag!r}"):
                build_swap_plan(self.app_dir, staged, None, parent_pid=0, backup_tag=bad_tag)

    def test_launch_helper_and_powershell_reject_unsafe_or_protected_plan_entries(self):
        self._write(self.app_dir, "config.json", b'{"keep": true}\n')
        self._write(self.app_dir, "runtime/python.exe", b"KEEP")
        outside_path = os.path.join(self.root, "outside.txt")
        self._write(self.extracted_dir, "main_app.py", b"new\n")

        base_plan = {
            "parent_pid": 0,
            "app_dir": self.app_dir,
            "extracted_dir": self.extracted_dir,
            "staging_dir": self.staging_dir,
            "backup_root": os.path.join(self.app_dir, ".update_backup"),
            "backup_dir": os.path.join(self.app_dir, ".update_backup", "t1"),
            "state_path": os.path.join(self.app_dir, "update_state.json"),
            "commit_sha": "c1",
            "etag": '"e1"',
            "copy_files": [],
            "delete_files": [],
            "relaunch_exe": None,
            "relaunch_args": [],
            "cooldown_seconds": 3600,
        }

        spawned = []
        def fail_if_spawned(*args, **kwargs):
            spawned.append(args)

        bad_copy_cases = [
            "../outside.txt",
            "C:/evil.txt",
            "/abs.txt",
            "config.json",
            "runtime/python.exe",
            "bin_ovpn/active_connection.ovpn",
        ]
        for bad_rel in bad_copy_cases:
            bad_plan = dict(base_plan)
            bad_plan["copy_files"] = [{"path": bad_rel, "size": 4, "sha256": hashlib.sha256(b"new\n").hexdigest()}]
            with self.assertRaises(ValueError):
                launch_apply_helper(bad_plan, helper_dir=os.path.join(self.root, "bad_h"), spawn=fail_if_spawned)
        for bad_rel in bad_copy_cases:
            bad_plan = dict(base_plan)
            bad_plan["delete_files"] = [bad_rel]
            with self.assertRaises(ValueError):
                launch_apply_helper(bad_plan, helper_dir=os.path.join(self.root, "bad_h"), spawn=fail_if_spawned)
        self.assertEqual(spawned, [])

        # Also verify PowerShell script itself rejects a crafted swap_plan.json with traversal / protected path
        for idx, crafted in enumerate([
            {"copy_files": [{"path": "../outside.txt", "size": 4, "sha256": hashlib.sha256(b"new\n").hexdigest()}], "delete_files": []},
            {"copy_files": [], "delete_files": ["config.json"]},
            {"copy_files": [{"path": "runtime/python.exe", "size": 4, "sha256": hashlib.sha256(b"new\n").hexdigest()}], "delete_files": []},
        ]):
            ps_dir = os.path.join(self.root, f"ps_reject_{idx}")
            os.makedirs(ps_dir, exist_ok=True)
            plan_path = os.path.join(ps_dir, "swap_plan.json")
            ps1_path = os.path.join(ps_dir, "apply_update.ps1")
            craft_plan = dict(base_plan, **crafted)
            with open(plan_path, "w", encoding="utf-8") as f:
                json.dump(craft_plan, f, indent=2)
            with open(ps1_path, "w", encoding="utf-8") as f:
                f.write(render_apply_script())
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps1_path, "-PlanPath", plan_path],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(os.path.exists(outside_path))
            self.assertEqual(self._read_bytes(self.app_dir, "config.json"), b'{"keep": true}\n')
            self.assertEqual(self._read_bytes(self.app_dir, "runtime/python.exe"), b"KEEP")

    def test_launch_apply_helper_writes_files_and_executes_real_powershell_in_temp(self):
        self._write(self.app_dir, "main_app.py", b"v1\n")
        new_app = self._write(self.extracted_dir, "main_app.py", b"v2_via_helper\n")
        marker_script = (
            b"import sys\n"
            b"with open('relaunch_marker.txt', 'w', encoding='utf-8') as f:\n"
            b"    f.write('|'.join(sys.argv[1:]))\n"
        )
        relaunch_meta = self._write(self.extracted_dir, "relaunch_check.py", marker_script)
        staged = StagedUpdate(
            commit_sha="commit_helper",
            etag='"etag-h"',
            staging_dir=self.staging_dir,
            extracted_dir=self.extracted_dir,
            copy_files=[
                {"path": "main_app.py", **new_app},
                {"path": "relaunch_check.py", **relaunch_meta},
            ],
            new_manifest=None,
        )
        pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        relaunch_exe = pythonw if os.path.isfile(pythonw) else sys.executable
        plan = build_swap_plan(
            self.app_dir,
            staged,
            old_manifest={"files": {"main_app.py": {}}},
            relaunch_cmd=[relaunch_exe, "-B", "relaunch_check.py", "arg with spaces"],
            parent_pid=0,
            backup_tag="20261129_210002",
        )

        # Render script must remain pure ASCII for Windows PowerShell 5.1 compatibility
        render_apply_script().encode("ascii")

        calls = []
        procs = []

        def spy_popen(cmd, **kwargs):
            calls.append((cmd, kwargs))
            p = subprocess.Popen(cmd, **kwargs)
            procs.append(p)
            return p

        fake_temp = os.path.join(self.root, "temp_base")
        os.makedirs(fake_temp, exist_ok=True)
        with mock.patch("core.updater.apply.tempfile.gettempdir", return_value=fake_temp):
            plan_path, script_path = launch_apply_helper(plan, spawn=spy_popen)

        expected_dir = os.path.join(fake_temp, "AutoKoreaVPN_Updater")
        self.assertEqual(plan_path, os.path.join(expected_dir, "swap_plan.json"))
        self.assertEqual(script_path, os.path.join(expected_dir, "apply_update.ps1"))
        self.assertEqual(len(calls), 1)
        cmd, kwargs = calls[0]
        self.assertEqual(
            cmd,
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", script_path, "-PlanPath", plan_path],
        )
        self.assertEqual(kwargs["cwd"], expected_dir)
        self.assertEqual(kwargs["creationflags"], CREATE_NO_WINDOW)

        rc = procs[0].wait(timeout=30)
        self.assertEqual(rc, 0)
        self.assertEqual(self._read_bytes(self.app_dir, "main_app.py"), b"v2_via_helper\n")
        state = self._read_json(self.app_dir, "update_state.json")
        self.assertEqual(state["installed_commit"], "commit_helper")
        self.assertTrue(state["pending_post_update"])

        marker_path = os.path.join(self.app_dir, "relaunch_marker.txt")
        deadline = time.monotonic() + 5.0
        while not os.path.isfile(marker_path) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(os.path.isfile(marker_path), msg="Relaunched command did not run")
        self.assertEqual(self._read_bytes(self.app_dir, "relaunch_marker.txt"), b"arg with spaces")

    def test_powershell_swap_preserves_updated_files_and_state_when_relaunch_fails(self):
        self._write(self.app_dir, "main_app.py", b"old_v1\n")
        self._write(self.app_dir, "obsolete.py", b"remove_me\n")
        self._write(self.app_dir, ".update_backup/zzz_older_backup/old.txt", b"older")
        self._write(
            self.app_dir,
            "update_state.json",
            json.dumps({
                "installed_commit": "commit_v1",
                "etag": '"etag-1"',
                "requirements_sha256": "req-keep",
            }).encode("utf-8"),
        )

        new_app = self._write(self.extracted_dir, "main_app.py", b"new_v2\n")
        staged = StagedUpdate(
            commit_sha="commit_v2",
            etag='"etag-2"',
            staging_dir=self.staging_dir,
            extracted_dir=self.extracted_dir,
            copy_files=[{"path": "main_app.py", **new_app}],
            new_manifest=None,
        )
        old_manifest = {"files": {"main_app.py": {}, "obsolete.py": {}}}
        plan = build_swap_plan(
            self.app_dir,
            staged,
            old_manifest,
            relaunch_cmd=["missing_dir/nonexistent_app.exe"],
            parent_pid=0,
            backup_tag="aaa_manual_tag",
        )

        helper_dir = os.path.join(self.root, "helper_relaunch_fail")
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
        # Verified files must NOT be rolled back when only relaunch fails
        self.assertEqual(self._read_bytes(self.app_dir, "main_app.py"), b"new_v2\n")
        self.assertFalse(os.path.exists(os.path.join(self.app_dir, "obsolete.py")))
        self.assertFalse(os.path.exists(self.staging_dir))
        # Non-timestamp backup_tag must be preserved while older backup is pruned
        self.assertTrue(os.path.isdir(os.path.join(self.app_dir, ".update_backup", "aaa_manual_tag")))
        self.assertFalse(os.path.exists(os.path.join(self.app_dir, ".update_backup", "zzz_older_backup")))

        state_bytes = self._read_bytes(self.app_dir, "update_state.json")
        self.assertFalse(state_bytes.startswith(b"\xef\xbb\xbf"))
        state = json.loads(state_bytes.decode("utf-8"))
        self.assertEqual(state["installed_commit"], "commit_v2")
        self.assertEqual(state["etag"], '"etag-2"')
        self.assertEqual(state["requirements_sha256"], "req-keep")
        self.assertTrue(state["pending_post_update"])
        self.assertTrue(bool(state["last_error"]))
        self.assertEqual(state["failed_commit_cooldown"], {"commit": None, "until": 0})

    def test_build_swap_plan_and_ps_reject_deleting_critical_bootstrap_files(self):
        self._write(self.app_dir, "main_app.py", b"keep_me\n")
        self._write(self.app_dir, "AutoKoreaVPN.exe", b"MZ")
        lic = self._write(self.extracted_dir, "LICENSE", b"Apache\n")
        staged = StagedUpdate(
            commit_sha="e8fa19a8",
            etag='"e1"',
            staging_dir=self.staging_dir,
            extracted_dir=self.extracted_dir,
            copy_files=[{"path": "LICENSE", **lic}],
            new_manifest=None,
        )
        old_manifest = {
            "files": {
                "main_app.py": {"size": 8, "sha256": "a" * 64},
                "AutoKoreaVPN.exe": {"size": 2, "sha256": "b" * 64},
            }
        }
        with self.assertRaises(ValueError):
            build_swap_plan(self.app_dir, staged, old_manifest, relaunch_cmd=None, parent_pid=0)

        crafted_plan = {
            "parent_pid": 0,
            "app_dir": self.app_dir,
            "extracted_dir": self.extracted_dir,
            "staging_dir": self.staging_dir,
            "backup_root": os.path.join(self.app_dir, ".update_backup"),
            "backup_dir": os.path.join(self.app_dir, ".update_backup", "t_crit"),
            "state_path": os.path.join(self.app_dir, "update_state.json"),
            "commit_sha": "e8fa19a8",
            "etag": '"e1"',
            "copy_files": [{"path": "LICENSE", **lic}],
            "delete_files": ["main_app.py"],
            "relaunch_exe": None,
            "relaunch_args": [],
            "cooldown_seconds": 3600,
        }
        ps_dir = os.path.join(self.root, "ps_reject_crit")
        os.makedirs(ps_dir, exist_ok=True)
        plan_path = os.path.join(ps_dir, "swap_plan.json")
        ps1_path = os.path.join(ps_dir, "apply_update.ps1")
        with open(plan_path, "w", encoding="utf-8") as f:
            json.dump(crafted_plan, f, indent=2)
        with open(ps1_path, "w", encoding="utf-8") as f:
            f.write(render_apply_script())
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps1_path, "-PlanPath", plan_path],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(self._read_bytes(self.app_dir, "main_app.py"), b"keep_me\n")


if __name__ == "__main__":
    unittest.main()

import ast
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.updater.github_client import GitHubUnavailableError, GitTreeResult, StagedUpdate
from core.updater.runner import StartupResult, run_startup_gate
from core.updater.splash import NullSplash, WinFormsSplash
from core.updater.state import load_update_state, save_update_state


class TestUpdaterRunner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base_dir = self.tmp.name
        for rel in (
            "runtime/python.exe",
            "runtime/pythonw.exe",
            "runtime/python312.dll",
            "runtime/python312._pth",
        ):
            self._write(rel, b"py")
        self.req_meta = self._write("requirements.txt", b"fastapi>=0.115.0\n")
        app_meta = self._write("main_app.py", b"print('ok')\n")
        manifest = {
            "schema_version": 1,
            "repo": "htphong0909/TR_VPN",
            "branch": "main",
            "version": "3.1.0",
            "requirements_sha256": self.req_meta["sha256"],
            "files": {"main_app.py": app_meta, "requirements.txt": self.req_meta},
        }
        self._write("update_manifest.json", json.dumps(manifest).encode("utf-8"))
        save_update_state(
            self.base_dir,
            {
                "installed_commit": "commit_1",
                "etag": '"e1"',
                "last_checked_at": 0.0,
                "last_check_status": "up_to_date",
                "requirements_sha256": self.req_meta["sha256"],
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

    def test_skip_update_env_allows_dev_bypass(self):
        fetcher = MagicMock()
        res = run_startup_gate(
            self.base_dir,
            argv=[],
            env={"AUTOVPN_SKIP_UPDATE": "1"},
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
            self.base_dir,
            argv=[],
            env={},
            splash=NullSplash(),
            tree_fetcher=offline_fetcher,
            runtime_finder=lambda _: object(),
        )
        self.assertTrue(res_ok.proceed)
        self.assertEqual(res_ok.status, "offline")

        # Delete main_app.py while offline -> blocks startup clearly
        os.remove(os.path.join(self.base_dir, "main_app.py"))
        splash = MagicMock()
        res_bad = run_startup_gate(
            self.base_dir,
            argv=[],
            env={},
            splash=splash,
            tree_fetcher=offline_fetcher,
            runtime_finder=lambda _: object(),
        )
        self.assertFalse(res_bad.proceed)
        self.assertTrue(res_bad.should_exit)
        self.assertEqual(res_bad.exit_code, 1)
        self.assertIn("main_app.py", res_bad.blocked_reason)
        self.assertIn("offline", res_bad.blocked_reason)
        splash.show_error.assert_called_once()

    def test_online_runtime_failure_message_does_not_claim_offline(self):
        tree = GitTreeResult(status="not_modified", commit_sha=None, etag='"e1"', blobs={})

        def online_up_to_date_fetcher(*args, **kwargs):
            return tree

        with patch(
            "core.updater.integrity.subprocess.run",
            return_value=MagicMock(returncode=0, stderr=""),
        ):
            res = run_startup_gate(
                self.base_dir,
                argv=[],
                env={},
                splash=NullSplash(),
                tree_fetcher=online_up_to_date_fetcher,
                runtime_finder=lambda mod: None if mod == "clr" else object(),
            )
        self.assertFalse(res.proceed)
        self.assertEqual(res.status, "corrupt")
        self.assertIn("clr", res.blocked_reason)
        self.assertNotIn("offline", res.blocked_reason.lower())

    def test_new_commit_stages_and_triggers_helper_and_exit_hook(self):
        tree = GitTreeResult(
            status="ok",
            commit_sha="commit_2",
            etag='"e2"',
            blobs={"main_app.py": {"sha": "abc", "size": 10}},
        )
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
            self.base_dir,
            argv=["--post-update"],
            env={},
            splash=NullSplash(),
            tree_fetcher=fetcher,
            runtime_finder=lambda _: object(),
        )
        self.assertTrue(res.proceed)
        fetcher.assert_not_called()
        self.assertFalse(load_update_state(self.base_dir)["pending_post_update"])

    def test_fresh_none_requirements_sha_persisted_on_early_post_update_exit(self):
        st = load_update_state(self.base_dir)
        st["requirements_sha256"] = None
        save_update_state(self.base_dir, st)

        fetcher = MagicMock()
        res = run_startup_gate(
            self.base_dir,
            argv=["--post-update"],
            env={},
            splash=NullSplash(),
            tree_fetcher=fetcher,
            runtime_finder=lambda _: object(),
        )
        self.assertTrue(res.proceed)
        fetcher.assert_not_called()
        persisted = load_update_state(self.base_dir)
        self.assertEqual(persisted["requirements_sha256"], self.req_meta["sha256"])

    def test_corrupt_local_bypasses_etag_to_fetch_full_tree_for_repair(self):
        os.remove(os.path.join(self.base_dir, "main_app.py"))
        seen_etags = []

        def fetcher(repo, branch="main", etag=None):
            seen_etags.append(etag)
            if etag is not None:
                return GitTreeResult(status="not_modified", etag=etag)
            return GitTreeResult(
                status="ok",
                commit_sha="commit_1",
                etag='"e1"',
                blobs={"main_app.py": {"sha": "abc", "size": 12}},
            )

        staged = StagedUpdate(
            commit_sha="commit_1",
            etag='"e1"',
            staging_dir=os.path.join(self.base_dir, ".update_staging", "commit_1"),
            extracted_dir=os.path.join(self.base_dir, ".update_staging", "commit_1", "extracted"),
            copy_files=[{"path": "main_app.py", "size": 12, "sha256": "0" * 64}],
            new_manifest=None,
        )
        launcher = MagicMock()
        exited = []
        res = run_startup_gate(
            self.base_dir,
            argv=[],
            env={},
            splash=NullSplash(),
            tree_fetcher=fetcher,
            zip_stager=lambda *a, **kw: staged,
            helper_launcher=launcher,
            exit_fn=lambda code: exited.append(code),
            runtime_finder=lambda _: object(),
        )
        self.assertEqual(seen_etags, [None])
        launcher.assert_called_once()
        self.assertEqual(exited, [0])
        self.assertEqual(res.status, "applying")

    def test_apply_on_update_false_stages_without_launching_helper(self):
        tree = GitTreeResult(
            status="ok",
            commit_sha="commit_2",
            etag='"e2"',
            blobs={"main_app.py": {"sha": "abc", "size": 10}},
        )
        staged = StagedUpdate(
            commit_sha="commit_2",
            etag='"e2"',
            staging_dir=os.path.join(self.base_dir, ".update_staging", "commit_2"),
            extracted_dir=os.path.join(self.base_dir, ".update_staging", "commit_2", "extracted"),
            copy_files=[{"path": "main_app.py", "size": 10, "sha256": "0" * 64}],
            new_manifest=None,
        )
        launcher = MagicMock()
        res = run_startup_gate(
            self.base_dir,
            argv=[],
            env={},
            splash=NullSplash(),
            apply_on_update=False,
            tree_fetcher=lambda *a, **kw: tree,
            zip_stager=lambda *a, **kw: staged,
            helper_launcher=launcher,
            runtime_finder=lambda _: object(),
        )
        self.assertTrue(res.proceed)
        self.assertFalse(res.should_exit)
        self.assertEqual(res.status, "update_staged")
        self.assertEqual(res.staged_commit, "commit_2")
        self.assertIs(res.staged_update, staged)
        launcher.assert_not_called()

    def test_zip_stager_failure_falls_back_when_local_ok_and_blocks_when_corrupt(self):
        tree = GitTreeResult(
            status="ok",
            commit_sha="commit_2",
            etag='"e2"',
            blobs={"main_app.py": {"sha": "abc", "size": 10}},
        )

        def bad_stager(*a, **kw):
            raise RuntimeError("zip failed")

        res_ok = run_startup_gate(
            self.base_dir,
            argv=[],
            env={},
            splash=NullSplash(),
            now_fn=lambda: 1000.0,
            tree_fetcher=lambda *a, **kw: tree,
            zip_stager=bad_stager,
            runtime_finder=lambda _: object(),
        )
        self.assertTrue(res_ok.proceed)
        self.assertEqual(res_ok.status, "update_error_fallback")
        st = load_update_state(self.base_dir)
        self.assertEqual(st["failed_commit_cooldown"]["commit"], "commit_2")

        os.remove(os.path.join(self.base_dir, "main_app.py"))
        st["failed_commit_cooldown"] = {"commit": None, "until": 0.0}
        save_update_state(self.base_dir, st)
        splash = MagicMock()
        res_bad = run_startup_gate(
            self.base_dir,
            argv=[],
            env={},
            splash=splash,
            now_fn=lambda: 1000.0,
            tree_fetcher=lambda *a, **kw: tree,
            zip_stager=bad_stager,
            runtime_finder=lambda _: object(),
        )
        self.assertFalse(res_bad.proceed)
        self.assertTrue(res_bad.should_exit)
        self.assertEqual(res_bad.exit_code, 1)
        self.assertEqual(res_bad.status, "error")
        splash.show_error.assert_called_once()

    def test_broken_runtime_blocks_launch_when_remote_up_to_date(self):
        os.remove(os.path.join(self.base_dir, "runtime", "python312.dll"))
        splash = MagicMock()
        res = run_startup_gate(
            self.base_dir,
            argv=[],
            env={},
            splash=splash,
            tree_fetcher=lambda *a, **kw: GitTreeResult(
                status="ok",
                commit_sha="commit_1",
                etag='"e2"',
                blobs=None,
            ),
            zip_stager=lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("not repairable")),
            runtime_finder=lambda _: object(),
        )
        self.assertFalse(res.proceed)
        self.assertTrue(res.should_exit)
        self.assertEqual(res.exit_code, 1)
        self.assertEqual(load_update_state(self.base_dir)["etag"], '"e1"')
        splash.show_error.assert_called_once()

    def test_cooldown_preserves_etag_and_installed_commit_for_post_cooldown_retry(self):
        st = load_update_state(self.base_dir)
        st["installed_commit"] = None
        st["etag"] = '"e1"'
        save_update_state(self.base_dir, st)

        seen_etags = []

        def etag_aware_fetcher(repo, branch="main", etag=None):
            seen_etags.append(etag)
            if etag == '"e2"':
                return GitTreeResult(status="not_modified", etag='"e2"')
            return GitTreeResult(
                status="ok",
                commit_sha="commit_2",
                etag='"e2"',
                blobs={"main_app.py": {"sha": "abc", "size": 10}},
            )

        # 1. Failed update to commit_2 enters cooldown; etag and installed_commit must remain untouched
        res_fail = run_startup_gate(
            self.base_dir,
            argv=[],
            env={},
            splash=NullSplash(),
            now_fn=lambda: 1000.0,
            tree_fetcher=etag_aware_fetcher,
            zip_stager=lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("zip failed")),
            runtime_finder=lambda _: object(),
        )
        self.assertTrue(res_fail.proceed)
        self.assertEqual(res_fail.status, "update_error_fallback")
        st_after_fail = load_update_state(self.base_dir)
        self.assertEqual(st_after_fail["etag"], '"e1"')
        self.assertIsNone(st_after_fail["installed_commit"])
        self.assertEqual(st_after_fail["failed_commit_cooldown"]["commit"], "commit_2")

        # 2. During cooldown: receives commit_2 / etag='"e2"', returns cooldown WITHOUT caching "e2" or "commit_2"
        res_cd = run_startup_gate(
            self.base_dir,
            argv=[],
            env={},
            splash=NullSplash(),
            now_fn=lambda: 1500.0,
            tree_fetcher=etag_aware_fetcher,
            runtime_finder=lambda _: object(),
        )
        self.assertTrue(res_cd.proceed)
        self.assertEqual(res_cd.status, "cooldown")
        st_during_cd = load_update_state(self.base_dir)
        self.assertEqual(st_during_cd["etag"], '"e1"')
        self.assertIsNone(st_during_cd["installed_commit"])
        self.assertEqual(st_during_cd["last_check_status"], "cooldown")

        # 3. After cooldown expires: sends If-None-Match '"e1"' (not '"e2"') and retries commit_2
        staged = StagedUpdate(
            commit_sha="commit_2",
            etag='"e2"',
            staging_dir=os.path.join(self.base_dir, ".update_staging", "commit_2"),
            extracted_dir=os.path.join(self.base_dir, ".update_staging", "commit_2", "extracted"),
            copy_files=[{"path": "main_app.py", "size": 10, "sha256": "0" * 64}],
            new_manifest=None,
        )
        launcher = MagicMock()
        exited = []
        res_retry = run_startup_gate(
            self.base_dir,
            argv=[],
            env={},
            splash=NullSplash(),
            now_fn=lambda: 5000.0,
            tree_fetcher=etag_aware_fetcher,
            zip_stager=lambda *a, **kw: staged,
            helper_launcher=launcher,
            exit_fn=lambda code: exited.append(code),
            runtime_finder=lambda _: object(),
        )
        self.assertEqual(seen_etags, ['"e1"', '"e1"', '"e1"'])
        launcher.assert_called_once()
        self.assertEqual(exited, [0])
        self.assertTrue(res_retry.should_exit)
        self.assertEqual(res_retry.status, "applying")
        self.assertEqual(res_retry.staged_commit, "commit_2")

    def test_splash_classes_and_main_app_import_order(self):
        self.assertTrue(issubclass(WinFormsSplash, NullSplash))
        ns = NullSplash()
        ns.set_status("ok")
        ns.set_progress(50)
        ns.show_error("t", "m")
        ns.close()

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        main_app_path = os.path.join(repo_root, "main_app.py")
        with open(main_app_path, "r", encoding="utf-8") as f:
            source = f.read()
        tree = ast.parse(source)
        forbidden = {
            "requests",
            "webview",
            "fastapi",
            "core.common",
            "core.vpn",
            "core.routing",
            "web.backend",
        }
        top_imports = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_imports.add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_imports.add(node.module)
        for mod in forbidden:
            for imp in top_imports:
                self.assertFalse(
                    imp == mod or imp.startswith(mod + "."),
                    f"main_app.py imports {imp} at top level before startup gate",
                )

        # Verify inside main() that run_startup_gate is called BEFORE any deferred heavy imports
        main_fn = next(
            (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main"),
            None,
        )
        self.assertIsNotNone(main_fn)
        gate_lines = [
            n.lineno
            for n in ast.walk(main_fn)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name)
            and n.func.id == "run_startup_gate"
        ]
        self.assertTrue(gate_lines, "main_app.main() must call run_startup_gate")
        gate_line = min(gate_lines)

        deferred_import_lines = []
        for node in ast.walk(main_fn):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                if any(name == mod or name.startswith(mod + ".") for mod in forbidden):
                    deferred_import_lines.append((name, node.lineno))
        self.assertTrue(deferred_import_lines, "Expected deferred imports inside main_app.main()")
        for mod_name, lineno in deferred_import_lines:
            self.assertGreater(
                lineno,
                gate_line,
                f"{mod_name} imported at line {lineno} before run_startup_gate at line {gate_line}",
            )

        # Verify importing main_app in a fresh interpreter does not pull heavy modules
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                (
                    "import json, sys, main_app; "
                    "loaded = [m for m in ('fastapi', 'webview', 'requests', 'core.vpn', 'core.routing', 'web.backend') if m in sys.modules]; "
                    "print(json.dumps(loaded))"
                ),
            ],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout.strip()), [])

        # Verify early exit on gate_res.should_exit stops before deferred imports/server start
        import main_app
        with patch("main_app.ctypes.windll.shell32.IsUserAnAdmin", return_value=1), \
             patch("main_app.WinFormsSplash"), \
             patch("main_app.run_startup_gate", return_value=StartupResult(proceed=False, should_exit=True, exit_code=0)) as mock_gate:
            with self.assertRaises(SystemExit) as ctx:
                main_app.main()
            self.assertEqual(ctx.exception.code, 0)
            mock_gate.assert_called_once()


if __name__ == "__main__":
    unittest.main()

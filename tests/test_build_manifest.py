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
        with open(manifest_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        self.assertEqual(loaded, manifest)

        report = verify_manifest_integrity(self.base_dir, loaded, repair_3proxy=False)
        self.assertTrue(report.ok)

    def test_build_manifest_in_git_repo_excludes_untracked_files(self):
        import subprocess

        self._touch("main_app.py", b"print('hi')\n")
        self._touch("requirements.txt", b"fastapi>=0.115.0\n")
        self._touch("AUTO_VPN.rar", b"local archive")
        self._touch("giao_dien_TR/shot.png", b"pngdata")

        subprocess.run(["git", "-C", self.base_dir, "init"], check=True, capture_output=True)
        subprocess.run(["git", "-C", self.base_dir, "add", "main_app.py", "requirements.txt"], check=True, capture_output=True)

        manifest = build_manifest(self.base_dir, repo="htphong0909/TR_VPN", branch="main", version="3.1.0")
        self.assertEqual(sorted(manifest["files"].keys()), ["main_app.py", "requirements.txt"])
        self.assertNotIn("AUTO_VPN.rar", manifest["files"])
        self.assertNotIn("giao_dien_TR/shot.png", manifest["files"])


if __name__ == "__main__":
    unittest.main()

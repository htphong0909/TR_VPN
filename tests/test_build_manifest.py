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


if __name__ == "__main__":
    unittest.main()

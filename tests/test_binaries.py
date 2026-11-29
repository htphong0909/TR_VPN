import os
import subprocess
import unittest

class TestCoreBinaries(unittest.TestCase):
    def setUp(self):
        self.base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.bin_dir = os.path.join(self.base_dir, "bin_ovpn")
        self.drivers_dir = os.path.join(self.base_dir, "drivers")
        self.openvpn_exe = os.path.join(self.bin_dir, "openvpn.exe")
        self.proxy_exe = os.path.join(self.bin_dir, "3proxy.exe")
        self.tap_setup = os.path.join(self.drivers_dir, "tap_setup.exe")
        self.proxifier_setup = os.path.join(self.drivers_dir, "ProxifierSetup.exe")

    def test_core_binaries_exist(self):
        self.assertTrue(os.path.exists(self.openvpn_exe), "openvpn.exe must exist")
        self.assertTrue(os.path.exists(self.proxy_exe), "3proxy.exe must exist")
        self.assertTrue(os.path.exists(self.tap_setup), "tap_setup.exe must exist")
        self.assertTrue(os.path.exists(self.proxifier_setup), "ProxifierSetup.exe must exist")

    def test_3proxy_executable(self):
        res = subprocess.run([self.proxy_exe, "--version"], capture_output=True, text=True)
        # 3proxy prints version to stdout or stderr
        output = (res.stdout + res.stderr).lower()
        self.assertIn("3proxy", output)

if __name__ == "__main__":
    unittest.main()

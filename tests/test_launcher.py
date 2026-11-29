import unittest
import os
import subprocess
import time

class TestLauncher(unittest.TestCase):
    def test_launcher_exe_exists(self):
        exe_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "AutoKoreaVPN.exe")
        self.assertTrue(os.path.exists(exe_path), "File AutoKoreaVPN.exe không tồn tại")
        self.assertGreater(os.path.getsize(exe_path), 50000, "File .exe quá nhỏ hoặc rỗng")

if __name__ == "__main__":
    unittest.main()

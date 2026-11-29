import os
import unittest


class TestLauncher(unittest.TestCase):
    def test_launcher_exe_exists(self):
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        exe_path = os.path.join(base_dir, "AutoKoreaVPN.exe")
        self.assertTrue(os.path.exists(exe_path), "File AutoKoreaVPN.exe không tồn tại")
        self.assertGreater(os.path.getsize(exe_path), 50000, "File .exe quá nhỏ hoặc rỗng")

    def test_launcher_cs_validates_updater_and_forwards_args(self):
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cs_path = os.path.join(base_dir, "launcher.cs")
        with open(cs_path, "r", encoding="utf-8") as f:
            src = f.read()
        self.assertIn("Main(string[] args)", src)
        self.assertIn("core", src)
        self.assertIn("updater", src)
        self.assertIn("__init__.py", src)
        self.assertIn("QuoteArg", src)


if __name__ == "__main__":
    unittest.main()

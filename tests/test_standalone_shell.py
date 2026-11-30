import json
import unittest
import os
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from web.backend.server import start_server_in_thread

class TestStandaloneShell(unittest.TestCase):
    def test_backend_startup_and_health(self):
        server, thread = start_server_in_thread(port=18088)
        time.sleep(1)
        try:
            resp = requests.get("http://127.0.0.1:18088/api/status", timeout=3)
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data["state"], "DISCONNECTED")
        finally:
            server.should_exit = True
            thread.join(timeout=3)

    def test_start_server_in_thread_handles_none_stdio(self):
        with patch.object(sys, "stdout", None), patch.object(sys, "stderr", None):
            server, thread = start_server_in_thread(port=18091)
            time.sleep(0.6)
            try:
                resp = requests.get("http://127.0.0.1:18091/api/status", timeout=3)
                self.assertEqual(resp.status_code, 200)
            finally:
                server.should_exit = True
                thread.join(timeout=3)

    @unittest.skipUnless(sys.platform == "win32", "pythonw.exe test is Windows-only")
    def test_pythonw_main_app_keeps_utf8_stdio_after_webview_import(self):
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        pythonw_exe = os.path.join(base_dir, "runtime", "pythonw.exe")
        if not os.path.isfile(pythonw_exe):
            self.skipTest("runtime/pythonw.exe not present")

        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() not in ("PYTHONUTF8", "PYTHONIOENCODING", "LANG")
        }
        with tempfile.TemporaryDirectory() as tmp:
            out_file = os.path.join(tmp, "result.txt")
            script_file = os.path.join(tmp, "check_stdio.py")
            with open(script_file, "w", encoding="utf-8") as f:
                f.write(
                    "import json, sys, traceback\n"
                    "from unittest.mock import patch\n"
                    f"sys.path.insert(0, {base_dir!r})\n"
                    f"out_path = {out_file!r}\n"
                    "try:\n"
                    "    import main_app\n"
                    "    from core.updater.runner import StartupResult\n"
                    "    import requests\n"
                    "    main_app.PORT = 18092\n"
                    "    main_app.SERVER_URL = 'http://127.0.0.1:18092'\n"
                    "    observed = {}\n"
                    "    def fake_webview_start(**kwargs):\n"
                    "        observed['encoding'] = getattr(sys.stdout, 'encoding', None)\n"
                    "        with patch('web.backend.controller.get_korea_servers_from_web', side_effect=lambda cb: (cb('⏳ Đang tải danh sách máy chủ...'), [{'hostname': 'kr1', 'speed': 10, 'ping': 20, 'sessions': 1, 'score': 100}])[1]):\n"
                    "            r = requests.get(f'{main_app.SERVER_URL}/api/servers', timeout=5)\n"
                    "            observed['status'] = r.status_code\n"
                    "            observed['count'] = len(r.json())\n"
                    "    with patch('main_app.ctypes.windll.shell32.IsUserAnAdmin', return_value=1), \\\n"
                    "         patch('main_app.WinFormsSplash'), \\\n"
                    "         patch('main_app.run_startup_gate', return_value=StartupResult(proceed=True)), \\\n"
                    "         patch('main_app.check_single_instance', return_value=True), \\\n"
                    "         patch('main_app.atexit.register'), \\\n"
                    "         patch('main_app.emergency_cleanup'), \\\n"
                    "         patch('main_app.ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID'), \\\n"
                    "         patch('core.common.add_defender_exclusion'), \\\n"
                    "         patch('core.routing.proxy.ensure_3proxy_ready'), \\\n"
                    "         patch('core.vpn.adapter.ensure_tap_interface'), \\\n"
                    "         patch('webview.create_window'), \\\n"
                    "         patch('webview.start', side_effect=fake_webview_start), \\\n"
                    "         patch('main_app.os._exit'):\n"
                    "        main_app.main()\n"
                    "    with open(out_path, 'w', encoding='utf-8') as out:\n"
                    "        out.write('OK:' + json.dumps(observed))\n"
                    "except Exception:\n"
                    "    with open(out_path, 'w', encoding='utf-8') as out:\n"
                    "        out.write(traceback.format_exc())\n"
                )
            subprocess.run([pythonw_exe, script_file], env=env, cwd=base_dir, check=True, timeout=20)
            with open(out_file, "r", encoding="utf-8") as f:
                result = f.read()
            self.assertTrue(result.startswith("OK:"), result)
            payload = json.loads(result[3:])
            self.assertEqual(payload["encoding"], "utf-8")
            self.assertEqual(payload["status"], 200)
            self.assertEqual(payload["count"], 1)

if __name__ == "__main__":
    unittest.main()

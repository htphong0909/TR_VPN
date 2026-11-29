import unittest
import os
import sys
import time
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

if __name__ == "__main__":
    unittest.main()

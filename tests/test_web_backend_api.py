import unittest
import os
import sys
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from web.backend.server import create_app

class TestWebBackendApi(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.client = TestClient(self.app)

    def test_status_endpoint(self):
        resp = self.client.get("/api/status")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("state", data)
        self.assertEqual(data["state"], "DISCONNECTED")

    def test_blacklist_endpoint(self):
        resp = self.client.get("/api/blacklist")
        self.assertEqual(resp.status_code, 200)
        self.assertIsInstance(resp.json(), dict)

    def test_frontend_serving(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("AUTO KOREA VPN", resp.text)
        self.assertIn("tr.rhaon.co.kr", resp.text)

    def test_frontend_static_css(self):
        resp = self.client.get("/style.css")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("app-container", resp.text)

    def test_frontend_static_js(self):
        resp = self.client.get("/app.js")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("initLogStream", resp.text)

    def test_frontend_supports_reconnecting_and_error_banner(self):
        html_resp = self.client.get("/")
        self.assertIn("statusErrorBanner", html_resp.text)

        js_resp = self.client.get("/app.js")
        self.assertIn("RECONNECTING", js_resp.text)
        self.assertIn("data.healthy", js_resp.text)
        self.assertIn("last_error", js_resp.text)

    def test_frontend_real_rtt_proto_and_safe_launch_error(self):
        css_resp = self.client.get("/style.css")
        self.assertEqual(css_resp.status_code, 200)
        self.assertIn(".status-dot.reconnecting", css_resp.text)
        self.assertIn(".status-dot.degraded", css_resp.text)
        self.assertIn(".error-banner", css_resp.text)
        self.assertIn(".proto-tag", css_resp.text)

        js_resp = self.client.get("/app.js")
        self.assertIn("real_rtt_ms", js_resp.text)
        self.assertIn("proto-tag", js_resp.text)
        self.assertIn("err.detail", js_resp.text)
        self.assertNotIn("window.open", js_resp.text)
        self.assertNotIn("onclick=", js_resp.text)
        render_fn = js_resp.text.split("function renderServerTable(servers)", 1)[1].split("function getSelectedOptions", 1)[0]
        self.assertIn("textContent", render_fn)
        self.assertIn("addEventListener", render_fn)
        self.assertNotIn("tr.innerHTML", render_fn)

    def test_update_status_and_check_endpoints(self):
        from unittest.mock import patch
        from core.updater.runner import StartupResult
        from web.backend import api as web_api

        resp = self.client.get("/api/update/status")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("version", body)
        self.assertIn("last_check_status", body)

        with patch.object(web_api.controller, "get_status", return_value={"state": "CONNECTED"}):
            blocked = self.client.post("/api/update/check")
            self.assertEqual(blocked.status_code, 400)

        with patch.object(web_api.controller, "get_status", return_value={"state": "DISCONNECTED"}):
            with patch("web.backend.api.run_startup_gate", return_value=StartupResult(proceed=True, status="up_to_date")):
                ok_resp = self.client.post("/api/update/check")
                self.assertEqual(ok_resp.status_code, 200)
                self.assertEqual(ok_resp.json()["status"], "up_to_date")

            dummy_staged = object()
            with patch("web.backend.api.run_startup_gate", return_value=StartupResult(proceed=True, status="update_staged", staged_commit="abc1234", staged_update=dummy_staged)):
                with patch("web.backend.api.trigger_staged_swap"):
                    upd_resp = self.client.post("/api/update/check")
                    self.assertEqual(upd_resp.status_code, 200)
                    self.assertEqual(upd_resp.json()["status"], "updating")
                    self.assertEqual(upd_resp.json()["staged_commit"], "abc1234")

        html_resp = self.client.get("/")
        self.assertIn("btnCheckUpdate", html_resp.text)
        self.assertIn("versionTag", html_resp.text)
        js_resp = self.client.get("/app.js")
        self.assertIn("/api/update/status", js_resp.text)
        self.assertIn("/api/update/check", js_resp.text)

if __name__ == "__main__":
    unittest.main()

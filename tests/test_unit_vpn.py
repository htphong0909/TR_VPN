import unittest
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.common import get_resource_path, BIN_DIR, DRIVERS_DIR
from core.vpn.blacklist import load_config, save_config, add_to_blacklist, get_last_connected, set_last_connected
from core.vpn.vpngate import calculate_server_score

class TestUnitVpn(unittest.TestCase):
    def test_calculate_score(self):
        score = calculate_server_score(speed_bytes=10_000_000, ping_ms=50, sessions=5)
        self.assertGreater(score, 0)

    def test_blacklist_add_and_load(self):
        add_to_blacklist("test.server.kr", "Test reason")
        cfg = load_config()
        self.assertIn("test.server.kr", cfg.get("blacklist", {}))

    def test_last_connected(self):
        set_last_connected("test.host.kr")
        host = get_last_connected()
        self.assertEqual(host, "test.host.kr")

    def test_resource_paths(self):
        self.assertTrue(os.path.isabs(BIN_DIR))
        self.assertTrue(os.path.isabs(DRIVERS_DIR))

if __name__ == "__main__":
    unittest.main()

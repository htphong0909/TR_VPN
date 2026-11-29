import unittest
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.vpn.vpngate import get_korea_servers_from_web, _CACHED_SERVERS

class TestVpnGateParsing(unittest.TestCase):
    def test_hostname_not_empty(self):
        servers = get_korea_servers_from_web(lambda m: None)
        self.assertGreater(len(servers), 0, "Phải tìm thấy ít nhất 1 server Hàn Quốc")
        
        # Kiểm tra máy chủ hàng đầu không được có hostname rỗng
        for s in servers[:5]:
            self.assertTrue(bool(s["hostname"]), f"Hostname bị rỗng: {s}")
            self.assertNotEqual(s["hostname"], "")
            self.assertIn(s["hostname"], _CACHED_SERVERS, f"Máy chủ {s['hostname']} không có trong cache")

if __name__ == "__main__":
    unittest.main()

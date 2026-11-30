import base64
import unittest
import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.vpn import vpngate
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

    def test_get_korea_servers_handles_short_malformed_csv_row(self):
        ovpn_tcp = base64.b64encode(b"client\nproto tcp\nremote 10.0.0.1 995\n").decode("ascii")
        csv_body = "\n".join([
            "*vpn_servers",
            "#HostName,IP,Score,Ping,Speed,CountryLong,CountryShort,NumVpnSessions,Uptime,TotalUsers,TotalTraffic,LogType,Operator,Message,OpenVPN_ConfigData_Base64",
            "truncated-row,1.2.3.4",
            f"kr-valid,10.0.0.1,100000,20,52428800,Korea Republic of,KR,5,1000,10,1000,2wk,op,,{ovpn_tcp}",
        ])
        mock_resp = MagicMock(text=csv_body)
        mock_resp.raise_for_status = MagicMock()

        with patch("core.vpn.vpngate.requests.get", return_value=mock_resp), \
             patch("core.vpn.vpngate.load_config", return_value={"blacklist": {}}):
            servers = vpngate.get_korea_servers_from_web(lambda m: None, probe=False)

        self.assertEqual([s["hostname"] for s in servers], ["kr-valid"])

if __name__ == "__main__":
    unittest.main()

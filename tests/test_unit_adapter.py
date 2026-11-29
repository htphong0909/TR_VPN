import os
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.common import CREATE_NO_WINDOW, is_process_running
from core.vpn.adapter import parse_netsh_ipv4, get_interface_ip


class TestUnitAdapter(unittest.TestCase):
    def test_is_process_running_detects_python_and_nonexistent(self):
        self.assertTrue(is_process_running("python.exe"))
        self.assertFalse(is_process_running("nonexistent_akvpn_xyz_999.exe"))

    def test_is_process_running_tasklist_fallback_on_win32_failure(self):
        with patch("core.common.ctypes.windll.kernel32.CreateToolhelp32Snapshot", side_effect=OSError("snap fail")):
            with patch("core.common.subprocess.run") as mock_run:
                mock_run.return_value = MagicMock(
                    stdout="Image Name                     PID\nopenvpn.exe                  1234\n"
                )
                self.assertTrue(is_process_running("openvpn.exe"))
                mock_run.assert_called_once_with(
                    ["tasklist", "/FI", "IMAGENAME eq openvpn.exe"],
                    capture_output=True,
                    text=True,
                    creationflags=CREATE_NO_WINDOW,
                )

                mock_run.reset_mock()
                mock_run.return_value = MagicMock(
                    stdout="INFO: No tasks are running which match the specified criteria.\n"
                )
                self.assertFalse(is_process_running("openvpn.exe"))

    def test_parse_netsh_ipv4_ignores_apipa_and_extracts_valid_ip(self):
        apipa_only = """
Configuration for interface "AutoKoreaVPN"
    DHCP enabled:                         Yes
    IP Address:                           169.254.12.34
"""
        self.assertIsNone(parse_netsh_ipv4(apipa_only))

        valid_out = """
Configuration for interface "AutoKoreaVPN"
    DHCP enabled:                         Yes
    IP Address:                           10.211.1.11
    Subnet Prefix:                        10.211.0.0/16 (mask 255.255.0.0)
"""
        self.assertEqual(parse_netsh_ipv4(valid_out), "10.211.1.11")

    def test_get_interface_ip_returns_none_for_missing_adapter(self):
        with patch("core.vpn.adapter.subprocess.run") as mock_run:
            self.assertIsNone(get_interface_ip("NonExistentAdapter_9999"))
            mock_run.assert_not_called()

    def test_get_interface_ip_win32_positive_lookup_skips_netsh(self):
        with patch("core.vpn.adapter.subprocess.run") as mock_run:
            with patch("core.vpn.adapter._get_interface_ip_win32", return_value="10.211.1.11") as mock_win32:
                self.assertEqual(get_interface_ip("AutoKoreaVPN"), "10.211.1.11")
                mock_win32.assert_called_once_with("AutoKoreaVPN")
                mock_run.assert_not_called()

            # Also verify real Win32 path on loopback adapter without invoking netsh
            loopback_ip = get_interface_ip("Loopback Pseudo-Interface 1")
            if loopback_ip is not None:
                self.assertEqual(loopback_ip, "127.0.0.1")
            mock_run.assert_not_called()

    def test_get_interface_ip_netsh_fallback_on_win32_error(self):
        netsh_out = """
Configuration for interface "AutoKoreaVPN"
    DHCP enabled:                         Yes
    IP Address:                           10.211.2.22
"""
        with patch("core.vpn.adapter.ctypes.windll.iphlpapi.GetAdaptersAddresses", return_value=5):
            with patch("core.vpn.adapter.subprocess.run") as mock_run:
                mock_run.return_value = subprocess.CompletedProcess(
                    args=["netsh"], returncode=0, stdout=netsh_out, stderr=""
                )
                self.assertEqual(get_interface_ip("AutoKoreaVPN"), "10.211.2.22")
                mock_run.assert_called_once_with(
                    ["netsh", "interface", "ipv4", "show", "addresses", "AutoKoreaVPN"],
                    capture_output=True,
                    text=True,
                    creationflags=CREATE_NO_WINDOW,
                )

        with patch("core.vpn.adapter._get_interface_ip_win32", side_effect=OSError("win32 failed")):
            with patch("core.vpn.adapter.subprocess.run") as mock_run:
                mock_run.return_value = subprocess.CompletedProcess(
                    args=["netsh"], returncode=0, stdout=netsh_out, stderr=""
                )
                self.assertEqual(get_interface_ip("AutoKoreaVPN"), "10.211.2.22")
                mock_run.assert_called_once()


if __name__ == "__main__":
    unittest.main()

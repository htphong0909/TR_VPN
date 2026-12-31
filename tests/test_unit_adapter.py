import ctypes
import ctypes.wintypes as wt
import os
import socket
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.common import CREATE_NO_WINDOW, is_process_running
from core.vpn.adapter import (
    _IP_ADAPTER_ADDRESSES,
    _IP_ADAPTER_UNICAST_ADDRESS,
    _get_interface_ip_win32,
    cleanup_stale_vpn_routes,
    configure_tap_interface,
    ensure_tap_interface,
    flush_dns_cache,
    get_default_route_interface,
    get_interface_ip,
    is_interface_connected,
    parse_netsh_ipv4,
)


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

    def test_parse_netsh_ipv4_ignores_zero_ip(self):
        zero_only = """
Configuration for interface "AutoKoreaVPN"
    DHCP enabled:                         Yes
    IP Address:                           0.0.0.0
    Subnet Prefix:                        0.0.0.0/0 (mask 255.255.255.0)
    IP Address:                           169.254.1.2
"""
        self.assertIsNone(parse_netsh_ipv4(zero_only))

        zero_then_valid = zero_only + "\n    IP Address:                           10.211.3.4\n"
        self.assertEqual(parse_netsh_ipv4(zero_then_valid), "10.211.3.4")

    def test_get_interface_ip_win32_filters_oper_status_and_dad_state(self):
        def _make_sockaddr(ip_str: str):
            raw = (ctypes.c_ubyte * 16)()
            raw[0] = 2  # AF_INET
            raw[1] = 0
            ip_bytes = socket.inet_aton(ip_str)
            for idx, b in enumerate(ip_bytes):
                raw[4 + idx] = b
            return raw

        def _query_with_adapter(alias: str, oper_status: int, entries: list[tuple[str, int]]):
            sock_bufs = [_make_sockaddr(ip) for ip, _ in entries]
            unicast_structs = []
            for idx, (_, dad_state) in enumerate(entries):
                u = _IP_ADAPTER_UNICAST_ADDRESS()
                u.Address.lpSockaddr = ctypes.addressof(sock_bufs[idx])
                u.Address.iSockaddrLength = 16
                u.DadState = dad_state
                unicast_structs.append(u)
            for idx in range(len(unicast_structs) - 1):
                unicast_structs[idx].Next = ctypes.pointer(unicast_structs[idx + 1])

            name_buf = ctypes.create_unicode_buffer(alias)
            adapter = _IP_ADAPTER_ADDRESSES()
            adapter.FriendlyName = ctypes.cast(name_buf, wt.LPWSTR)
            adapter.OperStatus = oper_status
            if unicast_structs:
                adapter.FirstUnicastAddress = ctypes.pointer(unicast_structs[0])

            adapter_bytes = ctypes.string_at(ctypes.byref(adapter), ctypes.sizeof(adapter))

            def fake_get_adapters(family, flags, reserved, buf, size_ptr):
                ctypes.memmove(buf, adapter_bytes, len(adapter_bytes))
                return 0

            with patch("core.vpn.adapter.ctypes.windll.iphlpapi.GetAdaptersAddresses", side_effect=fake_get_adapters):
                return _get_interface_ip_win32(alias)

        # OperStatus != 1 (Disconnected) must be rejected
        self.assertIsNone(_query_with_adapter("AutoKoreaVPN", 2, [("10.211.1.11", 4)]))
        # DadState != 4 (Deprecated) must be rejected
        self.assertIsNone(_query_with_adapter("AutoKoreaVPN", 1, [("10.211.1.11", 3)]))
        # Skips 0.0.0.0, 169.254.*, and deprecated entries, accepts OperStatus=1 + DadState=4
        self.assertEqual(
            _query_with_adapter(
                "AutoKoreaVPN",
                1,
                [
                    ("0.0.0.0", 4),
                    ("169.254.12.34", 4),
                    ("10.211.9.9", 3),
                    ("10.211.1.42", 4),
                ],
            ),
            "10.211.1.42",
        )

    def test_is_interface_connected(self):
        with patch("core.vpn.adapter.get_interface_ip", return_value="10.211.1.11"):
            self.assertTrue(is_interface_connected("AutoKoreaVPN"))
        with patch("core.vpn.adapter.get_interface_ip", return_value=None):
            self.assertFalse(is_interface_connected("AutoKoreaVPN"))

    def test_flush_dns_cache_win32_and_fallback(self):
        with patch("core.vpn.adapter.ctypes.windll.dnsapi.DnsFlushResolverCache", return_value=1) as mock_dns, \
             patch("core.vpn.adapter.subprocess.run") as mock_run:
            self.assertTrue(flush_dns_cache())
            mock_dns.assert_called_once()
            mock_run.assert_not_called()

        with patch("core.vpn.adapter.ctypes.windll.dnsapi.DnsFlushResolverCache", side_effect=OSError("no dnsapi")), \
             patch("core.vpn.adapter.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(args=["ipconfig"], returncode=0, stdout="", stderr="")
            self.assertTrue(flush_dns_cache())
            mock_run.assert_called_once_with(
                ["ipconfig", "/flushdns"],
                capture_output=True,
                text=True,
                creationflags=CREATE_NO_WINDOW,
            )

    def test_configure_tap_interface_proxy_and_global(self):
        ok_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with patch("core.vpn.adapter.subprocess.run", return_value=ok_proc) as mock_run:
            self.assertTrue(configure_tap_interface("AutoKoreaVPN", proxy_mode=True, log_cb=lambda m: None))
        cmds = [call.args[0] for call in mock_run.call_args_list]
        self.assertTrue(any("ipv4" in c and "metric=9999" in c for c in cmds))
        self.assertTrue(any("dnsservers" in c and "source=static" in c and "address=none" in c for c in cmds))
        self.assertTrue(any("ipv6" in c and "metric=9999" in c for c in cmds))

        # PowerShell fallback when netsh fails
        fail_proc = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="err")
        with patch("core.vpn.adapter.subprocess.run", side_effect=[fail_proc, ok_proc, ok_proc, ok_proc]) as mock_run:
            self.assertTrue(configure_tap_interface("AutoKoreaVPN", proxy_mode=True, log_cb=lambda m: None))
        ps_cmd = " ".join(mock_run.call_args_list[1].args[0])
        self.assertIn("Set-NetIPInterface", ps_cmd)
        self.assertIn("-InterfaceMetric 9999", ps_cmd)
        self.assertIn("-AutomaticMetric Disabled", ps_cmd)

        # Global mode resets DNS to dhcp and metric=10
        with patch("core.vpn.adapter.subprocess.run", return_value=ok_proc) as mock_run:
            self.assertTrue(configure_tap_interface("AutoKoreaVPN", proxy_mode=False, log_cb=lambda m: None))
        cmds = [call.args[0] for call in mock_run.call_args_list]
        self.assertTrue(any("dnsservers" in c and "source=dhcp" in c for c in cmds))
        self.assertTrue(any("ipv4" in c and "metric=10" in c for c in cmds))

    def test_cleanup_stale_vpn_routes(self):
        ok_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with patch("core.vpn.adapter.subprocess.run", return_value=ok_proc) as mock_run:
            cleanup_stale_vpn_routes("AutoKoreaVPN", log_cb=lambda m: None)
        cmds_joined = [" ".join(c.args[0]) if isinstance(c.args[0], list) else str(c.args[0]) for c in mock_run.call_args_list]
        self.assertTrue(any("0.0.0.0/1" in s and "128.0.0.0/1" in s and "Remove-NetRoute" in s for s in cmds_joined))
        self.assertTrue(any("netsh" in s and "metric=9999" in s for s in cmds_joined))

    def test_get_default_route_interface(self):
        with patch("core.vpn.adapter.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout="Ethernet\n", stderr="")
            self.assertEqual(get_default_route_interface(), "Ethernet")

            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout="  \n", stderr="")
            self.assertIsNone(get_default_route_interface())

            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="err")
            self.assertIsNone(get_default_route_interface())

    def test_ensure_tap_interface_picks_first_configures_and_no_infinite_recursion(self):
        # 1. Existing AutoKoreaVPN enables and configures it
        with patch("core.vpn.adapter.subprocess.run") as mock_run, \
             patch("core.vpn.adapter.configure_tap_interface", return_value=True) as mock_cfg:
            mock_run.side_effect = [
                subprocess.CompletedProcess(args=[], returncode=0, stdout="AutoKoreaVPN\n", stderr=""),
                subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
            ]
            self.assertTrue(ensure_tap_interface(log_cb=lambda m: None))
            enable_cmd = str(mock_run.call_args_list[1].args[0])
            self.assertIn("Enable-NetAdapter", enable_cmd)
            mock_cfg.assert_called_once()
            self.assertEqual(mock_cfg.call_args.kwargs.get("proxy_mode"), True)

        # 2. Multiple TAP adapters picks first only
        with patch("core.vpn.adapter.subprocess.run") as mock_run, \
             patch("core.vpn.adapter.configure_tap_interface", return_value=True) as mock_cfg:
            mock_run.side_effect = [
                subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
                subprocess.CompletedProcess(args=[], returncode=0, stdout="Ethernet 2\nEthernet 3\n", stderr=""),
                subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
                subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr=""),
            ]
            self.assertTrue(ensure_tap_interface(log_cb=lambda m: None))
            find_cmd = str(mock_run.call_args_list[1].args[0])
            self.assertIn("Select-Object -First 1 -ExpandProperty Name", find_cmd)
            rename_cmd = str(mock_run.call_args_list[2].args[0])
            self.assertIn("Ethernet 2", rename_cmd)
            self.assertNotIn("Ethernet 3", rename_cmd)
            mock_cfg.assert_called_once()

        # 3. Missing TAP installs once and does not infinitely recurse
        empty_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with patch("core.vpn.adapter.subprocess.run", return_value=empty_proc) as mock_run, \
             patch("core.vpn.adapter.os.path.exists", return_value=True), \
             patch("core.vpn.adapter.time.sleep"):
            self.assertFalse(ensure_tap_interface(log_cb=lambda m: None))
        installer_calls = [c for c in mock_run.call_args_list if isinstance(c.args[0], list) and str(c.args[0][0]).endswith("tap_setup.exe")]
        self.assertEqual(len(installer_calls), 1)


if __name__ == "__main__":
    unittest.main()

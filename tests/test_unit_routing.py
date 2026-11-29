import unittest
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.routing.proxifier import generate_proxifier_profile, inject_registry_license, stop_proxifier
from core.routing.proxy import is_proxy_socket_alive, start_3proxy
from core.routing.supervisor import RouteSupervisor

class TestUnitRouting(unittest.TestCase):
    def test_profile_generation(self):
        ppx = generate_proxifier_profile(10800, ["msedge.exe"])
        self.assertIn("10800", ppx)
        self.assertIn("STOVE_Isolation", ppx)
        self.assertIn("Game_Direct", ppx)
        self.assertIn("trgame.exe", ppx)
        self.assertIn("msedge.exe", ppx)

    def test_registry_license(self):
        ok = inject_registry_license(lambda m: None)
        self.assertTrue(ok)

    def test_socket_check_closed_port(self):
        # Cổng 59999 chưa mở phải trả về False, không văng ngoại lệ
        alive = is_proxy_socket_alive(port=59999, timeout=0.2)
        self.assertFalse(alive)

    def test_supervisor_initial_state(self):
        sup = RouteSupervisor()
        self.assertIsNone(sup.proxy_process)
        self.assertIsNone(sup.proxifier_process)
        self.assertFalse(sup.is_healthy())

    def test_start_routing_uses_passed_vpn_ip_without_adapter_poll(self):
        from unittest.mock import patch

        sup = RouteSupervisor(proxy_port=10800)
        log_cb = lambda m: None
        with patch("core.routing.supervisor.get_interface_ip") as mock_get_ip, \
             patch("core.routing.supervisor.start_3proxy", return_value=(False, None)) as mock_start_3proxy:
            ok = sup.start_routing("AutoKoreaVPN", ["msedge.exe"], log_cb=log_cb, vpn_ip="10.211.1.99")
        self.assertFalse(ok)
        mock_get_ip.assert_not_called()
        mock_start_3proxy.assert_called_once_with("10.211.1.99", port=10800, log_cb=log_cb)

    def test_stop_proxifier_skips_taskkill_when_not_running(self):
        from unittest.mock import patch

        with patch("core.routing.proxifier.is_process_running", return_value=False) as mock_running, \
             patch("core.routing.proxifier.subprocess.run") as mock_run:
            stop_proxifier()

        mock_run.assert_not_called()
        self.assertEqual(mock_running.call_count, 2)

    def test_stop_proxifier_waits_for_process_exit_after_taskkill(self):
        from unittest.mock import patch

        # Proxifier.exe: True (initial check) -> True (poll 1) -> False (poll 2, exited)
        # WinSystemHelper.exe: False (initial check)
        running_sequence = iter([True, True, False, False])

        with patch("core.routing.proxifier.is_process_running", side_effect=lambda name: next(running_sequence)) as mock_running, \
             patch("core.routing.proxifier.subprocess.run") as mock_run, \
             patch("core.routing.proxifier.time.sleep") as mock_sleep:
            stop_proxifier()

        mock_run.assert_called_once()
        self.assertIn("Proxifier.exe", mock_run.call_args[0][0])
        self.assertEqual(mock_running.call_count, 4)
        mock_sleep.assert_called_once_with(0.05)

    def test_start_3proxy_fails_fast_on_early_exit(self):
        from unittest.mock import MagicMock, patch
        import io

        mock_proc = MagicMock()
        mock_proc.poll.return_value = 1
        mock_proc.stderr = io.BytesIO(b"bind error")

        with patch("core.routing.proxy.ensure_3proxy_ready", return_value=True), \
             patch("core.routing.proxy.stop_3proxy"), \
             patch("core.routing.proxy.subprocess.Popen", return_value=mock_proc), \
             patch("core.routing.proxy.is_proxy_socket_alive") as mock_alive:
            ok, proc = start_3proxy("10.211.1.99", port=10800, log_cb=lambda m: None)

        self.assertFalse(ok)
        self.assertIsNone(proc)
        mock_alive.assert_not_called()

    def test_start_3proxy_succeeds_immediately_when_socket_alive(self):
        from unittest.mock import MagicMock, patch

        mock_proc = MagicMock()
        mock_proc.poll.return_value = None

        with patch("core.routing.proxy.ensure_3proxy_ready", return_value=True), \
             patch("core.routing.proxy.stop_3proxy"), \
             patch("core.routing.proxy.subprocess.Popen", return_value=mock_proc), \
             patch("core.routing.proxy.is_proxy_socket_alive", return_value=True) as mock_alive, \
             patch("core.routing.proxy.time.sleep") as mock_sleep:
            ok, proc = start_3proxy("10.211.1.99", port=10800, log_cb=lambda m: None)

        self.assertTrue(ok)
        self.assertIs(proc, mock_proc)
        mock_alive.assert_called_once_with(port=10800, timeout=0.3)
        mock_sleep.assert_not_called()

if __name__ == "__main__":
    unittest.main()

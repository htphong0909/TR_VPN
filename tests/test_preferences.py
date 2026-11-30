import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.vpn import blacklist


class TestPreferencesPersistence(unittest.TestCase):
    def test_get_preferences_returns_defaults_when_config_missing_or_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with patch.object(blacklist, "CONFIG_FILE", cfg_path):
                prefs = blacklist.get_preferences()
                self.assertEqual(prefs, {"browser": "msedge.exe", "mode": "proxy"})
                self.assertTrue(os.path.isfile(cfg_path))

                with open(cfg_path, "w", encoding="utf-8") as f:
                    json.dump({"last_connected": "kr1", "blacklist": {"bad": {"reason": "x"}}}, f)
                prefs_legacy = blacklist.get_preferences()
                self.assertEqual(prefs_legacy, {"browser": "msedge.exe", "mode": "proxy"})

    def test_update_preferences_persists_across_reloads_without_clobbering_blacklist(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"last_connected": "kr-top", "blacklist": {"dead": {"reason": "timeout"}}}, f)

            with patch.object(blacklist, "CONFIG_FILE", cfg_path):
                saved = blacklist.update_preferences(browser="chrome.exe", mode="global")
                self.assertEqual(saved, {"browser": "chrome.exe", "mode": "global"})
                self.assertEqual(blacklist.get_preferences(), {"browser": "chrome.exe", "mode": "global"})

                cfg = blacklist.load_config()
                self.assertEqual(cfg["last_connected"], "kr-top")
                self.assertIn("dead", cfg["blacklist"])
                self.assertEqual(cfg["preferences"], {"browser": "chrome.exe", "mode": "global"})

    def test_update_preferences_supports_partial_updates(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with patch.object(blacklist, "CONFIG_FILE", cfg_path):
                blacklist.update_preferences(browser="firefox.exe", mode="global")
                updated = blacklist.update_preferences(browser="chrome.exe")
                self.assertEqual(updated, {"browser": "chrome.exe", "mode": "global"})
                updated = blacklist.update_preferences(mode="proxy")
                self.assertEqual(updated, {"browser": "chrome.exe", "mode": "proxy"})

    def test_update_preferences_rejects_invalid_browser_or_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with patch.object(blacklist, "CONFIG_FILE", cfg_path):
                with self.assertRaises(ValueError):
                    blacklist.update_preferences(browser="opera.exe")
                with self.assertRaises(ValueError):
                    blacklist.update_preferences(mode="split-weird")

    def test_get_preferences_falls_back_when_stored_values_corrupted(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"last_connected": None, "blacklist": {}, "preferences": {"browser": "bad.exe", "mode": 123}}, f)
            with patch.object(blacklist, "CONFIG_FILE", cfg_path):
                self.assertEqual(blacklist.get_preferences(), {"browser": "msedge.exe", "mode": "proxy"})


if __name__ == "__main__":
    unittest.main()

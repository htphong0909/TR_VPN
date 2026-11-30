import copy
import os
import json
import threading
import time
from typing import Optional
from core.common import CONFIG_FILE

SUPPORTED_BROWSERS = ("msedge.exe", "chrome.exe", "firefox.exe")
SUPPORTED_MODES = ("proxy", "global")
DEFAULT_PREFERENCES = {
    "browser": "msedge.exe",
    "mode": "proxy",
}

DEFAULT_CONFIG = {
    "last_connected": None,
    "blacklist": {},
    "preferences": dict(DEFAULT_PREFERENCES),
}

BLACKLIST_TTL_SECONDS = 6 * 3600
_CONFIG_LOCK = threading.RLock()


def _normalize_preferences(raw_prefs) -> dict[str, str]:
    prefs = dict(DEFAULT_PREFERENCES)
    if isinstance(raw_prefs, dict):
        browser = raw_prefs.get("browser")
        mode = raw_prefs.get("mode")
        if browser in SUPPORTED_BROWSERS:
            prefs["browser"] = browser
        if mode in SUPPORTED_MODES:
            prefs["mode"] = mode
    return prefs


def load_config():
    with _CONFIG_LOCK:
        if not os.path.exists(CONFIG_FILE):
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            save_config(cfg)
            return cfg
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if not isinstance(cfg, dict):
                return copy.deepcopy(DEFAULT_CONFIG)

            # Tự động dọn dẹp các máy chủ trong blacklist đã hết hạn TTL (6 giờ)
            now = time.time()
            cleaned_bl = {}
            changed = False
            raw_bl = cfg.get("blacklist", {})
            if not isinstance(raw_bl, dict):
                raw_bl = {}
                changed = True
            for host, info in raw_bl.items():
                if isinstance(info, dict):
                    added_at = info.get("timestamp")
                    if isinstance(added_at, bool) or not isinstance(added_at, (int, float)):
                        cleaned_bl[host] = info
                    elif now - added_at < BLACKLIST_TTL_SECONDS:
                        cleaned_bl[host] = info
                    else:
                        changed = True
                else:
                    cleaned_bl[host] = info

            cfg["blacklist"] = cleaned_bl
            cfg["preferences"] = _normalize_preferences(cfg.get("preferences"))

            if changed:
                save_config(cfg)

            return cfg
        except Exception:
            return copy.deepcopy(DEFAULT_CONFIG)


def save_config(config):
    with _CONFIG_LOCK:
        tmp_path = CONFIG_FILE + ".tmp"
        try:
            parent = os.path.dirname(CONFIG_FILE)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(config, f, indent=4, ensure_ascii=False)
            os.replace(tmp_path, CONFIG_FILE)
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass


def add_to_blacklist(host, reason):
    with _CONFIG_LOCK:
        config = load_config()
        date_str = time.strftime("%Y-%m-%d %H:%M:%S")
        config.setdefault("blacklist", {})[host] = {
            "date": date_str,
            "reason": reason,
            "timestamp": time.time()
        }
        save_config(config)


def remove_from_blacklist(host):
    with _CONFIG_LOCK:
        config = load_config()
        if host in config.get("blacklist", {}):
            del config["blacklist"][host]
            save_config(config)


def get_last_connected():
    return load_config().get("last_connected")


def set_last_connected(host):
    with _CONFIG_LOCK:
        config = load_config()
        config["last_connected"] = host
        save_config(config)


def get_preferences() -> dict[str, str]:
    with _CONFIG_LOCK:
        cfg = load_config()
        return _normalize_preferences(cfg.get("preferences"))


def update_preferences(browser: Optional[str] = None, mode: Optional[str] = None) -> dict[str, str]:
    with _CONFIG_LOCK:
        config = load_config()
        prefs = _normalize_preferences(config.get("preferences"))
        if browser is not None:
            if browser not in SUPPORTED_BROWSERS:
                raise ValueError(f"Trình duyệt không được hỗ trợ: {browser}")
            prefs["browser"] = browser
        if mode is not None:
            if mode not in SUPPORTED_MODES:
                raise ValueError(f"Chế độ phân luồng không hợp lệ: {mode}")
            prefs["mode"] = mode
        config["preferences"] = prefs
        save_config(config)
        return dict(prefs)

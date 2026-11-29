import os
import json
import time
from core.common import CONFIG_FILE

DEFAULT_CONFIG = {
    "last_connected": None,
    "blacklist": {}
}

BLACKLIST_TTL_SECONDS = 6 * 3600

def load_config():
    if not os.path.exists(CONFIG_FILE):
        save_config(DEFAULT_CONFIG)
        return DEFAULT_CONFIG.copy()
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            cfg = json.load(f)
            
        # Tự động dọn dẹp các máy chủ trong blacklist đã hết hạn TTL (6 giờ)
        now = time.time()
        cleaned_bl = {}
        changed = False
        for host, info in cfg.get("blacklist", {}).items():
            if isinstance(info, dict):
                added_at = info.get("timestamp", 0)
                if now - added_at < BLACKLIST_TTL_SECONDS:
                    cleaned_bl[host] = info
                else:
                    changed = True
            else:
                cleaned_bl[host] = info
                
        if changed:
            cfg["blacklist"] = cleaned_bl
            save_config(cfg)
            
        return cfg
    except Exception:
        return DEFAULT_CONFIG.copy()

def save_config(config):
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=4, ensure_ascii=False)
    except Exception:
        pass

def add_to_blacklist(host, reason):
    config = load_config()
    date_str = time.strftime("%Y-%m-%d %H:%M:%S")
    config.setdefault("blacklist", {})[host] = {
        "date": date_str,
        "reason": reason,
        "timestamp": time.time()
    }
    save_config(config)

def remove_from_blacklist(host):
    config = load_config()
    if host in config.get("blacklist", {}):
        del config["blacklist"][host]
        save_config(config)

def get_last_connected():
    return load_config().get("last_connected")

def set_last_connected(host):
    config = load_config()
    config["last_connected"] = host
    save_config(config)

import csv
import io
import requests
from core.vpn.blacklist import load_config
from core.vpn.probe import probe_and_rank_servers

VPN_GATE_URL = "https://www.vpngate.net/api/iphone/"
_CACHED_SERVERS = {}

def calculate_server_score(speed_bytes, ping_ms, sessions):
    speed_mbps = speed_bytes / (1024 * 1024)
    ping_val = max(1, ping_ms)
    session_val = max(1, sessions)
    
    # Công thức tối ưu hóa: Điểm càng cao máy chủ càng tốt
    score = (speed_mbps * 2.0) + (1000.0 / ping_val * 3.0) + (500.0 / session_val)
    return round(score, 2)

def get_korea_servers_from_web(log_cb=print, probe=True):
    log_cb("⏳ Đang tải danh sách máy chủ từ VPN Gate qua HTTPS...")
    try:
        response = requests.get(VPN_GATE_URL, timeout=12)
        response.raise_for_status()
        csv_data = response.text
    except Exception as e:
        log_cb(f"❌ Lỗi kết nối máy chủ VPN Gate: {e}")
        return []

    lines = csv_data.splitlines()
    csv_lines = [l for l in lines if not l.startswith("*") and l.strip()]

    if len(csv_lines) < 2:
        log_cb("⚠️ Danh sách máy chủ phản hồi rỗng.")
        return []

    reader = csv.DictReader(io.StringIO("\n".join(csv_lines)))
    _CACHED_SERVERS.clear()
    servers = []
    config = load_config()
    blacklist = config.get("blacklist", {})

    for row in reader:
        cc = row.get("CountryShort", "").upper()
        if cc == "KR":
            host = row.get("#HostName") or row.get("HostName") or row.get("IP", "")
            host = host.strip()
            if not host:
                continue

            if host in blacklist:
                continue

            try:
                speed_bytes = int(row.get("Speed", 0))
                speed_mbps = round(speed_bytes / (1024 * 1024), 2)
                ping_ms = int(row.get("Ping", 999))
                sessions = int(row.get("NumVpnSessions", 999))
                ovpn_b64 = row.get("OpenVPN_ConfigData_Base64", "")
            except ValueError:
                continue

            if not ovpn_b64:
                continue

            score = calculate_server_score(speed_bytes, ping_ms, sessions)
            _CACHED_SERVERS[host] = ovpn_b64

            servers.append({
                "score": score,
                "hostname": host,
                "speed": speed_mbps,
                "ping": ping_ms,
                "sessions": sessions,
                "ip": row.get("IP", "")
            })

    if probe and servers:
        servers = probe_and_rank_servers(servers, _CACHED_SERVERS, log_cb=log_cb)
    else:
        # Sắp xếp từ điểm cao xuống thấp
        servers.sort(key=lambda s: s["score"], reverse=True)
    log_cb(f"✅ Đã tải và tối ưu hóa danh sách {len(servers)} máy chủ.")
    return servers

import base64
import re
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional
from core.common import CREATE_NO_WINDOW


def parse_ovpn_endpoint(ovpn_b64: str) -> tuple[Optional[str], Optional[int], str]:
    """Decode Base64 OVPN config and extract (remote_ip, port, proto)."""
    if not ovpn_b64:
        return None, None, "tcp"
    try:
        raw = base64.b64decode(ovpn_b64, validate=True).decode("utf-8", errors="ignore")
    except Exception:
        return None, None, "tcp"

    proto_match = re.search(r"^\s*proto\s+(\S+)", raw, re.IGNORECASE | re.MULTILINE)
    proto = proto_match.group(1).lower() if proto_match else "tcp"
    if proto.startswith("udp"):
        proto = "udp"
    else:
        proto = "tcp"

    remote_match = re.search(r"^\s*remote\s+(\S+)\s+(\d+)", raw, re.IGNORECASE | re.MULTILINE)
    if not remote_match:
        return None, None, proto

    return remote_match.group(1).strip(), int(remote_match.group(2)), proto


def probe_tcp_endpoint(ip: str, port: int, timeout: float = 1.5) -> tuple[bool, Optional[float]]:
    """Measure real TCP handshake RTT in ms to an OpenVPN TCP port."""
    t0 = time.perf_counter()
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True, round((time.perf_counter() - t0) * 1000, 1)
    except Exception:
        return False, None


def probe_udp_icmp(ip: str, timeout_ms: int = 1000) -> tuple[bool, Optional[float]]:
    """Measure ICMP ping RTT in ms for UDP servers where TCP connect is inapplicable."""
    try:
        res = subprocess.run(
            ["ping", "-n", "1", "-w", str(timeout_ms), ip],
            capture_output=True,
            text=True,
            timeout=(timeout_ms / 1000.0) + 1.5,
            creationflags=CREATE_NO_WINDOW,
        )
        if res.returncode != 0:
            return False, None
        m = re.search(r"(?:time|thời gian)[=<]\s*(\d+)\s*ms", res.stdout, re.IGNORECASE)
        if m:
            return True, float(m.group(1))
        return True, float(timeout_ms) * 0.5
    except Exception:
        return False, None


def calculate_real_server_score(
    speed_mbps: float,
    rtt_ms: Optional[float],
    sessions: int,
    reachable: bool,
    proto: str = "tcp",
) -> float:
    """Rank reachable servers primarily by measured RTT, speed, and low session load."""
    if not reachable:
        return -1000.0 + min(speed_mbps, 100.0) * 0.01

    effective_rtt = max(5.0, float(rtt_ms) if rtt_ms is not None else 350.0)
    rtt_score = 4000.0 / effective_rtt
    speed_score = min(float(speed_mbps), 300.0) * 0.6
    session_penalty = min(max(0, int(sessions)), 200) * 0.25
    proto_bonus = 8.0 if proto == "tcp" else 0.0
    return round(rtt_score + speed_score + proto_bonus - session_penalty, 2)


def _probe_single_server(server: dict, ovpn_b64: str) -> dict:
    ip, port, proto = parse_ovpn_endpoint(ovpn_b64)
    target_ip = ip or server.get("ip", "")
    reachable = False
    real_rtt_ms = None

    if target_ip and proto == "tcp" and port:
        reachable, real_rtt_ms = probe_tcp_endpoint(target_ip, port, timeout=1.5)
    elif target_ip and proto == "udp":
        reachable, real_rtt_ms = probe_udp_icmp(target_ip, timeout_ms=1000)
        if not reachable:
            # Some networks block ICMP while UDP OpenVPN still works; keep behind verified hosts
            reachable = True
            real_rtt_ms = 320.0

    enriched = dict(server)
    enriched["ip"] = target_ip
    enriched["port"] = port
    enriched["proto"] = proto
    enriched["reachable"] = reachable
    enriched["real_rtt_ms"] = real_rtt_ms
    enriched["score"] = calculate_real_server_score(
        speed_mbps=enriched.get("speed", 0.0),
        rtt_ms=real_rtt_ms,
        sessions=enriched.get("sessions", 0),
        reachable=reachable,
        proto=proto,
    )
    return enriched


def probe_and_rank_servers(
    servers: list[dict],
    b64_map: dict[str, str],
    log_cb=print,
    max_workers: int = 16,
) -> list[dict]:
    """Concurrently probe all candidate servers and sort by real-RTT score descending."""
    if not servers:
        return []

    with ThreadPoolExecutor(max_workers=min(max_workers, len(servers))) as pool:
        futures = [
            pool.submit(_probe_single_server, srv, b64_map.get(srv.get("hostname", ""), ""))
            for srv in servers
        ]
        ranked = [f.result() for f in futures]

    ranked.sort(key=lambda s: (s.get("reachable", False), s.get("score", -9999.0)), reverse=True)
    alive_count = sum(1 for s in ranked if s.get("reachable"))
    log_cb(f"📡 Đã đo RTT thực tế {len(ranked)} máy chủ ({alive_count} máy chủ phản hồi tốt).")
    return ranked

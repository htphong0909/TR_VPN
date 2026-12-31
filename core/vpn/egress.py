from typing import Optional
import requests

EGRESS_ENDPOINTS = (
    "https://ipinfo.io/json",
    "https://ipv4.geojs.io/v1/ip/geo.json",
)


def _probe_egress(
    proxies: Optional[dict[str, str]],
    timeout: float,
    log_cb,
    via_label: str,
) -> tuple[bool, Optional[str], Optional[str], str]:
    last_err = "Không nhận được phản hồi GeoIP"
    req_kwargs = {"timeout": timeout}
    if proxies is not None:
        req_kwargs["proxies"] = proxies

    for url in EGRESS_ENDPOINTS:
        try:
            resp = requests.get(url, **req_kwargs)
            if resp.status_code != 200:
                last_err = f"HTTP {resp.status_code} từ {url}"
                continue
            data = resp.json()
            ip = data.get("ip") or data.get("query")
            cc = data.get("countryCode") or data.get("country_code") or data.get("country")
            cc_norm = (str(cc).strip().upper() if cc is not None else "") or None
            if not ip:
                last_err = f"Thiếu trường IP từ {url}"
                continue
            if cc_norm is None:
                last_err = f"Thiếu mã quốc gia từ {url}"
                continue
            if cc_norm == "KR":
                log_cb(f"✅ Xác minh tunnel KR thật {via_label}: {ip} ({cc_norm})")
                return True, str(ip).strip(), cc_norm, "OK"
            last_err = f"IP {ip} thuộc quốc gia '{cc_norm}', không phải KR"
            log_cb(f"❌ Tunnel không phải KR ({cc_norm}): {last_err}")
            return False, str(ip).strip(), cc_norm, last_err
        except Exception as e:
            last_err = str(e)

    log_cb(f"❌ Tunnel không thông mạng KR {via_label}: {last_err}")
    return False, None, None, last_err


def verify_socks5_kr_egress(
    proxy_port: int = 10800,
    timeout: float = 4.0,
    log_cb=print,
) -> tuple[bool, Optional[str], Optional[str], str]:
    """Verify actual internet egress and KR country code through local SOCKS5 proxy."""
    proxy_url = f"socks5h://127.0.0.1:{proxy_port}"
    proxies = {"http": proxy_url, "https": proxy_url}
    return _probe_egress(proxies=proxies, timeout=timeout, log_cb=log_cb, via_label="qua SOCKS5")


def verify_socks5_liveness(
    proxy_port: int = 10800,
    timeout: float = 4.0,
) -> tuple[bool, Optional[str], Optional[str], str]:
    """Silent liveness check wrapping verify_socks5_kr_egress for background watchdogs."""
    return verify_socks5_kr_egress(proxy_port=proxy_port, timeout=timeout, log_cb=lambda m: None)


def verify_direct_liveness(
    timeout: float = 4.0,
) -> tuple[bool, Optional[str], Optional[str], str]:
    """Silent direct KR egress probe without proxy for Global Mode watchdog liveness checks."""
    return _probe_egress(proxies=None, timeout=timeout, log_cb=lambda m: None, via_label="trực tiếp")

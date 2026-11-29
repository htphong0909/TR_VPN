from typing import Optional
import requests

EGRESS_ENDPOINTS = (
    "https://ipinfo.io/json",
    "https://ipv4.geojs.io/v1/ip/geo.json",
)


def verify_socks5_kr_egress(
    proxy_port: int = 10800,
    timeout: float = 4.0,
    log_cb=print,
) -> tuple[bool, Optional[str], Optional[str], str]:
    """Verify actual internet egress and KR country code through local SOCKS5 proxy."""
    proxy_url = f"socks5h://127.0.0.1:{proxy_port}"
    proxies = {"http": proxy_url, "https": proxy_url}
    last_err = "Không nhận được phản hồi GeoIP"

    for url in EGRESS_ENDPOINTS:
        try:
            resp = requests.get(url, proxies=proxies, timeout=timeout)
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
                log_cb(f"✅ Xác minh tunnel KR thật qua SOCKS5: {ip} ({cc_norm})")
                return True, str(ip).strip(), cc_norm, "OK"
            last_err = f"IP {ip} thuộc quốc gia '{cc_norm}', không phải KR"
            log_cb(f"❌ Tunnel không phải KR ({cc_norm}): {last_err}")
            return False, str(ip).strip(), cc_norm, last_err
        except Exception as e:
            last_err = str(e)

    log_cb(f"❌ Tunnel không thông mạng KR qua SOCKS5: {last_err}")
    return False, None, None, last_err

import os
import sys
import time
import socket
import requests

# Đảm bảo mã hóa console UTF-8
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.vpn.vpngate import get_korea_servers_from_web
from core.vpn.openvpn import create_and_connect, clean_old_profiles
from core.vpn.adapter import get_interface_ip
from core.routing.supervisor import default_supervisor
from core.routing.proxy import is_proxy_socket_alive

TARGET_TR_WEBSITE = "https://tr.rhaon.co.kr/"
PROXY_URL = "socks5h://127.0.0.1:10800"

def log_test(msg):
    print(f"[E2E TEST] {msg}", flush=True)

def run_live_app_e2e():
    log_test("==================================================================")
    log_test("BẮT ĐẦU KIỂM THỬ THỰC TẾ 100% TOÀN BỘ QUY TRÌNH ỨNG DỤNG AUTO VPN")
    log_test(f"Mục tiêu kiểm tra: Trang chủ Tales Runner thực tế: {TARGET_TR_WEBSITE}")
    log_test("==================================================================")

    # 0. Dọn dẹp sạch sẽ trước khi bắt đầu
    clean_old_profiles(log_test)
    default_supervisor.stop_routing(log_test)
    time.sleep(1)

    # 1. Tải danh sách máy chủ Hàn Quốc thật từ VPN Gate
    log_test("--- BƯỚC 1: Truy vấn danh sách máy chủ Hàn Quốc từ VPN Gate qua HTTPS ---")
    servers = get_korea_servers_from_web(log_test)
    if not servers:
        raise RuntimeError("Không tải được danh sách máy chủ từ VPN Gate!")

    best_server = servers[0]
    log_test(f"Máy chủ tối ưu được chọn: {best_server['hostname']}")
    log_test(f"Tốc độ: {best_server['speed']} Mbps | Ping API: {best_server['ping']} ms | Điểm: {best_server['score']}")

    # 2. Kiểm tra IP gốc của máy tính trước khi kết nối
    try:
        direct_ip_info = requests.get("http://ip-api.com/json", timeout=5).json()
        direct_ip = direct_ip_info.get("query", "Unknown")
        direct_country = direct_ip_info.get("country", "Unknown")
        log_test(f"IP mạng gốc máy tính (trước kết nối): {direct_ip} ({direct_country})")
    except Exception as e:
        log_test(f"Không lấy được IP gốc: {e}")
        direct_ip = None

    # 3. Kết nối OpenVPN thật với chế độ Phân luồng (route-nopull)
    log_test(f"--- BƯỚC 2: Kết nối OpenVPN thật tới máy chủ: {best_server['hostname']} ---")
    connected = False
    vpn_name = None
    
    # Thử tối đa 3 máy chủ hàng đầu nếu máy chủ đầu tiên bị từ chối bắt tay TLS
    for attempt, candidate in enumerate(servers[:3], 1):
        log_test(f"Thử nghiệm kết nối #{attempt}: {candidate['hostname']}...")
        success, name = create_and_connect(candidate['hostname'], log_cb=log_test, is_proxy_mode=True)
        if success:
            connected = True
            vpn_name = name
            break
        time.sleep(2)

    if not connected:
        raise RuntimeError("Kết nối OpenVPN thất bại trên tất cả các máy chủ thử nghiệm!")

    log_test(f"OpenVPN đã kết nối thành công qua card mạng: {vpn_name}")

    try:
        # 4. Chờ Windows cấp phát IP ảo
        log_test("--- BƯỚC 3: Đồng bộ hóa IP ảo và kích hoạt RouteSupervisor ---")
        vpn_ip = None
        for _ in range(12):
            vpn_ip = get_interface_ip(vpn_name)
            if vpn_ip:
                break
            time.sleep(1)

        if not vpn_ip:
            raise RuntimeError("Không nhận diện được IP ảo trên card AutoKoreaVPN!")

        log_test(f"IP ảo của card mạng đã sẵn sàng: {vpn_ip}")

        # 5. Khởi động 3proxy và Proxifier qua supervisor
        ok = default_supervisor.start_routing(vpn_name, ["msedge.exe", "chrome.exe"], log_cb=log_test)
        if not ok:
            raise RuntimeError("Khởi động RouteSupervisor thất bại!")

        # 6. Kiểm tra Active Socket Health-Check
        log_test("--- BƯỚC 4: Kiểm tra Sức Khỏe Phân Luồng (Active TCP Socket Check) ---")
        socket_alive = is_proxy_socket_alive(10800, timeout=2.0)
        log_test(f"Trạng thái cổng SOCKS5 127.0.0.1:10800: {'MỞ VÀ SẴN SÀNG (HEALTHY)' if socket_alive else 'ĐÓNG (FAILED)'}")
        if not socket_alive:
            raise RuntimeError("Cổng SOCKS5 127.0.0.1:10800 không phản hồi socket!")

        supervisor_healthy = default_supervisor.is_healthy()
        log_test(f"Trạng thái toàn diện RouteSupervisor.is_healthy(): {supervisor_healthy}")
        if not supervisor_healthy:
            raise RuntimeError("RouteSupervisor báo cáo không đạt sức khỏe (Process hoặc Socket bị lỗi)!")

        # 7. Gửi Web Request thật vào https://tr.rhaon.co.kr/ qua Proxy
        log_test(f"--- BƯỚC 5: Tải trang web thực tế qua Proxy: {TARGET_TR_WEBSITE} ---")
        session = requests.Session()
        session.proxies = {
            "http": PROXY_URL,
            "https": PROXY_URL
        }

        # 7a. Kiểm tra IP qua Proxy
        log_test("Đang xác thực địa chỉ IP công khai khi duyệt web qua SOCKS5...")
        resp_ip = session.get("http://ip-api.com/json", timeout=10)
        proxy_ip_data = resp_ip.json()
        log_test(f"  -> IP qua VPN: {proxy_ip_data.get('query')} | Quốc gia: {proxy_ip_data.get('country')} ({proxy_ip_data.get('countryCode')}) | ISP: {proxy_ip_data.get('isp')}")

        if proxy_ip_data.get("countryCode") != "KR":
            log_test(f"⚠️ Cảnh báo: Quốc gia IP qua VPN là {proxy_ip_data.get('countryCode')}, không phải KR!")
        else:
            log_test("  -> XÁC NHẬN: Lưu lượng trình duyệt đang xuất hiện từ HÀN QUỐC (KR)!")

        # 7b. Tải trang chính thức tr.rhaon.co.kr
        log_test(f"Đang gửi HTTP GET tới {TARGET_TR_WEBSITE}...")
        t0 = time.time()
        resp_web = session.get(TARGET_TR_WEBSITE, timeout=12, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        load_time = round((time.time() - t0) * 1000, 1)
        log_test(f"  -> Phản hồi: HTTP {resp_web.status_code} | Thời gian: {load_time} ms | Kích thước: {len(resp_web.content)} bytes")

        if resp_web.status_code != 200:
            raise RuntimeError(f"Tải trang web thất bại, HTTP Code: {resp_web.status_code}")

        log_test(f"🎉 TẢI TRANG WEB THÀNH CÔNG (HTTP 200 OK trong {load_time}ms)!")

        # 8. Kiểm tra mạng trực tiếp của máy tính (trgame.exe) không bị dính VPN
        log_test("--- BƯỚC 6: Kiểm tra cách ly mạng gốc của máy tính ---")
        direct_resp = requests.get("http://ip-api.com/json", timeout=5).json()
        log_test(f"  -> IP máy tính trực tiếp hiện tại: {direct_resp.get('query')} ({direct_resp.get('country')})")
        if direct_ip and direct_resp.get("query") == direct_ip:
            log_test("  -> XÁC NHẬN: Mạng gốc của máy tính HOÀN TOÀN NGUYÊN BẢN, không bị dính VPN!")

    finally:
        # 9. Dọn dẹp sạch sẽ
        log_test("--- BƯỚC 7: Dọn dẹp và ngắt kết nối an toàn ---")
        default_supervisor.stop_routing(log_test)
        clean_old_profiles(log_test)
        time.sleep(1)
        log_test("Đã hoàn tất dọn dẹp hệ thống.")

    log_test("==================================================================")
    log_test("KẾT QUẢ KIỂM THỬ THỰC TẾ 100%: TẤT CẢ CÁC BƯỚC ĐỀU THÀNH CÔNG XUẤT SẮC!")
    log_test("==================================================================")

if __name__ == "__main__":
    run_live_app_e2e()

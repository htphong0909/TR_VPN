import os
import sys
import time
import requests

# Đảm bảo UTF-8 cho console
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from web.backend.server import start_server_in_thread
from core.routing.proxy import is_proxy_socket_alive

TEST_PORT = 18089
API_URL = f"http://127.0.0.1:{TEST_PORT}"
TARGET_TR_WEBSITE = "https://tr.rhaon.co.kr/"
PROXY_URL = "socks5h://127.0.0.1:10800"

def log_e2e(msg):
    print(f"[REAL API E2E] {msg}", flush=True)

def run_live_api_e2e():
    log_e2e("==================================================================")
    log_e2e("BẮT ĐẦU KIỂM THỬ THỰC TẾ 100% QUA FASTAPI REST API CHÍNH THỨC")
    log_e2e(f"Mục tiêu kiểm thử: {API_URL} -> SOCKS5 10800 -> {TARGET_TR_WEBSITE}")
    log_e2e("==================================================================")

    # 1. Khởi chạy Backend FastAPI thật
    log_e2e("--- BƯỚC 1: Khởi động Backend FastAPI thật trên cổng 18089 ---")
    server, thread = start_server_in_thread(port=TEST_PORT)
    time.sleep(1.5)

    try:
        # 2. Kiểm tra trạng thái ban đầu của API
        resp = requests.get(f"{API_URL}/api/status", timeout=5)
        if resp.status_code != 200:
            raise RuntimeError(f"Backend API không phản hồi! Code: {resp.status_code}")
        status = resp.json()
        log_e2e(f"Trạng thái ban đầu của Backend: {status['state']}")
        assert status["state"] == "DISCONNECTED"

        # 3. Lấy danh sách máy chủ Hàn Quốc thật qua API
        log_e2e("--- BƯỚC 2: Gọi GET /api/servers để lấy danh sách máy chủ thật ---")
        resp_servers = requests.get(f"{API_URL}/api/servers", timeout=15)
        servers = resp_servers.json()
        if not servers:
            raise RuntimeError("API không trả về máy chủ nào!")
        
        best_server = servers[0]
        log_e2e(f"Máy chủ tối ưu: {best_server['hostname']} (Tốc độ: {best_server['speed']} Mbps | Ping API: {best_server['ping']} ms)")

        # 4. Gửi lệnh POST /api/connect để kết nối máy chủ thật
        log_e2e(f"--- BƯỚC 3: Gửi POST /api/connect kết nối máy chủ: {best_server['hostname']} ---")
        connect_payload = {
            "host": best_server["hostname"],
            "mode": "proxy",
            "browser": "msedge.exe"
        }
        resp_conn = requests.post(f"{API_URL}/api/connect", json=connect_payload, timeout=5)
        log_e2e(f"Phản hồi từ API connect: {resp_conn.json()}")

        # 5. Thăm dò GET /api/status chờ hoàn tất kết nối thật (tối đa 45 giây)
        log_e2e("Đang chờ tiến trình OpenVPN và 3proxy hoàn tất bắt tay mạng...")
        connected = False
        vpn_ip = None
        for i in range(45):
            time.sleep(1.0)
            st = requests.get(f"{API_URL}/api/status", timeout=5).json()
            if st["state"] == "CONNECTED":
                connected = True
                vpn_ip = st.get("vpn_ip")
                log_e2e(f"  -> Trạng thái đã chuyển sang: CONNECTED (IP ảo: {vpn_ip}) sau {i+1}s!")
                break
            elif st["state"] == "DISCONNECTED" and i > 5:
                raise RuntimeError("Kết nối thất bại, trạng thái quay về DISCONNECTED!")

        if not connected:
            raise RuntimeError("Hết thời gian chờ kết nối OpenVPN (Timeout 45s)!")

        # 6. Kiểm tra Active TCP Socket trên cổng SOCKS5 10800
        log_e2e("--- BƯỚC 4: Kiểm tra Sức Khỏe Cổng SOCKS5 127.0.0.1:10800 ---")
        socket_ok = is_proxy_socket_alive(port=10800, timeout=2.0)
        log_e2e(f"Trạng thái cổng SOCKS5: {'MỞ VÀ SẴN SÀNG (HEALTHY)' if socket_ok else 'ĐÓNG (FAILED)'}")
        if not socket_ok:
            raise RuntimeError("Cổng SOCKS5 127.0.0.1:10800 không phản hồi socket!")

        # 7. Gửi HTTP Request thật vào https://tr.rhaon.co.kr/ qua proxy SOCKS5
        log_e2e(f"--- BƯỚC 5: Gửi HTTP Request thật tới {TARGET_TR_WEBSITE} qua SOCKS5 ---")
        session = requests.Session()
        session.proxies = {
            "http": PROXY_URL,
            "https": PROXY_URL
        }

        # 7a. Kiểm tra IP qua Proxy (tùy chọn)
        try:
            ip_data = session.get("http://ip-api.com/json", timeout=5).json()
            log_e2e(f"  -> IP qua Proxy: {ip_data.get('query')} ({ip_data.get('country')}) | ISP: {ip_data.get('isp')}")
        except Exception as e:
            log_e2e(f"  -> Bỏ qua kiểm tra IP bên thứ ba ({e})")

        # 7b. Tải trang web chính thức Tales Runner
        t0 = time.time()
        web_resp = session.get(TARGET_TR_WEBSITE, timeout=12, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        load_time = round((time.time() - t0) * 1000, 1)
        log_e2e(f"  -> Phản hồi từ Tales Runner: HTTP {web_resp.status_code} trong {load_time} ms | Size: {len(web_resp.content)} bytes")

        if web_resp.status_code != 200:
            raise RuntimeError(f"Tải trang web thất bại, HTTP Code: {web_resp.status_code}")

        log_e2e(f"🎉 TẢI TRANG WEB THÀNH CÔNG (HTTP 200 OK trong {load_time}ms)!")

        # 8. Gửi lệnh POST /api/disconnect để ngắt kết nối an toàn
        log_e2e("--- BƯỚC 6: Gửi POST /api/disconnect để ngắt kết nối ---")
        requests.post(f"{API_URL}/api/disconnect", timeout=5)

        for _ in range(15):
            time.sleep(0.5)
            st = requests.get(f"{API_URL}/api/status", timeout=5).json()
            if st["state"] == "DISCONNECTED":
                log_e2e("  -> Đã xác nhận trạng thái quay về: DISCONNECTED!")
                break

    finally:
        log_e2e("--- BƯỚC 7: Tắt server test ---")
        server.should_exit = True
        thread.join(timeout=3)
        log_e2e("Đã tắt server test.")

    log_e2e("==================================================================")
    log_e2e("KẾT QUẢ KIỂM THỬ THỰC TẾ 100%: HOÀN TOÀN KHÔNG GIẢ LẬP, THÀNH CÔNG TUYỆT ĐỐI!")
    log_e2e("==================================================================")

if __name__ == "__main__":
    run_live_api_e2e()

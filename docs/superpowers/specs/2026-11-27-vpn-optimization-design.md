# Thiết Kế Tối Ưu Toàn Diện AUTO_VPN (Tốc Độ, Ổn Định, Latency Thấp, Chống Lỗi)

- **Ngày tạo:** 2026-11-27
- **Trạng thái:** Đã duyệt (Approved)
- **Kiến trúc nền giữ nguyên:** OpenVPN (`tap-windows6` / adapter `AutoKoreaVPN`) + `3proxy` (SOCKS5 `127.0.0.1:10800`) + `Proxifier` (`talesrunner.ppx`) + FastAPI (`127.0.0.1:18080`) + PyWebView Native UI.

---

## 1. Bối Cảnh & Dữ Liệu Benchmark Trước Tối Ưu

Từ kết quả chạy thực tế `tests/benchmark_and_verify.py` (`benchmark_20261127_232029.json`):
1. **Cô lập tiến trình hoạt động đúng 100%:** Trình duyệt chọn (`msedge.exe` hoặc `chrome.exe`) + `Launcher.exe` + `xldr_talesrunner_kr_loader_win32.exe` đi qua IP Hàn Quốc (`218.52.95.131`) và vượt qua Tencent Cloud WAF 403 trên `https://tr.rhaon.co.kr/` và `https://tr.hangame.com/`. Trong khi đó `trgame.exe`, trình duyệt không chọn và các tiến trình thường giữ nguyên IP Việt Nam (`113.22.220.153`) và tiếp tục bị Rhaon chặn WAF.
2. **Overhead Proxifier + 3proxy rất thấp:** `Launcher.exe` qua Proxifier đạt `avg 732.1ms` (tương đương raw SOCKS5 `842.7ms`), còn `trgame.exe` Direct giữ `350–455ms`.
3. **Các nút thắt thực tế cần tối ưu:**
   - **Chọn server mù dẫn đến mất ~20–24s chờ timeout:** Server top #1 (`vpn746825511`) bị `Connection Timeout (20s)` trước khi nhảy sang `vpn691722441` (`6.75s`), nâng tổng thời gian kết nối lên `34.97s`.
   - **Độ trễ ~4.0–4.3s sau khi OpenVPN lên:** Do poll `PowerShell Get-NetIPAddress` (~1.25s/lần) lặp lại 2 lần ở `api.py` và `supervisor.py`, cộng thêm các `time.sleep` cứng (`0.3s + 0.8s + 0.3s + 1.0s`).
   - **Thiếu kiểm chứng tunnel sống:** OpenVPN báo `Initialization Sequence Completed` nhưng chưa kiểm tra xem tunnel có truyền dữ liệu ra Internet Hàn Quốc thật hay không.
   - **Thiếu bảo vệ trạng thái & tự phục hồi:** `current_state` không có `Lock`, không có Watchdog tự failover khi rớt mạng giữa chừng, `ensure_tap_interface()` chưa được gọi ở v3.0, `/api/launch-website` fallback `webbrowser.open()` có thể mở sai trình duyệt ngoài rule Proxifier, và `mode == "global"` chưa tiêm `redirect-gateway`.

---

## 2. Thiết Kế Kiến Trúc Tối Ưu

### 2.1. Pre-flight Probe & Xếp hạng theo RTT thực (`core/vpn/probe.py`, `core/vpn/vpngate.py`)
* Giải mã cấu hình Base64 của mỗi server KR để trích xuất `(ip, port, proto)` (`tcp` hoặc `udp`).
* Chạy thăm dò song song bằng `ThreadPoolExecutor(max_workers=16)`:
  * `proto == "tcp"`: gọi `socket.create_connection((ip, port), timeout=1.5)` đo chính xác RTT handshake TCP từ máy người dùng tới cổng OpenVPN. Server không kết nối được bị đánh dấu `reachable = False`.
  * `proto == "udp"`: gọi `ping -n 1 -w 1000 <ip>` đo RTT thực tế.
* Công thức tính điểm ưu tiên mới:
  * Loại/đẩy xuống cuối các server `reachable == False`.
  * Với server `reachable == True`: ưu tiên RTT thực thấp (`real_rtt_ms`), băng thông cao (`speed`), ít tải (`sessions`), và ưu tiên nhẹ `tcp` đã kiểm tra cổng mở chắc chắn hơn `udp` chưa xác minh cổng.
* Khi Auto-Connect: nếu `last_connected` còn nằm trong danh sách KR, không nằm trong blacklist và có `reachable == True` sau probe, đặt làm ứng viên **#1**.

### 2.2. Tăng tốc OpenVPN, Win32 IP Lookup & Kiểm chứng KR Egress (`core/common.py`, `core/vpn/adapter.py`, `core/vpn/openvpn.py`, `core/vpn/egress.py`, `core/routing/`)
* **Win32 API thay PowerShell/taskkill mù:**
  * `core/common.py`: cung cấp `is_process_running(exe_name)` dùng Win32 `CreateToolhelp32Snapshot` (~2ms, fallback `tasklist`).
  * `core/vpn/adapter.py`: `get_interface_ip(alias)` dùng Win32 `iphlpapi.GetAdaptersAddresses` (`~5ms`, fallback `netsh`) thay thế `PowerShell Get-NetIPAddress` (`~1254ms`).
* **OpenVPN tối ưu & Global mode đầy đủ:**
  * Bật `management 127.0.0.1 7505` và `remap-usr1 SIGTERM` trong `openvpn.py` để gửi `SIGTERM` êm trước khi fallback `taskkill`.
  * Giảm timeout mỗi lần thử kết nối xuống `15s` (kèm `connect-retry-max 1`, `hand-window 12`, `server-poll-timeout 8`, `ping 10`, `ping-exit 35`, `block-ipv6`).
  * Khi `is_proxy_mode=False` (Global mode), tiêm thêm `redirect-gateway def1 bypass-dhcp`, `dhcp-option DNS 8.8.8.8`, `dhcp-option DNS 8.8.4.4`, `route-metric 1`.
* **Routing không sleep mù & truyền `vpn_ip` trực tiếp:**
  * `RouteSupervisor.start_routing(vpn_name="AutoKoreaVPN", target_browsers=None, log_cb=print, vpn_ip=None)` nhận `vpn_ip` đã lấy sẵn từ controller (không poll lại lần 2).
  * `proxy.py` và `proxifier.py` chỉ chạy `taskkill` nếu `is_process_running()` là `True`, và dùng polling `0.1s` theo điều kiện thực (`is_proxy_socket_alive`, `is_process_running("Proxifier.exe")`) thay cho `sleep(0.8)` / `sleep(1.0)`.
* **Xác minh tunnel KR thật (`core/vpn/egress.py`):**
  * Sau khi `start_routing()` bật `3proxy` (`127.0.0.1:10800`), gọi `verify_socks5_kr_egress()` qua `socks5h://127.0.0.1:10800` tới `https://ipinfo.io/json` (fallback `https://ipv4.geojs.io/v1/ip/geo.json`, timeout `4s`).
  * Nếu lỗi mạng hoặc quốc gia trả về khác `"KR"`, lập tức dọn sạch kết nối, đưa host vào blacklist (`"Tunnel no KR egress"`), và thử ứng viên tiếp theo.

### 2.3. Thread-Safe `ConnectionController`, Auto-Failover Watchdog & An toàn Trình duyệt (`web/backend/controller.py`, `web/backend/api.py`, `main_app.py`)
* **Quản lý trạng thái an toàn luồng:**
  * Tách `ConnectionController` (có `threading.RLock`, `session_id`, `desired_connected`, `last_error`, `healthy`).
  * Thêm trạng thái `AppState.RECONNECTING = "RECONNECTING"`.
  * Mọi hàm kết nối/failover nền chỉ cập nhật state khi `session_id` còn khớp với phiên hiện tại và `desired_connected == True`. Nếu người dùng bấm Hủy/Ngắt, `session_id` tăng ngay và `desired_connected = False`.
* **Watchdog nền tự động phục hồi (mỗi `5s` khi `CONNECTED`):**
  * Kiểm tra `check_vpn_status()` và `default_supervisor.is_healthy()`.
  * Nếu rớt giữa chừng khi `desired_connected == True`: chuyển trạng thái sang `RECONNECTING`, blacklist server vừa rớt (`"Connection dropped"`), dọn OpenVPN + routing, và tự động nối lại qua tối đa **3 ứng viên khỏe tiếp theo** (không ảnh hưởng `trgame.exe` đang chạy Direct). Nếu toàn bộ đều hỏng → chuyển về `DISCONNECTED` và gán `last_error`.
* **Startup & Launch Website an toàn:**
  * `main_app.py` (và controller startup nếu cần) gọi `ensure_tap_interface()` để máy mới tự có card `AutoKoreaVPN`.
  * `POST /api/launch-website`: dùng `find_browser_exe(browser)` để tìm đúng trình duyệt đã chọn; nếu máy chưa cài trình duyệt đó, trả HTTP `400` + log hướng dẫn rõ ràng thay vì fallback sang `webbrowser.open()` (tránh lộ IP gốc).

### 2.4. Cập nhật Frontend (`web/frontend/`)
* Hiển thị trạng thái `RECONNECTING`, cảnh báo khi `data.healthy === false`, và banner hiển thị `data.last_error` nếu kết nối/failover thất bại.
* Hiển thị `real_rtt_ms` và `proto` (`TCP`/`UDP`) trên bảng server nếu có; hiển thị thông báo rõ khi `/api/launch-website` trả HTTP 400 (thay vì tự `window.open()` làm lộ IP gốc trên WebView).

---

## 3. Ràng Buộc Toàn Cục (Global Constraints)
* Nền tảng: Windows 10/11 x64, Python 3.12.9 embed (`runtime\python.exe`), chạy dưới quyền Administrator khi kết nối VPN/Proxifier.
* Giữ nguyên tương thích các endpoint REST hiện có (`/api/status`, `/api/servers`, `/api/servers/reload`, `/api/connect`, `/api/disconnect`, `/api/blacklist`, `/api/blacklist/{host}`, `/api/launch-website`, `/api/logs/stream`).
* Tuyệt đối không phá quy tắc cô lập: `trgame.exe` và các ứng dụng ngoài danh sách phải luôn đi `Direct`; chỉ trình duyệt chọn + danh sách launcher Tales Runner đi qua SOCKS5 `127.0.0.1:10800`.
* Mọi thay đổi phải viết unit test TDD trước, chạy pass toàn bộ offline suite và reset `config.json` sạch sau khi chạy unit test; sau đó kiểm chứng thực tế bằng `tests/benchmark_and_verify.py`.

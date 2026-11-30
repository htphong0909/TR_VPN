# Thiết Kế Nâng Cấp Giao Diện Tales Runner Liquid Glass, Lưu Profile Trình Duyệt & Khay Hệ Thống

- **Ngày tạo:** 2026-11-30
- **Trạng thái:** Chờ người dùng rà soát (Draft for Review)
- **Tham chiếu trực quan:** `giao_dien_TR/` (4 ảnh màn hình Tales Runner) & Phương án **A — Clear Liquid Glass × Tales Runner** đã chọn

---

## 1. Mục Tiêu & Phạm Vi

Bản nâng cấp giải quyết 3 yêu cầu cốt lõi trên nền kiến trúc hiện tại (`PyWebView` + `FastAPI` + `OpenVPN/3proxy/Proxifier`):

1. **Làm mới toàn bộ giao diện (`web/frontend/`) theo thẩm mỹ iOS 26 Liquid Glass kết hợp bản sắc Tales Runner (`giao_dien_TR`):**
   - Loại bỏ nền tối cyberpunk và các hộp nổi khối viền dày kiểu cũ.
   - Sử dụng nền trời cổ tích Talesland (`web/frontend/assets/tr-sky-bg.jpg`), thanh HUD nổi trên/dưới, huy hiệu la bàn vàng, và các lớp kính mờ quang học `Clear Liquid Glass`.
   - Sắp xếp lại điều hướng gồm đúng **2 tab chính trên thanh HUD**: **Sảnh VPN** và **Nhật ký** (không có tab Hạn chế).
2. **Lưu bền vững profile chọn trình duyệt & chế độ phân luồng:**
   - Tự động lưu lựa chọn trình duyệt (`msedge.exe`, `chrome.exe`, `firefox.exe`) và trạng thái bật/tắt `Phân luồng (Proxifier Hook)` vào `config.json` ngay khi người dùng thay đổi.
   - Tự động khôi phục đúng lựa chọn trước đó mỗi khi khởi động lại ứng dụng.
3. **Thu nhỏ xuống khay hệ thống (System Tray) khi đóng cửa sổ:**
   - Bấm nút đóng **`✕`** (hoặc nút thu xuống khay trên thanh HUD) sẽ **ẩn cửa sổ xuống góc phải dưới thanh taskbar** (ẩn khỏi taskbar chính), giữ kết nối VPN và watchdog tiếp tục chạy nền.
   - Bấm nút **`—`** (Minimize) vẫn thu nhỏ xuống thanh taskbar như bình thường.
   - Click trái / double-click icon dưới khay hệ thống để hiện lại cửa sổ; **chuột phải icon khay → `Thoát hẳn`** để ngắt kết nối VPN/Proxifier an toàn và đóng hoàn toàn ứng dụng.

---

## 2. Giao Diện Clear Liquid Glass × Tales Runner (`web/frontend/`)

### 2.1. Tài nguyên & Bảo toàn dòng nhị phân
- Lưu ảnh nền bầu trời Talesland vào `web/frontend/assets/tr-sky-bg.jpg` (chạy hoàn toàn offline trong gói ứng dụng, không phụ thuộc CDN ngoài).
- Bổ sung `*.jpg binary` và `*.png binary` vào `.gitattributes` để bảo đảm SHA-256 của ảnh nền đồng nhất giữa Windows, Git blob và gói ZIP auto-update.
- Toàn bộ icon trong giao diện sử dụng inline SVG thống nhất nét vẽ (không dùng emoji làm icon điều khiển).

### 2.2. Hệ thống vật liệu & Bố cục màn hình
- **Lớp nền (`body`):** Ảnh `assets/tr-sky-bg.jpg` phủ toàn màn hình (`background-size: cover; background-position: center`).
- **Chất liệu Clear Liquid Glass (`.lg-glass`):**
  - `backdrop-filter: blur(24px) saturate(190%)` (kèm `-webkit-backdrop-filter`), nền bán trong suốt sáng dịu (`rgba(255, 255, 255, 0.52)` cho vỏ ngoài, `rgba(255, 255, 255, 0.72)` cho khung điều khiển và `rgba(255, 255, 255, 0.84)` cho bảng máy chủ để đảm bảo độ tương phản chữ tối `≥ 7:1`).
  - Viền quang học khúc xạ ánh sáng (`inset 0 1.5px 1px rgba(255, 255, 255, 0.88)` + pseudo-element mask `1px` gradient trắng/xanh nhạt) và bán kính bo góc đồng tâm (`28px` vỏ ngoài → `20px` cột con → `14px` card/nút → `999px` pill).
- **Thanh HUD trên cùng (Floating Top Capsule):**
  - **Trái:** Pill trạng thái VPN (`#statusDot` + `#statusLabel`, hỗ trợ đầy đủ 5 trạng thái `DISCONNECTED`, `CONNECTING`, `CONNECTED`, `RECONNECTING`, `DISCONNECTING` và trạng thái cảnh báo `healthy === false`) + tiêu đề `AUTO KOREA VPN`.
  - **Giữa:** Segmented Capsule chuyển giữa **2 chế độ xem**:
    1. `Sảnh VPN` (mặc định): Hiển thị giao diện 2 cột gồm cột Điều khiển bên trái và Bảng máy chủ + thanh ticker log 1 dòng bên phải.
    2. `Nhật ký`: Mở rộng khung `#consoleOutput` toàn khung cửa sổ để theo dõi log SSE chi tiết và nút `Xóa log`.
  - **Phải:** 3 nút tròn kính mờ:
    - Làm mới danh sách máy chủ (kích hoạt `reloadServers()`).
    - Thu nhỏ xuống taskbar (`POST /api/window/minimize`).
    - Nút đỏ kính thu nhỏ xuống khay hệ thống (`POST /api/window/hide`).
- **Đầu cửa sổ nổi (Floating Window Header):**
  - Huy hiệu la bàn vàng (`svg`) ở góc trái + nhãn khu vực `Máy chủ Hàn Quốc (KR)` + chip phiên bản `#versionTag` kèm nút `#btnCheckUpdate` (`Kiểm tra cập nhật`) duy nhất.
- **Cột trái — Điều khiển & Profile (`Sảnh VPN`):**
  - Banner lỗi `#statusErrorBanner` (ẩn khi không có lỗi).
  - Thẻ telemetry: Tên máy chủ hiện tại, badge `#badgeVpnIp`, 2 thanh đo trực quan tốc độ (`Mbps`) và độ trễ RTT thực tế (`ms`).
  - Nút hành động chính `#btnAutoConnect` (kính cam pha ánh sáng) và `#btnDisconnect` (kính đỏ ruby).
  - Khung **Phân luồng Proxifier Hook**: công tắc `#chkProxyMode` + 3 pill chọn trình duyệt (`msedge.exe`, `chrome.exe`, `firefox.exe`) giữ input `name="browser"` để tương thích logic & test hiện có.
  - Hai nút truy cập nhanh cổng game chính thức: `https://tr.rhaon.co.kr/` và `https://tr.hangame.com/`.
- **Cột phải — Bảng máy chủ (`Sảnh VPN`):**
  - Thanh công cụ lọc nhanh trên frontend (`Tất cả`, `TCP ưu tiên`, `Ping < 80ms`), ô tìm nhanh theo hostname/IP, và nút `#btnReloadServers` (`Làm mới`).
  - Bảng `#serverTableBody` dựng thuần bằng DOM API (`textContent`, `addEventListener`, tuyệt đối không gán HTML thô), giữ class `.score-badge`, `.speed-text`, `.proto-tag` và hiển thị `real_rtt_ms` / `Timeout`.
  - Thanh ticker log rút gọn dưới đáy bảng hiển thị dòng log mới nhất kèm nút `Xem Nhật ký →` chuyển sang tab `Nhật ký`.
- **Thanh HUD dưới cùng:** Hiển thị trạng thái tóm tắt, trình duyệt đang lưu trong profile, và gợi ý đóng cửa sổ sẽ thu nhỏ xuống khay.

---

## 3. Lưu Profile Chọn Trình Duyệt (`config.json` & Backend API)

### 3.1. Schema `config.json` & An toàn đồng thời
Mở rộng `DEFAULT_CONFIG` trong `core/vpn/blacklist.py` (giữ nguyên toàn bộ hàm hiện có cho `blacklist` và `last_connected`):

```json
{
  "last_connected": null,
  "blacklist": {},
  "preferences": {
    "browser": "msedge.exe",
    "mode": "proxy"
  }
}
```

- **Tập giá trị hợp lệ:**
  - `SUPPORTED_BROWSERS = ("msedge.exe", "chrome.exe", "firefox.exe")`
  - `SUPPORTED_MODES = ("proxy", "global")`
- **An toàn luồng & ghi nguyên tử:**
  - Dùng `threading.RLock` bảo vệ mọi thao tác đọc/ghi `CONFIG_FILE` trong `core/vpn/blacklist.py`, ghi qua file tạm (`config.json.tmp` → `os.replace`) để tránh rách JSON khi đóng app đột ngột.
  - Hàm mới:
    - `get_preferences() -> dict`: Đọc `config.json`, trả về `{"browser": ..., "mode": ...}` đã chuẩn hóa; nếu thiếu hoặc giá trị không hợp lệ thì tự lùi về mặc định (`msedge.exe`, `proxy`).
    - `update_preferences(browser: Optional[str] = None, mode: Optional[str] = None) -> dict`: Kiểm tra giá trị hợp lệ (ném `ValueError` nếu sai), cập nhật vào `config.json` và trả về dict `preferences` mới nhất.

### 3.2. Backend API & Đồng bộ Frontend
- **`web/backend/api.py`:**
  - `GET /api/preferences`: Trả về `{"browser": "...", "mode": "..."}`.
  - `PUT /api/preferences`: Nhận `PreferencesRequest(browser: Optional[str], mode: Optional[str])`, gọi `update_preferences(...)`, trả về `200` với cấu hình đã lưu (hoặc `400` nếu giá trị không hợp lệ).
  - Trong `POST /api/connect`: Đồng bộ cập nhật `mode` và `browser` nếu hợp lệ để trạng thái kết nối lần cuối cũng nhất quán với profile đã chọn.
- **`web/frontend/app.js`:**
  - Trong `DOMContentLoaded`, gọi `await loadPreferences()` để lấy `/api/preferences`, cập nhật `#chkProxyMode.checked`, chọn đúng radio/pill `input[name="browser"]`, gọi `toggleProxyOptions()` và cập nhật nhãn trình duyệt ở thanh HUD dưới cùng.
  - Gắn listener `change` lên `#chkProxyMode` và các `input[name="browser"]` (không dùng inline `onchange=` nếu muốn sạch event binding, hoặc giữ tương thích HTML mà không dùng `onclick=`): mỗi lần đổi lựa chọn, gọi ngay `savePreferences()` (`PUT /api/preferences`) để lưu lập tức xuống `config.json`.

---

## 4. Thu Nhỏ Xuống Khay Hệ Thống & Vòng Đời Cửa Sổ

### 4.1. Kiến trúc module khay hệ thống (`core/desktop/tray.py`)
Sử dụng `System.Windows.Forms.NotifyIcon` và `System.Windows.Forms.ContextMenuStrip` qua `pythonnet` (`clr`) — tận dụng chính môi trường WinForms mà `pywebview` đang dùng trên Windows, **không thêm dependency mới** vào `requirements.txt`.

Lớp điều phối `WindowTrayManager`:
- **Thuộc tính & Trạng thái:**
  - `window`: Đối tượng cửa sổ `pywebview`.
  - `icon_path`: Đường dẫn tới `icon_app.ico`.
  - `status_provider`: Hàm lấy trạng thái hiện tại từ `controller.get_status()`.
  - `on_disconnect`: Hàm ngắt kết nối VPN từ menu khay.
  - `on_exit`: Hàm dọn dẹp hoàn toàn (`stop_watchdog`, `cancel_or_disconnect(async_mode=False)`, `emergency_cleanup()`, dừng `uvicorn`, gỡ tray icon, đóng cửa sổ).
  - `_force_exit: bool = False` (cờ phân biệt đóng tạm xuống khay với thoát hẳn).
- **Xử lý sự kiện đóng cửa sổ (`on_window_closing`):**
  - Gắn vào `window.events.closing`.
  - Nếu `_force_exit` là `False`: Gọi `hide_to_tray()` (`window.hide()` để ẩn hoàn toàn khỏi màn hình và taskbar) và **trả về `False`** để PyWebView (`Event.set()` hủy đóng khi handler trả `False`) giữ cửa sổ lại dưới khay.
  - Nếu `_force_exit` là `True`: Trả về `True` để cho phép đóng cửa sổ sạch sẽ.
- **Tương tác Icon Khay (`NotifyIcon`):**
  - Icon nạp từ `icon_app.ico` (fallback `SystemIcons.Application` nếu thiếu file).
  - **Click trái hoặc Double-click icon khay:** Gọi `restore_from_tray()` (`window.show()`, nếu đang minimized thì `window.restore()`).
  - **Chuột phải icon khay (`ContextMenuStrip`):**
    1. `Mở Auto Korea VPN` (in đậm, gọi `restore_from_tray()`).
    2. Dòng trạng thái động (disabled, ví dụ: `Trạng thái: Chưa kết nối` / `Đã kết nối: <host>` — cập nhật trong sự kiện `ContextMenuStrip.Opening`).
    3. `Ngắt kết nối VPN` (chỉ bật khi state thuộc `CONNECTING`, `CONNECTED`, `RECONNECTING`).
    4. Đường phân cách (`ToolStripSeparator`).
    5. `Thoát hẳn` (gọi `request_exit()`).
  - **Cập nhật tooltip động:** Đồng bộ ngắn gọn theo trạng thái VPN (`<= 63` ký tự giới hạn của WinForms `NotifyIcon.Text`) mỗi khi mở menu hoặc qua vòng cập nhật trạng thái nhẹ.

### 4.2. API điều khiển cửa sổ & Kích hoạt lại khi đang ẩn (`web/backend/api.py` & `main_app.py`)
- **`web/backend/api.py`:**
  - Đăng ký callback cửa sổ tùy chọn (`register_window_actions(show_cb, hide_cb, minimize_cb, dispose_tray_cb)`) mặc định là no-op an toàn cho test headless.
  - Thêm các route loopback nội bộ:
    - `POST /api/window/show` → gọi `show_cb()` (hiện lại cửa sổ từ khay).
    - `POST /api/window/hide` → gọi `hide_cb()` (ẩn cửa sổ xuống khay từ nút `✕` trên web HUD).
    - `POST /api/window/minimize` → gọi `minimize_cb()` (thu nhỏ xuống taskbar từ nút `—` trên web HUD).
  - Trong `POST /api/update/check`: callback `on_before_swap` gọi thêm `dispose_tray_cb()` trước khi swap để không sót icon ma dưới khay sau khi khởi động lại.
- **`main_app.py`:**
  - Trong `check_single_instance()`: Khi `ERROR_ALREADY_EXISTS`, dùng `urllib.request` (stdlib, không phá vỡ quy tắc lazy-import trước `run_startup_gate`) gửi `POST http://127.0.0.1:18080/api/window/show` (timeout `0.8s`); nếu thành công thì thoát tiến trình thứ 2 êm ái (cửa sổ đang ẩn dưới khay tự bật lên ngay cho người dùng). Nếu gọi thất bại mới hiện `MessageBoxW` thông báo app đang chạy như cũ.
  - Trong `main()`:
    - Tạo `window` như hiện tại, gắn `tray_manager` vào `window.events.closing` và `window.events.shown` (khởi tạo `NotifyIcon` trên chính WinForms UI thread ngay khi cửa sổ sẵn sàng, và dọn dẹp `tray_manager.dispose()` trong khối `finally` khi thoát hẳn).
    - Chuyển logic dừng an toàn khi `request_exit()` chạy xong để không gọi `os._exit(0)` trước khi `NotifyIcon` được `Dispose()` (tránh để lại icon ma dưới khay cho tới khi rê chuột qua).

---

## 5. Bảo Toàn Toàn Vẹn & Xử Lý Lỗi

- **Single-instance & Duplicate launch:** Nếu tiến trình phụ mở lại khi tiến trình chính đang chạy ngầm ở khay, quy tắc bảo vệ `atexit` hiện có của tiến trình phụ vẫn được giữ nguyên (không chạy `emergency_cleanup()` nếu `check_single_instance()` trả `False`).
- **Thoát khi đang kết nối VPN:** Bấm `Thoát hẳn` từ menu khay luôn thực thi đồng bộ `controller.cancel_or_disconnect(async_mode=False)` và `emergency_cleanup()` để đóng `openvpn.exe`, `3proxy.exe` và `Proxifier.exe` trước khi kết thúc tiến trình.
- **Cập nhật (`update/check`) khi có tray:** Trước khi `trigger_staged_swap` gọi `os._exit(0)`, callback `on_before_swap` cũng dọn dẹp tray icon (`tray_manager.dispose()`) để không lưu icon ma sau khi tự khởi động lại.
- **Manifest:** Khi hoàn tất triển khai code, chạy `build_manifest` loại trừ mọi tệp nén lưu trữ ngoài repo (như `*.rar` tạm nếu còn trong workspace) và kiểm tra `verify_manifest_integrity` trả về `ok=True`.

---

## 6. Chiến Lược Kiểm Thử

1. **Preferences (`tests/test_preferences.py` hoặc trong `test_connection_controller.py`):**
   - Đọc mặc định khi thiếu `config.json` hoặc thiếu khóa `"preferences"`.
   - Lưu `chrome.exe` + `global`, tải lại từ đĩa vẫn giữ nguyên và không làm mất `last_connected` / `blacklist`.
   - Từ chối `browser` / `mode` không hợp lệ (`400` trên API).
2. **Tray & Window Lifecycle (`tests/test_tray_manager.py`):**
   - Kiểm tra `on_window_closing` trả về `False` và gọi `window.hide()` khi `_force_exit == False`.
   - Kiểm tra `request_exit()` đặt `_force_exit = True`, ngắt VPN, dọn dẹp tray icon và cho phép đóng (`on_window_closing` trả về `True`).
   - Kiểm tra `restore_from_tray()` gọi `window.show()` và `window.restore()`.
   - Kiểm tra `POST /api/window/show|hide|minimize` trên `TestClient` và hành vi `check_single_instance()` khi bản cũ đang chạy.
3. **Frontend Liquid Glass & Tab Navigation (`tests/test_web_backend_api.py`):**
   - Kiểm tra tồn tại `assets/tr-sky-bg.jpg`, giữ nguyên các selector & ràng buộc bảo mật DOM hiện tại.
   - Chạy Node VM kiểm tra: khởi động gọi `/api/preferences` tự chọn `chrome.exe`, đổi trình duyệt/công tắc gọi `PUT /api/preferences`, chuyển tab giữa `Sảnh VPN` và `Nhật ký` (và xác nhận không có tab `Hạn chế`), lọc server và xử lý lỗi HTTP 500.
4. **Kiểm thử tổng thể:** Chạy toàn bộ `unittest discover` và `verify_manifest_integrity`.

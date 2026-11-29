# Thiết Kế Hệ Thống Kiểm Tra Toàn Vẹn & Auto-Update Qua GitHub (`htphong0909/TR_VPN`)

- **Ngày tạo:** 2026-11-29
- **Trạng thái:** Chờ người dùng rà soát (Draft for Review)
- **Repository GitHub mục tiêu:** `https://github.com/htphong0909/TR_VPN` (nhánh `main`, Public)
- **Phương án đã chọn:** Phương án 2 — Kiểm tra toàn vẹn cục bộ mỗi lần bật app + kiểm tra nhánh `main` qua GitHub Git Tree API (`ETag`) + tải trọn gói ZIP theo `commit_sha`, xác thực 4 lớp trong staging trước khi hoán đổi ngoài tiến trình và tự động rollback nếu lỗi.

---

## 1. Mục Tiêu & Ràng Buộc Thiết Kế

1. **Mỗi lần bật app đều kiểm tra chặt chẽ:**
   - Kiểm tra sự tồn tại, kích thước (`size`) và chữ ký `SHA-256` của toàn bộ file ứng dụng bắt buộc ngay khi khởi động, **trước khi nạp giao diện hay module VPN**.
   - Kiểm tra sức khỏe tối thiểu của `runtime\` (`python.exe`, `pythonw.exe`, `python312.dll`, `python312._pth` và khả năng import các gói cốt lõi trong `requirements.txt`).
2. **Hạn chế tối đa lỗi tải & hỏng file:**
   - Tải gói ZIP gắn cố định theo `commit_sha` (tránh cache CDN và rách file giữa các commit).
   - Xác thực 4 lớp (ghi `.part` kiểm `Content-Length` -> `ZipFile.testzip()` CRC-32 + chặn Zip-Slip -> đối chiếu `git_blob_sha1` + `size` từng file với Git Tree API -> đối chiếu `SHA-256` trong `update_manifest.json`) **trong thư mục staging tạm** trước khi chạm vào file chạy thật.
   - Sao lưu trước khi chép đè, kiểm tra lại `SHA-256` sau khi chép, tự động **rollback** nếu lỗi ghi/AV lock và đặt cooldown tránh lặp vô tận.
3. **An toàn khi mất mạng hoặc đang dùng chế độ dev:**
   - Offline mà toàn bộ file cục bộ nguyên vẹn → vào thẳng app bình thường (log cảnh báo nhẹ).
   - Offline mà phát hiện file bắt buộc thiếu/hỏng không tự khôi phục được → chặn khởi động lỗi ngầm và hiển thị rõ danh sách file thiếu/hỏng.
   - Chế độ dev (`--no-update` hoặc `AUTOVPN_SKIP_UPDATE=1`) bỏ qua tự động cập nhật ghi đè file đang sửa cục bộ.
4. **Bảo toàn dữ liệu người dùng & kết nối `TR_VPN` chỉnh chu:**
   - Tuyệt đối không ghi đè/xóa `config.json`, `update_state.json`, `runtime/`, `bin_ovpn/active_connection.ovpn`, `.git/`.
   - Chuẩn hóa xuống dòng bằng `.gitattributes` để byte trên đĩa Windows, byte trong Git blob và byte trong ZIP GitHub khớp nhau 100%, tránh sai hash giả do CRLF/LF.
   - Tích hợp bước kết nối local workspace với `https://github.com/htphong0909/TR_VPN.git` (giữ lại commit `LICENSE` sẵn có trên `origin/main`), tạo `.gitignore`, `update_manifest.json` và đẩy lên nhánh `main`.

---

## 2. Cấu Trúc Repo GitHub & Quản Lý Manifest

### 2.1. Thành phần đẩy lên nhánh `main` (`htphong0909/TR_VPN`)
* **Mã nguồn & UI:** `main_app.py`, `core/`, `web/`, `tests/`, `tools/build_manifest.py`
* **Launcher & môi trường:** `launcher.cs`, `app.manifest`, `icon_app.ico`, `AutoKoreaVPN.exe`, `Run_AutoVPN.bat`, `setup_embed_env.py`, `requirements.txt`
* **Binaries & Drivers (~16.9 MB tổng cộng):** `bin_ovpn/` (trừ `bin_ovpn/active_connection.ovpn`), `drivers/` (`tap_setup.exe`, `ProxifierSetup.exe`)
* **Chuẩn dự án GitHub:** `LICENSE`, `README.md`, `.gitignore`, `.gitattributes`, `docs/`, `update_manifest.json`, `.github/workflows/update-manifest.yml`

### 2.2. Thành phần không đẩy lên Git (`.gitignore`) & `PROTECTED_PATHS`
* **`.gitignore`:**
  * `runtime/` (`5.581` file / `113.82 MB` Python 3.12.9 embed + `site-packages`; máy mới dùng bản đóng gói portable hoặc `Run_AutoVPN.bat` gọi `setup_embed_env.py`)
  * `config.json` (lưu `last_connected` & `blacklist` riêng từng máy; `core/vpn/blacklist.py` tự tạo mặc định nếu thiếu)
  * `update_state.json`
  * `bin_ovpn/active_connection.ovpn`
  * `__pycache__/`, `*.py[cod]`
  * `.update_staging/`, `.update_backup/`
  * `.agents/`, `AGENTS.md`, `GEMINI.md`, `.superpowers/`
* **`PROTECTED_PATHS` (Updater không bao giờ xóa hoặc ghi đè khi swap):**
  * `config.json`, `update_state.json`, `runtime/`, `bin_ovpn/active_connection.ovpn`, `.git/`, `.update_staging/`, `.update_backup/`, `.agents/`

### 2.3. Chuẩn hóa Line Endings (`.gitattributes`)
Do Git trên Windows có `core.autocrlf=true`, nếu để tự động chuyển LF ↔ CRLF thì file ZIP từ GitHub (`LF`) sẽ khác byte với file checkout trên máy (`CRLF`). Do đó repo dùng `.gitattributes`:
* `* text=auto eol=lf`
* `*.bat -text` (giữ nguyên CRLF cho `Run_AutoVPN.bat` trong cả Git blob, ZIP và đĩa Windows)
* `*.exe binary`, `*.dll binary`, `*.ico binary`, `*.pkg binary`, `*.zip binary`

### 2.4. Schema `update_manifest.json` & `update_state.json`
* **`update_manifest.json`** (nằm trên Git `main`, do `tools/build_manifest.py` sinh ra; không tự hash chính nó để tránh vòng lặp hash):
  ```json
  {
    "schema_version": 1,
    "repo": "htphong0909/TR_VPN",
    "branch": "main",
    "version": "3.1.0",
    "requirements_sha256": "<sha256 của requirements.txt>",
    "files": {
      "main_app.py": { "size": 4120, "sha256": "..." },
      "AutoKoreaVPN.exe": { "size": 73216, "sha256": "..." }
    }
  }
  ```
* **`update_state.json`** (cục bộ, gitignored):
  ```json
  {
    "installed_commit": "<40-char git tree/commit sha hoặc null>",
    "etag": "<HTTP ETag từ GitHub Tree API hoặc null>",
    "last_checked_at": 1764420000.0,
    "last_check_status": "up_to_date | updated | offline | error",
    "requirements_sha256": "<sha256 của requirements.txt đã cài trong runtime/>",
    "last_error": null,
    "failed_commit_cooldown": { "commit": null, "until": 0.0 }
  }
  ```

---

## 3. Thiết Kế Các Module & Luồng Xử Lý

### 3.1. Tầng 0 — Kiểm tra tối thiểu & truyền tham số trong `launcher.cs` (`AutoKoreaVPN.exe`)
Trước khi gọi `runtime\pythonw.exe main_app.py` với `Verb = "runas"`, `launcher.cs`:
1. Kiểm tra đồng thời sự tồn tại của `main_app.py`, `runtime\pythonw.exe` và `core\updater\__init__.py`; nếu chính các file lõi này bị mất trước khi Python kịp chạy, hiển thị `MessageBox` báo rõ tên file bị thiếu.
2. Cập nhật `Main(string[] args)` để chuyển tiếp tham số CLI (như `--post-update`, `--no-update`) sang `runtime\pythonw.exe main_app.py ...`. (Sau cập nhật cũng kết hợp cờ `pending_post_update` một lần trong `update_state.json` để chống loop ngay cả khi chạy trực tiếp không qua CLI flag.)

### 3.2. Tầng 1 — Kiểm tra toàn vẹn cục bộ (`core/updater/integrity.py`)
Chạy đầu `main_app.py` **trước khi import `fastapi`, `uvicorn`, `webview`, `core.vpn`**, chỉ dùng Python stdlib (`hashlib`, `json`, `os`, `importlib`, `subprocess`):
1. `compute_sha256(path)` và `compute_git_blob_sha1(path)` đọc theo chunk `64 KB` (`git_blob_sha1 = sha1(b"blob " + str(len(data)).encode() + b"\0" + data)` hoặc stream header + file size).
2. `verify_manifest_integrity(base_dir, manifest, repair_3proxy=True)`:
   * Kiểm tra mọi mục trong `manifest["files"]`: `tồn tại` → `size` → `sha256`.
   * Nếu riêng `bin_ovpn/3proxy.exe` thiếu hoặc sai hash nhưng `bin_ovpn/3proxy.pkg` khớp `sha256` trong manifest → gọi `core.routing.proxy.ensure_3proxy_ready()` giải nén lại `3proxy.exe`, rồi đo lại hash `3proxy.exe`. (Import cục bộ chỉ `proxy.py` hoặc giải nén theo cùng khóa `3proxy.pkg` để không kéo module nặng).
   * Trả về `IntegrityReport(ok, manifest_missing, missing_files, corrupted_files, recovered_files)`.
3. `verify_runtime_health(base_dir, state)`:
   * Xác nhận `runtime/python.exe`, `runtime/pythonw.exe`, `runtime/python312.dll`, `runtime/python312._pth` tồn tại và `size > 0`.
   * Kiểm tra nhanh các module trong `requirements.txt` (`fastapi`, `uvicorn`, `webview`, `requests`, `pythonnet`, `win32api`, `socks`, `httpx`) bằng `importlib.util.find_spec` / import nhẹ; nếu thiếu gói hoặc `sha256(requirements.txt) != state["requirements_sha256"]`, chạy `runtime\python.exe -m pip install -r requirements.txt --no-warn-script-location` (nếu có mạng) và cập nhật `requirements_sha256`.

### 3.3. Tầng 2 — Đồng bộ GitHub `main` & Xác thực ZIP 4 lớp (`core/updater/github_client.py`)
1. **Kiểm tra thay đổi bằng `ETag`:**
   * Gọi `GET https://api.github.com/repos/htphong0909/TR_VPN/git/trees/main?recursive=1` kèm `User-Agent: AutoKoreaVPN-Updater` và `If-None-Match: <etag>` (timeout kết nối/đọc `6s`).
   * Nếu `304 Not Modified` **và** Tầng 1 `ok == True` → không tốn quota `60 req/giờ`, cập nhật `last_checked_at`, trả `UP_TO_DATE`.
   * Nếu `200 OK`: kiểm tra `truncated == False`. Lấy `remote_sha = data["sha"]`.
   * Xác định `needs_sync`:
     * Tầng 1 báo `ok == False` (thiếu/hỏng file → **bắt buộc tải để tự sửa**, bỏ qua cooldown), HOẶC
     * `remote_sha != state.get("installed_commit")` (và không thuộc `failed_commit_cooldown`), HOẶC
     * Bất kỳ file quản lý nào trong manifest có `git_blob_sha1` cục bộ khác với blob trên `tree`.
2. **Tải ZIP & Xác thực 4 lớp trong `.update_staging/<remote_sha>/`:**
   * **Lớp 1 — Tải theo `remote_sha` vào `.part` + Retry:** URL `https://codeload.github.com/htphong0909/TR_VPN/zip/<remote_sha>` ghi vào `repo.zip.part` (tối đa 3 lần, xóa `.part` khi đứt kết nối, kiểm tra `Content-Length` nếu server trả về rồi mới rename `repo.zip`).
   * **Lớp 2 — CRC-32 & Chống Zip-Slip:** Kiểm tra `zipfile.is_zipfile()` và `zf.testzip() is None`. Khi giải nén ra `extracted/`, bỏ prefix thư mục gốc `<repo>-<sha>/` của GitHub archive và chặn mọi đường dẫn chứa `..` hoặc drive/root path.
   * **Lớp 3 — Đối chiếu 100% file giải nén với Git Tree:** Mỗi entry `type == "blob"` (nằm trong phạm vi đồng bộ, không nằm trong `.gitignore` / `PROTECTED_PATHS`) phải tồn tại trong `extracted/`, khớp `size` và khớp `compute_git_blob_sha1(extracted_file) == entry["sha"]`.
   * **Lớp 4 — Đối chiếu `SHA-256` trong `update_manifest.json` của bản tải về:** Nếu `extracted/update_manifest.json` tồn tại, kiểm tra toàn bộ `files` bên trong khớp `size` và `sha256`.
   * **Thất bại ở bất kỳ lớp nào:** Xóa `.update_staging/<remote_sha>/`, ghi log lỗi, tuyệt đối không sửa thư mục đang chạy.

### 3.4. Tầng 3 — Atomic Swap Ngoài Tiến Trình & Rollback (`core/updater/apply.py`)
1. Khi staging sạch 100%, chuẩn bị kế hoạch hoán đổi `%TEMP%\AutoKoreaVPN_Updater\swap_plan.json` gồm:
   * `parent_pid`, `app_dir`, `extracted_dir`, `backup_dir`, `remote_sha`, `new_etag`, `protected_paths`, `copy_files` (kèm `expected_size` + `expected_sha256`), `delete_files` (chỉ những path có trong `update_manifest.json` cũ nhưng bị xóa khỏi cây mới, không đụng `PROTECTED_PATHS`), `relaunch_cmd` (`AutoKoreaVPN.exe --post-update` hoặc `runtime\pythonw.exe main_app.py --post-update`).
2. Dừng sạch VPN/routing nếu có (`emergency_cleanup()`), xuất `apply_update.ps1` ra `%TEMP%\AutoKoreaVPN_Updater\apply_update.ps1` và chạy tách tiến trình (`powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ...`), rồi tiến trình `main_app.py` hiện tại thoát ngay (`os._exit(0)` / clean exit).
3. Trong `apply_update.ps1`:
   * Đợi `parent_pid` thoát hoàn toàn (tối đa `15s`) và bảo đảm không còn `openvpn.exe` / `3proxy.exe` / `AutoKoreaVPN.exe` khóa file.
   * Sao lưu toàn bộ file sắp bị ghi đè hoặc xóa sang `.update_backup/<timestamp>/`.
   * Chép từng file từ `extracted_dir` sang `app_dir`, xóa `delete_files`.
   * **Kiểm tra lại `size` + `SHA-256` trực tiếp trên `app_dir`** cho mọi file trong `copy_files`.
   * **Auto-Rollback nếu bất kỳ bước chép/xác thực nào lỗi:** Phục hồi toàn bộ file từ `.update_backup/<timestamp>/` về `app_dir`, ghi `last_error` + `failed_commit_cooldown` (`3600s` cho `remote_sha`) vào `update_state.json`.
   * **Thành công:** Cập nhật `update_state.json` (`installed_commit = remote_sha`, `etag = new_etag`, `pending_post_update = true`, `last_error = null`), xóa `.update_staging/`, giữ lại tối đa 1 bản `.update_backup/` gần nhất, rồi chạy `relaunch_cmd` với `--post-update` (kế thừa token Administrator hiện tại nên không bật lại UAC).

### 3.5. Splash Khởi Động, Web UI & Điểm Chèn Vào `main_app.py`
* **Splash WinForms nhẹ (không phụ thuộc `web/`/`fastapi`):** Dùng `pythonnet` + `System.Windows.Forms` hiển thị thanh trạng thái nhỏ chỉ khi thực sự phải sửa `runtime/`, tải gói cập nhật hoặc báo lỗi thiếu file lúc offline (`MessageBoxW` / dialog liệt kê file lỗi). Nếu đã lên mới nhất (`304` hoặc trùng `commit_sha`) và toàn vẹn OK → đi thẳng vào WebView chính.
* **Trên Backend & Web UI ([api.py](file:///C:/WORKSPACE/AUTO_VPN/web/backend/api.py), [index.html](file:///C:/WORKSPACE/AUTO_VPN/web/frontend/index.html), [app.js](file:///C:/WORKSPACE/AUTO_VPN/web/frontend/app.js)):**
  * Thêm `GET /api/update/status` trả `version`, `installed_commit` (rút gọn 7 ký tự), `last_check_status`, `last_checked_at`, `last_error`.
  * Thêm `POST /api/update/check` để kiểm tra thủ công từ giao diện: nếu trạng thái VPN không phải `DISCONNECTED` → trả HTTP `400` (`"Hãy ngắt kết nối VPN trước khi kiểm tra/cập nhật."`); nếu có bản mới hoặc file thiếu/hỏng → tải + xác thực 4 lớp và kích hoạt swap/khởi động lại; nếu đã mới nhất → trả trạng thái `up_to_date`.
  * Trên thanh header bên dưới `AUTO KOREA VPN` (`v3.0 Standalone Engine`), hiển thị nhãn phiên bản/commit gọn nhẹ và nút `"Kiểm tra cập nhật"`.

---

## 4. Công Cụ Manifest, Thiết Lập Git & Đẩy Lên `htphong0909/TR_VPN`

1. **`tools/build_manifest.py`:** Script chuẩn chạy bằng `runtime\python.exe -B tools/build_manifest.py` để quét toàn bộ file tracked hợp lệ, kiểm tra line endings đúng chuẩn `.gitattributes` và xuất `update_manifest.json` chính xác.
2. **`.github/workflows/update-manifest.yml` (tùy chọn bổ trợ trên GitHub):** Nếu bạn sửa file trực tiếp trên web GitHub hoặc quên chạy `tools/build_manifest.py`, GitHub Action tự chạy lại script tạo `update_manifest.json` và commit với `[skip ci]` (không gây vòng lặp workflow).
3. **Quy trình kết nối & đẩy repo local lên `https://github.com/htphong0909/TR_VPN.git`:**
   * Kiểm tra bảo mật trước khi commit (chắc chắn không có token/secret hay `config.json` máy cá nhân bị commit; giữ `config.json`, `runtime/`, `.agents/` trong `.gitignore`).
   * `git init -b main` → thêm `.gitattributes` và `.gitignore`.
   * `git remote add origin https://github.com/htphong0909/TR_VPN.git` → `git fetch origin main` → kéo `LICENSE` từ `e8fa19a81bfc20ec16f9d71a7f141680533c9ddc` về nền lịch sử để giữ nguyên commit gốc trên GitHub (`git reset --soft`/`checkout`/`rebase` sạch).
   * Sinh `update_manifest.json` từ `tools/build_manifest.py` (bao gồm cả `LICENSE`).
   * Chạy toàn bộ test suite (`unittest` cũ + mới) trước khi commit & push lên `origin main`. *(Lưu ý: nếu `gh` / Git Credential Manager chưa đăng nhập sẵn khi `git push`, bước push sẽ báo hoặc yêu cầu bạn xác thực đăng nhập GitHub qua trình duyệt Windows 1 lần).*

---

## 5. Kế Hoạch Kiểm Thử (`unittest`)

1. **`tests/test_updater_integrity.py`:**
   * Pass khi toàn bộ file trong `update_manifest.json` khớp `size` + `sha256`.
   * Phát hiện chính xác từng file thiếu, sai `size`, sai `sha256`.
   * Tự phục hồi `bin_ovpn/3proxy.exe` bị xóa/hỏng khi `3proxy.pkg` hợp lệ; fail khi cả `3proxy.pkg` cũng bị sửa.
   * Phát hiện thiếu file cốt lõi trong `runtime/` hoặc đổi `requirements_sha256`.
2. **`tests/test_updater_github_client.py`:**
   * Mock HTTP `304 Not Modified` với `If-None-Match`.
   * Mock HTTP `200` + `codeload` ZIP thật tạo động trong `tempfile`: verify đủ 4 lớp (ZIP CRC-32, Zip-Slip rejection với `../evil.txt`, `git_blob_sha1` mismatch rejection, `update_manifest.json` `sha256` mismatch rejection, retry tải lại khi đứt gãy).
   * Kiểm thử trường hợp offline: PASS cho vào app khi Tầng 1 sạch, CHẶN với danh sách file lỗi khi Tầng 1 thiếu/hỏng.
3. **`tests/test_updater_apply.py`:**
   * Tạo thư mục app giả + staging zip giải nén thật trong `%TEMP%`, chạy logic `apply_update.ps1` / `apply`:
     * Xác nhận `config.json` & `runtime/` được giữ nguyên tuyệt đối.
     * Xác nhận file cũ không còn trong cây mới bị xóa đúng cách.
     * Giả lập lỗi hash / lỗi khóa file sau chép → xác nhận **auto-rollback** khôi phục nguyên bản từ `.update_backup/` và ghi `failed_commit_cooldown`.
4. **`tests/test_web_backend_api.py` & `tests/test_launcher.py`:**
   * Kiểm tra `GET /api/update/status`, `POST /api/update/check` (bao gồm chặn khi VPN đang `CONNECTED`), và kiểm tra `launcher.cs` vẫn biên dịch sạch `AutoKoreaVPN.exe` nếu cập nhật `launcher.cs`.

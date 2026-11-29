# Auto Korea VPN (`TR_VPN`)

Ứng dụng VPN Hàn Quốc (VPNGate) tối ưu phân luồng riêng cho trình duyệt + Launcher Tales Runner qua **OpenVPN (`tap-windows6`) + `3proxy` SOCKS5 (`127.0.0.1:10800`) + `Proxifier`**, giữ nguyên IP gốc cho `trgame.exe` và các ứng dụng khác.

## Tính năng chính
- **Pre-flight Probe & Xếp hạng RTT thực:** Đo TCP/ICMP thực tế từ máy người dùng trước khi chọn server Hàn Quốc, ưu tiên `last_connected` khỏe và tự lọc server chết.
- **Tự động xác minh IP Hàn Quốc & Watchdog Auto-Failover:** Kiểm tra egress SOCKS5 thực tế qua IP Hàn và tự chuyển server nếu tunnel rớt giữa chừng.
- **Kiểm tra toàn vẹn & Auto-Update từ GitHub `main`:**
  - Mọi file cốt lõi được đối chiếu `size` + `SHA-256` theo `update_manifest.json` mỗi lần khởi động; tự khôi phục `bin_ovpn/3proxy.exe` từ `3proxy.pkg` và đồng bộ `requirements.txt` nếu cần.
  - Kiểm tra thay đổi trên `htphong0909/TR_VPN` (`ETag`), tải gói ZIP theo `commit_sha`, xác thực 4 lớp trong thư mục staging trước khi hoán đổi ngoài tiến trình và tự động rollback nếu có lỗi.

## Khởi chạy
- **Người dùng:** Chạy `AutoKoreaVPN.exe` (tự yêu cầu quyền Administrator qua UAC).
- **Cài mới từ source (chưa có `runtime/`):** Chạy `Run_AutoVPN.bat` bằng quyền Administrator để `setup_embed_env.py` tự cài Python 3.12.9 Portable và `requirements.txt`.
- **Chế độ dev (bỏ qua auto-update):** `runtime\python.exe -B main_app.py --no-update` hoặc đặt `AUTOVPN_SKIP_UPDATE=1`.
- **Tạo lại `update_manifest.json`:** `runtime\python.exe -B tools\build_manifest.py`.

## Kiểm thử offline
```powershell
C:\WORKSPACE\AUTO_VPN\runtime\python.exe -B -m unittest tests.test_build_manifest tests.test_updater_integrity tests.test_updater_github_client tests.test_updater_apply tests.test_updater_runner tests.test_vpn_probe tests.test_unit_adapter tests.test_openvpn_and_egress tests.test_unit_routing tests.test_connection_controller tests.test_web_backend_api tests.test_standalone_shell tests.test_binaries tests.test_launcher tests.test_unit_vpn tests.test_benchmark_logic -v
```

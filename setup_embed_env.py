import os
import sys
import urllib.request
import zipfile
import subprocess

# Đảm bảo UTF-8 cho Windows console
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

PYTHON_EMBED_URL = "https://www.python.org/ftp/python/3.12.9/python-3.12.9-embed-amd64.zip"
GET_PIP_URL = "https://bootstrap.pypa.io/get-pip.py"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RUNTIME_DIR = os.path.join(BASE_DIR, "runtime")

def log(msg):
    print(f"[SETUP EMBED] {msg}", flush=True)

def setup_embed():
    log("==================================================================")
    log("BẮT ĐẦU THIẾT LẬP PYTHON EMBED PORTABLE CHO AUTO KOREA VPN")
    log(f"Thư mục đích: {RUNTIME_DIR}")
    log("==================================================================")

    # 1. Tạo thư mục runtime
    os.makedirs(RUNTIME_DIR, exist_ok=True)
    zip_path = os.path.join(BASE_DIR, "python_embed.zip")

    # 2. Tải Python Embed nếu chưa có python.exe
    py_exe = os.path.join(RUNTIME_DIR, "python.exe")
    if not os.path.exists(py_exe):
        log("1. Đang tải Python 3.12.9 Embed từ python.org...")
        urllib.request.urlretrieve(PYTHON_EMBED_URL, zip_path)
        log("2. Đang giải nén vào thư mục runtime/...")
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(RUNTIME_DIR)
        if os.path.exists(zip_path):
            os.remove(zip_path)
            
        # Giải nén python312.zip vào Lib để tương thích 100% với inspect và webview
        py_zip = os.path.join(RUNTIME_DIR, "python312.zip")
        lib_dir = os.path.join(RUNTIME_DIR, "Lib")
        if os.path.exists(py_zip):
            os.makedirs(lib_dir, exist_ok=True)
            with zipfile.ZipFile(py_zip, "r") as zf:
                zf.extractall(lib_dir)
            os.remove(py_zip)
    else:
        log("1. Đã phát hiện python.exe trong thư mục runtime/. Bỏ qua tải lại.")

    # 3. Kích hoạt 'import site' và thêm 'Lib\site-packages' vào python312._pth
    log("3. Đang cấu hình file python312._pth để hỗ trợ pip và thư viện ngoài...")
    pth_files = [f for f in os.listdir(RUNTIME_DIR) if f.endswith("._pth")]
    if pth_files:
        pth_path = os.path.join(RUNTIME_DIR, pth_files[0])
        with open(pth_path, "w", encoding="utf-8") as f:
            f.write(".\n..\nLib\nLib\\site-packages\nimport site\n")
        log("   -> Cấu hình ._pth hoàn tất (Đã kích hoạt site-packages và import site).")

    # 4. Tải và cài đặt pip
    site_packages_dir = os.path.join(RUNTIME_DIR, "Lib", "site-packages")
    os.makedirs(site_packages_dir, exist_ok=True)
    
    pip_check = subprocess.run([py_exe, "-m", "pip", "--version"], capture_output=True)
    if pip_check.returncode != 0:
        log("4. Đang tải và cài đặt pip cho môi trường Portable...")
        get_pip_path = os.path.join(RUNTIME_DIR, "get-pip.py")
        urllib.request.urlretrieve(GET_PIP_URL, get_pip_path)
        
        proc = subprocess.run([py_exe, get_pip_path, "--no-warn-script-location"], cwd=RUNTIME_DIR)
        if proc.returncode != 0:
            log("❌ Cài đặt pip thất bại.")
            return False
        if os.path.exists(get_pip_path):
            os.remove(get_pip_path)
        log("   -> Cài đặt pip thành công!")
    else:
        log("4. pip đã sẵn sàng trong runtime/.")

    # 5. Cài đặt requirements.txt
    req_file = os.path.join(BASE_DIR, "requirements.txt")
    if os.path.exists(req_file):
        log("5. Đang cài đặt các thư viện cần thiết từ requirements.txt...")
        proc = subprocess.run([
            py_exe, "-m", "pip", "install", 
            "-r", req_file, 
            "--no-warn-script-location"
        ], cwd=BASE_DIR)
        if proc.returncode != 0:
            log("❌ Cài đặt thư viện thất bại.")
            return False

    # 6. Kiểm tra nghiệm thu môi trường
    log("6. Đang kiểm tra môi trường portable...")
    test_proc = subprocess.run([
        py_exe, "-c", 
        "import fastapi, uvicorn, webview, requests; print('SUCCESS: Tất cả thư viện portable đã sẵn sàng!')"
    ], capture_output=True, text=True, cwd=BASE_DIR)
    
    if test_proc.returncode == 0:
        log(f"   -> {test_proc.stdout.strip()}")
        log("==================================================================")
        log("🎉 THIẾT LẬP MÔI TRƯỜNG PYTHON EMBED PORTABLE HOÀN TẤT!")
        log("Người dùng chỉ cần click đúp 'Run_AutoVPN.bat' để sử dụng trên bất kỳ máy nào.")
        log("==================================================================")
        return True
    else:
        log(f"❌ Kiểm tra thất bại: {test_proc.stderr.strip()}")
        return False

if __name__ == "__main__":
    setup_embed()

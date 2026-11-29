@echo off
title Auto Korea VPN Manager (Portable Edition)

:: 1. Kiem tra va yeu cau quyen Administrator (UAC Elevation)
net session >nul 2>&1
if %errorLevel% neq 0 (
    echo [!] Yeu cau quyen Administrator de cau hinh mang...
    powershell -Command "Start-Process '%~f0' -Verb RunAs"
    exit /b
)

:: 2. Chuyen den thu muc goc cua ung dung
cd /d "%~dp0"

:: 3. Kiem tra moi truong Python Embed
if not exist "runtime\python.exe" (
    echo ========================================================
    echo   CHUA PHAT HIEN MOI TRUONG PYTHON EMBED TRONG RUNTIME/
    echo   Dang tu dong khoi tao moi truong (chi can chay 1 lan)...
    echo ========================================================
    python setup_embed_env.py
    if not exist "runtime\python.exe" (
        echo.
        echo [!] Khong the khoi tao moi truong Python. Vui long kiem tra ket noi mang.
        pause
        exit /b
    )
)

:: 4. Khoi chay ung dung chinh
echo [*] Dang khoi dong Auto Korea VPN Manager...
runtime\python.exe main_app.py

if %errorlevel% neq 0 (
    echo.
    echo [!] Ung dung da ket thuc voi ma loi: %errorlevel%
    pause
)

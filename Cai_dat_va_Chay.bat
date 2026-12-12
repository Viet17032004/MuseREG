@echo off
chcp 65001 >nul
title RegMuse - Cai dat & Khoi dong WebUI
cd /d "%~dp0"

echo ========================================================
echo   RegMuse - Khoi tao moi truong & Chay WebUI (8766)
echo ========================================================

if not exist ".venv\Scripts\python.exe" (
    echo [1/3] Dang tao moi truong ao Python (.venv)...
    where py >nul 2>&1
    if %errorlevel% equ 0 (
        py -3 -m venv .venv
    ) else (
        python -m venv .venv
    )
    if not exist ".venv\Scripts\python.exe" (
        echo [LOI] Khong tim thay Python 3. Vui long cai Python 3.10+ va tick "Add Python to PATH".
        pause
        exit /b 1
    )
    echo [2/3] Dang cai dat cac thu vien trong requirements.txt...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
) else (
    echo [OK] Da co .venv san sang.
)

echo [3/3] Dang mo RegMuse WebUI (tu kiem tra cap nhat & tu khoi dong lai)...
".venv\Scripts\python.exe" start_webui.py --port 8766 --supervisor --auto-update
pause

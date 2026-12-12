@echo off
chcp 65001 >nul
title MuseReg - Khoi dong dich vu WebUI
cd /d "%~dp0"

echo ========================================================
echo   Dang khoi dong MuseReg WebUI :8766 ...
echo ========================================================

netstat -ano | findstr :8766 | findstr LISTENING >nul
if not errorlevel 1 (
    echo [OK] MuseReg WebUI dang chay san tai cong 8766.
    start http://127.0.0.1:8766
    exit /b 0
)

if exist ".venv\Scripts\python.exe" (
    start "MuseReg-WebUI" /min cmd /k "cd /d "%~dp0" && .venv\Scripts\python.exe start_webui.py --port 8766 --no-browser --supervisor --auto-update"
) else (
    call "%~dp0Cai_dat_va_Chay.bat"
    exit /b %errorlevel%
)

ping 127.0.0.1 -n 3 >nul
start http://127.0.0.1:8766
echo [OK] Da mo trinh duyet http://127.0.0.1:8766
ping 127.0.0.1 -n 3 >nul

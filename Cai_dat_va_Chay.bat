@echo off
chcp 65001 >nul
title RegMuse - Cai dat va Khoi dong WebUI
cd /d "%~dp0"

echo ========================================================
echo   RegMuse - Khoi tao moi truong va Chay WebUI :8766
echo ========================================================

if exist ".venv\Scripts\python.exe" goto :HAS_VENV

echo [1/3] Dang tim Python 3 va tao moi truong ao .venv ...
set "PY_CMD="

py -3 -c "import sys; exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=py -3"
    goto :FOUND_PY
)

python -c "import sys; exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "PY_CMD=python"
    goto :FOUND_PY
)

echo.
echo [LOI] May nay chua co Python 3.10+ hoac chua bat "Add Python to PATH".
echo       Vui long cai Python 3.10/3.11/3.12 tai https://www.python.org/downloads/
echo       (Khi cai nho tick o "Add python.exe to PATH" roi chay lai file nay).
echo.
pause
exit /b 1

:FOUND_PY
echo [OK] Dung Python: %PY_CMD%
%PY_CMD% -m venv .venv
if errorlevel 1 goto :VENV_FAIL
if not exist ".venv\Scripts\python.exe" goto :VENV_FAIL

echo [2/3] Dang cai dat cac thu vien trong requirements.txt ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :PIP_FAIL
goto :RUN_APP

:VENV_FAIL
echo.
echo [LOI] Khong tao duoc moi truong ao .venv. Hay thu chay voi quyen Administrator hoac cai lai Python 3.12.
echo.
pause
exit /b 1

:PIP_FAIL
echo.
echo [LOI] Cai thu vien that bai. Kiem tra ket noi mang roi chay lai file nay.
echo.
pause
exit /b 1

:HAS_VENV
echo [OK] Da co san moi truong .venv

:RUN_APP
echo [3/3] Dang khoi dong RegMuse WebUI tai http://127.0.0.1:8766 ...
".venv\Scripts\python.exe" start_webui.py --port 8766 --supervisor --auto-update
if errorlevel 1 (
    echo.
    echo [LOI] WebUI da dung dot ngot. Xem thong bao loi o tren.
    pause
)
exit /b 0

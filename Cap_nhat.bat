@echo off
chcp 65001 >nul
title RegMuse - Cap nhat phien ban moi
cd /d "%~dp0"

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

echo ========================================================
echo   RegMuse - Kiem tra va Cap nhat tu GitHub
echo ========================================================
"%PY%" -c "import sys; sys.path.insert(0,'.'); from webui import db, updater; db.init_db(); chk=updater.check_for_updates(); print('Hien tai:', chk.get('current_version'), chk.get('current_sha')); print('Tu xa  :', chk.get('remote_version'), chk.get('remote_sha')); res=updater.apply_update() if chk.get('ok') else {'ok':False,'error':chk.get('error')}; print(res)"
echo.
pause

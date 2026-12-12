#!/usr/bin/env python3
"""WebUI 一键启动脚本：装依赖 → 跑 uvicorn。

用法：
    python start_webui.py             # 默认 127.0.0.1:8765
    python start_webui.py --port 9000 # 自定义端口
    python start_webui.py --host 0.0.0.0 --port 8765  # 内网监听
"""
from __future__ import annotations

import argparse
import os
import sys
import webbrowser
from pathlib import Path

# Windows 控制台 GBK 编码兼容：强制 UTF-8 输出
if sys.platform.startswith("win"):
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ.setdefault("NO_PROXY", "localhost,127.0.0.1,::1")
    os.environ.setdefault("no_proxy", "localhost,127.0.0.1,::1")
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

IS_FROZEN = getattr(sys, "frozen", False)
ROOT = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent


def _ensure_dependencies():
    if IS_FROZEN:
        return
    missing = []
    for mod in ("fastapi", "uvicorn", "pydantic", "httpx", "curl_cffi"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if missing:
        print(f"[!] Thieu thu vien ({', '.join(missing)}), dang cai dat tu requirements.txt ...")
        import subprocess
        req = ROOT / "requirements.txt"
        cmd = [sys.executable, "-m", "pip", "install"]
        cmd += ["-r", str(req)] if req.exists() else ["fastapi", "uvicorn[standard]", "pydantic>=2", "httpx>=0.27", "curl-cffi>=0.7"]
        subprocess.check_call(cmd)


def _maybe_auto_update_on_boot(force_check: bool = False) -> None:
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from webui import db, updater
        db.init_db()
        cfg = updater.get_update_config()
        if not force_check and not cfg.get("auto_update"):
            return
        chk = updater.check_for_updates(timeout=6.0)
        if chk.get("ok") and chk.get("update_available"):
            print(f"[Updater] Phat hien ban moi v{chk.get('remote_version')} ({chk.get('remote_sha')}), dang tu cap nhat...")
            res = updater.apply_update(timeout=45.0)
            print(f"[Updater] Da cap nhat {res.get('updated_files')} tep thanh cong!")
    except Exception as exc:
        print(f"[Updater] Bo qua kiem tra cap nhat luc khoi dong: {exc}")


def _run_supervisor(args) -> int:
    import subprocess
    if IS_FROZEN:
        child_cmd = [sys.executable, "--worker"]
    else:
        child_cmd = [sys.executable, str(Path(__file__).resolve())]
    child_cmd += ["--host", args.host, "--port", str(args.port)]
    if args.no_browser:
        child_cmd.append("--no-browser")
    if args.reload and not IS_FROZEN:
        child_cmd.append("--reload")
    env = dict(os.environ)
    env["REGMUSE_SUPERVISOR"] = "1"
    env["REGMUSE_HOST"] = args.host
    env["REGMUSE_PORT"] = str(args.port)
    first_run = True
    while True:
        cmd = list(child_cmd)
        if first_run and args.auto_update:
            cmd.append("--auto-update")
        first_run = False
        rc = subprocess.call(cmd, cwd=str(ROOT), env=env)
        if rc == 42:
            print("\n[Updater] Da ap dung ban cap nhat moi, dang khoi dong lai WebUI...\n")
            if "--no-browser" not in child_cmd:
                child_cmd.append("--no-browser")
            continue
        return rc


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1", help="监听地址 (默认 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8766, help="监听端口 (默认 8766)")
    ap.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    ap.add_argument("--reload", action="store_true", help="开发模式 (代码改动自动重启)")
    ap.add_argument("--supervisor", action="store_true", help="Giám sát và tự khởi động lại khi cập nhật")
    ap.add_argument("--auto-update", action="store_true", help="Tự kiểm tra và cập nhật trước khi khởi động")
    ap.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()

    _ensure_dependencies()

    # Compiled MuseReg.exe automatically boots in supervisor mode unless invoked as --worker
    if IS_FROZEN and not args.worker:
        args.supervisor = True
        args.auto_update = True

    if args.supervisor:
        raise SystemExit(_run_supervisor(args))

    os.environ["REGMUSE_HOST"] = args.host
    os.environ["REGMUSE_PORT"] = str(args.port)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    _maybe_auto_update_on_boot(force_check=args.auto_update)

    import importlib
    import uvicorn

    url = f"http://{args.host if args.host != '0.0.0.0' else '127.0.0.1'}:{args.port}/"
    print(f"\n[*] MuseReg WebUI dang khoi dong tai {url}")
    print("    (Giu cua so nay mo trong khi dung tool; dong cua so de tat WebUI)\n")

    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    if args.reload and not IS_FROZEN:
        uvicorn.run(
            "webui.app:app",
            host=args.host,
            port=args.port,
            reload=True,
            log_level="info",
        )
    else:
        app_obj = importlib.import_module("webui.app").app
        uvicorn.run(
            app_obj,
            host=args.host,
            port=args.port,
            log_level="info",
        )


if __name__ == "__main__":
    main()

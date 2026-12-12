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

ROOT = Path(__file__).resolve().parent


def _ensure_dependencies():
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


def _run_supervisor(args) -> int:
    import subprocess
    child_cmd = [
        sys.executable, str(Path(__file__).resolve()),
        "--host", args.host,
        "--port", str(args.port),
    ]
    if args.no_browser:
        child_cmd.append("--no-browser")
    if args.reload:
        child_cmd.append("--reload")
    env = dict(os.environ)
    env["REGMUSE_SUPERVISOR"] = "1"
    while True:
        rc = subprocess.call(child_cmd, cwd=str(ROOT), env=env)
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
    args = ap.parse_args()

    _ensure_dependencies()

    if args.supervisor:
        raise SystemExit(_run_supervisor(args))

    sys.path.insert(0, str(ROOT))
    import uvicorn

    url = f"http://{args.host if args.host != '0.0.0.0' else '127.0.0.1'}:{args.port}/"
    print(f"\n🔔 MuseReg WebUI đang khởi động...")
    print(f"   访问: {url}\n")

    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    uvicorn.run(
        "webui.app:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="info",
    )


if __name__ == "__main__":
    main()

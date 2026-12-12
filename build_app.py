"""Build standalone Windows App (`dist/MuseReg_App/MuseReg.exe` + `dist/MuseReg-Win64-App-v<ver>.zip`).

Customer machines do NOT need Python or Node.js installed:
- All Python 3.12 runtime + third-party libraries (`fastapi`, `uvicorn`, `pydantic`, `httpx`, `curl_cffi`, ...)
  are compiled inside `_internal/` alongside `MuseReg.exe`.
- App `.py` modules + prebuilt `webui/static/` stay external next to `MuseReg.exe` so GitHub Auto-Update
  continues to update app code and UI without rebuilding the `.exe`.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BUILD_DIR = ROOT / "build"
DIST_DIR = ROOT / "dist"

EXCLUDE_APP_MODULES = [
    "webui",
    "musepy",
    "mail_providers",
    "auth_flow",
    "config",
    "fingerprint",
    "http_client",
    "mail_cf",
    "mail_outlook",
    "import_icloud",
    "start_webui",
    "build_package",
    "build_app",
]

COLLECT_PACKAGES = [
    "curl_cffi",
    "fastapi",
    "starlette",
    "uvicorn",
    "pydantic",
    "pydantic_core",
    "httpx",
    "httpcore",
    "h11",
    "anyio",
    "requests",
    "certifi",
    "charset_normalizer",
    "idna",
    "urllib3",
    "click",
    "cffi",
    "annotated_types",
    "typing_extensions",
]

HIDDEN_IMPORTS = [
    "asyncio",
    "base64",
    "concurrent.futures",
    "dataclasses",
    "datetime",
    "email",
    "email.header",
    "email.parser",
    "email.policy",
    "hashlib",
    "html",
    "imaplib",
    "importlib",
    "io",
    "json",
    "logging.handlers",
    "queue",
    "random",
    "re",
    "secrets",
    "shutil",
    "sqlite3",
    "string",
    "subprocess",
    "tempfile",
    "threading",
    "traceback",
    "urllib.parse",
    "urllib.request",
    "uuid",
    "webbrowser",
    "zipfile",
]

ROOT_FILES_TO_COPY = [
    "VERSION",
    "requirements.txt",
    "README_SETUP.txt",
    "auth_flow.py",
    "config.py",
    "fingerprint.py",
    "http_client.py",
    "import_icloud.py",
    "mail_cf.py",
    "mail_outlook.py",
]

SOURCE_DIRS_TO_COPY = [
    "musepy",
    "mail_providers",
    "webui",
]

SKIP_DIR_NAMES = {"__pycache__", ".pytest_cache", "node_modules", "frontend", "logs"}
SKIP_FILE_NAMES = {"webui.db", "webui.db-shm", "webui.db-wal", "webui.db-journal"}
SKIP_SUFFIXES = (".pyc", ".pyo", ".db", ".db.bak", ".sqlite", ".sqlite3", ".log")


def make_icon() -> Path | None:
    png = ROOT / "webui" / "frontend" / "src" / "assets" / "musereg-logo.png"
    if not png.exists():
        return None
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    ico = BUILD_DIR / "musereg.ico"
    from PIL import Image
    img = Image.open(png).convert("RGBA")
    img.save(ico, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    return ico


def copy_live_app_tree(app_dir: Path) -> int:
    copied = 0
    for name in ROOT_FILES_TO_COPY:
        src = ROOT / name
        if src.is_file():
            shutil.copy2(src, app_dir / name)
            copied += 1

    for dname in SOURCE_DIRS_TO_COPY:
        src_dir = ROOT / dname
        if not src_dir.is_dir():
            continue
        for p in src_dir.rglob("*"):
            rel = p.relative_to(ROOT)
            if any(part in SKIP_DIR_NAMES for part in rel.parts):
                continue
            if p.name in SKIP_FILE_NAMES or p.suffix.lower() in SKIP_SUFFIXES:
                continue
            dst = app_dir / rel
            if p.is_dir():
                dst.mkdir(parents=True, exist_ok=True)
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(p, dst)
                copied += 1
    return copied


def build() -> Path:
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip() if (ROOT / "VERSION").exists() else "2.2.0"
    ico = make_icon()

    stage_work = BUILD_DIR / "pyinstaller_work"
    stage_dist = BUILD_DIR / "pyinstaller_dist"
    shutil.rmtree(stage_work, ignore_errors=True)
    shutil.rmtree(stage_dist, ignore_errors=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--name",
        "MuseReg",
        "--workpath",
        str(stage_work),
        "--distpath",
        str(stage_dist),
        "--specpath",
        str(BUILD_DIR),
    ]
    if ico:
        cmd += ["--icon", str(ico)]
    for pkg in COLLECT_PACKAGES:
        cmd += ["--collect-all", pkg]
    for hi in HIDDEN_IMPORTS:
        cmd += ["--hidden-import", hi]
    for ex in EXCLUDE_APP_MODULES:
        cmd += ["--exclude-module", ex]
    cmd.append(str(ROOT / "start_webui.py"))

    print("[1/3] Compiling standalone MuseReg.exe via PyInstaller...")
    subprocess.check_call(cmd, cwd=str(ROOT))

    compiled_dir = stage_dist / "MuseReg"
    app_dir = DIST_DIR / "MuseReg_App"
    shutil.rmtree(app_dir, ignore_errors=True)
    shutil.copytree(compiled_dir, app_dir)

    print("[2/3] Copying live updateable app code & prebuilt WebUI assets...")
    copied = copy_live_app_tree(app_dir)
    try:
        import json
        sha = subprocess.check_output(
            ["git", "rev-parse", "--short=12", "HEAD"], cwd=str(ROOT), stderr=subprocess.DEVNULL
        ).decode("utf-8", errors="ignore").strip()
        if sha:
            (app_dir / "BUILD_INFO.json").write_text(
                json.dumps({"version": ver, "sha": sha}, indent=2), encoding="utf-8"
            )
    except Exception:
        pass

    DIST_DIR.mkdir(parents=True, exist_ok=True)
    out_zip = DIST_DIR / f"MuseReg-Win64-App-v{ver}.zip"
    if out_zip.exists():
        out_zip.unlink()

    print(f"[3/3] Creating customer archive {out_zip.name}...")
    file_count = 0
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=5) as zf:
        for p in sorted(app_dir.rglob("*")):
            if p.is_dir():
                continue
            arc = Path("MuseReg") / p.relative_to(app_dir)
            zf.write(p, arc.as_posix())
            file_count += 1

    size_mb = out_zip.stat().st_size / (1024 * 1024)
    print(f"[OK] Built {app_dir / 'MuseReg.exe'}")
    print(f"[OK] Built {out_zip} ({file_count} files, copied {copied} live files, {size_mb:.1f} MB)")
    return out_zip


if __name__ == "__main__":
    build()

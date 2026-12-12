"""Build a clean Portable .zip archive of RegMuse for running on other machines."""
from __future__ import annotations

import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent

EXCLUDE_DIRS = {
    ".venv",
    "venv",
    "env",
    "ENV",
    ".git",
    "__pycache__",
    ".pytest_cache",
    "node_modules",
    "build",
    "dist",
    "outputs",
    "logs",
}

EXCLUDE_FILES = {
    "webui.db",
    "webui.db-shm",
    "webui.db-wal",
    "webui.db-journal",
    "secrets.json",
    "config.local.json",
    ".env",
    ".env.local",
    ".update_meta.json",
}

EXCLUDE_SUFFIXES = (".db", ".db.bak", ".db.backup", ".sqlite", ".sqlite3", ".log", ".pyc", ".pyo", ".zip")


def should_include(path: Path) -> bool:
    rel = path.relative_to(ROOT)
    parts = rel.parts
    if any(p in EXCLUDE_DIRS for p in parts):
        return False
    if path.name in EXCLUDE_FILES:
        return False
    low = rel.as_posix().lower()
    if low.startswith("webui/logs/") or low.startswith("webui/frontend/node_modules/"):
        return False
    if any(low.endswith(suf) for suf in EXCLUDE_SUFFIXES):
        return False
    return True


def build_zip(out_dir: Path | None = None) -> Path:
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip() if (ROOT / "VERSION").exists() else "2.2.0"
    target_dir = out_dir or (ROOT / "dist")
    target_dir.mkdir(parents=True, exist_ok=True)
    out_zip = target_dir / f"RegMuse-Portable-v{ver}.zip"

    count = 0
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(ROOT.rglob("*")):
            if p.is_dir() or not should_include(p):
                continue
            arcname = Path("RegMuse") / p.relative_to(ROOT)
            zf.write(p, arcname.as_posix())
            count += 1
        try:
            import json, subprocess
            sha = subprocess.check_output(
                ["git", "rev-parse", "--short=12", "HEAD"], cwd=str(ROOT), stderr=subprocess.DEVNULL
            ).decode("utf-8", errors="ignore").strip()
            if sha:
                zf.writestr("RegMuse/BUILD_INFO.json", json.dumps({"version": ver, "sha": sha}, indent=2))
                count += 1
        except Exception:
            pass

    print(f"[OK] Built {out_zip} ({count} files, {out_zip.stat().st_size / 1024:.1f} KB)")
    return out_zip


if __name__ == "__main__":
    build_zip()

"""Self-update engine for RegMuse (GitHub repo / release zipball overlay).

Works identically for both `git clone` and Portable `.zip` installations on other machines:
- Checks remote `VERSION` and latest commit SHA on GitHub.
- Downloads & overlays updated source files + prebuilt `webui/static/`.
- Strictly preserves user databases (`webui/webui.db*`), logs, `.venv`, and local secrets.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Optional

import httpx

from . import db

ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = ROOT / "VERSION"
META_FILE = ROOT / ".update_meta.json"
DEFAULT_UPDATE_REPO = "https://github.com/Viet17032004/MuseREG"
RESTART_EXIT_CODE = 42

_PROTECTED_DIRS = {
    ".venv",
    "venv",
    "env",
    "ENV",
    ".git",
    "_internal",
    "__pycache__",
    ".pytest_cache",
    "node_modules",
    "dist",
    "build",
    "outputs",
}

_PROTECTED_FILES = {
    "webui.db",
    "webui.db-shm",
    "webui.db-wal",
    "webui.db-journal",
    "secrets.json",
    "config.local.json",
    ".env",
    ".env.local",
    ".update_meta.json",
    "MuseReg.exe",
}

_PROTECTED_SUFFIXES = (".db", ".db.bak", ".db.backup", ".sqlite", ".sqlite3", ".log", ".exe", ".dll", ".pyd")
_PROTECTED_REL_PREFIXES = ("webui/logs/", "webui/webui.db", "webui/frontend/node_modules/")
_GH_SLUG_RE = re.compile(
    r"^(?:https?://github\.com/|git@github\.com:)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git|/.*)?$"
)


def current_version() -> str:
    try:
        v = VERSION_FILE.read_text(encoding="utf-8").strip()
        if v:
            return v
    except Exception:
        pass
    return "2.2.0"


def _parse_ver_tuple(ver: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", ver or "")
    return tuple(int(x) for x in nums) if nums else (0,)


def _read_meta() -> dict:
    try:
        if META_FILE.exists():
            return json.loads(META_FILE.read_text(encoding="utf-8")) or {}
    except Exception:
        pass
    return {}


def _write_meta(meta: dict) -> None:
    try:
        META_FILE.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _git_output(*args: str) -> str:
    if not (ROOT / ".git").exists():
        return ""
    try:
        out = subprocess.check_output(
            ["git", *args],
            cwd=str(ROOT),
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=3,
        )
        return out.decode("utf-8", errors="ignore").strip()
    except Exception:
        return ""


def _read_build_sha() -> str:
    try:
        bf = ROOT / "BUILD_INFO.json"
        if bf.exists():
            return str((json.loads(bf.read_text(encoding="utf-8")) or {}).get("sha") or "")[:12]
    except Exception:
        pass
    return ""


def current_sha() -> str:
    meta_sha = (_read_meta().get("sha") or "").strip()
    if meta_sha:
        return meta_sha[:12]
    git_sha = _git_output("rev-parse", "--short=12", "HEAD")
    if git_sha:
        return git_sha
    return _read_build_sha()


def parse_github_repo(raw: str) -> Optional[tuple[str, str]]:
    s = (raw or "").strip().rstrip("/")
    if not s:
        return None
    m = _GH_SLUG_RE.match(s)
    if not m:
        return None
    return m.group(1), m.group(2)


def get_update_config() -> dict:
    repo = (db.get_setting("update_repo") or "").strip()
    branch = (db.get_setting("update_branch") or "").strip() or "main"
    token = (db.get_setting("update_token") or "").strip()
    auto_update = (db.get_setting("update_auto") or "0") == "1"
    if not repo:
        origin = _git_output("remote", "get-url", "origin")
        parsed = parse_github_repo(origin)
        if parsed:
            repo = f"https://github.com/{parsed[0]}/{parsed[1]}"
        else:
            repo = DEFAULT_UPDATE_REPO
    return {
        "repo": repo,
        "branch": branch,
        "has_token": bool(token),
        "auto_update": auto_update,
    }


def save_update_config(
    repo: str,
    branch: str = "main",
    token: Optional[str] = None,
    auto_update: Optional[bool] = None,
) -> dict:
    cleaned_repo = (repo or "").strip()
    if cleaned_repo:
        parsed = parse_github_repo(cleaned_repo)
        if not parsed:
            raise ValueError("Repo GitHub không hợp lệ (ví dụ: https://github.com/user/RegMuse hoặc user/RegMuse)")
        cleaned_repo = f"https://github.com/{parsed[0]}/{parsed[1]}"
    cleaned_branch = (branch or "").strip() or "main"
    db.set_setting("update_repo", cleaned_repo)
    db.set_setting("update_branch", cleaned_branch)
    if token is not None:
        db.set_setting("update_token", token.strip())
    if auto_update is not None:
        db.set_setting("update_auto", "1" if auto_update else "0")
    return get_update_config()


def _github_headers(token: str = "", accept: str = "application/vnd.github+json") -> dict:
    hdr = {
        "User-Agent": "RegMuse-Updater/1.0",
        "Accept": accept,
    }
    if token:
        hdr["Authorization"] = f"Bearer {token}"
    return hdr


def check_for_updates(timeout: float = 12.0) -> dict:
    cfg = get_update_config()
    cur_ver = current_version()
    cur_sha = current_sha()
    repo_raw = cfg.get("repo") or ""
    branch = cfg.get("branch") or "main"
    token = (db.get_setting("update_token") or "").strip()

    parsed = parse_github_repo(repo_raw)
    if not parsed:
        return {
            "ok": False,
            "configured": False,
            "error": "Chưa cấu hình GitHub Repo nguồn cập nhật",
            "current_version": cur_ver,
            "current_sha": cur_sha,
            "repo": repo_raw,
            "branch": branch,
            "update_available": False,
        }

    owner, repo = parsed
    remote_ver = ""
    remote_sha = ""
    remote_msg = ""
    remote_date = ""

    with httpx.Client(trust_env=False, timeout=timeout, follow_redirects=True) as sess:
        # 1) Latest commit on target branch
        commit_url = f"https://api.github.com/repos/{owner}/{repo}/commits/{branch}"
        r_com = sess.get(commit_url, headers=_github_headers(token))
        if r_com.status_code == 200:
            data = r_com.json() or {}
            remote_sha = str(data.get("sha") or "")[:12]
            commit_obj = data.get("commit") or {}
            remote_msg = str(commit_obj.get("message") or "").splitlines()[0][:120]
            author_obj = commit_obj.get("committer") or commit_obj.get("author") or {}
            remote_date = str(author_obj.get("date") or "")
        elif r_com.status_code in (401, 403, 404):
            return {
                "ok": False,
                "configured": True,
                "error": f"Không truy cập được {owner}/{repo} ({branch}) [HTTP {r_com.status_code}] — kiểm tra tên repo/nhánh hoặc thêm GitHub Token nếu repo Private",
                "current_version": cur_ver,
                "current_sha": cur_sha,
                "repo": cfg["repo"],
                "branch": branch,
                "update_available": False,
            }

        # 2) Remote VERSION file (works for both public & private repos via API or raw)
        if token:
            ver_url = f"https://api.github.com/repos/{owner}/{repo}/contents/VERSION?ref={branch}"
            r_ver = sess.get(
                ver_url,
                headers=_github_headers(token, accept="application/vnd.github.raw+json"),
            )
        else:
            ver_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/VERSION"
            r_ver = sess.get(ver_url, headers={"User-Agent": "RegMuse-Updater/1.0"})
        if r_ver.status_code == 200:
            remote_ver = (r_ver.text or "").strip().splitlines()[0][:32]

    cur_t = _parse_ver_tuple(cur_ver)
    rem_t = _parse_ver_tuple(remote_ver) if remote_ver else ()
    ver_newer = bool(rem_t and rem_t > cur_t)
    ver_older = bool(rem_t and rem_t < cur_t)
    sha_changed = bool(remote_sha and cur_sha and remote_sha != cur_sha)
    first_bind_sha = bool(remote_sha and not cur_sha)
    update_available = ver_newer or (not ver_older and (sha_changed or first_bind_sha))

    return {
        "ok": True,
        "configured": True,
        "repo": cfg["repo"],
        "branch": branch,
        "current_version": cur_ver,
        "current_sha": cur_sha,
        "remote_version": remote_ver or cur_ver,
        "remote_sha": remote_sha,
        "remote_message": remote_msg,
        "remote_date": remote_date,
        "update_available": update_available,
    }


def _is_protected_rel(rel_posix: str) -> bool:
    rel = rel_posix.lstrip("/")
    if not rel:
        return True
    parts = rel.split("/")
    if any(p in _PROTECTED_DIRS for p in parts):
        return True
    name = parts[-1]
    if name in _PROTECTED_FILES:
        return True
    low = rel.lower()
    if any(low.startswith(pref) for pref in _PROTECTED_REL_PREFIXES):
        return True
    if any(low.endswith(suf) for suf in _PROTECTED_SUFFIXES):
        return True
    return False


def _sync_extracted_tree(src_root: Path, dst_root: Path) -> int:
    """Copy files from extracted archive into `dst_root` while skipping protected files."""
    copied = 0
    for src_path in src_root.rglob("*"):
        rel = src_path.relative_to(src_root)
        rel_posix = rel.as_posix()
        if _is_protected_rel(rel_posix):
            continue
        dst_path = (dst_root / rel).resolve()
        # Prevent path escape outside project root
        if dst_root.resolve() not in dst_path.parents and dst_path != dst_root.resolve():
            continue
        if src_path.is_dir():
            dst_path.mkdir(parents=True, exist_ok=True)
            continue
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_path, dst_path)
        copied += 1
    return copied


def apply_update(timeout: float = 60.0) -> dict:
    """Download latest branch archive from GitHub and apply over local RegMuse files."""
    info = check_for_updates(timeout=15.0)
    if not info.get("ok"):
        raise RuntimeError(info.get("error") or "Kiểm tra cập nhật thất bại")

    parsed = parse_github_repo(info["repo"])
    if not parsed:
        raise RuntimeError("Repo GitHub không hợp lệ")
    owner, repo = parsed
    branch = info["branch"]
    token = (db.get_setting("update_token") or "").strip()

    if token:
        zip_url = f"https://api.github.com/repos/{owner}/{repo}/zipball/{branch}"
        headers = _github_headers(token)
    else:
        zip_url = f"https://codeload.github.com/{owner}/{repo}/zip/refs/heads/{branch}"
        headers = {"User-Agent": "RegMuse-Updater/1.0"}

    old_req = (ROOT / "requirements.txt").read_bytes() if (ROOT / "requirements.txt").exists() else b""

    with httpx.Client(trust_env=False, timeout=timeout, follow_redirects=True) as sess:
        resp = sess.get(zip_url, headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(f"Tải gói cập nhật thất bại: HTTP {resp.status_code}")
        raw_zip = resp.content

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
            zf.extractall(tmp_dir)
        top_dirs = [p for p in tmp_dir.iterdir() if p.is_dir()]
        src_root = top_dirs[0] if len(top_dirs) == 1 else tmp_dir
        copied = _sync_extracted_tree(src_root, ROOT)

    new_req = (ROOT / "requirements.txt").read_bytes() if (ROOT / "requirements.txt").exists() else b""
    pip_updated = False
    if new_req and new_req != old_req:
        try:
            subprocess.check_call(
                [sys.executable, "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            pip_updated = True
        except Exception:
            pass

    _write_meta({
        "version": info.get("remote_version") or current_version(),
        "sha": info.get("remote_sha") or "",
        "repo": info["repo"],
        "branch": branch,
        "updated_at": time.time(),
    })

    return {
        "ok": True,
        "updated_files": copied,
        "version": current_version(),
        "sha": info.get("remote_sha") or current_sha(),
        "pip_updated": pip_updated,
        "restart_required": True,
    }


def has_supervisor() -> bool:
    return os.environ.get("REGMUSE_SUPERVISOR") == "1"


def schedule_self_restart(delay_s: float = 0.6) -> None:
    """Gracefully shut down the current WebUI process and relaunch cleanly."""
    import threading

    host = os.environ.get("REGMUSE_HOST") or "127.0.0.1"
    port = os.environ.get("REGMUSE_PORT") or "8766"

    def _do_restart():
        time.sleep(max(0.2, delay_s))
        if has_supervisor():
            os._exit(RESTART_EXIT_CODE)
            return
        flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        try:
            if getattr(sys, "frozen", False):
                cmd_str = (
                    f'ping 127.0.0.1 -n 3 >nul && "{sys.executable}" '
                    f'--host {host} --port {port} --no-browser'
                )
                subprocess.Popen(
                    ["cmd", "/c", cmd_str],
                    cwd=str(ROOT),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags,
                )
            else:
                helper_code = (
                    "import subprocess, sys, time; "
                    "time.sleep(1.5); "
                    "subprocess.Popen([sys.executable, 'start_webui.py', '--host', %r, '--port', %r, '--no-browser', '--supervisor'], cwd=%r)"
                    % (host, str(port), str(ROOT))
                )
                subprocess.Popen(
                    [sys.executable, "-c", helper_code],
                    cwd=str(ROOT),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags,
                )
        except Exception:
            pass
        os._exit(0)

    threading.Thread(target=_do_restart, daemon=True).start()

"""Muse 注册结果批量导出格式注册表。"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass(frozen=True)
class ExportFormat:
    id: str
    label: str
    filename: str
    mode: str = "text"                            # "text" | "download"
    mime: str = "text/plain; charset=utf-8"
    render: Optional[Callable[[dict], str]] = None
    render_all: Optional[Callable[[list], bytes]] = None
    note: str = ""


def _s(row: dict, key: str) -> str:
    v = row.get(key)
    if v is None:
        return ""
    return str(v).strip()


def _render_json_all(rows: list) -> bytes:
    payload = []
    for r in rows or []:
        extra = r.get("extra") or {}
        payload.append({
            "email": _s(r, "email"),
            "status": _s(r, "status"),
            "stage": _s(r, "stage"),
            "account_id": _s(r, "account_id"),
            "own_code": _s(r, "own_code"),
            "used_invite_code": _s(r, "used_invite_code"),
            "hatch_sess": _s(r, "session_token"),
            "frl_access_token": _s(r, "access_token"),
            "vm_id": _s(r, "device_id"),
            "ip": _s(r, "ip"),
            "relay_url": _s(r, "relay_url"),
            "first_name": extra.get("first_name", ""),
            "last_name": extra.get("last_name", ""),
            "date_of_birth": extra.get("date_of_birth", ""),
        })
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")


def _cookie_line(r: dict) -> str:
    hdr = _s(r, "cookie_header")
    if hdr:
        return hdr
    sess = _s(r, "session_token")
    return f"hatch_sess={sess}" if sess else ""


FORMATS: list[ExportFormat] = [
    ExportFormat(
        id="pipe_cookie",
        label="Email|Password|Mã mời|Full Cookie",
        filename="muse_pipe_cookie.txt",
        render=lambda r: (
            f'{_s(r, "email")}|{_s(r, "password")}|{_s(r, "own_code")}|{_cookie_line(r)}'
        ),
        note="Định dạng email|password|own_code|cookie_string đầy đủ",
    ),
    ExportFormat(
        id="email_sess",
        label="Email----hatch_sess",
        filename="muse_email_sess.txt",
        render=lambda r: f'{_s(r, "email")}----{_s(r, "session_token")}',
        note="Cookie đăng nhập cốt lõi của Muse",
    ),
    ExportFormat(
        id="hatch_sess",
        label="Chỉ hatch_sess",
        filename="hatch_sess.txt",
        render=lambda r: _s(r, "session_token"),
    ),
    ExportFormat(
        id="email_own_code",
        label="Email----Mã mời riêng",
        filename="muse_email_invites.txt",
        render=lambda r: f'{_s(r, "email")}----{_s(r, "own_code")}',
    ),
    ExportFormat(
        id="own_codes",
        label="Chỉ mã mời riêng (nhập trực tiếp vào kho mã mời)",
        filename="muse_invite_codes.txt",
        render=lambda r: _s(r, "own_code"),
        note="Mỗi mã dùng được cho tối đa 30 tài khoản mới",
    ),
    ExportFormat(
        id="full_line",
        label="Email----AccountID----hatch_sess----Mã mời riêng",
        filename="muse_full.txt",
        render=lambda r: (
            f'{_s(r, "email")}----{_s(r, "account_id")}----'
            f'{_s(r, "session_token")}----{_s(r, "own_code")}'
        ),
    ),
    ExportFormat(
        id="full_relay",
        label="Email----hatch_sess----Mã mời riêng----URL lấy mã",
        filename="muse_full_relay.txt",
        render=lambda r: (
            f'{_s(r, "email")}----{_s(r, "session_token")}----'
            f'{_s(r, "own_code")}----{_s(r, "relay_url")}'
        ),
        note="Bao gồm link nhận thư, hãy bảo quản cẩn thận",
    ),
    ExportFormat(
        id="json_all",
        label="File JSON đầy đủ (tải về .json)",
        filename="muse_accounts.json",
        mode="download",
        mime="application/json; charset=utf-8",
        render_all=_render_json_all,
        note="Chứa đầy đủ cấu trúc các trường",
    ),
]

_BY_ID = {f.id: f for f in FORMATS}


def list_formats() -> list[dict]:
    return [
        {
            "id": f.id,
            "label": f.label,
            "filename": f.filename,
            "mode": f.mode,
            "mime": f.mime,
            "note": f.note,
        }
        for f in FORMATS
    ]


def get_format(fmt_id: str) -> Optional[ExportFormat]:
    return _BY_ID.get((fmt_id or "").strip())


def render_text(rows: list, fmt: "ExportFormat | str") -> str:
    f = get_format(fmt) if isinstance(fmt, str) else fmt
    if f is None or not f.render:
        raise KeyError(f"未知文本导出格式: {fmt}")
    lines = []
    for r in rows or []:
        try:
            line = f.render(r)
            if f.id == "own_codes" and not line.strip():
                continue
            lines.append(line)
        except Exception:
            lines.append("")
    return "\n".join(lines)


def render_bytes(rows: list, fmt: "ExportFormat | str") -> bytes:
    f = get_format(fmt) if isinstance(fmt, str) else fmt
    if f is None or not f.render_all:
        raise KeyError(f"未知文件导出格式: {fmt}")
    return f.render_all(rows or [])

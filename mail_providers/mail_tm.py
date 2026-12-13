"""Mail.tm free temporary email provider (REST JSON API).

Sử dụng API công khai của Mail.tm (`https://api.mail.tm`):
- `GET /domains` để lấy danh sách tên miền đang hoạt động (ví dụ `euploading.com`)
- `POST /accounts` + `POST /token` để tạo hộp thư tạm và lấy Bearer JWT
- `GET /messages` + `GET /messages/{id}` để đọc thư OTP từ muse.ai / meta.com
"""
from __future__ import annotations

import json as _json
import logging
import random
import re
import string
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Optional

from .base import (
    ConfigField,
    MailProvider,
    MailProviderError,
    extract_otp,
    register,
)

logger = logging.getLogger("mail_providers.mail_tm")

DEFAULT_MAIL_TM_API_URL = "https://api.mail.tm"
_OTP_6 = re.compile(r"^\d{6}$")


def _gen_local_part(prefix: str = "", length: int = 10) -> str:
    clean = re.sub(r"[^a-zA-Z0-9._-]", "", (prefix or "").strip().lower())
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=max(6, length)))
    return f"{clean}{suffix}" if clean else suffix


def _gen_password(length: int = 14) -> str:
    chars = string.ascii_letters + string.digits
    return "Tm!" + "".join(random.choices(chars, k=max(8, length)))


def _parse_iso_ts(val) -> Optional[float]:
    if not val:
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


@register
class MailTmProvider(MailProvider):
    """Mail.tm ephemeral email provider."""

    kind = "mail_tm"
    display_name = "Mail.tm (Tự tạo miễn phí)"

    pooled = False
    ephemeral = True
    accepts_existing_account = False

    config_fields = [
        ConfigField(
            "mail_tm_api_url",
            "URL API Mail.tm",
            placeholder="https://api.mail.tm",
            required=False,
            help="Bỏ trống để dùng mặc định https://api.mail.tm",
        ),
        ConfigField(
            "mail_tm_domain",
            "Tên miền ưu tiên (tùy chọn)",
            placeholder="euploading.com",
            required=False,
            help="Bỏ trống sẽ tự lấy domain đang hoạt động từ /domains",
        ),
        ConfigField(
            "mail_tm_prefix",
            "Tiền tố tên email (tùy chọn)",
            placeholder="rm",
            required=False,
            help="Tiền tố đứng trước chuỗi ngẫu nhiên của địa chỉ email",
        ),
    ]

    def __init__(
        self,
        api_url: str = DEFAULT_MAIL_TM_API_URL,
        domain: str = "",
        prefix: str = "",
        *,
        session=None,
    ):
        self.api_url = (api_url or DEFAULT_MAIL_TM_API_URL).strip().rstrip("/") or DEFAULT_MAIL_TM_API_URL
        self.domain = (domain or "").strip().lower().lstrip("@")
        self.prefix = (prefix or "").strip()
        self._current_email: str = ""
        self._token: str = ""
        self._seen_mail_ids: set[str] = set()
        self.last_persona = None

        if session is not None:
            self._session = session
        else:
            try:
                from curl_cffi.requests import Session as CffiSession
                from musepy.client import direct_curl_options

                self._session = CffiSession(
                    impersonate="chrome136",
                    curl_options=direct_curl_options(None),
                )
                self._session.trust_env = False
            except ImportError:
                self._session = None

    @classmethod
    def from_config(cls, settings: dict, account: Optional[dict] = None) -> "MailTmProvider":
        return cls(
            api_url=(settings.get("mail_tm_api_url") or DEFAULT_MAIL_TM_API_URL).strip(),
            domain=(settings.get("mail_tm_domain") or "").strip(),
            prefix=(settings.get("mail_tm_prefix") or "").strip(),
        )

    def _headers(self, *, auth: bool = False) -> dict:
        h = {
            "accept": "application/json",
            "content-type": "application/json",
        }
        if auth and self._token:
            h["authorization"] = f"Bearer {self._token}"
        return h

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[dict] = None,
        params: Optional[dict] = None,
        auth: bool = False,
        timeout: int = 15,
    ):
        url = f"{self.api_url}{path}"
        m = method.upper()
        headers = self._headers(auth=auth)

        if self._session is not None:
            try:
                kwargs: dict = {"headers": headers, "timeout": timeout}
                if params:
                    kwargs["params"] = params
                if json_body is not None:
                    kwargs["json"] = json_body
                if m == "GET":
                    return self._session.get(url, **kwargs)
                return self._session.request(m, url, **kwargs)
            except Exception as exc:
                logger.warning(f"[mail_tm] curl_cffi lỗi, chuyển sang urllib: {exc}")

        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        data_bytes = _json.dumps(json_body).encode("utf-8") if json_body is not None else None
        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=m)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout) as r:
                r.status_code = r.status
                r._text = r.read().decode("utf-8", errors="replace")
                r.text = r._text
                r.json = lambda: _json.loads(r._text or "null")
                return r
        except urllib.error.HTTPError as e:
            e.status_code = e.code
            try:
                e._text = e.read().decode("utf-8", errors="replace")
            except Exception:
                e._text = ""
            e.text = e._text
            e.json = lambda: _json.loads(e._text or "null")
            return e

    @staticmethod
    def _parse_json(resp):
        try:
            return resp.json() if callable(getattr(resp, "json", None)) else _json.loads(resp.text)
        except Exception:
            return None

    def _resolve_domain(self) -> str:
        if self.domain:
            return self.domain
        resp = self._request("GET", "/domains", timeout=15)
        if resp.status_code != 200:
            raise MailProviderError(
                f"Không lấy được /domains từ Mail.tm (HTTP {resp.status_code})",
                fatal=False,
                kind="mail_tm",
            )
        data = self._parse_json(resp)
        items = data.get("hydra:member", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        active = [
            d for d in items
            if isinstance(d, dict) and d.get("domain") and d.get("isActive", True) and not d.get("isPrivate", False)
        ]
        chosen = active[0]["domain"] if active else (items[0]["domain"] if items and isinstance(items[0], dict) else "")
        chosen = str(chosen or "").strip().lower()
        if not chosen:
            raise MailProviderError("Mail.tm /domains không trả về tên miền khả dụng", fatal=False, kind="mail_tm")
        return chosen

    def create_mailbox(self) -> str:
        domain = self._resolve_domain()
        last_err = ""
        for attempt in range(4):
            addr = f"{_gen_local_part(self.prefix, length=9)}@{domain}"
            pw = _gen_password()
            r_acc = self._request("POST", "/accounts", json_body={"address": addr, "password": pw}, timeout=15)
            if r_acc.status_code == 429:
                last_err = f"HTTP 429 rate-limit ({r_acc.text[:120]})"
                time.sleep(1.5 + attempt * 1.0)
                continue
            if r_acc.status_code == 422:
                last_err = f"HTTP 422 ({r_acc.text[:120]})"
                continue
            if r_acc.status_code not in (200, 201):
                last_err = f"HTTP {r_acc.status_code} ({r_acc.text[:120]})"
                time.sleep(1.0)
                continue

            r_tok = self._request("POST", "/token", json_body={"address": addr, "password": pw}, timeout=15)
            if r_tok.status_code == 200:
                tok_data = self._parse_json(r_tok) or {}
                tok = str(tok_data.get("token") or "").strip()
                if tok:
                    self._token = tok
                    self._current_email = addr
                    self._seen_mail_ids.clear()
                    return addr
            last_err = f"token HTTP {r_tok.status_code}"
            time.sleep(1.0)

        raise MailProviderError(
            f"Tạo hộp thư Mail.tm thất bại sau 4 lần thử: {last_err}",
            fatal=False,
            kind="mail_tm",
        )

    def _extract_code_from_item(self, detail: dict) -> Optional[str]:
        html_raw = detail.get("html")
        if isinstance(html_raw, list):
            html_part = "\n".join(str(x or "") for x in html_raw)
        else:
            html_part = str(html_raw or "")

        parts = [
            str(detail.get("subject") or ""),
            str(detail.get("text") or ""),
            html_part,
            str(detail.get("intro") or ""),
        ]
        code = extract_otp("\r\n\r\n" + "\n".join(parts))
        if code and _OTP_6.match(code):
            return code
        return None

    def wait_for_otp(
        self,
        email_addr: str,
        timeout: int = 120,
        issued_after: Optional[float] = None,
    ) -> str:
        addr = (email_addr or self._current_email or "").strip().lower()
        if not addr or not self._token:
            raise ValueError("Chưa tạo hộp thư / token Mail.tm trước khi chờ OTP")

        deadline = time.time() + max(15, int(timeout or 120))
        while time.time() < deadline:
            try:
                resp = self._request("GET", "/messages", auth=True, timeout=15)
                if resp.status_code == 200:
                    data = self._parse_json(resp)
                    items = (
                        data.get("hydra:member", [])
                        if isinstance(data, dict)
                        else (data if isinstance(data, list) else [])
                    )
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        mid = str(item.get("id") or "").strip()
                        if not mid or mid in self._seen_mail_ids:
                            continue
                        if issued_after is not None:
                            ts = _parse_iso_ts(item.get("createdAt"))
                            if ts is not None and ts < issued_after - 15.0:
                                self._seen_mail_ids.add(mid)
                                continue
                        self._seen_mail_ids.add(mid)
                        d_resp = self._request("GET", f"/messages/{mid}", auth=True, timeout=15)
                        if d_resp.status_code == 200:
                            detail = self._parse_json(d_resp)
                            if isinstance(detail, dict):
                                code = self._extract_code_from_item(detail)
                                if code:
                                    return code
                        else:
                            code = self._extract_code_from_item(item)
                            if code:
                                return code
                elif resp.status_code == 401:
                    raise MailProviderError("Token Mail.tm hết hạn hoặc không hợp lệ (HTTP 401)", fatal=False, kind="mail_tm")
            except MailProviderError:
                raise
            except Exception as exc:
                logger.debug(f"[mail_tm] Lỗi tạm thời khi poll OTP: {exc}")

            time.sleep(2.2)

        raise TimeoutError(f"Mail.tm chờ OTP quá hạn ({timeout}s) cho {addr}")

    def self_test(self) -> dict:
        dom = self._resolve_domain()
        return {"ok": True, "message": f"Kết nối Mail.tm thành công (domain={dom})"}

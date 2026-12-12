"""PeeMail self-hosted Cloudflare Worker email provider (catch-all + D1).

Hỗ trợ cả:
- PeeMail API nâng cấp (/api/health, /api/mailbox/new, /api/messages?full=1, /api/otp)
- PeeMail API gốc (/api/config, /api/messages?to=..., /api/messages/:id)

Đặc tính:
- pooled=False (tự tạo địa chỉ ngẫu nhiên trên domain catch-all, không giới hạn)
- ephemeral=True (mỗi lượt đăng ký dùng một địa chỉ hoàn toàn mới)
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
from typing import Optional

from .base import ConfigField, MailProvider, extract_otp, register

logger = logging.getLogger(__name__)

_OTP_6 = re.compile(r"^\d{6}$")
_SAFE_PREFIX = re.compile(r"[^a-z0-9._+-]")


def _gen_local_part(prefix: str = "", length: int = 10) -> str:
    clean_prefix = _SAFE_PREFIX.sub("", (prefix or "").strip().lower())[:24]
    rand_len = max(6, int(length or 10))
    alphabet = string.ascii_lowercase + string.digits
    rand = "".join(random.choices(alphabet, k=rand_len))
    return (clean_prefix + rand)[:64]


@register
class PeeMailProvider(MailProvider):
    """PeeMail Cloudflare Worker catch-all provider."""

    kind = "peemail"
    display_name = "PeeMail (Tên miền riêng)"
    pooled = False
    ephemeral = True

    line_segments = 0
    import_hint = ""
    import_placeholder = ""

    config_fields = [
        ConfigField(
            "peemail_api_url",
            "URL PeeMail",
            placeholder="https://peemail.top",
            help="Địa chỉ Cloudflare Worker hoặc tên miền PeeMail (không có dấu / ở cuối)",
        ),
        ConfigField(
            "peemail_api_key",
            "Mật khẩu / API Key (tùy chọn)",
            type="password",
            required=False,
            help="APP_PASSWORD gửi qua Authorization: Bearer; có thể bỏ trống với địa chỉ >= 6 ký tự",
        ),
        ConfigField(
            "peemail_domain",
            "Tên miền nhận thư (tùy chọn)",
            required=False,
            placeholder="peemail.top",
            help="Bỏ trống sẽ tự lấy từ /api/config của PeeMail",
        ),
        ConfigField(
            "peemail_prefix",
            "Tiền tố email (tùy chọn)",
            required=False,
            placeholder="muse_",
            help="Tiền tố gắn trước tên ngẫu nhiên (chỉ gồm a-z, 0-9, ., _, +, -)",
        ),
    ]

    def __init__(
        self,
        api_url: str,
        api_key: str = "",
        domain: str = "",
        prefix: str = "",
        session=None,
    ):
        if not (api_url or "").strip():
            raise ValueError("peemail_api_url không được để trống")
        self.api_url = api_url.strip().rstrip("/")
        self.api_key = (api_key or "").strip()
        self.domain = (domain or "").strip().lower().lstrip("@")
        self.prefix = (prefix or "").strip()
        self._current_email: str = ""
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
    def from_config(cls, settings: dict, account: Optional[dict] = None) -> "PeeMailProvider":
        api_url = (settings.get("peemail_api_url") or "").strip()
        if not api_url:
            raise RuntimeError(
                "Chưa cấu hình PeeMail (thiếu URL PeeMail), vui lòng vào trang «Cấu hình Email» để nhập."
            )
        return cls(
            api_url=api_url,
            api_key=(settings.get("peemail_api_key") or "").strip(),
            domain=(settings.get("peemail_domain") or "").strip(),
            prefix=(settings.get("peemail_prefix") or "").strip(),
        )

    def _headers(self) -> dict:
        h = {
            "accept": "application/json, text/plain, */*",
            "content-type": "application/json",
        }
        if self.api_key:
            h["authorization"] = f"Bearer {self.api_key}"
        return h

    def _request(self, method: str, path: str, *, params: Optional[dict] = None, timeout: int = 15):
        url = f"{self.api_url}{path}"
        m = method.upper()
        headers = self._headers()

        if self._session is not None:
            try:
                if m == "GET":
                    return self._session.get(url, headers=headers, params=params, timeout=timeout)
                return self._session.request(m, url, headers=headers, params=params, timeout=timeout)
            except Exception as e:
                logger.warning(f"[peemail] curl_cffi lỗi, chuyển sang urllib: {e}")

        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers=headers, method=m)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout) as r:
                r.status_code = r.status
                r._text = r.read().decode("utf-8", errors="replace")
                r.text = r._text
                r.json = lambda: _json.loads(r._text or "{}")
                return r
        except urllib.error.HTTPError as e:
            e.status_code = e.code
            try:
                e._text = e.read().decode("utf-8", errors="replace")
            except Exception:
                e._text = ""
            e.text = e._text
            e.json = lambda: _json.loads(e._text or "{}")
            return e

    @staticmethod
    def _parse_json(resp) -> dict:
        try:
            return resp.json() if callable(getattr(resp, "json", None)) else _json.loads(resp.text)
        except Exception:
            return {}

    def _resolve_domain(self) -> str:
        if self.domain:
            return self.domain
        resp = self._request("GET", "/api/config", timeout=15)
        if resp.status_code != 200:
            raise RuntimeError(f"Không lấy được /api/config từ PeeMail (HTTP {resp.status_code})")
        data = self._parse_json(resp)
        dom = (data.get("domain") or "").strip().lower()
        if not dom:
            raise RuntimeError("PeeMail /api/config không trả về domain")
        self.domain = dom
        return dom

    def create_mailbox(self) -> str:
        domain = self._resolve_domain()
        local = _gen_local_part(self.prefix, length=10)
        email = f"{local}@{domain}"
        self._current_email = email
        self._seen_mail_ids.clear()
        return email

    def _extract_code_from_msg(self, msg: dict) -> Optional[str]:
        otp_raw = str(msg.get("otp") or "").strip()
        if _OTP_6.match(otp_raw):
            return otp_raw

        parts = [
            str(msg.get("subject") or ""),
            str(msg.get("text") or ""),
            str(msg.get("html") or ""),
            str(msg.get("preview") or ""),
        ]
        code = extract_otp("\r\n\r\n" + "\n".join(parts))
        if code:
            return code

        # Nếu chỉ có preview (chưa nâng cấp full=1), lấy chi tiết 1 lần theo id
        msg_id = str(msg.get("id") or "").strip()
        if msg_id and "text" not in msg and "html" not in msg:
            detail_resp = self._request("GET", f"/api/messages/{msg_id}", timeout=15)
            if detail_resp.status_code == 200:
                detail = self._parse_json(detail_resp)
                otp_detail = str(detail.get("otp") or "").strip()
                if _OTP_6.match(otp_detail):
                    return otp_detail
                full_parts = [
                    str(detail.get("subject") or ""),
                    str(detail.get("text") or ""),
                    str(detail.get("html") or ""),
                ]
                return extract_otp("\r\n\r\n" + "\n".join(full_parts))
        return None

    def wait_for_otp(
        self,
        email_addr: str,
        timeout: int = 120,
        issued_after: Optional[float] = None,
    ) -> str:
        addr = (email_addr or self._current_email or "").strip().lower()
        if not addr:
            raise ValueError("Thiếu địa chỉ email để chờ OTP")

        deadline = time.time() + max(15, int(timeout or 120))
        poll_interval = 2.0

        while time.time() < deadline:
            try:
                resp = self._request(
                    "GET",
                    "/api/messages",
                    params={"to": addr, "limit": 20, "full": "1"},
                    timeout=15,
                )
                if resp.status_code == 200:
                    data = self._parse_json(resp)
                    messages = data.get("messages") or []
                    for msg in messages:
                        if not isinstance(msg, dict):
                            continue
                        mid = str(msg.get("id") or "")
                        if mid and mid in self._seen_mail_ids:
                            continue

                        created_raw = msg.get("created_at")
                        if issued_after is not None and created_raw is not None:
                            try:
                                created_sec = float(created_raw)
                                if created_sec > 1e12:
                                    created_sec /= 1000.0
                                if created_sec < issued_after - 5.0:
                                    if mid:
                                        self._seen_mail_ids.add(mid)
                                    continue
                            except (TypeError, ValueError):
                                pass

                        code = self._extract_code_from_msg(msg)
                        if mid:
                            self._seen_mail_ids.add(mid)
                        if code:
                            return code
                elif resp.status_code in (401, 403):
                    raise RuntimeError(f"PeeMail từ chối truy cập (HTTP {resp.status_code}) — kiểm tra lại API Key")
            except RuntimeError:
                raise
            except Exception as e:
                logger.debug(f"[peemail] Lỗi tạm thời khi poll OTP: {e}")

            time.sleep(poll_interval)

        raise TimeoutError(f"Quá thời gian chờ OTP ({timeout}s) cho {addr}")

    def self_test(self) -> dict:
        try:
            dom = self._resolve_domain()
        except Exception as e:
            return {"ok": False, "message": f"Không kết nối được {self.api_url}: {e}"}

        if self.api_key:
            r = self._request("GET", "/api/messages", params={"limit": 1}, timeout=15)
            if r.status_code == 400:
                return {
                    "ok": False,
                    "message": f"Đã kết nối {dom}, nhưng APP_PASSWORD / API Key không khớp (HTTP 400 need_address)",
                }
            if r.status_code != 200:
                return {"ok": False, "message": f"Kiểm tra API Key lỗi HTTP {r.status_code}"}
            return {"ok": True, "message": f"Kết nối PeeMail thành công ({dom}, đã xác thực API Key)"}

        # Không đặt API Key: thử đọc 1 địa chỉ ngẫu nhiên >= 6 ký tự
        probe = f"{_gen_local_part('probe_', 8)}@{dom}"
        r = self._request("GET", "/api/messages", params={"to": probe, "limit": 1}, timeout=15)
        if r.status_code != 200:
            return {"ok": False, "message": f"Kết nối {dom} trả về HTTP {r.status_code}"}
        return {"ok": True, "message": f"Kết nối PeeMail thành công (domain={dom})"}

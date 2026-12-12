"""ZiOProxy API v1 client & auto-rotation bindings (Rotating Port Open API + Rotating IP GB).

Tài liệu tham chiếu: https://my.zioproxy.com/docs/#/guides/getting-started
- Base API v1: https://api.zioproxy.com/api/v1
- Open API (theo systemKey / accessKey, không cần Bearer):
    GET /open/get-proxy/:systemKey
    GET /open/change-ip/:systemKey
    GET /open/auto-change-ip/:systemKey?time=...
    GET /open/getip/:accessKey
- Authorization API (Bearer accessToken):
    GET  /proxy/list/rotating-ip-gb/:state
    GET  /proxy/sub-proxies/rotating-ip-gb/:uId
    POST /proxy/sub-proxies/rotating-ip-gb/create/:uId
    GET  /proxy/list/rotating-ip-port/:state
    GET  /proxy/rotating-ip-port/detail/:uId
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from . import db

logger = logging.getLogger("zioproxy")

ZIO_API_BASE = "https://my.zioproxy.com/api/v1"
ZIO_OPEN_BASE = f"{ZIO_API_BASE}/open"

_KEY_AUTO_ROTATE = "zioproxy_auto_rotate"
_KEY_WAIT_COOLDOWN = "zioproxy_wait_cooldown"
_KEY_TOKEN = "zioproxy_token"
_KEY_BINDINGS = "zioproxy_bindings"

_BIND_LOCK = threading.Lock()


class ZioProxyError(RuntimeError):
    """Lỗi nghiệp vụ hoặc kết nối khi gọi ZiOProxy API."""

    def __init__(self, message: str, *, status_code: int = 0, remaining_seconds: int = 0):
        super().__init__(message)
        self.status_code = status_code
        self.remaining_seconds = remaining_seconds


def _http_call(
    method: str,
    url: str,
    *,
    token: str = "",
    params: Optional[dict] = None,
    json_body: Optional[dict] = None,
    timeout: int = 20,
) -> tuple[int, dict]:
    """Gọi trực tiếp ZiOProxy API (bỏ qua proxy hệ thống)."""
    m = method.upper()
    # api.zioproxy.com / api.zingproxy.com thường bị Cloudflare chặn 403 khi gọi từ script; ưu tiên my.zioproxy.com
    for old_prefix in ("https://api.zioproxy.com/", "https://api.zingproxy.com/"):
        if url.startswith(old_prefix):
            rest = url[len(old_prefix):]
            if rest.startswith("open/"):
                rest = "api/v1/" + rest
            url = "https://my.zioproxy.com/" + rest
            break
    headers = {
        "accept": "application/json, text/plain, */*",
    }
    if m != "GET":
        headers["content-type"] = "application/json"
    if token:
        headers["authorization"] = f"Bearer {token.strip()}"

    try:
        from curl_cffi.requests import Session as CffiSession

        sess = CffiSession(impersonate="chrome142")
        sess.trust_env = False
        try:
            if m == "GET":
                resp = sess.get(url, headers=headers, params=params, timeout=timeout, allow_redirects=True)
            else:
                data = json.dumps(json_body, separators=(",", ":")) if json_body is not None else None
                resp = sess.request(m, url, headers=headers, params=params, data=data, timeout=timeout, allow_redirects=True)
            try:
                payload = resp.json() or {}
            except Exception:
                payload = {"message": (resp.text or "")[:300]}
            return int(resp.status_code), payload
        finally:
            try:
                sess.close()
            except Exception:
                pass
    except ImportError:
        pass

    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    body = json.dumps(json_body).encode("utf-8") if json_body is not None else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            txt = r.read().decode("utf-8", errors="replace")
            try:
                return int(r.status), json.loads(txt or "{}")
            except Exception:
                return int(r.status), {"message": txt[:300]}
    except urllib.error.HTTPError as e:
        txt = e.read().decode("utf-8", errors="replace")
        try:
            return int(e.code), json.loads(txt or "{}")
        except Exception:
            return int(e.code), {"error": txt[:300]}


def parse_open_target(raw: str) -> dict:
    """Chuẩn hóa đầu vào từ user (systemKey, URL change-ip, URL get-proxy, URL getip, hoặc proxy|key).

    Trả về:
      {"kind": "system_key" | "url", "key": ..., "get_url": ..., "rotate_url": ..., "proxy_hint": ...}
    """
    s = (raw or "").strip()
    if not s:
        raise ValueError("Chuỗi key/URL ZiOProxy trống")

    proxy_hint = ""
    if "|" in s:
        left, right = s.split("|", 1)
        if ":" in left:
            proxy_hint = left.strip()
            s = right.strip()

    if s.startswith("http://") or s.startswith("https://"):
        parsed = urllib.parse.urlsplit(s)
        path = parsed.path or ""
        qs = dict(urllib.parse.parse_qsl(parsed.query or ""))

        # Legacy: https://api.zioproxy.com/get-proxy?key=XXX hoặc /open/getip?key=XXX
        if qs.get("key"):
            key = qs["key"].strip()
            return {
                "kind": "system_key",
                "key": key,
                "get_url": f"{ZIO_OPEN_BASE}/get-proxy/{urllib.parse.quote(key, safe='')}",
                "rotate_url": f"{ZIO_OPEN_BASE}/change-ip/{urllib.parse.quote(key, safe='')}",
                "proxy_hint": proxy_hint,
            }

        m_sys = re.search(r"/open/(?:get-proxy|change-ip|auto-change-ip)/([^/?#]+)", path)
        if m_sys:
            key = urllib.parse.unquote(m_sys.group(1)).strip()
            return {
                "kind": "system_key",
                "key": key,
                "get_url": f"{ZIO_OPEN_BASE}/get-proxy/{urllib.parse.quote(key, safe='')}",
                "rotate_url": f"{ZIO_OPEN_BASE}/change-ip/{urllib.parse.quote(key, safe='')}",
                "proxy_hint": proxy_hint,
            }

        # /open/getip/:accessKey hoặc /open/getip/:countryCode/:accessKey
        m_getip = re.search(r"/open/getip/(?:[^/]+/)?([^/?#]+)", path)
        if m_getip:
            access_key = urllib.parse.unquote(m_getip.group(1)).strip()
            return {
                "kind": "access_key",
                "key": access_key,
                "get_url": "",
                "rotate_url": s,
                "proxy_hint": proxy_hint,
            }

        return {
            "kind": "url",
            "key": s,
            "get_url": "",
            "rotate_url": s,
            "proxy_hint": proxy_hint,
        }

    # Bare key (systemKey)
    key = s
    return {
        "kind": "system_key",
        "key": key,
        "get_url": f"{ZIO_OPEN_BASE}/get-proxy/{urllib.parse.quote(key, safe='')}",
        "rotate_url": f"{ZIO_OPEN_BASE}/change-ip/{urllib.parse.quote(key, safe='')}",
        "proxy_hint": proxy_hint,
    }


def fetch_open_proxy(raw_target: str, *, protocol: str = "http") -> dict:
    """Lấy thông tin proxy từ Open API /open/get-proxy/:systemKey."""
    info = parse_open_target(raw_target)
    if not info["get_url"]:
        if info["proxy_hint"]:
            return {
                "ok": True,
                "proxy_line": info["proxy_hint"],
                "rotate_target": info["rotate_url"],
                "key": info["key"],
            }
        raise ZioProxyError(
            "URL dạng getip/tùy chỉnh không trả về host:port; hãy nhập dạng `host:port:user:pass|URL` hoặc dùng systemKey"
        )

    code, data = _http_call("GET", info["get_url"])
    if code != 200 or data.get("status") == "error":
        raise ZioProxyError(
            data.get("error") or data.get("message") or f"HTTP {code}",
            status_code=code,
        )

    px = data.get("proxy") or {}
    http_proxy = (px.get("httpProxy") or "").strip()
    socks5_proxy = (px.get("socks5Proxy") or "").strip()

    chosen = ""
    if (protocol or "http").lower() == "socks5" and socks5_proxy:
        if "://" not in socks5_proxy:
            parts = socks5_proxy.split(":")
            if len(parts) == 4:
                chosen = f"socks5://{parts[2]}:{parts[3]}@{parts[0]}:{parts[1]}"
            elif len(parts) == 2:
                chosen = f"socks5://{socks5_proxy}"
            else:
                chosen = f"socks5://{socks5_proxy}"
        else:
            chosen = socks5_proxy
    else:
        chosen = http_proxy or socks5_proxy

    if not chosen:
        raise ZioProxyError("API ZiOProxy không trả về httpProxy hoặc socks5Proxy")

    real_key = (px.get("key") or info["key"]).strip()
    rotate_url = f"{ZIO_OPEN_BASE}/change-ip/{urllib.parse.quote(real_key, safe='')}"
    return {
        "ok": True,
        "proxy_line": chosen,
        "rotate_target": rotate_url,
        "key": real_key,
        "http_proxy": http_proxy,
        "socks5_proxy": socks5_proxy,
    }


def rotate_open_ip(
    raw_target: str,
    *,
    wait_cooldown: bool = True,
    max_wait_seconds: int = 65,
    stop_event: Optional[threading.Event] = None,
) -> dict:
    """Gọi ZiOProxy đổi IP mới. Tự động chờ nếu đang trong cooldown (remainingSeconds)."""
    info = parse_open_target(raw_target)
    rotate_url = info["rotate_url"]

    for attempt in range(2):
        code, data = _http_call("GET", rotate_url, timeout=25)
        if code == 200 and data.get("status") != "error":
            px = data.get("proxy") or {}
            return {
                "ok": True,
                "ip": px.get("ip") or "",
                "city": px.get("city") or "",
                "message": data.get("message") or "Đổi IP thành công",
                "remaining_seconds": 0,
            }

        rem = int(data.get("remainingSeconds") or 0)
        err_msg = data.get("error") or data.get("message") or f"HTTP {code}"
        if attempt == 0 and wait_cooldown and 0 < rem <= max_wait_seconds:
            wait_s = rem + 1
            logger.info(f"[zioproxy] Đang cooldown đổi IP, chờ {wait_s}s ({info['key']})...")
            deadline = time.time() + wait_s
            while time.time() < deadline:
                if stop_event is not None and stop_event.is_set():
                    raise ZioProxyError("Đã dừng khi chờ cooldown đổi IP", status_code=code, remaining_seconds=rem)
                time.sleep(min(0.4, max(0.05, deadline - time.time())))
            continue

        raise ZioProxyError(err_msg, status_code=code, remaining_seconds=rem)

    raise ZioProxyError("Đổi IP ZiOProxy thất bại sau khi chờ cooldown")


# ──────────────────────── Authorization API (Bearer) ────────────────────────


def _require_token(token: str) -> str:
    tk = (token or "").strip()
    if not tk or tk == "***":
        tk = db.get_setting(_KEY_TOKEN, "").strip()
    if not tk:
        raise ZioProxyError("Chưa nhập Bearer accessToken của ZiOProxy", status_code=400)
    return tk


def list_rotating_packages(token: str = "", *, state: str = "all") -> dict:
    """Lấy danh sách gói Rotating IP GB và Rotating IP Port đang hoạt động."""
    tk = _require_token(token)
    c_gb, d_gb = _http_call("GET", f"{ZIO_API_BASE}/proxy/list/rotating-ip-gb/{state}", token=tk)
    if c_gb == 401:
        raise ZioProxyError("Bearer accessToken không hợp lệ hoặc đã hết hạn (401)", status_code=401)

    gb_items = []
    if c_gb == 200 and d_gb.get("status") != "error":
        for p in d_gb.get("proxies") or []:
            if state == "all" and (p.get("status") != "active" or float(p.get("remainingBandwidth") or 0) <= 0):
                continue
            uid = p.get("uId") or p.get("_id") or ""
            detail = dict(p)
            if uid:
                dc, dd = _http_call("GET", f"{ZIO_API_BASE}/proxy/list/rotating-ip-gb/detail/{uid}", token=tk)
                if dc == 200 and isinstance(dd.get("proxy"), dict):
                    detail.update(dd["proxy"])
                    if dd.get("countries"):
                        detail["countries"] = dd["countries"]
            gb_items.append(detail)

    c_port, d_port = _http_call("GET", f"{ZIO_API_BASE}/proxy/list/rotating-ip-port/running", token=tk)
    port_items = []
    if c_port == 200 and d_port.get("status") != "error":
        for p in d_port.get("proxies") or []:
            if (p.get("state") or "").lower() == "expired":
                continue
            uid = p.get("uId") or p.get("_id") or ""
            detail = dict(p)
            if uid:
                dc, dd = _http_call("GET", f"{ZIO_API_BASE}/proxy/rotating-ip-port/detail/{uid}", token=tk)
                if dc == 200 and isinstance(dd.get("proxy"), dict):
                    detail.update(dd["proxy"])
            port_items.append(detail)

    return {"ok": True, "gb_packages": gb_items, "port_packages": port_items}


def list_gb_sub_proxies(token: str, uid: str, *, country_code: str = "") -> list[dict]:
    tk = _require_token(token)
    params = {"countryCode": country_code.strip().lower()} if (country_code or "").strip() else None
    code, data = _http_call(
        "GET",
        f"{ZIO_API_BASE}/proxy/sub-proxies/rotating-ip-gb/{urllib.parse.quote(uid.strip(), safe='')}",
        token=tk,
        params=params,
    )
    if code != 200 or data.get("status") == "error":
        raise ZioProxyError(data.get("error") or data.get("message") or f"HTTP {code}", status_code=code)
    return data.get("subProxies") or data.get("proxies") or []


def create_gb_sub_proxies(
    token: str,
    uid: str,
    *,
    country_code: str = "jp",
    quantity: int = 5,
    city_code: str = "random",
    protocol: str = "http",
    stick_ip_minutes: int = 5,
) -> list[dict]:
    tk = _require_token(token)
    body = {
        "countryCode": (country_code or "jp").strip().lower(),
        "quantity": max(1, min(50, int(quantity or 5))),
        "cityCode": (city_code or "random").strip() or "random",
        "protocol": (protocol or "http").strip().lower(),
        "stickIpInMinutes": max(0, int(stick_ip_minutes if stick_ip_minutes is not None else 5)),
    }
    code, data = _http_call(
        "POST",
        f"{ZIO_API_BASE}/proxy/sub-proxies/rotating-ip-gb/create/{urllib.parse.quote(uid.strip(), safe='')}",
        token=tk,
        json_body=body,
    )
    if code != 200 or data.get("status") == "error":
        raise ZioProxyError(data.get("error") or data.get("message") or f"HTTP {code}", status_code=code)
    return data.get("subProxies") or []


# ──────────────────────── Lưu cấu hình & Bindings trong DB ────────────────────────


def _load_bindings() -> dict[str, str]:
    raw = db.get_setting(_KEY_BINDINGS, "{}")
    try:
        data = json.loads(raw or "{}")
        if isinstance(data, dict):
            return {str(k).strip(): str(v).strip() for k, v in data.items() if str(k).strip() and str(v).strip()}
    except Exception:
        pass
    return {}


def _save_bindings(bindings: dict[str, str]) -> None:
    clean = {str(k).strip(): str(v).strip() for k, v in (bindings or {}).items() if str(k).strip() and str(v).strip()}
    db.set_setting(_KEY_BINDINGS, json.dumps(clean, ensure_ascii=False))


def get_config() -> dict:
    with _BIND_LOCK:
        bindings = _load_bindings()
    return {
        "auto_rotate": db.get_setting(_KEY_AUTO_ROTATE, "1") != "0",
        "wait_cooldown": db.get_setting(_KEY_WAIT_COOLDOWN, "1") != "0",
        "has_token": bool(db.get_setting(_KEY_TOKEN, "").strip()),
        "token": "***" if db.get_setting(_KEY_TOKEN, "").strip() else "",
        "bindings": bindings,
    }


def save_config(data: dict) -> dict:
    with _BIND_LOCK:
        if "auto_rotate" in data:
            db.set_setting(_KEY_AUTO_ROTATE, "1" if data["auto_rotate"] else "0")
        if "wait_cooldown" in data:
            db.set_setting(_KEY_WAIT_COOLDOWN, "1" if data["wait_cooldown"] else "0")
        if "token" in data:
            tk = str(data["token"] or "").strip()
            if tk != "***":
                db.set_setting(_KEY_TOKEN, tk)
        if "bindings" in data and isinstance(data["bindings"], dict):
            _save_bindings(data["bindings"])
    return get_config()


def merge_bindings(new_bindings: dict[str, str]) -> dict[str, str]:
    with _BIND_LOCK:
        cur = _load_bindings()
        for k, v in (new_bindings or {}).items():
            ks, vs = str(k or "").strip(), str(v or "").strip()
            if ks and vs:
                cur[ks] = vs
        _save_bindings(cur)
        return cur


def get_rotate_target(proxy_line: Optional[str]) -> str:
    p = (proxy_line or "").strip()
    if not p:
        return ""
    with _BIND_LOCK:
        return _load_bindings().get(p, "")

"""Bộ điều phối mời chéo / mời nhau nhận thưởng token giữa các tài khoản Muse."""
from __future__ import annotations

import json
import logging
import queue
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional
from urllib.parse import parse_qs, urlsplit

from auth_flow import fetch_account_invite_info, redeem_registered_account

from . import db, nordvpn, piavpn

logger = logging.getLogger("cross_invite")

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_CODE_URL_PARAM_KEYS = ("invite", "code", "invite_code")


def _parse_proxy_pool(proxy: str = "", proxy_pool: str = "") -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in [proxy, *(proxy_pool or "").splitlines()]:
        s = (raw or "").strip()
        if s and not s.startswith("#") and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def parse_target_codes(raw_text: str) -> list[str]:
    """Trích xuất danh sách mã mời đích từ text nhiều dòng hoặc link ?invite=..."""
    codes: list[str] = []
    seen: set[str] = set()
    for line in (raw_text or "").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        code = ""
        if "://" in s or "invite=" in s.lower():
            try:
                qs = parse_qs(urlsplit(s).query)
                for k in _CODE_URL_PARAM_KEYS:
                    vals = qs.get(k) or []
                    if vals and vals[0].strip():
                        code = vals[0].strip()
                        break
            except Exception:
                code = ""
        if not code:
            for part in re.split(r"[\s,;]+", s):
                p = part.strip()
                if p and len(p) >= 6:
                    code = p
                    break
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    return codes


def parse_session_accounts(raw_text: str, prefix: str = "ext") -> list[dict]:
    """Phân tích danh sách tài khoản dán ngoài (email----hatch_sess, hatch_sess thuần, hoặc JSON)."""
    text = (raw_text or "").strip()
    if not text:
        return []

    items: list[dict] = []
    seen_keys: set[str] = set()

    def _add(email: str, sess: str, access_token: str = "", own_code: str = ""):
        sess = (sess or "").strip()
        if sess.startswith("hatch_sess="):
            sess = sess[len("hatch_sess="):].strip()
        if not sess and not access_token:
            return
        em = (email or "").strip().lower()
        if not em:
            em = f"{prefix}_{len(items) + 1}@external.local"
        dedup = f"{em}::{sess[:24]}"
        if dedup in seen_keys:
            return
        seen_keys.add(dedup)
        items.append({
            "email": em,
            "session_token": sess,
            "access_token": (access_token or "").strip(),
            "own_code": (own_code or "").strip(),
            "status": "activated" if sess else "registered_unactivated",
            "external": True,
        })

    if text.startswith("["):
        try:
            arr = json.loads(text)
            if isinstance(arr, list):
                for obj in arr:
                    if isinstance(obj, dict):
                        _add(
                            str(obj.get("email") or ""),
                            str(obj.get("session_token") or obj.get("hatch_sess") or ""),
                            str(obj.get("access_token") or ""),
                            str(obj.get("own_code") or ""),
                        )
                return items
        except Exception:
            pass

    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("{") and s.endswith("}"):
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    _add(
                        str(obj.get("email") or ""),
                        str(obj.get("session_token") or obj.get("hatch_sess") or ""),
                        str(obj.get("access_token") or ""),
                        str(obj.get("own_code") or ""),
                    )
                    continue
            except Exception:
                pass

        # Hỗ trợ định dạng email----hatch_sess, email|...|hatch_sess, hoặc chỉ hatch_sess
        parts = [p.strip() for p in re.split(r"----|\||\t", s) if p.strip()]
        email = ""
        sess = ""
        for p in parts:
            if p.startswith("hatch_sess="):
                sess = p[len("hatch_sess="):].strip()
            elif not email and _EMAIL_RE.match(p):
                email = p.lower()
        if not sess:
            candidates = [p for p in parts if p.lower() != email and "@" not in p]
            if candidates:
                sess = max(candidates, key=len)
            elif len(parts) == 1 and "@" not in parts[0]:
                sess = parts[0]
        if sess:
            _add(email, sess)

    return items


def build_participant_list(emails: Optional[list[str]] = None, raw_text: str = "") -> list[dict]:
    """Gộp tài khoản lấy từ DB (registered) và tài khoản dán trực tiếp từ bên ngoài."""
    accounts: list[dict] = []
    seen_emails: set[str] = set()

    for email in (emails or []):
        em = (email or "").strip().lower()
        if not em or em in seen_emails:
            continue
        cred = db.get_registered(em)
        if cred:
            cred["external"] = False
            accounts.append(cred)
            seen_emails.add(em)

    for ext in parse_session_accounts(raw_text):
        if ext["email"] in seen_emails:
            continue
        accounts.append(ext)
        seen_emails.add(ext["email"])

    return accounts


def _pick_proxy(proxies: list[str], index: int) -> Optional[str]:
    if not proxies:
        return None
    return proxies[index % len(proxies)]


def inspect_accounts_invite(
    *,
    emails: Optional[list[str]] = None,
    raw_text: str = "",
    proxy: str = "",
    proxy_pool: str = "",
    impersonate: str = "chrome142",
    lang: str = "ja",
    create_if_missing: bool = False,
    save_external: bool = False,
    auto_pool_own_code: bool = False,
) -> dict:
    """Kiểm tra trạng thái mã mời, lượt đã mời và reward token của nhiều tài khoản."""
    accounts = build_participant_list(emails, raw_text)
    if not accounts:
        raise ValueError("Chưa chọn hoặc dán tài khoản nào có session_token / hatch_sess")

    proxies = _parse_proxy_pool(proxy, proxy_pool)
    results: list[dict] = []
    checked_at = time.time()
    pooled_new = 0

    for idx, acc in enumerate(accounts):
        px = _pick_proxy(proxies, idx)
        email = acc["email"]
        try:
            res = fetch_account_invite_info(
                acc,
                proxy=px,
                impersonate=impersonate,
                lang=lang,
                create_if_missing=create_if_missing,
            )
        except Exception as exc:
            results.append({
                "email": email,
                "external": bool(acc.get("external")),
                "ok": False,
                "status": "error",
                "reason": str(exc)[:140],
                "own_code": acc.get("own_code") or "",
                "invite_info": {},
            })
            continue

        own = res.get("own_code") or acc.get("own_code") or ""
        meta = res.get("invite_info") or {}
        ok = bool(res.get("ok"))

        if ok and not acc.get("external"):
            db.update_live_check(
                email,
                {"status": "live", "label": "TK sống (200)", "checked_at": checked_at},
                own_code=own,
                invite_info=meta,
            )
        elif ok and acc.get("external") and save_external:
            db.save_registered({
                "email": email,
                "session_token": res.get("session_token") or acc.get("session_token") or "",
                "own_code": own,
                "status": "redeemed" if meta.get("has_redeemed_invite_code") else "activated",
                "invite_info": meta,
                "live_check": {"status": "live", "label": "TK sống (200)", "checked_at": checked_at},
            })

        if ok and own and auto_pool_own_code:
            imp = db.import_invite_codes([own], max_uses=int(meta.get("max_uses") or 30), source=f"inspect:{email}")
            pooled_new += int(imp.get("inserted") or 0)

        results.append({
            "email": email,
            "external": bool(acc.get("external")),
            "ok": ok,
            "status": res.get("status") or ("live" if ok else "error"),
            "reason": res.get("reason") or "",
            "own_code": own,
            "invite_info": meta,
        })

    return {"ok": True, "items": results, "pooled_new": pooled_new}


class _NordBarrier:
    """Thread-safe coordinator pausing workers while NordVPN switches exit nodes."""

    def __init__(
        self,
        rotator: Optional[nordvpn.NordVPNRotator],
        *,
        max_per_ip: int = 40,
        stop_event: Optional[threading.Event] = None,
        log_fn=None,
    ):
        self.rotator = rotator
        self.max_per_ip = max(1, int(max_per_ip or 40))
        self.stop_event = stop_event or threading.Event()
        self.log_fn = log_fn or (lambda msg, lvl="info": None)
        self._lock = threading.RLock()
        self._ready = threading.Event()
        self._ready.set()
        self._drained = threading.Event()
        self._drained.set()
        self._in_flight = 0
        self._uses = 0
        self._epoch = 1
        self._rotate_needed = False
        self._rotating = False
        self._rotate_reason = ""

    def enter(self) -> tuple[bool, int]:
        if self.rotator is None:
            return True, 0
        while not self.stop_event.is_set():
            do_rotate = False
            with self._lock:
                if self._rotate_needed and not self._rotating:
                    self._rotating = True
                    self._ready.clear()
                    do_rotate = True
                elif self._ready.is_set() and not self._rotate_needed:
                    self._in_flight += 1
                    self._drained.clear()
                    return True, self._epoch
            if do_rotate:
                self._execute_rotation()
            else:
                self._ready.wait(timeout=0.3)
        return False, 0

    def leave(self) -> None:
        if self.rotator is None:
            return
        with self._lock:
            if self._in_flight > 0:
                self._in_flight -= 1
            if self._in_flight == 0:
                self._drained.set()

    def record_ok(self, epoch: int) -> None:
        if self.rotator is None:
            return
        with self._lock:
            if epoch == self._epoch:
                self._uses += 1
                if self._uses >= self.max_per_ip and not self._rotate_needed:
                    self._rotate_needed = True
                    self._rotate_reason = f"Đạt {self._uses}/{self.max_per_ip} lượt"
                    self._ready.clear()

    def record_block(self, epoch: int, reason: str) -> None:
        if self.rotator is None:
            return
        with self._lock:
            if epoch == self._epoch and not self._rotate_needed:
                self._rotate_needed = True
                self._rotate_reason = reason or "Gặp giới hạn IP"
                self._ready.clear()

    def _execute_rotation(self) -> None:
        try:
            with self._lock:
                reason = self._rotate_reason
            self.log_fn(f"🔄 {reason} — chờ các luồng xong để xoay node NordVPN...", "warn")
            deadline = time.time() + 60.0
            while not self.stop_event.is_set() and time.time() < deadline:
                if self._drained.wait(timeout=0.4):
                    break
            if self.stop_event.is_set() or self.rotator is None:
                return
            st = self.rotator.rotate_next(stop_event=self.stop_event)
            with self._lock:
                self._uses = 0
                self._epoch += 1
            self.log_fn(f"🔄 Đã xoay NordVPN -> {st.node} ({st.ip} · {st.cc})", "success")
        except InterruptedError:
            pass
        except Exception as exc:
            self.log_fn(f"⚠ Xoay NordVPN thất bại (tiếp tục chạy): {exc}", "warn")
        finally:
            with self._lock:
                self._rotate_needed = False
                self._rotating = False
                self._ready.set()


class CrossInviteController:
    """Bộ chạy nền cho luồng mời nhau nhận token (SSE stream + dừng an toàn)."""

    def __init__(self):
        self._lock = threading.RLock()
        self._state = "stopped"  # stopped | running
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._subscribers: list[queue.Queue] = []

        self._mode = "ring"
        self._total = 0
        self._done = 0
        self._redeemed = 0
        self._skipped = 0
        self._failed = 0
        self._harvested_codes: list[str] = []
        self._results: list[dict] = []
        self._logs: list[dict] = []
        self._last_message = ""
        self._started_at = 0.0
        self._nord_rotator: Optional[nordvpn.NordVPNRotator] = None
        self._nord_barrier: Optional[_NordBarrier] = None
        self._nord_max_per_ip: int = 40
        self._nord_uses: int = 0

    def _emit(self, kind: str, data: dict) -> None:
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait({"kind": kind, "data": data})
            except Exception:
                pass

    def _log(self, msg: str, level: str = "info") -> None:
        ts = time.strftime("%H:%M:%S")
        entry = {"ts": ts, "level": level, "message": msg}
        with self._lock:
            self._logs.append(entry)
            if len(self._logs) > 400:
                self._logs = self._logs[-400:]
            self._last_message = msg
        self._emit("log", entry)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "state": self._state,
                "mode": self._mode,
                "total": self._total,
                "done": self._done,
                "redeemed": self._redeemed,
                "skipped": self._skipped,
                "failed": self._failed,
                "harvested_codes": list(self._harvested_codes),
                "results": list(self._results),
                "logs": list(self._logs[-150:]),
                "last_message": self._last_message,
                "started_at": self._started_at,
            }

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=300)
        with self._lock:
            self._subscribers.append(q)
        q.put_nowait({"kind": "state", "data": self.snapshot()})
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def stop(self) -> dict:
        with self._lock:
            if self._state != "running":
                return {"ok": False, "error": "Phiên mời nhau hiện không chạy"}
            self._stop_event.set()
            if self._nord_barrier is not None:
                self._nord_barrier._ready.set()
                self._nord_barrier._drained.set()
        self._log("Đang dừng phiên mời nhau sau bước hiện tại...", "warn")
        return {"ok": True}

    def start(self, options: dict) -> dict:
        mode = str(options.get("mode") or "ring").strip().lower()
        if mode not in ("ring", "target", "pool"):
            return {"ok": False, "error": f"Chế độ mời không hợp lệ: {mode}"}

        if options.get("include_all_unredeemed"):
            db_accs = db.list_unredeemed_tier10()
            ext_accs = parse_session_accounts(options.get("raw_text") or "")
            seen_em = {a["email"] for a in db_accs}
            accounts = db_accs + [e for e in ext_accs if e["email"] not in seen_em]
        else:
            accounts = build_participant_list(
                options.get("emails") or [],
                options.get("raw_text") or "",
            )
        if not accounts:
            return {"ok": False, "error": "Chưa chọn hoặc không có tài khoản 10/10 nào sẵn sàng"}
        if mode == "ring" and len(accounts) < 2 and not (options.get("seed_code") or "").strip():
            return {"ok": False, "error": "Chế độ Buff vòng cần ít nhất 2 tài khoản (khuyên dùng từ 3 trở lên)"}

        target_codes = parse_target_codes(options.get("target_codes_text") or "")
        target_accounts = build_participant_list(
            options.get("target_emails") or [],
            options.get("target_raw_text") or "",
        )
        if mode == "target" and not target_codes and not target_accounts:
            return {"ok": False, "error": "Chế độ Dồn mời cần nhập ít nhất 1 mã mời đích hoặc chọn nick chính"}

        with self._lock:
            if self._state == "running":
                return {"ok": False, "error": "Đang có phiên mời nhau chạy, hãy đợi xong hoặc bấm Dừng"}
            self._state = "running"
            self._stop_event.clear()
            self._mode = mode
            self._total = len(accounts)
            self._done = 0
            self._redeemed = 0
            self._skipped = 0
            self._failed = 0
            self._harvested_codes = []
            self._results = []
            self._logs = []
            self._started_at = time.time()
            self._last_message = f"Khởi chạy mời nhau ({mode}) cho {len(accounts)} tài khoản"

            cfg = dict(options)
            cfg["_accounts"] = accounts
            cfg["_target_codes"] = target_codes
            cfg["_target_accounts"] = target_accounts
            self._thread = threading.Thread(target=self._run, args=(cfg,), daemon=True, name="cross-invite")
            self._thread.start()

        self._emit("state", self.snapshot())
        return {"ok": True, **self.snapshot()}

    def _record_result(self, item: dict, outcome: str) -> None:
        with self._lock:
            self._results.append(item)
            self._done += 1
            if outcome == "redeemed":
                self._redeemed += 1
            elif outcome == "skipped":
                self._skipped += 1
            else:
                self._failed += 1
            own = (item.get("own_code") or "").strip()
            if own and own not in self._harvested_codes:
                self._harvested_codes.append(own)
        self._emit("state", self.snapshot())

    def _persist_account(
        self,
        acc: dict,
        *,
        used_code: str,
        res: dict,
        save_external: bool,
        auto_pool_own_code: bool,
    ) -> None:
        email = acc["email"]
        own = (res.get("own_code") or acc.get("own_code") or "").strip()
        meta = res.get("invite_info") or {}
        sess = res.get("session_token") or acc.get("session_token") or ""
        vm_id = res.get("vm_id") or ""

        if not acc.get("external"):
            db.update_redemption(
                email,
                status="redeemed",
                used_code=used_code,
                own_code=own,
                session_token=sess,
                vm_id=vm_id,
                invite_info=meta,
            )
            db.mark_done(email)
        elif save_external:
            db.save_registered({
                "email": email,
                "session_token": sess,
                "device_id": vm_id,
                "status": "redeemed",
                "used_invite_code": used_code,
                "own_code": own,
                "invite_info": meta,
            })

        if own and auto_pool_own_code:
            db.import_invite_codes([own], max_uses=int((meta or {}).get("max_uses") or 30), source=f"cross:{email}")

    def _sleep_delay(self, delay_s: float) -> bool:
        if delay_s <= 0:
            return not self._stop_event.is_set()
        deadline = time.time() + delay_s
        while time.time() < deadline:
            if self._stop_event.is_set():
                return False
            time.sleep(min(0.25, max(0.05, deadline - time.time())))
        return not self._stop_event.is_set()

    def _prepare_invite_state(self, acc: dict, px: Optional[str], impersonate: str, lang: str, create_code: bool = True) -> dict:
        try:
            return fetch_account_invite_info(
                acc, proxy=px, impersonate=impersonate, lang=lang, create_if_missing=create_code
            )
        except Exception as exc:
            return {"ok": False, "status": "error", "reason": str(exc)[:140]}

    def _maybe_rotate_nordvpn(self, *, force: bool = False, reason: str = "") -> None:
        if self._nord_rotator is None or self._stop_event.is_set():
            return
        if not force and self._nord_uses < self._nord_max_per_ip:
            return
        msg = f"🔄 {reason or f'Đạt {self._nord_uses}/{self._nord_max_per_ip} lượt'} — đang xoay node NordVPN..."
        self._log(msg, "warn")
        try:
            st = self._nord_rotator.rotate_next(stop_event=self._stop_event)
            self._nord_uses = 0
            self._log(f"🔄 Đã xoay NordVPN -> {st.node} ({st.ip} · {st.cc})", "success")
        except InterruptedError:
            pass
        except Exception as exc:
            self._log(f"⚠ Xoay NordVPN thất bại (tiếp tục chạy): {exc}", "warn")

    def _run(self, cfg: dict) -> None:
        accounts: list[dict] = cfg["_accounts"]
        proxies = _parse_proxy_pool(cfg.get("proxy") or "", cfg.get("proxy_pool") or "")
        impersonate = str(cfg.get("impersonate") or "chrome142").strip()
        lang = str(cfg.get("lang") or "en-US").strip()
        delay_s = max(0.0, min(60.0, float(cfg.get("delay_seconds") or 1.5)))
        concurrency = max(1, min(20, int(cfg.get("concurrency") or 8)))
        auto_pool = bool(cfg.get("auto_pool_own_code", True))
        save_external = bool(cfg.get("save_external", True))
        seed_code = str(cfg.get("seed_code") or "").strip()

        self._nord_rotator = None
        self._nord_barrier = None
        self._nord_uses = 0
        self._nord_max_per_ip = max(1, int(cfg.get("max_per_ip") or 40))
        self._vpn_provider = str(cfg.get("vpn_provider") or "nordvpn").strip().lower()
        if cfg.get("nordvpn_rotate") and not proxies:
            if self._vpn_provider == "pia":
                regions = piavpn.parse_regions(cfg.get("pia_regions"))
                rot = piavpn.PIARotator(regions)
                pia_ok, pia_reg = piavpn.is_pia_connected(rot.regions)
                info = nordvpn.get_exit_info(fast=True) if pia_ok else {}
                if pia_ok and info.get("ip"):
                    rot.state = nordvpn.NordRotationState(
                        node=f"PIA: {pia_reg}", ip=info["ip"], cc=(info.get("cc") or "TW").upper(), city=info.get("city") or ""
                    )
                else:
                    self._log(f"🔄 Đang kết nối PIA ({','.join(rot.regions)})...")
                    rot.rotate_next(stop_event=self._stop_event)
            else:
                countries = nordvpn.parse_countries(cfg.get("nordvpn_countries"))
                rot = nordvpn.NordVPNRotator(countries, live_fetch=True)
                info = nordvpn.get_exit_info(fast=True)
                cc = (info.get("cc") or "").upper()
                if info.get("ip") and cc in rot.countries:
                    rot.state = nordvpn.NordRotationState(
                        node=f"Hiện tại ({cc})", ip=info["ip"], cc=cc, city=info.get("city") or ""
                    )
                else:
                    self._log(f"🔄 IP hiện tại chưa thuộc {','.join(rot.countries)}, đang chuyển NordVPN...")
                    rot.rotate_next(stop_event=self._stop_event)
            self._nord_rotator = rot
            self._nord_barrier = _NordBarrier(
                rot,
                max_per_ip=self._nord_max_per_ip,
                stop_event=self._stop_event,
                log_fn=self._log,
            )
            self._log(f"{'PIA' if self._vpn_provider == 'pia' else 'NordVPN'} sẵn sàng: {rot.state.node} ({rot.state.ip} · {rot.state.cc})")

        try:
            mode = self._mode
            self._log(
                f"Bắt đầu chế độ [{mode}] cho {len(accounts)} tài khoản "
                f"(luồng={concurrency}, proxy={len(proxies) or 'trực tiếp'}, tls={impersonate})..."
            )

            if mode == "target":
                self._run_target_mode(
                    accounts,
                    cfg["_target_codes"],
                    cfg["_target_accounts"],
                    proxies, impersonate, lang, delay_s, auto_pool, save_external,
                )
            elif mode == "pool":
                self._run_pool_mode(
                    accounts, proxies, impersonate, lang, delay_s, auto_pool, save_external,
                )
            else:
                self._run_ring_mode(
                    accounts, seed_code, proxies, impersonate, lang, delay_s, auto_pool, save_external,
                    concurrency=concurrency,
                )
        except Exception as exc:
            logger.exception("[cross_invite] Lỗi không mong đợi")
            self._log(f"Lỗi hệ thống: {exc}", "error")
        finally:
            if self._vpn_provider == "pia" and self._nord_rotator is not None:
                try:
                    piavpn.disconnect_pia(max_wait=10.0)
                except Exception:
                    pass
            with self._lock:
                self._state = "stopped"
            self._log(
                f"Hoàn tất: thành công {self._redeemed}/{self._total}, "
                f"bỏ qua {self._skipped}, thất bại {self._failed}, thu {len(self._harvested_codes)} mã mới.",
                "success" if self._redeemed > 0 and self._failed == 0 else "info",
            )
            self._emit("state", self.snapshot())

    def _run_target_mode(
        self,
        accounts: list[dict],
        target_codes: list[str],
        target_accounts: list[dict],
        proxies: list[str],
        impersonate: str,
        lang: str,
        delay_s: float,
        auto_pool: bool,
        save_external: bool,
    ) -> None:
        resolved_codes = list(target_codes)
        code_owners: dict[str, str] = {}

        # Nếu người dùng chọn nick chính, tự trích xuất own_code của từng nick chính
        for idx, t_acc in enumerate(target_accounts):
            if self._stop_event.is_set():
                return
            t_email = t_acc["email"]
            t_code = (t_acc.get("own_code") or "").strip()
            if not t_code:
                self._log(f"[Nick chính] Đang lấy mã mời riêng của {t_email}...")
                info = self._prepare_invite_state(t_acc, _pick_proxy(proxies, idx), impersonate, lang, True)
                if info.get("ok") and info.get("own_code"):
                    t_code = info["own_code"]
                    if not t_acc.get("external"):
                        db.update_live_check(
                            t_email,
                            {"status": "live", "label": "TK sống (200)", "checked_at": time.time()},
                            own_code=t_code,
                            invite_info=info.get("invite_info"),
                        )
                    self._log(f"[Nick chính] {t_email} -> mã mời: {t_code}", "success")
                else:
                    self._log(f"[Nick chính] Không lấy được mã mời của {t_email}: {info.get('reason')}", "warn")
            if t_code and t_code not in resolved_codes:
                resolved_codes.append(t_code)
                code_owners[t_code] = t_email

        if not resolved_codes:
            self._log("Không có mã mời đích hợp lệ để buff token!", "error")
            return

        target_email_set = {t["email"] for t in target_accounts}
        exhausted_codes: set[str] = set()
        target_idx = 0

        for idx, acc in enumerate(accounts):
            if self._stop_event.is_set():
                return
            email = acc["email"]
            px = _pick_proxy(proxies, idx)

            # Bỏ qua nếu chính tài khoản này nằm trong danh sách nick chính đang nhận lượt
            acc_own = (acc.get("own_code") or "").strip()
            if email in target_email_set:
                self._log(f"[Bỏ qua] {email}: nằm trong danh sách nick chính đang nhận lượt", "warn")
                self._record_result({"email": email, "status": "skipped", "reason": "is_target_owner", "used_code": "", "own_code": acc_own}, "skipped")
                continue

            chosen_code = ""
            attempts = 0
            while attempts < len(resolved_codes):
                cand = resolved_codes[target_idx % len(resolved_codes)]
                target_idx += 1
                attempts += 1
                if cand in exhausted_codes or (acc_own and cand == acc_own):
                    continue
                chosen_code = cand
                break

            if not chosen_code:
                self._log(f"[Bỏ qua] {email}: không còn mã đích khả dụng (hoặc trùng mã chính mình)", "warn")
                self._record_result({"email": email, "status": "skipped", "reason": "no_target_code", "used_code": "", "own_code": acc_own}, "skipped")
                continue

            self._log(f"[{idx + 1}/{len(accounts)}] {email} -> nhập mã đích {chosen_code}...")
            try:
                res = redeem_registered_account(acc, chosen_code, proxy=px, impersonate=impersonate, lang=lang)
            except Exception as exc:
                self._log(f"  ✖ {email} lỗi mạng: {exc}", "error")
                self._record_result({"email": email, "status": "failed", "reason": str(exc)[:120], "used_code": chosen_code, "own_code": acc_own}, "failed")
                continue

            if res.get("ok"):
                reason = res.get("reason") or "redeemed"
                self._persist_account(acc, used_code=chosen_code, res=res, save_external=save_external, auto_pool_own_code=auto_pool)
                if reason == "already_redeemed":
                    self._log(f"  ↷ {email}: tài khoản này đã từng nhập mã trước đó (own_code={res.get('own_code') or '—'})", "warn")
                    self._record_result({"email": email, "status": "skipped", "reason": "already_redeemed", "used_code": chosen_code, "own_code": res.get("own_code") or acc_own, "invite_info": res.get("invite_info") or {}}, "skipped")
                else:
                    owner = code_owners.get(chosen_code, chosen_code)
                    self._log(f"  ✔ {email} đã mời thành công cho [{owner}]! (mã riêng={res.get('own_code') or '—'})", "success")
                    self._record_result({"email": email, "status": "redeemed", "reason": "redeemed", "used_code": chosen_code, "own_code": res.get("own_code") or acc_own, "invite_info": res.get("invite_info") or {}}, "redeemed")
                    self._nord_uses += 1
                    self._maybe_rotate_nordvpn()
            else:
                reason = res.get("reason") or "unknown"
                if reason in ("used_up", "invalid"):
                    exhausted_codes.add(chosen_code)
                self._log(f"  ✖ {email} thất bại ({chosen_code}): {reason}", "error")
                self._record_result({"email": email, "status": "failed", "reason": reason, "used_code": chosen_code, "own_code": acc_own}, "failed")
                if reason in ("http-403", "http-429"):
                    self._maybe_rotate_nordvpn(force=True, reason=f"Gặp {reason}")

            if idx + 1 < len(accounts) and not self._sleep_delay(delay_s):
                return

    def _run_pool_mode(
        self,
        accounts: list[dict],
        proxies: list[str],
        impersonate: str,
        lang: str,
        delay_s: float,
        auto_pool: bool,
        save_external: bool,
    ) -> None:
        for idx, acc in enumerate(accounts):
            if self._stop_event.is_set():
                return
            email = acc["email"]
            px = _pick_proxy(proxies, idx)

            redeemed_done = False
            for attempt in range(1, 6):
                code = db.claim_invite_code()
                if not code:
                    self._log("Kho mã mời đã hết lượt khả dụng!", "warn")
                    self._record_result({"email": email, "status": "skipped", "reason": "pool_empty", "used_code": "", "own_code": acc.get("own_code") or ""}, "skipped")
                    redeemed_done = True
                    break
                self._log(f"[{idx + 1}/{len(accounts)}] {email} -> dùng mã kho {code} (lần {attempt})...")
                try:
                    res = redeem_registered_account(acc, code, proxy=px, impersonate=impersonate, lang=lang)
                except Exception as exc:
                    db.finish_invite_code(code, False, "network_error")
                    self._log(f"  ✖ {email} lỗi mạng: {exc}", "error")
                    self._record_result({"email": email, "status": "failed", "reason": str(exc)[:120], "used_code": code, "own_code": acc.get("own_code") or ""}, "failed")
                    redeemed_done = True
                    break

                reason = res.get("reason") or ""
                db.finish_invite_code(code, bool(res.get("ok")) and reason == "redeemed", reason)
                if res.get("ok"):
                    self._persist_account(acc, used_code=code, res=res, save_external=save_external, auto_pool_own_code=auto_pool)
                    outcome = "skipped" if reason == "already_redeemed" else "redeemed"
                    self._log(
                        f"  {'↷' if outcome == 'skipped' else '✔'} {email} -> {reason} (mã riêng={res.get('own_code') or '—'})",
                        "warn" if outcome == "skipped" else "success",
                    )
                    self._record_result({"email": email, "status": outcome, "reason": reason, "used_code": code, "own_code": res.get("own_code") or "", "invite_info": res.get("invite_info") or {}}, outcome)
                    redeemed_done = True
                    break
                if reason in ("used_up", "invalid"):
                    self._log(f"  Mã {code} báo {reason}, tự đổi mã khác trong kho...", "warn")
                    continue
                self._log(f"  ✖ {email} thất bại: {reason}", "error")
                self._record_result({"email": email, "status": "failed", "reason": reason, "used_code": code, "own_code": acc.get("own_code") or ""}, "failed")
                redeemed_done = True
                break

            if not redeemed_done:
                self._record_result({"email": email, "status": "failed", "reason": "pool_retries_exhausted", "used_code": "", "own_code": acc.get("own_code") or ""}, "failed")
            if idx + 1 < len(accounts) and not self._sleep_delay(delay_s):
                return

    def _run_ring_mode(
        self,
        accounts: list[dict],
        seed_code: str,
        proxies: list[str],
        impersonate: str,
        lang: str,
        delay_s: float,
        auto_pool: bool,
        save_external: bool,
        *,
        concurrency: int = 8,
    ) -> None:
        workers = 1 if (len(accounts) <= 3 and concurrency > 1 and delay_s == 0) else min(concurrency, max(1, len(accounts)))
        barrier = self._nord_barrier
        verbose_prep = len(accounts) <= 20
        self._log(
            f"Bước 1/2: Kiểm tra sống & lấy mã mời riêng cho {len(accounts)} tài khoản (song song {workers} luồng)..."
        )

        prep_slots: list[Optional[dict]] = [None] * len(accounts)
        prep_done = {"n": 0, "ok": 0}
        prep_lock = threading.Lock()

        def _prep_one(idx: int, acc: dict) -> None:
            email = acc["email"]
            px = _pick_proxy(proxies, idx)
            last_info = {"ok": False, "reason": "stopped"}
            for attempt in range(3):
                if self._stop_event.is_set():
                    return
                entered, epoch = barrier.enter() if barrier else (True, 0)
                if not entered:
                    return
                try:
                    info = self._prepare_invite_state(acc, px, impersonate, lang, True)
                finally:
                    if barrier:
                        barrier.leave()
                last_info = info
                if info.get("ok"):
                    if barrier:
                        barrier.record_ok(epoch)
                    break
                reason = str(info.get("reason") or "")
                if attempt < 2 and (reason in ("http-403", "http-429") or "timed out" in reason.lower() or "connection" in reason.lower()):
                    if barrier:
                        barrier.record_block(epoch, f"Bước 1 gặp {reason}")
                    time.sleep(0.4)
                    continue
                break

            if not last_info.get("ok"):
                self._log(f"  ✖ {email}: không lấy được mã mời ({last_info.get('reason')})", "error")
                self._record_result({"email": email, "status": "failed", "reason": last_info.get("reason") or "invalid_session", "used_code": "", "own_code": acc.get("own_code") or ""}, "failed")
                return

            own = (last_info.get("own_code") or acc.get("own_code") or "").strip()
            meta = last_info.get("invite_info") or {}
            entry = {
                **acc,
                "session_token": last_info.get("session_token") or acc.get("session_token") or "",
                "own_code": own,
                "invite_info": meta,
            }
            if not acc.get("external"):
                db.update_live_check(
                    email,
                    {"status": "live", "label": "TK sống (200)", "checked_at": time.time()},
                    own_code=own,
                    invite_info=meta,
                )
            if own and auto_pool:
                db.import_invite_codes([own], max_uses=int(meta.get("max_uses") or 30), source=f"cross:{email}")
            prep_slots[idx] = entry
            with prep_lock:
                prep_done["n"] += 1
                prep_done["ok"] += 1
                if verbose_prep:
                    self._log(
                        f"  • {email}: mã={own or '(chưa có)'}, đã mời={meta.get('use_count')}/{meta.get('max_uses')}, "
                        f"đã nhập mã={'Rồi' if meta.get('has_redeemed_invite_code') else 'Chưa'}"
                    )
                elif prep_done["n"] % 25 == 0 or prep_done["n"] == len(accounts):
                    self._log(f"  … Đã chuẩn bị xong {prep_done['ok']}/{len(accounts)} nick sống có mã mời riêng")

        with ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(lambda p: _prep_one(p[0], p[1]), enumerate(accounts)))

        if self._stop_event.is_set():
            return

        prepared = [e for e in prep_slots if e is not None]
        if not prepared:
            self._log("Không có tài khoản sống nào để buff vòng!", "error")
            return

        # Giữ nhóm chưa nhập mã thành vòng kín cân bằng A -> B -> C -> ... -> A (mỗi nick 1 mời + 1 nhận = 2B)
        prepared.sort(key=lambda x: (0 if x["own_code"] else 1))
        if not prepared[0]["own_code"] and seed_code:
            first = prepared[0]
            self._log(f"Chưa nick nào có sẵn mã mời -> dùng mã mồi {seed_code} kích cho {first['email']} trước...")
            res0 = redeem_registered_account(first, seed_code, proxy=_pick_proxy(proxies, 0), impersonate=impersonate, lang=lang)
            if res0.get("ok"):
                first["own_code"] = (res0.get("own_code") or "").strip()
                first["invite_info"] = res0.get("invite_info") or first["invite_info"]
                first["invite_info"]["has_redeemed_invite_code"] = True
                self._persist_account(first, used_code=seed_code, res=res0, save_external=save_external, auto_pool_own_code=auto_pool)
                self._record_result({"email": first["email"], "status": "redeemed", "reason": "seed_redeemed", "used_code": seed_code, "own_code": first["own_code"], "invite_info": first["invite_info"]}, "redeemed")
            else:
                self._log(f"Mã mồi {seed_code} thất bại: {res0.get('reason')}", "warn")

        already_recorded = {r["email"] for r in self._results}
        receivers: list[dict] = []
        fallback_inviters: list[dict] = []
        for item in prepared:
            if item["email"] in already_recorded:
                if item.get("own_code"):
                    fallback_inviters.append(item)
                continue
            meta = item.get("invite_info") or {}
            if meta.get("has_redeemed_invite_code"):
                self._log(f"  ↷ Bỏ qua {item['email']}: đã từng nhập mã mời trước đó (mã riêng={item['own_code'] or '—'})", "warn")
                self._record_result({"email": item["email"], "status": "skipped", "reason": "already_redeemed", "used_code": "", "own_code": item["own_code"], "invite_info": meta}, "skipped")
                if item.get("own_code"):
                    fallback_inviters.append(item)
            else:
                receivers.append(item)

        if not receivers:
            self._log("Tất cả tài khoản sống đều đã nhập mã từ trước!", "info")
            return

        # Ghép cặp vòng tròn cân bằng 1-1: receiver[i] nhận mã của inviter = receivers[(i - 1) % M]
        pairs: list[tuple[int, dict, Optional[dict]]] = []
        m = len(receivers)
        for i, receiver in enumerate(receivers):
            inviter = None
            for step in range(1, m):
                cand = receivers[(i - step) % m]
                c_code = (cand.get("own_code") or "").strip()
                if c_code and c_code != receiver["own_code"]:
                    inviter = cand
                    break
            if inviter is None:
                for cand in fallback_inviters:
                    c_code = (cand.get("own_code") or "").strip()
                    c_rem = (cand.get("invite_info") or {}).get("uses_remaining")
                    if c_code and c_code != receiver["own_code"] and (c_rem is None or c_rem > 0):
                        inviter = cand
                        break
            pairs.append((i, receiver, inviter))

        step2_workers = 1 if (m <= 3 and delay_s > 0) else min(concurrency, m)
        self._log(
            f"Bước 2/2: Chạy buff vòng cân bằng cho {m} nick ({step2_workers} luồng song song → mỗi nick +1 mời & +1 nhận = 2B)..."
        )

        def _redeem_one(pair: tuple[int, dict, Optional[dict]]) -> None:
            i, receiver, inviter = pair
            email = receiver["email"]
            if self._stop_event.is_set():
                return
            if inviter is None:
                self._log(f"  ✖ {email}: không tìm thấy tài khoản khác có mã mời khả dụng", "error")
                self._record_result({"email": email, "status": "failed", "reason": "no_inviter_code", "used_code": "", "own_code": receiver["own_code"]}, "failed")
                return

            code = inviter["own_code"]
            px = _pick_proxy(proxies, i)
            res: Optional[dict] = None
            last_exc: Optional[Exception] = None
            for attempt in range(3):
                if self._stop_event.is_set():
                    return
                entered, epoch = barrier.enter() if barrier else (True, 0)
                if not entered:
                    return
                try:
                    res = redeem_registered_account(receiver, code, proxy=px, impersonate=impersonate, lang=lang)
                    last_exc = None
                except Exception as exc:
                    last_exc = exc
                    res = None
                finally:
                    if barrier:
                        barrier.leave()

                if res is not None and res.get("ok"):
                    if barrier:
                        barrier.record_ok(epoch)
                    break
                reason_try = (res or {}).get("reason") or (str(last_exc) if last_exc else "unknown")
                if attempt < 2 and (
                    last_exc is not None
                    or reason_try in ("http-403", "http-429")
                    or "timed out" in str(reason_try).lower()
                ):
                    if barrier:
                        barrier.record_block(epoch, f"Redeem gặp {str(reason_try)[:60]}")
                    time.sleep(0.4)
                    continue
                break

            if last_exc is not None or res is None:
                self._log(f"  ✖ {email} lỗi mạng: {last_exc}", "error")
                self._record_result({"email": email, "status": "failed", "reason": str(last_exc or "error")[:120], "used_code": code, "own_code": receiver["own_code"]}, "failed")
                return

            if res.get("ok"):
                reason = res.get("reason") or "redeemed"
                receiver["own_code"] = (res.get("own_code") or receiver["own_code"] or "").strip()
                if res.get("invite_info"):
                    receiver["invite_info"] = res["invite_info"]
                self._persist_account(receiver, used_code=code, res=res, save_external=save_external, auto_pool_own_code=auto_pool)
                if reason == "already_redeemed":
                    self._log(f"  ↷ {email}: đã từng nhập mã (own_code={receiver['own_code'] or '—'})", "warn")
                    self._record_result({"email": email, "status": "skipped", "reason": "already_redeemed", "used_code": code, "own_code": receiver["own_code"], "invite_info": receiver["invite_info"]}, "skipped")
                else:
                    if not inviter.get("external"):
                        db.increment_inviter_use(inviter["email"])
                    if m <= 30 or (i + 1) % 10 == 0 or (i + 1) == m:
                        self._log(
                            f"  ✔ [{i + 1}/{m}] {email} ← {inviter['email']} ({code}) thành công! (mã riêng={receiver['own_code'] or '—'})",
                            "success",
                        )
                    self._record_result({"email": email, "status": "redeemed", "reason": "redeemed", "used_code": code, "inviter": inviter["email"], "own_code": receiver["own_code"], "invite_info": receiver["invite_info"]}, "redeemed")
            else:
                reason = res.get("reason") or "unknown"
                extra_hint = " (Muse chặn buff 2 chiều trực tiếp A↔B, hãy chọn >= 3 nick theo vòng A→B→C→A)" if (m == 2 and reason == "invalid") else ""
                self._log(f"  ✖ {email} nhập mã {code} thất bại: {reason}{extra_hint}", "error")
                self._record_result({"email": email, "status": "failed", "reason": reason, "used_code": code, "own_code": receiver["own_code"]}, "failed")

            if step2_workers == 1 and i + 1 < m and delay_s > 0:
                self._sleep_delay(delay_s)

        with ThreadPoolExecutor(max_workers=step2_workers) as ex:
            list(ex.map(_redeem_one, pairs))


CONTROLLER = CrossInviteController()

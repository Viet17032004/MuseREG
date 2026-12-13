"""SQLite 数据存储层（邮箱号池 + 邀请码池 + Muse 注册结果 + 运行记录 + 全局配置）。"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Optional

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

DB_PATH = Path(__file__).resolve().parent / "webui.db"

_lock = threading.Lock()
# 内存中记录每个邀请码当前并发占用数，支持 1 个码 (max_uses=30) 被多个并发 worker 同时安全领用
_invite_inflight: dict[str, int] = {}

DEFAULT_MAIL_SOURCE = "icloud_relay"


_tls = threading.local()
_all_conns: list[sqlite3.Connection] = []
_conn_pool_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    target = str(DB_PATH)
    cache: dict = getattr(_tls, "conns", None)
    if cache is None:
        cache = {}
        _tls.conns = cache
    con = cache.get(target)
    if con is None:
        con = sqlite3.connect(target, check_same_thread=False, timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        cache[target] = con
        with _conn_pool_lock:
            _all_conns.append(con)
    return con


def close_connections() -> None:
    """关闭所有线程缓存的 SQLite 连接（供测试清理或退出时释放 Windows 文件句柄）。"""
    with _conn_pool_lock:
        conns = list(_all_conns)
        _all_conns.clear()
    for c in conns:
        try:
            c.close()
        except Exception:
            pass
    if hasattr(_tls, "conns"):
        _tls.conns.clear()


def init_db():
    con = _conn()
    con.executescript("""
        CREATE TABLE IF NOT EXISTS outlook_accounts (
            email           TEXT PRIMARY KEY,
            password        TEXT,
            client_id       TEXT,
            refresh_token   TEXT,
            relay_url       TEXT,
            kind            TEXT NOT NULL DEFAULT 'icloud_relay',
            status          TEXT NOT NULL DEFAULT 'available',
            imported_at     REAL,
            claimed_at      REAL,
            finished_at     REAL,
            fail_reason     TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_outlook_status ON outlook_accounts(status);

        CREATE TABLE IF NOT EXISTS settings (
            key     TEXT PRIMARY KEY,
            value   TEXT
        );

        CREATE TABLE IF NOT EXISTS registered (
            email               TEXT PRIMARY KEY,
            password            TEXT,
            account_id          TEXT,
            access_token        TEXT,
            session_token       TEXT,
            refresh_token       TEXT,
            id_token            TEXT,
            device_id           TEXT,
            csrf_token          TEXT,
            cookie_header       TEXT,
            totp_secret         TEXT,
            totp_factor_id      TEXT,
            status              TEXT,
            stage               TEXT,
            own_code            TEXT,
            used_invite_code    TEXT,
            ip                  TEXT,
            extra_json          TEXT,
            created_at          REAL
        );

        CREATE TABLE IF NOT EXISTS runs (
            run_id          TEXT PRIMARY KEY,
            email           TEXT,
            status          TEXT,
            stage           TEXT,
            started_at      REAL,
            finished_at     REAL,
            log_path        TEXT,
            error           TEXT,
            error_category  TEXT
        );

        CREATE TABLE IF NOT EXISTS invite_codes (
            code        TEXT PRIMARY KEY,
            status      TEXT NOT NULL DEFAULT 'available',
            used_count  INTEGER NOT NULL DEFAULT 0,
            max_uses    INTEGER NOT NULL DEFAULT 30,
            source      TEXT DEFAULT 'manual',
            note        TEXT,
            created_at  REAL,
            updated_at  REAL
        );

        CREATE INDEX IF NOT EXISTS idx_invite_status ON invite_codes(status);

        CREATE TABLE IF NOT EXISTS nord_history (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            node            TEXT,
            ip              TEXT,
            cc              TEXT,
            city            TEXT,
            reason          TEXT,
            ok_count        INTEGER NOT NULL DEFAULT 0,
            fail_count      INTEGER NOT NULL DEFAULT 0,
            waitlist_count  INTEGER NOT NULL DEFAULT 0,
            last_error      TEXT,
            started_at      REAL,
            updated_at      REAL
        );

        CREATE INDEX IF NOT EXISTS idx_nord_history_started ON nord_history(started_at);
    """)
    con.commit()

    # 增量列迁移（兼容存量空库或旧库）
    run_cols = {r[1] for r in con.execute("PRAGMA table_info(runs)").fetchall()}
    for col in ("error_category", "stage", "ip", "cc", "node"):
        if col not in run_cols:
            con.execute(f"ALTER TABLE runs ADD COLUMN {col} TEXT")
            con.commit()
    con.execute("CREATE INDEX IF NOT EXISTS idx_runs_ip ON runs(ip)")
    con.commit()

    acc_cols = {r[1] for r in con.execute("PRAGMA table_info(outlook_accounts)").fetchall()}
    if "kind" not in acc_cols:
        con.execute("ALTER TABLE outlook_accounts ADD COLUMN kind TEXT NOT NULL DEFAULT 'icloud_relay'")
        con.commit()
    if "relay_url" not in acc_cols:
        con.execute("ALTER TABLE outlook_accounts ADD COLUMN relay_url TEXT")
        con.commit()
    con.execute("CREATE INDEX IF NOT EXISTS idx_outlook_kind ON outlook_accounts(kind, status)")
    con.commit()

    reg_cols = {r[1] for r in con.execute("PRAGMA table_info(registered)").fetchall()}
    for col in (
        "totp_secret", "totp_factor_id", "account_id", "status",
        "stage", "own_code", "used_invite_code", "ip",
    ):
        if col not in reg_cols:
            con.execute(f"ALTER TABLE registered ADD COLUMN {col} TEXT")
            con.commit()
    if "deleted_at" not in reg_cols:
        con.execute("ALTER TABLE registered ADD COLUMN deleted_at REAL")
        con.commit()
    con.execute("CREATE INDEX IF NOT EXISTS idx_registered_deleted ON registered(deleted_at)")
    con.commit()


# ════════════════════════ 邮箱号池 ════════════════════════


def parse_lines(text: str, kind: str = "") -> list[dict]:
    from mail_providers import parse_import_text
    return parse_import_text(text or "", kind)


def import_accounts(text: str, kind: str = "") -> dict:
    rows = parse_lines(text, kind)
    now = time.time()
    inserted = updated = skipped = 0
    with _lock:
        con = _conn()
        for r in rows:
            row_kind = r.get("kind") or kind or DEFAULT_MAIL_SOURCE
            password = r.get("password", "") or ""
            client_id = r.get("client_id", "") or ""
            refresh = r.get("refresh_token", "") or ""
            relay = r.get("relay_url", "") or ""

            cur = con.execute(
                "SELECT refresh_token, relay_url, kind FROM outlook_accounts WHERE email=?",
                (r["email"],),
            )
            existing = cur.fetchone()
            if existing is None:
                con.execute(
                    "INSERT INTO outlook_accounts(email, password, client_id, refresh_token, "
                    "relay_url, kind, status, imported_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, 'available', ?)",
                    (r["email"], password, client_id, refresh, relay, row_kind, now),
                )
                inserted += 1
            elif (
                (existing["refresh_token"] or "") != refresh
                or (existing["relay_url"] or "") != relay
                or (existing["kind"] or "") != row_kind
            ):
                con.execute(
                    "UPDATE outlook_accounts SET refresh_token=?, password=?, client_id=?, "
                    "relay_url=?, kind=?, status='available', imported_at=?, fail_reason=NULL "
                    "WHERE email=?",
                    (refresh, password, client_id, relay, row_kind, now, r["email"]),
                )
                updated += 1
            else:
                skipped += 1
        con.commit()
    return {"parsed": len(rows), "inserted": inserted, "updated": updated, "skipped": skipped}


def count_accounts(status: str = "", kind: str = "") -> int:
    con = _conn()
    sql = "SELECT COUNT(*) FROM outlook_accounts"
    where, args = [], []
    if status:
        where.append("status=?")
        args.append(status)
    if kind:
        where.append("kind=?")
        args.append(kind.strip().lower())
    if where:
        sql += " WHERE " + " AND ".join(where)
    return con.execute(sql, args).fetchone()[0]


def list_accounts(status: str = "", limit: int = 50, offset: int = 0, kind: str = "") -> list[dict]:
    con = _conn()
    sql = "SELECT * FROM outlook_accounts"
    where, args = [], []
    if status:
        where.append("status=?")
        args.append(status)
    if kind:
        where.append("kind=?")
        args.append(kind.strip().lower())
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY imported_at DESC LIMIT ? OFFSET ?"
    args += [limit, offset]
    return [dict(r) for r in con.execute(sql, args).fetchall()]


def stats_by_kind() -> dict:
    con = _conn()
    cur = con.execute(
        "SELECT kind, status, COUNT(*) AS n FROM outlook_accounts GROUP BY kind, status"
    )
    out: dict[str, dict] = {}
    for r in cur.fetchall():
        k = r["kind"] or DEFAULT_MAIL_SOURCE
        slot = out.setdefault(
            k, {"available": 0, "in_use": 0, "done": 0, "failed": 0, "total": 0}
        )
        slot[r["status"]] = r["n"]
        slot["total"] += r["n"]
    return out


def get_account(email: str) -> Optional[dict]:
    con = _conn()
    cur = con.execute("SELECT * FROM outlook_accounts WHERE email=?", (email.lower(),))
    row = cur.fetchone()
    return dict(row) if row else None


def claim_account(email: str) -> Optional[dict]:
    email = (email or "").strip().lower()
    if not email:
        return None
    with _lock:
        con = _conn()
        cur = con.execute(
            "SELECT * FROM outlook_accounts WHERE email=? AND status IN ('available', 'failed')",
            (email,),
        )
        row = cur.fetchone()
        if not row:
            return None
        rc = con.execute(
            "UPDATE outlook_accounts SET status='in_use', claimed_at=?, fail_reason=NULL "
            "WHERE email=? AND status IN ('available', 'failed')",
            (time.time(), email),
        )
        con.commit()
        if rc.rowcount != 1:
            return None
        return dict(row)


def claim_next(kind: str = "") -> Optional[dict]:
    k = (kind or "").strip().lower()
    with _lock:
        con = _conn()
        for _ in range(50):
            if k:
                cur = con.execute(
                    "SELECT * FROM outlook_accounts WHERE status='available' AND kind=? "
                    "ORDER BY imported_at ASC LIMIT 1",
                    (k,),
                )
            else:
                cur = con.execute(
                    "SELECT * FROM outlook_accounts WHERE status='available' "
                    "ORDER BY imported_at ASC LIMIT 1"
                )
            row = cur.fetchone()
            if not row:
                return None
            rc = con.execute(
                "UPDATE outlook_accounts SET status='in_use', claimed_at=? "
                "WHERE email=? AND status='available'",
                (time.time(), row["email"]),
            )
            con.commit()
            if rc.rowcount == 1:
                return dict(row)
        return None


def mark_done(email: str) -> None:
    with _lock:
        con = _conn()
        con.execute(
            "UPDATE outlook_accounts SET status='done', finished_at=?, fail_reason=NULL WHERE email=?",
            (time.time(), email.lower()),
        )
        con.commit()


def mark_failed(email: str, reason: str = "") -> None:
    with _lock:
        con = _conn()
        con.execute(
            "UPDATE outlook_accounts SET status='failed', finished_at=?, fail_reason=? WHERE email=?",
            (time.time(), (reason or "")[:500], email.lower()),
        )
        con.commit()


def release_unused(email: str) -> None:
    with _lock:
        con = _conn()
        con.execute(
            "UPDATE outlook_accounts SET status='available', claimed_at=NULL "
            "WHERE email=? AND status='in_use'",
            (email.lower(),),
        )
        con.commit()


def reset_to_available(email: str) -> bool:
    with _lock:
        con = _conn()
        rc = con.execute(
            "UPDATE outlook_accounts SET status='available', claimed_at=NULL, "
            "finished_at=NULL, fail_reason=NULL WHERE lower(email)=lower(?)",
            (email,),
        )
        con.commit()
        return rc.rowcount > 0


def bulk_reset_to_available(emails: list[str]) -> int:
    if not emails:
        return 0
    with _lock:
        con = _conn()
        rc = con.execute(
            f"UPDATE outlook_accounts SET status='available', claimed_at=NULL, "
            f"finished_at=NULL, fail_reason=NULL "
            f"WHERE lower(email) IN ({','.join(['lower(?)'] * len(emails))})",
            emails,
        )
        con.commit()
        return rc.rowcount


def reset_failed_to_available() -> int:
    with _lock:
        con = _conn()
        rc = con.execute(
            "UPDATE outlook_accounts SET status='available', fail_reason=NULL, "
            "finished_at=NULL WHERE status='failed'"
        )
        con.commit()
        return rc.rowcount


def release_stale_in_use(stale_seconds: float = 1800) -> int:
    with _lock:
        con = _conn()
        cutoff = time.time() - stale_seconds
        rc = con.execute(
            "UPDATE outlook_accounts SET status='available', claimed_at=NULL "
            "WHERE status='in_use' AND (claimed_at IS NULL OR claimed_at < ?)",
            (cutoff,),
        )
        con.commit()
        return rc.rowcount


def delete_account(email: str) -> bool:
    with _lock:
        con = _conn()
        rc = con.execute("DELETE FROM outlook_accounts WHERE email=?", (email.lower(),))
        con.commit()
        return rc.rowcount > 0


def delete_accounts_by_status(status: str) -> int:
    valid = {"available", "in_use", "done", "failed", "all"}
    s = (status or "").strip().lower()
    if s not in valid:
        return 0
    with _lock:
        con = _conn()
        if s == "all":
            rc = con.execute("DELETE FROM outlook_accounts")
        else:
            rc = con.execute("DELETE FROM outlook_accounts WHERE status=?", (s,))
        con.commit()
        return rc.rowcount


def delete_accounts_by_emails(emails: list[str]) -> int:
    cleaned = [e.strip().lower() for e in (emails or []) if e and e.strip()]
    if not cleaned:
        return 0
    with _lock:
        con = _conn()
        placeholders = ",".join("?" * len(cleaned))
        rc = con.execute(
            f"DELETE FROM outlook_accounts WHERE email IN ({placeholders})",
            cleaned,
        )
        con.commit()
        return rc.rowcount


def stats() -> dict:
    con = _conn()
    cur = con.execute(
        "SELECT status, COUNT(*) AS n FROM outlook_accounts GROUP BY status"
    )
    out = {"available": 0, "in_use": 0, "done": 0, "failed": 0, "total": 0}
    for r in cur.fetchall():
        out[r["status"]] = r["n"]
        out["total"] += r["n"]
    return out


# ════════════════════════ 邀请码池 (invite_codes) ════════════════════════


def _clean_code(raw: str) -> str:
    s = (raw or "").strip()
    if not s or s.startswith("#"):
        return ""
    # 允许带 URL 粘贴，如 https://muse.ai/?invite=XXXX 或纯邀请码
    m = re.search(r"[?&](?:invite|code)=([A-Za-z0-9_-]{4,64})", s, re.I)
    if m:
        return m.group(1)
    return s


def import_invite_codes(text_or_list, max_uses: int = 30, source: str = "manual") -> dict:
    if isinstance(text_or_list, str):
        lines = text_or_list.splitlines()
    else:
        lines = list(text_or_list or [])

    codes = []
    seen = set()
    for ln in lines:
        c = _clean_code(str(ln))
        if c and c not in seen:
            seen.add(c)
            codes.append(c)

    max_uses = max(1, int(max_uses or 30))
    now = time.time()
    inserted = skipped = 0
    with _lock:
        con = _conn()
        for c in codes:
            row = con.execute("SELECT code FROM invite_codes WHERE code=?", (c,)).fetchone()
            if row is None:
                con.execute(
                    "INSERT INTO invite_codes(code, status, used_count, max_uses, source, created_at, updated_at) "
                    "VALUES (?, 'available', 0, ?, ?, ?, ?)",
                    (c, max_uses, source, now, now),
                )
                inserted += 1
            else:
                skipped += 1
        con.commit()
    return {"parsed": len(codes), "inserted": inserted, "skipped": skipped}


def claim_invite_code() -> Optional[str]:
    """按先进先出领取一个还有余量的邀请码（支持同一码并发多次兑换直到 max_uses）。"""
    with _lock:
        con = _conn()
        rows = con.execute(
            "SELECT code, used_count, max_uses FROM invite_codes "
            "WHERE status='available' AND used_count < max_uses "
            "ORDER BY created_at ASC"
        ).fetchall()
        for r in rows:
            code = r["code"]
            inflight = _invite_inflight.get(code, 0)
            if r["used_count"] + inflight < r["max_uses"]:
                _invite_inflight[code] = inflight + 1
                return code
        return None


def finish_invite_code(code: str, ok: bool, reason: str = "") -> None:
    """回写邀请码兑换结果。"""
    code = (code or "").strip()
    if not code:
        return
    now = time.time()
    with _lock:
        if code in _invite_inflight:
            _invite_inflight[code] = max(0, _invite_inflight[code] - 1)
            if _invite_inflight[code] == 0:
                _invite_inflight.pop(code, None)

        con = _conn()
        row = con.execute(
            "SELECT used_count, max_uses, status FROM invite_codes WHERE code=?", (code,)
        ).fetchone()
        if not row:
            return
        if ok:
            new_used = int(row["used_count"] or 0) + 1
            new_status = "exhausted" if new_used >= int(row["max_uses"] or 30) else "available"
            con.execute(
                "UPDATE invite_codes SET used_count=?, status=?, updated_at=?, note=? WHERE code=?",
                (new_used, new_status, now, "redeemed", code),
            )
        elif reason == "used_up":
            con.execute(
                "UPDATE invite_codes SET status='exhausted', used_count=max_uses, updated_at=?, note=? WHERE code=?",
                (now, "服务端返回 used_up (已达30次上限)", code),
            )
        elif reason == "invalid":
            con.execute(
                "UPDATE invite_codes SET status='invalid', updated_at=?, note=? WHERE code=?",
                (now, "服务端返回 invalid (邀请码无效)", code),
            )
        con.commit()


def list_invite_codes(status: str = "", limit: int = 100, offset: int = 0) -> list[dict]:
    con = _conn()
    sql = "SELECT * FROM invite_codes"
    args: list = []
    if status:
        sql += " WHERE status=?"
        args.append(status.strip().lower())
    sql += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
    args += [limit, offset]
    rows = [dict(r) for r in con.execute(sql, args).fetchall()]
    with _lock:
        for r in rows:
            r["in_flight"] = _invite_inflight.get(r["code"], 0)
    return rows


def count_invite_codes(status: str = "") -> int:
    con = _conn()
    if status:
        return con.execute(
            "SELECT COUNT(*) FROM invite_codes WHERE status=?", (status.strip().lower(),)
        ).fetchone()[0]
    return con.execute("SELECT COUNT(*) FROM invite_codes").fetchone()[0]


def invite_stats() -> dict:
    con = _conn()
    cur = con.execute(
        "SELECT status, COUNT(*) AS n, "
        "SUM(CASE WHEN status='available' AND max_uses > used_count THEN (max_uses - used_count) ELSE 0 END) AS rem "
        "FROM invite_codes GROUP BY status"
    )
    out = {"available": 0, "exhausted": 0, "invalid": 0, "total": 0, "remaining_uses": 0}
    for r in cur.fetchall():
        st = r["status"]
        if st in out:
            out[st] = r["n"]
        out["total"] += r["n"]
        out["remaining_uses"] += int(r["rem"] or 0)
    return out


def delete_invite_codes(codes: Optional[list[str]] = None, status: str = "") -> int:
    with _lock:
        con = _conn()
        if status == "all":
            _invite_inflight.clear()
            rc = con.execute("DELETE FROM invite_codes")
            con.commit()
            return rc.rowcount
        if status:
            rc = con.execute("DELETE FROM invite_codes WHERE status=?", (status.strip().lower(),))
            con.commit()
            return rc.rowcount
        cleaned = [c.strip() for c in (codes or []) if c and c.strip()]
        if not cleaned:
            return 0
        for c in cleaned:
            _invite_inflight.pop(c, None)
        placeholders = ",".join("?" * len(cleaned))
        rc = con.execute(f"DELETE FROM invite_codes WHERE code IN ({placeholders})", cleaned)
        con.commit()
        return rc.rowcount


def reset_invite_codes(codes: Optional[list[str]] = None) -> int:
    now = time.time()
    with _lock:
        con = _conn()
        if codes:
            cleaned = [c.strip() for c in codes if c and c.strip()]
            if not cleaned:
                return 0
            placeholders = ",".join("?" * len(cleaned))
            rc = con.execute(
                f"UPDATE invite_codes SET status='available', used_count=0, note=NULL, updated_at=? "
                f"WHERE code IN ({placeholders})",
                [now, *cleaned],
            )
        else:
            rc = con.execute(
                "UPDATE invite_codes SET status='available', note=NULL, updated_at=? "
                "WHERE status IN ('exhausted', 'invalid') AND used_count < max_uses",
                (now,),
            )
        con.commit()
        return rc.rowcount


# ════════════════════════ 注册结果 (registered) ════════════════════════


_DIRECT_REG_COLS = {
    "email", "password", "account_id", "access_token", "session_token",
    "refresh_token", "id_token", "device_id", "csrf_token", "cookie_header",
    "totp_secret", "totp_factor_id", "status", "stage", "own_code",
    "used_invite_code", "ip",
}


def save_registered(d: dict) -> None:
    """保存或合并更新 Muse 注册结果（保留已有非空凭证与自有邀请码）。"""
    email = (d.get("email") or "").strip().lower()
    if not email:
        return

    extra_in = {k: v for k, v in d.items() if k not in _DIRECT_REG_COLS}
    with _lock:
        con = _conn()
        prev = con.execute("SELECT * FROM registered WHERE email=?", (email,)).fetchone()
        prev_dict = dict(prev) if prev else {}
        prev_extra = {}
        if prev_dict.get("extra_json"):
            try:
                prev_extra = json.loads(prev_dict["extra_json"])
            except Exception:
                prev_extra = {}

        merged_extra = {**prev_extra, **extra_in}

        def pick(key: str) -> str:
            val = str(d.get(key) or "").strip()
            if val:
                return val
            return str(prev_dict.get(key) or "").strip()

        session_token = pick("session_token")
        cookie_header = pick("cookie_header") or (f"hatch_sess={session_token}" if session_token else "")
        status = str(d.get("status") or "").strip() or str(prev_dict.get("status") or "activated")
        if prev_dict.get("status") == "redeemed" and status != "redeemed":
            status = "redeemed"

        con.execute(
            "INSERT OR REPLACE INTO registered "
            "(email, password, account_id, access_token, session_token, refresh_token, "
            "id_token, device_id, csrf_token, cookie_header, totp_secret, totp_factor_id, "
            "status, stage, own_code, used_invite_code, ip, extra_json, created_at, deleted_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
            (
                email,
                pick("password"),
                pick("account_id"),
                pick("access_token"),
                session_token,
                pick("refresh_token"),
                pick("id_token"),
                pick("device_id"),
                pick("csrf_token"),
                cookie_header,
                pick("totp_secret"),
                pick("totp_factor_id"),
                status,
                pick("stage"),
                pick("own_code"),
                pick("used_invite_code"),
                pick("ip"),
                json.dumps(merged_extra, ensure_ascii=False) if merged_extra else None,
                prev_dict.get("created_at") or time.time(),
            ),
        )
        con.commit()


def update_live_check(
    email: str,
    live_info: dict,
    own_code: str = "",
    invite_info: Optional[dict] = None,
) -> None:
    email = (email or "").strip().lower()
    if not email:
        return
    with _lock:
        con = _conn()
        row = con.execute("SELECT extra_json, own_code FROM registered WHERE email=?", (email,)).fetchone()
        if not row:
            return
        extra = {}
        if row["extra_json"]:
            try:
                extra = json.loads(row["extra_json"])
            except Exception:
                extra = {}
        extra["live_check"] = live_info
        if isinstance(invite_info, dict) and invite_info:
            extra["invite_info"] = invite_info
        final_own = (own_code or "").strip() or (row["own_code"] or "").strip()
        con.execute(
            "UPDATE registered SET extra_json=?, own_code=? WHERE email=?",
            (json.dumps(extra, ensure_ascii=False), final_own, email),
        )
        con.commit()


def update_redemption(
    email: str,
    *,
    status: str,
    used_code: str = "",
    own_code: str = "",
    session_token: str = "",
    cookie_header: str = "",
    vm_id: str = "",
    invite_info: Optional[dict] = None,
) -> None:
    email = (email or "").strip().lower()
    if not email:
        return
    with _lock:
        con = _conn()
        row = con.execute("SELECT * FROM registered WHERE email=?", (email,)).fetchone()
        if not row:
            return
        final_sess = (session_token or "").strip() or (row["session_token"] or "")
        existing_cookie = (row["cookie_header"] or "").strip()
        explicit_cookie = (cookie_header or "").strip()
        if explicit_cookie:
            final_cookie = explicit_cookie
        elif existing_cookie and "; " in existing_cookie:
            final_cookie = existing_cookie
        else:
            final_cookie = f"hatch_sess={final_sess}" if final_sess else existing_cookie
        final_own = (own_code or "").strip() or (row["own_code"] or "")
        final_used = (used_code or "").strip() or (row["used_invite_code"] or "")
        final_vm = (vm_id or "").strip() or (row["device_id"] or "")
        extra = {}
        if row["extra_json"]:
            try:
                extra = json.loads(row["extra_json"])
            except Exception:
                extra = {}
        if isinstance(invite_info, dict) and invite_info:
            extra["invite_info"] = invite_info
        con.execute(
            "UPDATE registered SET status=?, stage='own_code', used_invite_code=?, "
            "own_code=?, session_token=?, cookie_header=?, device_id=?, extra_json=? WHERE email=?",
            (
                status,
                final_used,
                final_own,
                final_sess,
                final_cookie,
                final_vm,
                json.dumps(extra, ensure_ascii=False) if extra else None,
                email,
            ),
        )
        con.commit()


def increment_inviter_use(email: str) -> None:
    """Update cached inviter use_count/uses_remaining in extra_json after a confirmed redeem."""
    email = (email or "").strip().lower()
    if not email:
        return
    with _lock:
        con = _conn()
        row = con.execute("SELECT extra_json FROM registered WHERE email=?", (email,)).fetchone()
        if not row:
            return
        extra = {}
        if row["extra_json"]:
            try:
                extra = json.loads(row["extra_json"])
            except Exception:
                extra = {}
        meta = dict(extra.get("invite_info") or {})
        max_u = int(meta.get("max_uses") or 30)
        cur_u = int(meta.get("use_count") or 0) + 1
        meta["max_uses"] = max_u
        meta["use_count"] = cur_u
        meta["uses_remaining"] = max(0, max_u - cur_u)
        if not meta.get("reward_title"):
            meta["reward_title"] = "You've earned 1 billion Muse tokens"
            meta["reward_body"] = f"{cur_u} friend(s) redeemed your code."
        extra["invite_info"] = meta
        con.execute(
            "UPDATE registered SET extra_json=? WHERE email=?",
            (json.dumps(extra, ensure_ascii=False), email),
        )
        con.commit()


def list_unredeemed_tier10(limit: int = 10000) -> list[dict]:
    """Return all 10/10 accounts that have not yet redeemed an invite code."""
    con = _conn()
    cur = con.execute(
        "SELECT * FROM registered "
        "WHERE deleted_at IS NULL "
        "AND status IN ('activated', 'registered_pending_redemption') "
        "AND (length(coalesce(session_token, '')) > 0 OR length(coalesce(access_token, '')) > 0) "
        "ORDER BY created_at DESC LIMIT ?",
        (limit,),
    )
    out = []
    for row in cur.fetchall():
        d = dict(row)
        d["external"] = False
        out.append(d)
    return out


def _registered_where(filt: str, alias: str = "") -> str:
    p = f"{alias}." if alias else ""
    if filt == "trash":
        return f"WHERE {p}deleted_at IS NOT NULL"
    cond = f"{p}deleted_at IS NULL"
    if filt == "live_10":
        return f"WHERE {cond} AND {p}status IN ('redeemed', 'activated', 'registered_pending_redemption')"
    if filt == "unactivated_7":
        return f"WHERE {cond} AND {p}status IN ('registered_unactivated', 'registered_waitlist')"
    if filt == "redeemed":
        return f"WHERE {cond} AND {p}status = 'redeemed'"
    if filt == "has_own_code":
        return f"WHERE {cond} AND length(coalesce({p}own_code, '')) > 0"
    if filt == "activated":
        return f"WHERE {cond} AND {p}status IN ('activated', 'registered_pending_redemption')"
    if filt == "waitlist":
        return f"WHERE {cond} AND {p}status = 'registered_waitlist'"
    if filt == "unchecked":
        return f"WHERE {cond} AND ({p}extra_json IS NULL OR {p}extra_json NOT LIKE '%\"live_check\"%')"
    if filt == "live":
        return (
            f"WHERE {cond} AND "
            f"({p}extra_json LIKE '%\"status\": \"live\"%' OR {p}extra_json LIKE '%\"status\":\"live\"%')"
        )
    if filt == "checkpoint":
        return (
            f"WHERE {cond} AND "
            f"({p}extra_json LIKE '%\"status\": \"checkpoint\"%' OR {p}extra_json LIKE '%\"status\":\"checkpoint\"%')"
        )
    if filt == "token_invalid":
        return (
            f"WHERE {cond} AND ("
            f"{p}extra_json LIKE '%\"token_invalid\"%' "
            f"OR {p}extra_json LIKE '%\"forbidden\"%')"
        )
    return f"WHERE {cond}"


def count_registered(filter_rt: str = "all") -> int:
    con = _conn()
    cur = con.execute(f"SELECT COUNT(*) FROM registered {_registered_where(filter_rt)}")
    return cur.fetchone()[0]


def registered_stats() -> dict:
    con = _conn()
    active = "deleted_at IS NULL"
    total = con.execute(f"SELECT COUNT(*) FROM registered WHERE {active}").fetchone()[0]
    redeemed = con.execute(f"SELECT COUNT(*) FROM registered WHERE {active} AND status='redeemed'").fetchone()[0]
    activated = con.execute(
        f"SELECT COUNT(*) FROM registered WHERE {active} AND status IN ('activated', 'registered_pending_redemption')"
    ).fetchone()[0]
    waitlist = con.execute(
        f"SELECT COUNT(*) FROM registered WHERE {active} AND status='registered_waitlist'"
    ).fetchone()[0]
    unactivated_7 = con.execute(
        f"SELECT COUNT(*) FROM registered WHERE {active} AND status IN ('registered_unactivated', 'registered_waitlist')"
    ).fetchone()[0]
    checked_live = con.execute(
        f"SELECT COUNT(*) FROM registered WHERE {active} AND "
        "(extra_json LIKE '%\"status\": \"live\"%' OR extra_json LIKE '%\"status\":\"live\"%')"
    ).fetchone()[0]
    checked_checkpoint = con.execute(
        f"SELECT COUNT(*) FROM registered WHERE {active} AND "
        "(extra_json LIKE '%\"status\": \"checkpoint\"%' OR extra_json LIKE '%\"status\":\"checkpoint\"%')"
    ).fetchone()[0]
    own_codes = con.execute(
        f"SELECT COUNT(*) FROM registered WHERE {active} AND length(coalesce(own_code, '')) > 0"
    ).fetchone()[0]
    trash = con.execute("SELECT COUNT(*) FROM registered WHERE deleted_at IS NOT NULL").fetchone()[0]
    return {
        "total": total,
        "live_10": redeemed + activated,
        "unactivated_7": unactivated_7,
        "checked_live": checked_live,
        "checked_checkpoint": checked_checkpoint,
        "redeemed": redeemed,
        "activated": activated,
        "waitlist": waitlist,
        "own_codes": own_codes,
        "trash": trash,
    }


def list_registered(limit: int = 20, offset: int = 0, filter_rt: str = "all") -> list[dict]:
    con = _conn()
    where = _registered_where(filter_rt)
    order = "deleted_at DESC, created_at DESC" if filter_rt == "trash" else "created_at DESC"
    cur = con.execute(
        f"SELECT email, account_id, status, stage, own_code, used_invite_code, ip, "
        f"device_id, length(access_token) AS at_len, length(session_token) AS st_len, "
        f"extra_json, created_at, deleted_at FROM registered "
        f"{where} ORDER BY {order} LIMIT ? OFFSET ?",
        (limit, offset),
    )
    rows = []
    for r in cur.fetchall():
        d = dict(r)
        live_check = None
        invite_info = None
        persona = ""
        if d.get("extra_json"):
            try:
                extra = json.loads(d["extra_json"])
                live_check = extra.get("live_check")
                invite_info = extra.get("invite_info")
                ln = extra.get("last_name") or ""
                fn = extra.get("first_name") or ""
                if ln or fn:
                    persona = f"{ln} {fn}".strip()
            except Exception:
                pass
        d["live_check"] = live_check
        d["invite_info"] = invite_info
        d["persona"] = persona
        d.pop("extra_json", None)
        rows.append(d)
    return rows


def list_registered_emails(filter_rt: str = "all") -> dict:
    """Return all matching emails (and tier-10 subset) for cross-page Select All."""
    con = _conn()
    where = _registered_where(filter_rt)
    order = "deleted_at DESC, created_at DESC" if filter_rt == "trash" else "created_at DESC"
    cur = con.execute(f"SELECT email, status FROM registered {where} ORDER BY {order}")
    emails: list[str] = []
    tier10_emails: list[str] = []
    tier10_statuses = {"redeemed", "activated", "registered_pending_redemption"}
    for row in cur.fetchall():
        em = row["email"]
        emails.append(em)
        if row["status"] in tier10_statuses:
            tier10_emails.append(em)
    return {"emails": emails, "tier10_emails": tier10_emails}


def list_registered_full(limit: int = 5000, filter_rt: str = "all") -> list[dict]:
    con = _conn()
    where_r = _registered_where(filter_rt, alias="r")
    cur = con.execute(
        "SELECT r.*, a.relay_url AS relay_url, "
        "CASE WHEN length(coalesce(r.password,''))>0 THEN r.password ELSE coalesce(a.password,'') END AS password "
        "FROM registered r LEFT JOIN outlook_accounts a ON a.email = r.email "
        f"{where_r} ORDER BY r.created_at DESC LIMIT ?",
        (limit,),
    )
    out = []
    for row in cur.fetchall():
        d = dict(row)
        if d.get("extra_json"):
            try:
                d["extra"] = json.loads(d["extra_json"])
            except Exception:
                d["extra"] = {}
        else:
            d["extra"] = {}
        d.pop("extra_json", None)
        out.append(d)
    return out


def list_registered_by_emails(emails: list[str]) -> list[dict]:
    cleaned = [e.strip().lower() for e in (emails or []) if e and e.strip()]
    if not cleaned:
        return []

    con = _conn()
    out = []
    CHUNK = 500
    for i in range(0, len(cleaned), CHUNK):
        part = cleaned[i:i + CHUNK]
        placeholders = ",".join("?" * len(part))
        cur = con.execute(
            f"SELECT r.*, a.relay_url AS relay_url, "
            f"CASE WHEN length(coalesce(r.password,''))>0 THEN r.password ELSE coalesce(a.password,'') END AS password "
            f"FROM registered r LEFT JOIN outlook_accounts a ON a.email = r.email "
            f"WHERE r.email IN ({placeholders})",
            part,
        )
        for row in cur.fetchall():
            d = dict(row)
            if d.get("extra_json"):
                try:
                    d["extra"] = json.loads(d["extra_json"])
                except Exception:
                    d["extra"] = {}
            else:
                d["extra"] = {}
            d.pop("extra_json", None)
            out.append(d)

    out.sort(key=lambda d: d.get("created_at") or 0, reverse=True)
    return out


def get_registered(email: str) -> Optional[dict]:
    con = _conn()
    cur = con.execute(
        "SELECT r.*, a.relay_url AS relay_url "
        "FROM registered r LEFT JOIN outlook_accounts a ON a.email = r.email "
        "WHERE r.email=?",
        (email.lower(),),
    )
    row = cur.fetchone()
    if not row:
        return None
    out = dict(row)
    if out.get("extra_json"):
        try:
            out["extra"] = json.loads(out["extra_json"])
        except Exception:
            out["extra"] = {}
    else:
        out["extra"] = {}
    out.pop("extra_json", None)
    return out


def trash_registered(email: str) -> bool:
    with _lock:
        con = _conn()
        rc = con.execute(
            "UPDATE registered SET deleted_at=? WHERE email=? AND deleted_at IS NULL",
            (time.time(), email.lower()),
        )
        con.commit()
        return rc.rowcount > 0


def trash_registered_by_emails(emails: list[str]) -> int:
    cleaned = [e.strip().lower() for e in (emails or []) if e and e.strip()]
    if not cleaned:
        return 0
    now = time.time()
    total = 0
    with _lock:
        con = _conn()
        for i in range(0, len(cleaned), 500):
            part = cleaned[i:i + 500]
            placeholders = ",".join("?" * len(part))
            rc = con.execute(
                f"UPDATE registered SET deleted_at=? WHERE email IN ({placeholders}) AND deleted_at IS NULL",
                [now, *part],
            )
            total += rc.rowcount
        con.commit()
        return total


def trash_registered_by_filter(filter_rt: str = "all") -> int:
    if filter_rt == "trash":
        return 0
    where = _registered_where(filter_rt)
    with _lock:
        con = _conn()
        rc = con.execute(f"UPDATE registered SET deleted_at=? {where}", (time.time(),))
        con.commit()
        return rc.rowcount


def restore_registered(email: str) -> bool:
    with _lock:
        con = _conn()
        rc = con.execute(
            "UPDATE registered SET deleted_at=NULL WHERE email=? AND deleted_at IS NOT NULL",
            (email.lower(),),
        )
        con.commit()
        return rc.rowcount > 0


def restore_registered_by_emails(emails: list[str]) -> int:
    cleaned = [e.strip().lower() for e in (emails or []) if e and e.strip()]
    if not cleaned:
        return 0
    total = 0
    with _lock:
        con = _conn()
        for i in range(0, len(cleaned), 500):
            part = cleaned[i:i + 500]
            placeholders = ",".join("?" * len(part))
            rc = con.execute(
                f"UPDATE registered SET deleted_at=NULL WHERE email IN ({placeholders}) AND deleted_at IS NOT NULL",
                part,
            )
            total += rc.rowcount
        con.commit()
        return total


def restore_all_registered() -> int:
    with _lock:
        con = _conn()
        rc = con.execute("UPDATE registered SET deleted_at=NULL WHERE deleted_at IS NOT NULL")
        con.commit()
        return rc.rowcount


def empty_trash() -> int:
    with _lock:
        con = _conn()
        rc = con.execute("DELETE FROM registered WHERE deleted_at IS NOT NULL")
        con.commit()
        return rc.rowcount


def delete_registered(email: str) -> bool:
    with _lock:
        con = _conn()
        rc = con.execute("DELETE FROM registered WHERE email=?", (email.lower(),))
        con.commit()
        return rc.rowcount > 0


def delete_registered_by_emails(emails: list[str]) -> int:
    cleaned = [e.strip().lower() for e in (emails or []) if e and e.strip()]
    if not cleaned:
        return 0
    total = 0
    with _lock:
        con = _conn()
        for i in range(0, len(cleaned), 500):
            part = cleaned[i:i + 500]
            placeholders = ",".join("?" * len(part))
            rc = con.execute(
                f"DELETE FROM registered WHERE email IN ({placeholders})",
                part,
            )
            total += rc.rowcount
        con.commit()
        return total


def delete_all_registered() -> int:
    with _lock:
        con = _conn()
        rc = con.execute("DELETE FROM registered")
        con.commit()
        return rc.rowcount


# ════════════════════════ 运行记录 (runs) ════════════════════════


def create_run(run_id: str, email: str, log_path: str) -> None:
    with _lock:
        con = _conn()
        con.execute(
            "INSERT INTO runs(run_id, email, status, stage, started_at, log_path) "
            "VALUES (?, ?, 'running', 'initialized', ?, ?)",
            (run_id, email.lower(), time.time(), log_path),
        )
        con.commit()


def finish_run(
    run_id: str,
    status: str,
    error: str = "",
    category: str = "",
    stage: str = "",
    email: str = "",
    ip: str = "",
    cc: str = "",
    node: str = "",
) -> None:
    with _lock:
        con = _conn()
        ip_v = (ip or "").strip() or None
        cc_v = (cc or "").strip().upper() or None
        node_v = (node or "").strip() or None
        if email:
            con.execute(
                "UPDATE runs SET email=?, status=?, stage=?, finished_at=?, error=?, error_category=?, "
                "ip=coalesce(?, ip), cc=coalesce(?, cc), node=coalesce(?, node) WHERE run_id=?",
                (
                    email.lower(), status, stage or None, time.time(),
                    (error or "")[:500], category or None, ip_v, cc_v, node_v, run_id,
                ),
            )
        else:
            con.execute(
                "UPDATE runs SET status=?, stage=?, finished_at=?, error=?, error_category=?, "
                "ip=coalesce(?, ip), cc=coalesce(?, cc), node=coalesce(?, node) WHERE run_id=?",
                (
                    status, stage or None, time.time(),
                    (error or "")[:500], category or None, ip_v, cc_v, node_v, run_id,
                ),
            )
        con.commit()


def record_run_ip(run_id: str, ip: str = "", cc: str = "", node: str = "") -> None:
    ip_v = (ip or "").strip()
    cc_v = (cc or "").strip().upper()
    node_v = (node or "").strip()
    if not (ip_v or cc_v or node_v):
        return
    with _lock:
        con = _conn()
        con.execute(
            "UPDATE runs SET ip=coalesce(NULLIF(?, ''), ip), cc=coalesce(NULLIF(?, ''), cc), "
            "node=coalesce(NULLIF(?, ''), node) WHERE run_id=?",
            (ip_v, cc_v, node_v, run_id),
        )
        con.commit()


def log_nord_switch(node: str, ip: str, cc: str, city: str = "", reason: str = "") -> int:
    now = time.time()
    with _lock:
        con = _conn()
        cur = con.execute(
            "INSERT INTO nord_history(node, ip, cc, city, reason, ok_count, fail_count, waitlist_count, started_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 0, 0, 0, ?, ?)",
            ((node or "").strip(), (ip or "").strip(), (cc or "").strip().upper(), (city or "").strip(), (reason or "")[:240], now, now),
        )
        con.commit()
        return int(cur.lastrowid or 0)


def bump_nord_history(hist_id: int, outcome: str, error: str = "") -> None:
    if not hist_id:
        return
    col = "ok_count"
    if outcome == "waitlist":
        col = "waitlist_count"
    elif outcome != "ok":
        col = "fail_count"
    with _lock:
        con = _conn()
        if error and outcome != "ok":
            con.execute(
                f"UPDATE nord_history SET {col}={col}+1, last_error=?, updated_at=? WHERE id=?",
                (error[:240], time.time(), hist_id),
            )
        else:
            con.execute(
                f"UPDATE nord_history SET {col}={col}+1, updated_at=? WHERE id=?",
                (time.time(), hist_id),
            )
        con.commit()


def clear_ip_stats() -> dict:
    with _lock:
        con = _conn()
        rc_hist = con.execute("DELETE FROM nord_history").rowcount
        rc_runs = con.execute("UPDATE runs SET ip=NULL, cc=NULL, node=NULL WHERE ip IS NOT NULL OR node IS NOT NULL").rowcount
        con.commit()
        return {"deleted_history": rc_hist, "cleared_runs": rc_runs}


def get_ip_stats(limit: int = 100) -> dict:
    con = _conn()
    now = time.time()

    # 1) Read active 6h blacklist memory from settings
    bad_nodes_map: dict[str, float] = {}
    bad_ips_map: dict[str, float] = {}
    raw_mem = (get_setting("nord_rotator_state") or "").strip()
    if raw_mem:
        try:
            mem = json.loads(raw_mem) or {}
            for k, exp in (mem.get("bad_nodes") or {}).items():
                if k and float(exp) > now:
                    bad_nodes_map[str(k)] = float(exp)
            for k, exp in (mem.get("bad_ips") or {}).items():
                if k and float(exp) > now:
                    bad_ips_map[str(k)] = float(exp)
        except Exception:
            pass

    blacklist = []
    for k, exp in sorted(bad_ips_map.items(), key=lambda x: x[1], reverse=True):
        blacklist.append({"kind": "ip", "value": k, "expires_at": exp, "ttl_remaining_s": int(max(0, exp - now))})
    for k, exp in sorted(bad_nodes_map.items(), key=lambda x: x[1], reverse=True):
        blacklist.append({"kind": "node", "value": k, "expires_at": exp, "ttl_remaining_s": int(max(0, exp - now))})

    # 2) Node switch history (latest 100)
    hist_rows = [
        dict(r)
        for r in con.execute(
            "SELECT * FROM nord_history ORDER BY started_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    ]

    # 3) Country summary from nord_history + runs
    cc_map: dict[str, dict] = {}
    for h in con.execute(
        "SELECT cc, COUNT(*) AS switches, COUNT(DISTINCT node) AS nodes_used, "
        "SUM(ok_count) AS ok, SUM(fail_count) AS fail, SUM(waitlist_count) AS waitlist, "
        "MAX(updated_at) AS last_used_at FROM nord_history "
        "WHERE length(coalesce(cc, '')) > 0 GROUP BY cc"
    ).fetchall():
        d = dict(h)
        cc_map[d["cc"]] = d

    # Supplement countries seen directly in runs if not yet in nord_history
    for r in con.execute(
        "SELECT cc, "
        "SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) AS ok, "
        "SUM(CASE WHEN status='failed' AND error_category='region_waitlist' THEN 1 ELSE 0 END) AS waitlist, "
        "SUM(CASE WHEN status='failed' AND coalesce(error_category,'')!='region_waitlist' THEN 1 ELSE 0 END) AS fail, "
        "MAX(coalesce(finished_at, started_at)) AS last_used_at "
        "FROM runs WHERE length(coalesce(cc, '')) > 0 GROUP BY cc"
    ).fetchall():
        d = dict(r)
        cc = d["cc"]
        if cc not in cc_map:
            cc_map[cc] = {
                "cc": cc,
                "switches": 0,
                "nodes_used": 0,
                "ok": int(d["ok"] or 0),
                "fail": int(d["fail"] or 0),
                "waitlist": int(d["waitlist"] or 0),
                "last_used_at": d["last_used_at"] or 0,
            }

    country_summary = sorted(
        cc_map.values(),
        key=lambda x: ((x.get("switches") or 0) + (x.get("ok") or 0) + (x.get("fail") or 0)),
        reverse=True,
    )

    # 4) Per-IP stats combining runs (live/failed) + legacy registered rows without runs.ip
    ip_agg: dict[str, dict] = {}

    def _slot(ip_addr: str) -> dict:
        if ip_addr not in ip_agg:
            exp = bad_ips_map.get(ip_addr, 0.0)
            ip_agg[ip_addr] = {
                "ip": ip_addr,
                "cc": "",
                "node": "",
                "ok": 0,
                "fail": 0,
                "waitlist": 0,
                "total": 0,
                "last_error": "",
                "last_seen": 0.0,
                "is_blacklisted": bool(exp > now),
                "ttl_remaining_s": int(max(0, exp - now)) if exp > now else 0,
            }
        return ip_agg[ip_addr]

    for r in con.execute(
        "SELECT ip, cc, node, status, error_category, error, coalesce(finished_at, started_at, 0) AS ts "
        "FROM runs WHERE length(coalesce(ip, '')) > 0 ORDER BY ts ASC"
    ).fetchall():
        s = _slot(r["ip"])
        if r["cc"]:
            s["cc"] = r["cc"]
        if r["node"]:
            s["node"] = r["node"]
        if (r["ts"] or 0) >= s["last_seen"]:
            s["last_seen"] = float(r["ts"] or 0)
            if r["error"]:
                s["last_error"] = r["error"][:180]
        if r["status"] == "done":
            s["ok"] += 1
        elif r["error_category"] == "region_waitlist":
            s["waitlist"] += 1
        elif r["status"] == "failed":
            s["fail"] += 1
        s["total"] += 1

    # Also include historical registered accounts whose email has no runs.ip entry
    for r in con.execute(
        "SELECT ip, status, created_at, extra_json FROM registered "
        "WHERE length(coalesce(ip, '')) > 0 "
        "AND email NOT IN (SELECT DISTINCT coalesce(email, '') FROM runs WHERE length(coalesce(ip, '')) > 0)"
    ).fetchall():
        s = _slot(r["ip"])
        st = r["status"] or ""
        if st in ("redeemed", "activated", "registered_pending_redemption"):
            s["ok"] += 1
        elif st == "registered_waitlist":
            s["waitlist"] += 1
        else:
            s["fail"] += 1
            if not s["last_error"]:
                s["last_error"] = f"status={st}"
        if (r["created_at"] or 0) > s["last_seen"]:
            s["last_seen"] = float(r["created_at"] or 0)
        s["total"] += 1

    # Fill missing cc/node from nord_history by matching IP
    for h in reversed(hist_rows):
        hip = (h.get("ip") or "").strip()
        if hip and hip in ip_agg:
            if not ip_agg[hip]["cc"] and h.get("cc"):
                ip_agg[hip]["cc"] = h["cc"]
            if not ip_agg[hip]["node"] and h.get("node"):
                ip_agg[hip]["node"] = h["node"]

    top_bad_ips = sorted(
        ip_agg.values(),
        key=lambda x: (
            x["fail"] + x["waitlist"],
            1 if x["is_blacklisted"] else 0,
            -x["ok"],
            x["last_seen"],
        ),
        reverse=True,
    )[:limit]

    return {
        "top_bad_ips": top_bad_ips,
        "nord_history": hist_rows,
        "country_summary": country_summary,
        "blacklist": blacklist,
    }


def get_run(run_id: str) -> Optional[dict]:
    con = _conn()
    row = con.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    return dict(row) if row else None


def list_runs(limit: int = 50) -> list[dict]:
    con = _conn()
    cur = con.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,))
    return [dict(r) for r in cur.fetchall()]


# ════════════════════════ 配置 (settings) ════════════════════════


def get_setting(key: str, default: str = "") -> str:
    con = _conn()
    cur = con.execute("SELECT value FROM settings WHERE key=?", (key,))
    row = cur.fetchone()
    return row["value"] if row else default


def set_setting(key: str, value) -> None:
    with _lock:
        con = _conn()
        con.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )
        con.commit()


def get_mail_config() -> dict:
    from mail_providers import list_providers

    out = {"mail_source": get_setting("mail_source", DEFAULT_MAIL_SOURCE)}
    for p in list_providers():
        for f in p["config_fields"]:
            key = f["key"]
            if f.get("type") == "password":
                out[key] = "***" if get_setting(key) else ""
            else:
                out[key] = get_setting(key, "")
    return out


def save_mail_config(data: dict) -> None:
    from mail_providers import get_provider_class, list_providers

    if "mail_source" in data:
        src = str(data["mail_source"]).strip().lower()
        get_provider_class(src)
        set_setting("mail_source", src)

    for p in list_providers():
        for f in p["config_fields"]:
            key = f["key"]
            if key not in data:
                continue
            val = data[key]
            if f.get("type") == "password":
                if not val or val == "***":
                    continue
            set_setting(key, str(val).strip())


def get_mail_settings() -> dict:
    from mail_providers import list_providers

    out = {"mail_source": get_setting("mail_source", DEFAULT_MAIL_SOURCE)}
    for p in list_providers():
        for f in p["config_fields"]:
            out[f["key"]] = get_setting(f["key"], "")
    return out


init_db()

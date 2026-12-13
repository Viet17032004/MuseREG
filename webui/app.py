"""Muse 批量注册 WebUI FastAPI 主服务（默认监听 127.0.0.1:8766）。"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from auth_flow import check_account_live, redeem_registered_account  # noqa: E402
from mail_providers import (  # noqa: E402
    ImportValidationError,
    MailProviderError,
    create_mail_provider,
    get_provider_class,
    list_pooled_providers,
    list_providers,
)

from . import db, export_formats, nordvpn, piavpn, registrar, updater, zioproxy  # noqa: E402
from .auto_loop import CONTROLLER as AUTO_LOOP  # noqa: E402
from .cross_invite import CONTROLLER as CROSS_INVITE, inspect_accounts_invite  # noqa: E402

try:
    _released = db.release_stale_in_use(stale_seconds=1800)
    if _released > 0:
        logging.getLogger("webui").info(f"[startup] 释放 {_released} 个卡死的 in_use 邮箱")
except Exception as _e:
    logging.getLogger("webui").warning(f"[startup] release_stale 失败: {_e}")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("webui")

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="MuseReg WebUI", docs_url=None, redoc_url=None)


# ════════════════════════ 请求模型 ════════════════════════


class ImportReq(BaseModel):
    text: str = Field(..., description="每行一个邮箱凭证")
    kind: str = Field("", description="邮箱来源标识")


class SyncLocalIcloudReq(BaseModel):
    limit: int = Field(0, description="最多同步多少个 unused 邮箱，0=全部")


class RegisterReq(BaseModel):
    email: Optional[str] = Field(None, description="留空 = 自动 claim 下一个 available")
    proxy: str = ""
    otp_timeout: int = 45
    lang: str = "ja"
    impersonate: str = "chrome142"
    first_name: str = ""
    last_name: str = ""
    date_of_birth: str = ""
    send_caa: bool = True
    send_falco: bool = True
    resolve_ip: bool = True
    redeem_mode: str = "pool"         # "pool" | "single" | "none"
    invite_code: str = ""
    auto_pool_own_code: bool = True


class AutoLoopStartReq(BaseModel):
    proxy: str = ""
    proxy_pool: str = ""
    concurrency: int = 3
    max_per_ip: int = 2
    otp_timeout: int = 120
    cool_down_seconds: float = 1.0
    target_count: int = 0
    lang: str = "ja"
    impersonate: str = "chrome142"
    send_caa: bool = True
    send_falco: bool = True
    resolve_ip: bool = True
    redeem_mode: str = "pool"         # "pool" | "none"
    auto_pool_own_code: bool = True
    stop_on_reject: bool = True
    nordvpn_rotate: bool = False
    nordvpn_countries: str = "TW,HK,NZ"
    vpn_provider: str = "nordvpn"     # "nordvpn" | "pia"
    pia_regions: str = "taiwan,tw-streaming-optimized"


class NordRotateReq(BaseModel):
    countries: str = "TW,HK,NZ"
    provider: str = "nordvpn"
    pia_regions: str = "taiwan,tw-streaming-optimized"


class InviteImportReq(BaseModel):
    text: str
    max_uses: int = 30


class InviteBulkDeleteReq(BaseModel):
    codes: Optional[list[str]] = None
    status: str = ""


class InviteResetReq(BaseModel):
    codes: Optional[list[str]] = None


class CheckLiveReq(BaseModel):
    emails: list[str] = Field(default_factory=list)
    all: bool = False
    filter: str = "all"
    proxy: str = ""
    fetch_own_code: bool = True
    auto_pool_own_code: bool = False
    concurrency: int = 10


class RedeemAccountReq(BaseModel):
    emails: list[str]
    redeem_mode: str = "pool"         # "pool" | "single"
    invite_code: str = ""
    proxy: str = ""
    auto_pool_own_code: bool = True


class BulkDeleteReq(BaseModel):
    status: Optional[str] = None
    emails: Optional[list[str]] = None


class BulkResetReq(BaseModel):
    emails: list[str]


class ProxyTestReq(BaseModel):
    proxies: list[str]
    timeout: int = 8
    test_url: str = "https://api64.ipify.org?format=json"


class BulkDeleteRegisteredReq(BaseModel):
    emails: Optional[list[str]] = None
    all: bool = False
    filter: str = "all"
    permanent: bool = False


class ExportRegisteredReq(BaseModel):
    format: str
    emails: Optional[list[str]] = None
    all: bool = False
    filter: str = "all"


class SaveMailConfigReq(BaseModel):
    model_config = {"extra": "allow"}
    mail_source: Optional[str] = None


class CrossInviteInspectReq(BaseModel):
    emails: list[str] = Field(default_factory=list)
    raw_text: str = ""
    proxy: str = ""
    proxy_pool: str = ""
    impersonate: str = "chrome142"
    lang: str = "ja"
    create_if_missing: bool = False
    save_external: bool = False
    auto_pool_own_code: bool = False


class CrossInviteStartReq(BaseModel):
    mode: str = "ring"                # "ring" | "target" | "pool"
    emails: list[str] = Field(default_factory=list)
    raw_text: str = ""
    target_codes_text: str = ""
    target_emails: list[str] = Field(default_factory=list)
    target_raw_text: str = ""
    seed_code: str = ""
    proxy: str = ""
    proxy_pool: str = ""
    impersonate: str = "chrome142"
    lang: str = "ja"
    delay_seconds: float = 1.5
    concurrency: int = 8
    include_all_unredeemed: bool = False
    auto_pool_own_code: bool = True
    save_external: bool = True
    nordvpn_rotate: bool = False
    nordvpn_countries: str = "TW,HK,NZ"
    vpn_provider: str = "nordvpn"
    pia_regions: str = "taiwan,tw-streaming-optimized"
    max_per_ip: int = 40


# ════════════════════════ 统计与健康检查 ════════════════════════


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "stats": db.stats(),
        "invites": db.invite_stats(),
        "registered": db.registered_stats(),
    }


@app.get("/api/stats")
def api_stats():
    return {
        "ok": True,
        "stats": db.stats(),
        "invites": db.invite_stats(),
        "registered": db.registered_stats(),
    }


# ════════════════════════ 邮箱池管理 ════════════════════════


@app.post("/api/import")
def api_import(req: ImportReq):
    try:
        result = db.import_accounts(req.text, kind=req.kind)
    except ImportValidationError as e:
        return JSONResponse(
            status_code=422,
            content={"ok": False, "message": str(e), "errors": e.errors},
        )
    except MailProviderError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, **result, "stats": db.stats()}


@app.post("/api/import/icloud_local")
def api_import_icloud_local(req: SyncLocalIcloudReq):
    """一键从本地 icloud 服务 (4173) 同步 unused 隐藏邮箱到号池。"""
    try:
        from import_icloud import sync_icloud_to_muse
        res = sync_icloud_to_muse(limit=req.limit)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(500, f"同步本地 iCloud 邮箱失败: {e}")
    return {"ok": True, **res, "stats": db.stats()}


@app.get("/api/accounts")
def api_accounts(status: str = "", limit: int = 50, offset: int = 0, kind: str = ""):
    items = db.list_accounts(status=status, limit=limit, offset=offset, kind=kind)
    total = db.count_accounts(status=status, kind=kind)
    return {
        "ok": True,
        "items": items,
        "total": total,
        "by_kind": db.stats_by_kind(),
    }


@app.delete("/api/accounts/{email}")
def api_delete_account(email: str):
    if not db.delete_account(email):
        raise HTTPException(404, "not found")
    return {"ok": True}


@app.post("/api/accounts/bulk_delete")
def api_bulk_delete(req: BulkDeleteReq):
    if req.status:
        n = db.delete_accounts_by_status(req.status)
        return {"ok": True, "deleted": n, "by": "status", "stats": db.stats()}
    if req.emails:
        n = db.delete_accounts_by_emails(req.emails)
        return {"ok": True, "deleted": n, "by": "emails", "stats": db.stats()}
    raise HTTPException(400, "需要 status 或 emails")


@app.post("/api/accounts/reset_failed")
def api_reset_failed():
    n = db.reset_failed_to_available()
    return {"ok": True, "reset": n, "stats": db.stats()}


@app.post("/api/accounts/reset/{email}")
def api_reset_account(email: str):
    if not db.reset_to_available(email):
        raise HTTPException(404, f"邮箱 {email} 不存在")
    return {"ok": True, "email": email}


@app.post("/api/accounts/bulk_reset")
def api_bulk_reset(req: BulkResetReq):
    if not req.emails:
        raise HTTPException(400, "emails 不能为空")
    n = db.bulk_reset_to_available(req.emails)
    return {"ok": True, "reset": n, "stats": db.stats()}


@app.post("/api/accounts/release_stale")
def api_release_stale(stale_seconds: int = 1800):
    n = db.release_stale_in_use(stale_seconds=stale_seconds)
    return {"ok": True, "released": n, "stats": db.stats()}


# ════════════════════════ 邀请码池管理 ════════════════════════


@app.get("/api/invites")
def api_list_invites(status: str = "", limit: int = 50, offset: int = 0):
    return {
        "ok": True,
        "items": db.list_invite_codes(status=status, limit=limit, offset=offset),
        "total": db.count_invite_codes(status=status),
        "stats": db.invite_stats(),
    }


@app.get("/api/invites/stats")
def api_invite_stats():
    return {"ok": True, "stats": db.invite_stats()}


@app.post("/api/invites/import")
def api_import_invites(req: InviteImportReq):
    if not (req.text or "").strip():
        raise HTTPException(400, "请输入邀请码")
    res = db.import_invite_codes(req.text, max_uses=req.max_uses, source="manual")
    return {"ok": True, **res, "stats": db.invite_stats()}


@app.post("/api/invites/bulk_delete")
def api_delete_invites(req: InviteBulkDeleteReq):
    n = db.delete_invite_codes(codes=req.codes, status=req.status)
    return {"ok": True, "deleted": n, "stats": db.invite_stats()}


@app.post("/api/invites/reset")
def api_reset_invites(req: InviteResetReq):
    n = db.reset_invite_codes(codes=req.codes)
    return {"ok": True, "reset": n, "stats": db.invite_stats()}


# ════════════════════════ 代理连通性测试 ════════════════════════


@app.post("/api/proxy/test")
def api_proxy_test(req: ProxyTestReq):
    from http_client import create_http_session

    timeout = max(1, min(int(req.timeout or 8), 60))
    test_url = (req.test_url or "https://api64.ipify.org?format=json").strip()
    proxies = [p.strip() for p in (req.proxies or []) if p and p.strip()]
    if not proxies:
        raise HTTPException(400, "proxies 不能为空")

    def _test_one(proxy: str):
        t0 = time.perf_counter()
        sess = None
        try:
            sess = create_http_session(proxy=proxy, impersonate="chrome142")
            resp = sess.get(test_url, timeout=timeout)
            latency = int((time.perf_counter() - t0) * 1000)
            if resp.status_code != 200:
                return {"ok": False, "latency_ms": latency, "error": f"HTTP {resp.status_code}"}
            try:
                ip = resp.json().get("ip", "")
            except Exception:
                ip = (resp.text or "").strip()[:64]
            return {"ok": True, "latency_ms": latency, "ip": ip}
        except Exception as e:
            latency = int((time.perf_counter() - t0) * 1000)
            return {"ok": False, "latency_ms": latency, "error": str(e)[:140]}
        finally:
            if sess is not None:
                try:
                    sess.close()
                except Exception:
                    pass

    results = {}
    with ThreadPoolExecutor(max_workers=min(20, len(proxies))) as ex:
        for proxy, res in zip(proxies, ex.map(_test_one, proxies)):
            results[proxy] = res
    return {"ok": True, "results": results}


# ════════════════════════ 单次注册与 SSE 流 ════════════════════════


@app.post("/api/register")
def api_register(req: RegisterReq):
    mail_source = db.get_setting("mail_source", db.DEFAULT_MAIL_SOURCE)
    try:
        provider_cls = get_provider_class(mail_source)
    except MailProviderError as e:
        raise HTTPException(400, str(e))

    if not provider_cls.pooled:
        account = {
            "email": f"{mail_source}_placeholder_{int(time.time())}@placeholder.local",
            "password": "",
            "client_id": "",
            "refresh_token": "",
            "relay_url": "",
            "kind": mail_source,
        }
    elif req.email:
        account = db.claim_account(req.email)
        if not account:
            raise HTTPException(400, f"邮箱 {req.email} 不可用（不存在 / 正在使用 / 已完成）")
        if (account.get("kind") or db.DEFAULT_MAIL_SOURCE) != mail_source:
            db.release_unused(account["email"])
            raise HTTPException(
                400,
                f"{req.email} 是 {account.get('kind')} 类型，当前邮箱来源设为 {mail_source}，请先切换邮箱来源",
            )
    else:
        account = db.claim_next(kind=mail_source)
        if not account:
            raise HTTPException(
                400,
                f"号池中没有可用的 {provider_cls.display_name} 邮箱；请先去「导入邮箱」添加",
            )

    options = req.model_dump()
    run_id = registrar.start_registration(account, options)
    logger.info(f"[run] {run_id} -> {account['email']} (mail_source={mail_source})")
    return {"ok": True, "run_id": run_id, "email": account["email"]}


@app.get("/api/runs/{run_id}/stream")
async def api_stream(run_id: str, request: Request):
    q = registrar.get_run_queue(run_id)
    if q is None:
        raise HTTPException(404, "run_id not found or finished")

    async def event_gen():
        loop = asyncio.get_event_loop()
        try:
            while True:
                if await request.is_disconnected():
                    break
                msg = await loop.run_in_executor(None, _safe_get, q)
                if msg is None:
                    yield "event: end\ndata: {}\n\n"
                    break
                if not msg:
                    yield ": heartbeat\n\n"
                    continue
                if msg.startswith("__EVENT__:"):
                    yield f"event: status\ndata: {msg[len('__EVENT__:'):]}\n\n"
                else:
                    yield f"event: log\ndata: {json.dumps({'line': msg}, ensure_ascii=False)}\n\n"
        finally:
            registrar.remove_run_queue(run_id)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


def _safe_get(q):
    try:
        return q.get(timeout=45)
    except Exception:
        return ""


@app.get("/api/runs")
def api_runs(limit: int = 50):
    return {"ok": True, "items": db.list_runs(limit=limit)}


# ════════════════════════ 注册结果、测活、补兑与导出 ════════════════════════


@app.get("/api/registered")
def api_registered(limit: int = 20, offset: int = 0, filter: str = "all"):
    items = db.list_registered(limit=limit, offset=offset, filter_rt=filter)
    total = db.count_registered(filter_rt=filter)
    return {
        "ok": True,
        "items": items,
        "total": total,
        "summary": db.registered_stats(),
    }


@app.get("/api/registered/emails")
def api_registered_emails(filter: str = "all"):
    data = db.list_registered_emails(filter_rt=filter)
    return {"ok": True, **data, "total": len(data["emails"])}


@app.get("/api/registered/export/formats")
def api_export_formats():
    return {"ok": True, "formats": export_formats.list_formats()}


@app.post("/api/registered/export")
def api_export_registered(req: ExportRegisteredReq):
    fmt = export_formats.get_format(req.format)
    if fmt is None:
        raise HTTPException(400, f"未知导出格式: {req.format}")

    if req.all:
        rows = db.list_registered_full(limit=100000, filter_rt=req.filter or "all")
    elif req.emails:
        rows = db.list_registered_by_emails(req.emails)
    else:
        raise HTTPException(400, "需要 emails 或 all=true")

    base = {
        "ok": True,
        "count": len(rows),
        "filename": fmt.filename,
        "label": fmt.label,
        "mode": fmt.mode,
        "mime": fmt.mime,
        "emails": [(r.get("email") or "") for r in rows],
    }

    if fmt.mode == "download":
        blob = export_formats.render_bytes(rows, fmt)
        return {**base, "b64": base64.b64encode(blob).decode("ascii"), "size": len(blob)}

    return {**base, "text": export_formats.render_text(rows, fmt)}


@app.post("/api/registered/check_live")
def api_check_live(req: CheckLiveReq):
    """Kiểm tra hàng loạt tình trạng sống / bị xác minh (Checkpoint) / hết hạn của tài khoản trong Kho Muse."""
    from concurrent.futures import ThreadPoolExecutor

    if req.all:
        emails = list(db.list_registered_emails(filter_rt=req.filter or "all").get("emails") or [])
    else:
        emails = [str(e).strip() for e in (req.emails or []) if str(e).strip()]
    if not emails:
        raise HTTPException(400, "Chưa chọn tài khoản nào để kiểm tra")

    proxy = (req.proxy or "").strip() or None
    checked_at = time.time()
    workers = max(1, min(20, int(req.concurrency or 10)))

    creds: dict[str, Optional[dict]] = {em: db.get_registered(em) for em in emails}

    def _probe(em: str) -> tuple[str, dict]:
        cred = creds.get(em)
        if not cred:
            return em, {"status": "not_found", "label": "Không tìm thấy"}
        try:
            info = check_account_live(cred, proxy=proxy, fetch_own_code=req.fetch_own_code)
            return em, info
        except Exception as exc:
            logger.warning(f"[check_live] {em} lỗi kiểm tra: {exc}")
            return em, {"status": "error", "label": "Lỗi mạng"}

    results: dict[str, dict] = {}
    pooled_new = 0
    counts = {"live": 0, "checkpoint": 0, "forbidden": 0, "token_invalid": 0, "error": 0}

    with ThreadPoolExecutor(max_workers=min(workers, len(emails))) as pool:
        for em, info in pool.map(_probe, emails):
            results[em] = info
            st = info.get("status") or "error"
            if st in counts:
                counts[st] += 1
            else:
                counts["error"] += 1

            own = info.get("own_code") or ""
            invite_meta = info.get("invite_info") or {}
            if st not in ("not_found", "no_session", "error"):
                db_payload = {"status": st, "label": info.get("label") or st, "checked_at": checked_at}
                if info.get("checkpoint_url"):
                    db_payload["checkpoint_url"] = info["checkpoint_url"]
                db.update_live_check(
                    em,
                    db_payload,
                    own_code=own,
                    invite_info=invite_meta,
                )
                if own and req.auto_pool_own_code:
                    r_imp = db.import_invite_codes([own], max_uses=30, source=f"check:{em}")
                    pooled_new += int(r_imp.get("inserted") or 0)

    return {
        "ok": True,
        "results": results,
        "pooled_new": pooled_new,
        "total_checked": len(emails),
        "summary": counts,
    }


@app.post("/api/registered/redeem")
def api_redeem_registered(req: RedeemAccountReq):
    """对已注册但尚未兑换邀请码的账号执行 wake_vm + redeem + scratch_code。"""
    if not req.emails:
        raise HTTPException(400, "emails 不能为空")
    proxy = (req.proxy or "").strip() or None
    mode = (req.redeem_mode or "pool").strip().lower()
    fixed_code = (req.invite_code or "").strip()
    if mode == "single" and not fixed_code:
        raise HTTPException(400, "指定兑换模式下请填写邀请码")

    details = {}
    ok_count = 0
    fail_count = 0
    harvested = []

    for email in req.emails:
        cred = db.get_registered(email)
        if not cred:
            details[email] = {"ok": False, "reason": "not_found"}
            fail_count += 1
            continue

        code = fixed_code if mode == "single" else db.claim_invite_code()
        if not code:
            details[email] = {"ok": False, "reason": "no_available_invite_code"}
            fail_count += 1
            continue

        try:
            res = redeem_registered_account(cred, code, proxy=proxy)
        except Exception as e:
            if mode == "pool":
                db.finish_invite_code(code, False, "network_error")
            details[email] = {"ok": False, "reason": str(e)[:120]}
            fail_count += 1
            continue

        if mode == "pool":
            db.finish_invite_code(code, res["ok"] and res["reason"] == "redeemed", res["reason"])

        if res["ok"]:
            ok_count += 1
            own = res.get("own_code") or ""
            db.update_redemption(
                email,
                status="redeemed",
                used_code=code,
                own_code=own,
                session_token=res.get("session_token") or "",
                vm_id=res.get("vm_id") or "",
                invite_info=res.get("invite_info"),
            )
            db.mark_done(email)
            if own:
                harvested.append(own)
                if req.auto_pool_own_code:
                    db.import_invite_codes([own], max_uses=30, source=f"redeem:{email}")
            details[email] = {"ok": True, "reason": res["reason"], "own_code": own}
        else:
            fail_count += 1
            details[email] = {"ok": False, "reason": res["reason"]}

    return {
        "ok": True,
        "redeemed": ok_count,
        "failed": fail_count,
        "harvested_codes": harvested,
        "details": details,
    }


@app.get("/api/registered/{email}")
def api_registered_one(email: str):
    row = db.get_registered(email)
    if not row:
        raise HTTPException(404, "not found")
    return {"ok": True, "data": row}


@app.delete("/api/registered/{email}")
def api_delete_registered(email: str, permanent: bool = False):
    ok = db.delete_registered(email) if permanent else db.trash_registered(email)
    if not ok:
        raise HTTPException(404, "not found")
    return {"ok": True, "permanent": permanent}


@app.post("/api/registered/bulk_delete")
def api_bulk_delete_registered(req: BulkDeleteRegisteredReq):
    if req.permanent:
        if req.all:
            n = db.empty_trash() if req.filter == "trash" else db.delete_all_registered()
            return {"ok": True, "deleted": n, "by": "all", "permanent": True}
        if req.emails:
            n = db.delete_registered_by_emails(req.emails)
            return {"ok": True, "deleted": n, "by": "emails", "permanent": True}
        raise HTTPException(400, "需要 emails 或 all=true")
    if req.all:
        n = db.trash_registered_by_filter(req.filter or "all")
        return {"ok": True, "deleted": n, "trashed": n, "by": "all", "permanent": False}
    if req.emails:
        n = db.trash_registered_by_emails(req.emails)
        return {"ok": True, "deleted": n, "trashed": n, "by": "emails", "permanent": False}
    raise HTTPException(400, "需要 emails 或 all=true")


@app.post("/api/registered/restore")
def api_restore_registered(req: BulkDeleteRegisteredReq):
    if req.all:
        n = db.restore_all_registered()
        return {"ok": True, "restored": n, "by": "all"}
    if req.emails:
        n = db.restore_registered_by_emails(req.emails)
        return {"ok": True, "restored": n, "by": "emails"}
    raise HTTPException(400, "需要 emails 或 all=true")


@app.post("/api/registered/empty_trash")
def api_empty_trash():
    n = db.empty_trash()
    return {"ok": True, "deleted": n}


# ════════════════════════ 邮箱来源配置 ════════════════════════


@app.get("/api/mail/providers")
def api_mail_providers(pooled_only: bool = False):
    return {
        "ok": True,
        "providers": list_pooled_providers() if pooled_only else list_providers(),
        "current": db.get_setting("mail_source", db.DEFAULT_MAIL_SOURCE),
    }


@app.get("/api/settings/mail")
def api_get_mail_config():
    return {"ok": True, "config": db.get_mail_config()}


@app.post("/api/settings/mail")
def api_save_mail_config(req: SaveMailConfigReq):
    try:
        db.save_mail_config(req.model_dump(exclude_none=True))
    except MailProviderError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "config": db.get_mail_config()}


@app.post("/api/settings/mail/test")
def api_test_mail():
    mail_source = db.get_setting("mail_source", db.DEFAULT_MAIL_SOURCE)
    try:
        provider_cls = get_provider_class(mail_source)
    except MailProviderError as e:
        raise HTTPException(400, str(e))

    if provider_cls.pooled:
        raise HTTPException(
            400,
            f"{provider_cls.display_name} 属于号池类型，导入时自动校验格式，无需单独测试全局连通性",
        )

    try:
        provider = create_mail_provider(mail_source, db.get_mail_settings())
        result = provider.self_test()
    except Exception as e:
        raise HTTPException(500, f"测试失败: {e}")

    if not result.get("ok"):
        raise HTTPException(500, result.get("message") or "连接失败")
    return {"ok": True, "message": result.get("message", "连接成功")}


# ════════════════════════ 自动批量调度 ════════════════════════


@app.post("/api/auto/start")
def api_auto_start(req: AutoLoopStartReq):
    res = AUTO_LOOP.start(req.model_dump())
    if not res.get("ok"):
        raise HTTPException(400, res.get("error", "启动失败"))
    return res


@app.post("/api/auto/pause")
def api_auto_pause():
    res = AUTO_LOOP.pause()
    if not res.get("ok"):
        raise HTTPException(400, res.get("error", "暂停失败"))
    return res


@app.post("/api/auto/resume")
def api_auto_resume():
    res = AUTO_LOOP.resume()
    if not res.get("ok"):
        raise HTTPException(400, res.get("error", "恢复失败"))
    return res


@app.post("/api/auto/stop")
def api_auto_stop():
    res = AUTO_LOOP.stop()
    if not res.get("ok"):
        raise HTTPException(400, res.get("error", "停止失败"))
    return res


@app.get("/api/auto/status")
def api_auto_status():
    return {"ok": True, **AUTO_LOOP.status()}


@app.get("/api/nordvpn/status")
def api_nordvpn_status():
    info = nordvpn.get_exit_info()
    countries = nordvpn.DEFAULT_COUNTRIES
    mem = nordvpn._load_nord_memory()
    pia_mem = piavpn._load_pia_memory()
    now = time.time()
    bad_nodes = nordvpn._prune_bad_map(mem.get("bad_nodes") or {}, now)
    bad_ips = nordvpn._prune_bad_map(mem.get("bad_ips") or {}, now)
    pia_bad_ips = nordvpn._prune_bad_map(pia_mem.get("bad_ips") or {}, now)
    return {
        "ok": bool(info.get("ip")),
        "exit": info,
        "pool_counts": {cc: len(nordvpn.STATIC_NODES[cc]) for cc in countries},
        "bad_nodes_count": len(bad_nodes),
        "bad_ips_count": len(bad_ips),
        "pia_installed": bool(piavpn.find_pia_exe()),
        "pia_bad_ips_count": len(pia_bad_ips),
        "pia_regions": piavpn.AVAILABLE_PIA_REGIONS,
    }


@app.post("/api/nordvpn/reset_bad")
def api_nordvpn_reset_bad():
    nordvpn.reset_nord_memory()
    piavpn.reset_pia_memory()
    return {"ok": True}


@app.get("/api/nordvpn/stats")
def api_nordvpn_stats(limit: int = 100):
    return {"ok": True, **db.get_ip_stats(limit=limit)}


@app.post("/api/nordvpn/stats/clear")
def api_nordvpn_stats_clear():
    return {"ok": True, **db.clear_ip_stats()}


@app.post("/api/nordvpn/rotate")
def api_nordvpn_rotate(req: NordRotateReq):
    prov = (req.provider or "nordvpn").strip().lower()
    try:
        if prov == "pia":
            regions = piavpn.parse_regions(req.pia_regions)
            rotator = piavpn.PIARotator(regions)
            cur = nordvpn.get_exit_info()
            if cur.get("ip"):
                rotator.state.ip = cur["ip"]
            st = rotator.rotate_next()
            db.log_nord_switch(st.node, st.ip, st.cc, st.city, "Đổi PIA thủ công trên UI")
            return {
                "ok": True,
                "provider": "pia",
                "node": st.node,
                "ip": st.ip,
                "cc": st.cc,
                "city": st.city,
            }
        countries = nordvpn.parse_countries(req.countries)
        rotator = nordvpn.NordVPNRotator(countries, live_fetch=True)
        cur = nordvpn.get_exit_info()
        if cur.get("ip"):
            rotator.state.ip = cur["ip"]
        st = rotator.rotate_next()
        db.log_nord_switch(st.node, st.ip, st.cc, st.city, "Đổi thủ công trên UI")
        return {
            "ok": True,
            "provider": "nordvpn",
            "node": st.node,
            "ip": st.ip,
            "cc": st.cc,
            "city": st.city,
        }
    except Exception as exc:
        raise HTTPException(500, str(exc))


@app.post("/api/pia/disconnect")
def api_pia_disconnect():
    piavpn.disconnect_pia(max_wait=10.0)
    return {"ok": True, "exit": nordvpn.get_exit_info(fast=True)}


@app.get("/api/auto/stream")
async def api_auto_stream(request: Request):
    q = AUTO_LOOP.subscribe()

    async def gen():
        loop = asyncio.get_event_loop()
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await loop.run_in_executor(None, lambda: q.get(timeout=30))
                except Exception:
                    yield ": heartbeat\n\n"
                    continue
                if msg is None:
                    break
                kind = msg.get("kind", "state")
                data = msg.get("data", {})
                yield f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        finally:
            AUTO_LOOP.unsubscribe(q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


class ZioConfigReq(BaseModel):
    auto_rotate: Optional[bool] = None
    wait_cooldown: Optional[bool] = None
    token: Optional[str] = None
    bindings: Optional[dict[str, str]] = None


class ZioImportOpenReq(BaseModel):
    keys_text: str
    protocol: str = "http"


class ZioRotateReq(BaseModel):
    target_or_proxy: str
    wait_cooldown: bool = True


class ZioGbPackagesReq(BaseModel):
    token: str = ""
    state: str = "all"


class ZioGbSubProxiesReq(BaseModel):
    token: str = ""
    uid: str
    country_code: str = ""


class ZioGbCreateSubReq(BaseModel):
    token: str = ""
    uid: str
    country_code: str = "jp"
    quantity: int = 5
    city_code: str = "random"
    protocol: str = "http"
    stick_ip_minutes: int = 5


@app.get("/api/zioproxy/config")
def api_zio_get_config():
    return {"ok": True, **zioproxy.get_config()}


@app.post("/api/zioproxy/config")
def api_zio_save_config(req: ZioConfigReq):
    cfg = zioproxy.save_config(req.model_dump(exclude_none=True))
    return {"ok": True, **cfg}


@app.post("/api/zioproxy/import_open")
def api_zio_import_open(req: ZioImportOpenReq):
    lines = [
        ln.strip()
        for ln in (req.keys_text or "").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    if not lines:
        raise HTTPException(400, "Vui lòng nhập ít nhất 1 systemKey hoặc link ZiOProxy")

    proxies = []
    new_bindings = {}
    errors = []
    for idx, ln in enumerate(lines, start=1):
        try:
            res = zioproxy.fetch_open_proxy(ln, protocol=req.protocol)
            px_line = res["proxy_line"]
            proxies.append(px_line)
            new_bindings[px_line] = res["rotate_target"]
        except Exception as exc:
            errors.append({"line": idx, "input": ln[:60], "error": str(exc)})

    bindings = zioproxy.merge_bindings(new_bindings) if new_bindings else zioproxy.get_config()["bindings"]
    return {
        "ok": len(proxies) > 0,
        "proxies": proxies,
        "bindings": bindings,
        "errors": errors,
    }


@app.post("/api/zioproxy/rotate")
def api_zio_rotate(req: ZioRotateReq):
    raw = (req.target_or_proxy or "").strip()
    if not raw:
        raise HTTPException(400, "Thiếu proxy hoặc key/URL cần đổi IP")
    target = zioproxy.get_rotate_target(raw) or raw
    try:
        res = zioproxy.rotate_open_ip(target, wait_cooldown=req.wait_cooldown)
        return res
    except zioproxy.ZioProxyError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/zioproxy/gb/packages")
def api_zio_gb_packages(req: ZioGbPackagesReq):
    try:
        if (req.token or "").strip() and req.token.strip() != "***":
            zioproxy.save_config({"token": req.token.strip()})
        return zioproxy.list_rotating_packages(req.token, state=req.state)
    except zioproxy.ZioProxyError as exc:
        raise HTTPException(exc.status_code or 400, str(exc))


@app.post("/api/zioproxy/gb/sub_proxies")
def api_zio_gb_sub_proxies(req: ZioGbSubProxiesReq):
    try:
        items = zioproxy.list_gb_sub_proxies(req.token, req.uid, country_code=req.country_code)
        return {"ok": True, "items": items}
    except zioproxy.ZioProxyError as exc:
        raise HTTPException(exc.status_code or 400, str(exc))


@app.post("/api/zioproxy/gb/create_sub_proxies")
def api_zio_gb_create_sub_proxies(req: ZioGbCreateSubReq):
    try:
        items = zioproxy.create_gb_sub_proxies(
            req.token,
            req.uid,
            country_code=req.country_code,
            quantity=req.quantity,
            protocol=req.protocol,
            stick_ip_minutes=req.stick_ip_minutes,
        )
        return {"ok": True, "items": items}
    except zioproxy.ZioProxyError as exc:
        raise HTTPException(exc.status_code or 400, str(exc))


# ════════════════════════ Mời nhau nhận thưởng Token ════════════════════════


@app.post("/api/cross_invite/inspect")
def api_cross_invite_inspect(req: CrossInviteInspectReq):
    try:
        return inspect_accounts_invite(**req.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/cross_invite/start")
def api_cross_invite_start(req: CrossInviteStartReq):
    res = CROSS_INVITE.start(req.model_dump())
    if not res.get("ok"):
        raise HTTPException(400, res.get("error", "Không thể khởi chạy mời nhau"))
    return res


@app.post("/api/cross_invite/stop")
def api_cross_invite_stop():
    res = CROSS_INVITE.stop()
    if not res.get("ok"):
        raise HTTPException(400, res.get("error", "Không thể dừng"))
    return res


@app.get("/api/cross_invite/status")
def api_cross_invite_status():
    return {"ok": True, **CROSS_INVITE.snapshot()}


@app.get("/api/cross_invite/stream")
async def api_cross_invite_stream(request: Request):
    q = CROSS_INVITE.subscribe()

    async def gen():
        loop = asyncio.get_event_loop()
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await loop.run_in_executor(None, lambda: q.get(timeout=30))
                except Exception:
                    yield ": heartbeat\n\n"
                    continue
                if msg is None:
                    break
                kind = msg.get("kind", "state")
                data = msg.get("data", {})
                yield f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        finally:
            CROSS_INVITE.unsubscribe(q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


class UpdateConfigReq(BaseModel):
    repo: str = ""
    branch: str = "main"
    token: Optional[str] = None
    auto_update: Optional[bool] = None


class UpdateApplyReq(BaseModel):
    restart: bool = True


@app.get("/api/system/version")
def api_system_version():
    cfg = updater.get_update_config()
    return {
        "ok": True,
        "version": updater.current_version(),
        "sha": updater.current_sha(),
        "supervisor": updater.has_supervisor(),
        **cfg,
    }


@app.post("/api/system/update/config")
def api_system_update_config(req: UpdateConfigReq):
    try:
        cfg = updater.save_update_config(req.repo, req.branch, req.token, req.auto_update)
        return {"ok": True, **cfg}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/system/update/check")
def api_system_update_check():
    return updater.check_for_updates()


@app.post("/api/system/update/apply")
def api_system_update_apply(req: UpdateApplyReq):
    try:
        res = updater.apply_update()
    except Exception as exc:
        raise HTTPException(500, str(exc))
    will_restart = bool(req.restart)
    if will_restart:
        updater.schedule_self_restart(delay_s=0.6)
    return {**res, "will_restart": will_restart}


# ════════════════════════ 静态资源 ════════════════════════


@app.get("/")
def root():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("webui.app:app", host="127.0.0.1", port=8766, reload=False)

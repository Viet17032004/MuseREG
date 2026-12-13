"""Muse 全自动批量调度控制器（对齐 musepy/runner.py 调度语义）。

核心调度特性：
- Worker 独占 sticky 代理（claim / release）：不抢其他 worker 的代理，池耗尽才共享。
- max_per_ip：按每个代理的验证成功数计数（默认 6），达上限自动释放并切换其他代理。
- pre-send 传输失败换代理重试：在发出 OTP 前（ip_check / bootstrap / restart）遇到网络失败，
  零副作用释放坏代理、标记内存黑名单，同邮箱换代理重试最多 3 次，不浪费邮箱。
- stop_on_reject（默认开启）：遇到 region_waitlist（地区受限，账号已保留）、server_rejected、
  OTP 超时或邀请码耗尽时自动暂停整批并推送告警横幅，防止烧号；用户排查后可随时点击恢复。
"""
from __future__ import annotations

import logging
import queue
import random
import threading
import time
from typing import Optional

from mail_providers import MailProviderError, get_provider_class
from musepy.runner import proxy_endpoint

from . import db, nordvpn, piavpn, registrar, zioproxy

logger = logging.getLogger("auto_loop")


class AutoLoopState:
    STOPPED = "stopped"
    RUNNING = "running"
    PAUSED = "paused"


def _parse_proxy_pool(text: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for line in (text or "").splitlines():
        s = line.strip()
        if s and not s.startswith("#") and s not in seen:
            seen.add(s)
            out.append(s)
    return out


class AutoLoopController:
    def __init__(self):
        self._lock = threading.RLock()
        self._state = AutoLoopState.STOPPED
        self._manage_thread: Optional[threading.Thread] = None
        self._workers: list[threading.Thread] = []
        self._options: dict = {}
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()

        self._started_at: float = 0.0
        self._registered_ok = 0
        self._registered_waitlist = 0
        self._registered_fail = 0
        self._ip_switches = 0

        self._worker_status: dict[int, dict] = {}
        self._last_message = ""
        self._subscribers: list[queue.Queue] = []

        self._proxy_pool: list[str] = []
        self._proxy_claims: set[str] = set()
        self._pool_bad: set[str] = set()
        self._concurrency: int = 1
        self._max_per_ip: int = 6
        self._target_count: int = 0
        self._stop_on_reject: bool = True

        self._vpn_provider: str = "nordvpn"
        self._nordvpn_rotate: bool = False
        self._nordvpn_countries: list[str] = list(nordvpn.DEFAULT_COUNTRIES)
        self._pia_regions: list[str] = list(piavpn.DEFAULT_PIA_REGIONS)
        self._nord_rotator: Optional[object] = None
        self._nord_hist_id: int = 0
        self._nord_node_ok: int = 0
        self._nord_epoch: int = 0
        self._nord_in_flight: int = 0
        self._nord_rotate_needed: bool = False
        self._nord_rotate_reason: str = ""
        self._nord_rotating: bool = False
        self._nord_consecutive_empty: int = 0
        self._nord_ready = threading.Event()
        self._nord_ready.set()
        self._nord_drained = threading.Event()
        self._nord_drained.set()

    def start(self, options: dict) -> dict:
        with self._lock:
            if self._state in (AutoLoopState.RUNNING, AutoLoopState.PAUSED):
                return {"ok": False, "error": f"已经在运行中 (state={self._state})"}

            self._stop_event.clear()
            self._pause_event.clear()
            self._options = dict(options or {})
            self._state = AutoLoopState.RUNNING
            self._started_at = time.time()
            self._registered_ok = 0
            self._registered_waitlist = 0
            self._registered_fail = 0
            self._ip_switches = 0
            self._worker_status.clear()
            self._proxy_claims.clear()
            self._pool_bad.clear()

            self._concurrency = max(1, min(20, int(self._options.get("concurrency") or 1)))
            self._max_per_ip = max(1, int(self._options.get("max_per_ip") or 6))
            self._target_count = max(0, int(self._options.get("target_count") or 0))
            self._stop_on_reject = bool(self._options.get("stop_on_reject", True))
            self._proxy_pool = _parse_proxy_pool(self._options.get("proxy_pool") or "")
            vpn_prov = str(self._options.get("vpn_provider") or "nordvpn").strip().lower()
            if vpn_prov not in ("nordvpn", "pia"):
                vpn_prov = "nordvpn"
            self._vpn_provider = vpn_prov
            self._nordvpn_rotate = bool(
                self._options.get("nordvpn_rotate", False)
                or self._options.get("pia_rotate", False)
            )
            self._nordvpn_countries = nordvpn.parse_countries(
                self._options.get("nordvpn_countries")
            )
            self._pia_regions = piavpn.parse_regions(
                self._options.get("pia_regions")
            )
            self._nord_rotator = None
            self._nord_hist_id = 0
            self._nord_node_ok = 0
            self._nord_epoch = 0
            self._nord_in_flight = 0
            self._nord_rotate_needed = False
            self._nord_rotate_reason = ""
            self._nord_rotating = False
            self._nord_consecutive_empty = 0
            self._nord_ready.set()
            self._nord_drained.set()
            if self._nordvpn_rotate and self._vpn_provider == "pia":
                mode_desc = f"PIA auto-rotate ({','.join(self._pia_regions)})"
            elif self._nordvpn_rotate:
                mode_desc = f"NordVPN auto-rotate ({','.join(self._nordvpn_countries)})"
            else:
                mode_desc = f"代理池={len(self._proxy_pool)}"
            self._last_message = (
                f"批量调度已启动 (并发={self._concurrency}, "
                f"{mode_desc}, max_per_ip={self._max_per_ip})"
            )

            self._manage_thread = threading.Thread(
                target=self._manage_loop, daemon=True, name="auto-loop-manage"
            )
            self._manage_thread.start()

        self._broadcast("state", self._snapshot())
        return {
            "ok": True,
            "state": self._state,
            "concurrency": self._concurrency,
            "proxy_pool_size": len(self._proxy_pool),
            "max_per_ip": self._max_per_ip,
            "target_count": self._target_count,
        }

    def pause(self) -> dict:
        with self._lock:
            if self._state != AutoLoopState.RUNNING:
                return {"ok": False, "error": f"当前状态={self._state}，无法暂停"}
            self._pause_event.set()
            self._state = AutoLoopState.PAUSED
            self._last_message = "已请求暂停（当前执行中的账号跑完后生效）"
        self._broadcast("state", self._snapshot())
        return {"ok": True, "state": self._state}

    def resume(self) -> dict:
        with self._lock:
            if self._state != AutoLoopState.PAUSED:
                return {"ok": False, "error": f"当前状态={self._state}，无法恢复"}
            # 恢复时清空内存坏代理表，允许用户修复代理后继续使用
            self._pool_bad.clear()
            self._nord_consecutive_empty = 0
            if self._nordvpn_rotate and self._nord_rotator is not None:
                st = self._nord_rotator.state
                if st.node or st.ip:
                    self._nord_rotator.mark_bad(st.node, st.ip)
                self._request_nordvpn_rotation_locked(
                    f"Tiếp tục chạy — bỏ qua IP cũ ({st.ip or st.node or 'NordVPN'}) để xoay node mới"
                )
            self._pause_event.clear()
            self._state = AutoLoopState.RUNNING
            self._last_message = "Đã tiếp tục chạy (đang chuyển sang IP mới...)" if self._nordvpn_rotate else "批量任务已恢复运行"
        self._broadcast("state", self._snapshot())
        return {"ok": True, "state": self._state}

    def stop(self) -> dict:
        with self._lock:
            if self._state == AutoLoopState.STOPPED:
                return {"ok": False, "error": "当前未在运行"}
            self._stop_event.set()
            self._pause_event.clear()
            self._nord_ready.set()
            self._nord_drained.set()
            self._last_message = "已请求停止（等待当前 worker 收尾）"
        self._broadcast("state", self._snapshot())
        return {"ok": True}

    def status(self) -> dict:
        return self._snapshot()

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=100)
        with self._lock:
            self._subscribers.append(q)
        try:
            q.put_nowait({"kind": "state", "data": self._snapshot()})
        except queue.Full:
            pass
        return q

    def unsubscribe(self, q: queue.Queue):
        with self._lock:
            try:
                self._subscribers.remove(q)
            except ValueError:
                pass

    # ──────────────────────── Sticky 代理调度 ────────────────────────

    def _pick_proxy(self, *, current: Optional[str] = None, avoid: Optional[str] = None) -> str:
        """对齐 musepy/runner.py 的独占 sticky 代理选择逻辑。"""
        with self._lock:
            if not self._proxy_pool:
                return (self._options.get("proxy") or "").strip()

            if current and current not in self._pool_bad and current != avoid:
                self._proxy_claims.add(current)
                return current

            free_candidates = [
                p for p in self._proxy_pool
                if p not in self._pool_bad and p not in self._proxy_claims and p != avoid
            ]
            if free_candidates:
                chosen = random.choice(free_candidates)
                self._proxy_claims.add(chosen)
                return chosen

            # 没有完全空闲且未 avoid 的，退而求其次找非 bad 的未占用行
            fallback_free = [
                p for p in self._proxy_pool
                if p not in self._pool_bad and p not in self._proxy_claims
            ]
            if fallback_free:
                chosen = random.choice(fallback_free)
                self._proxy_claims.add(chosen)
                return chosen

            # 池内代理少于并发 worker 数时共享非 bad 代理
            non_bad = [p for p in self._proxy_pool if p not in self._pool_bad]
            pool = non_bad or list(self._proxy_pool)
            chosen = random.choice(pool)
            logger.info(f"[auto_loop] 代理池已满载，共享代理节点: {proxy_endpoint(chosen)}")
            self._proxy_claims.add(chosen)
            return chosen

    def _release_proxy(self, line: Optional[str]) -> None:
        if not line:
            return
        with self._lock:
            self._proxy_claims.discard(line)

    def _try_rotate_zioproxy(self, worker_id: int, proxy_line: Optional[str]) -> bool:
        """Gọi API đổi IP của ZiOProxy nếu proxy_line có gắn rotate_target."""
        if not proxy_line:
            return False
        target = zioproxy.get_rotate_target(proxy_line)
        if not target:
            return False
        cfg = zioproxy.get_config()
        if not cfg.get("auto_rotate", True):
            return False

        with self._lock:
            self._last_message = f"worker-{worker_id}: Đang gọi ZiOProxy API đổi IP mới..."
        self._broadcast("state", self._snapshot())
        try:
            res = zioproxy.rotate_open_ip(
                target,
                wait_cooldown=bool(cfg.get("wait_cooldown", True)),
                stop_event=self._stop_event,
            )
            with self._lock:
                self._ip_switches += 1
                self._last_message = (
                    f"worker-{worker_id}: ZiOProxy đổi IP -> {res.get('ip') or 'IP mới'} "
                    f"({res.get('city') or 'OK'})"
                )
            logger.info(
                f"[auto_loop][W{worker_id}] ZiOProxy đổi IP thành công: "
                f"ip={res.get('ip')} city={res.get('city')}"
            )
            self._broadcast("state", self._snapshot())
            return True
        except Exception as exc:
            logger.warning(f"[auto_loop][W{worker_id}] ZiOProxy đổi IP thất bại: {exc}")
            return False

    # ──────────────────────── 状态与通知 ────────────────────────

    def _snapshot(self) -> dict:
        with self._lock:
            stats = db.stats()
            inv = db.invite_stats()
            workers_info = [
                {
                    "id": wid,
                    "email": info.get("email", ""),
                    "run_id": info.get("run_id", ""),
                    "proxy": proxy_endpoint(info.get("proxy", "")) or "直连",
                    "uses": info.get("uses", 0),
                    "started_at": info.get("started_at", 0),
                }
                for wid, info in sorted(self._worker_status.items())
            ]
            return {
                "state": self._state,
                "started_at": self._started_at,
                "elapsed": (time.time() - self._started_at) if self._started_at else 0,
                "registered_ok": self._registered_ok,
                "registered_waitlist": self._registered_waitlist,
                "registered_fail": self._registered_fail,
                "ip_switches": self._ip_switches,
                "max_per_ip": self._max_per_ip,
                "target_count": self._target_count,
                "remaining": (
                    max(0, self._target_count - self._registered_ok)
                    if self._target_count else None
                ),
                "concurrency": self._concurrency,
                "proxy_pool_size": len(self._proxy_pool),
                "stop_on_reject": self._stop_on_reject,
                "nordvpn": {
                    "enabled": self._nordvpn_rotate,
                    "provider": self._vpn_provider,
                    "countries": list(self._nordvpn_countries),
                    "regions": list(self._pia_regions),
                    "node": self._nord_rotator.state.node if self._nord_rotator else "",
                    "ip": self._nord_rotator.state.ip if self._nord_rotator else "",
                    "cc": self._nord_rotator.state.cc if self._nord_rotator else "",
                    "city": self._nord_rotator.state.city if self._nord_rotator else "",
                    "node_ok": self._nord_node_ok,
                    "pool_size": self._nord_rotator.pool_size if self._nord_rotator else 0,
                    "rotating": self._nord_rotating,
                },
                "workers": workers_info,
                "last_message": self._last_message,
                "pool_stats": stats,
                "invite_stats": inv,
            }

    def _broadcast(self, kind: str, data):
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait({"kind": kind, "data": data})
            except queue.Full:
                pass

    def _trigger_pause_alert(self, reason: str):
        should_emit = False
        with self._lock:
            if self._state == AutoLoopState.RUNNING:
                self._pause_event.set()
                self._state = AutoLoopState.PAUSED
                self._last_message = reason
                should_emit = True
        if should_emit:
            logger.warning(f"[auto_loop] 触发停批保护暂停: {reason}")
            self._broadcast("circuit_break", {"reason": reason})
            self._broadcast("state", self._snapshot())

    def _check_target_reached(self) -> bool:
        with self._lock:
            if self._target_count and self._registered_ok >= self._target_count:
                if not self._stop_event.is_set():
                    self._stop_event.set()
                    self._last_message = (
                        f"🎯 已达成目标 {self._target_count} 个账号，自动停止 "
                        f"(成功 {self._registered_ok} / 受限 {self._registered_waitlist} / 失败 {self._registered_fail})"
                    )
                    logger.info(self._last_message)
                return True
        return False

    # ──────────────────────── NordVPN 协同换IP ────────────────────────

    def _vpn_label(self) -> str:
        return "PIA" if self._vpn_provider == "pia" else "NordVPN"

    def _nord_node_label_locked(self) -> str:
        if self._nord_rotator and self._nord_rotator.state.node:
            st = self._nord_rotator.state
            return f"{st.node} ({st.ip})" if st.ip else st.node
        return self._vpn_label()

    def _request_nordvpn_rotation_locked(self, reason: str) -> None:
        self._nord_rotate_needed = True
        self._nord_rotate_reason = reason
        self._nord_ready.clear()

    def _prepare_nordvpn_start(self) -> bool:
        vpn_label = self._vpn_label()
        targets_desc = ",".join(self._pia_regions if self._vpn_provider == "pia" else self._nordvpn_countries)
        try:
            if self._vpn_provider == "pia":
                rotator = piavpn.PIARotator(self._pia_regions)
                pia_ok, pia_reg = piavpn.is_pia_connected(rotator.regions)
                info = nordvpn.get_exit_info() if pia_ok else {}
                can_reuse = bool(pia_ok and info.get("ip") and not rotator.is_ip_bad(info.get("ip") or ""))
                reuse_node = f"PIA: {pia_reg}" if pia_reg else "PIA"
            else:
                rotator = nordvpn.NordVPNRotator(self._nordvpn_countries, live_fetch=True)
                info = nordvpn.get_exit_info()
                cc_pre = (info.get("cc") or "").upper()
                can_reuse = bool(info.get("ip") and cc_pre in rotator.countries and not rotator.is_ip_bad(info.get("ip") or ""))
                reuse_node = f"Hiện tại ({cc_pre})"

            cc = (info.get("cc") or "").upper()
            cur_ip = (info.get("ip") or "").strip()
            if can_reuse and cur_ip:
                rotator.state = nordvpn.NordRotationState(
                    node=reuse_node,
                    ip=cur_ip,
                    cc=cc or (rotator.countries[0] if rotator.countries else ""),
                    city=info.get("city") or "",
                )
                hist_id = db.log_nord_switch(
                    rotator.state.node, cur_ip, rotator.state.cc, info.get("city") or "", "Khởi động sẵn trên IP hiện tại"
                )
                with self._lock:
                    self._nord_rotator = rotator
                    self._nord_hist_id = hist_id
                    self._nord_epoch = 1
                    self._last_message = (
                        f"{vpn_label} sẵn sàng: {cur_ip} ({rotator.state.cc}), pool {rotator.pool_size} mục (bỏ qua {rotator.bad_count} IP/node xấu)"
                    )
                self._broadcast("state", self._snapshot())
                return True

            with self._lock:
                self._nord_rotator = rotator
                if cur_ip and rotator.is_ip_bad(cur_ip):
                    rotator.state.ip = cur_ip
                    self._last_message = (
                        f"🔄 IP hiện tại {cur_ip} ({cc}) vừa bị chặn ở lượt trước — đang nhảy sang IP mới..."
                    )
                else:
                    self._last_message = (
                        f"🔄 Đang kết nối {vpn_label} ({targets_desc})..."
                    )
            self._broadcast("state", self._snapshot())
            st = rotator.rotate_next(stop_event=self._stop_event)
            hist_id = db.log_nord_switch(st.node, st.ip, st.cc, st.city, f"Khởi động chuyển vùng {vpn_label}")
            with self._lock:
                self._nord_hist_id = hist_id
                self._nord_epoch = 1
                self._ip_switches += 1
                self._last_message = f"🔄 Đã nối {st.node} ({st.ip} · {st.cc})"
            self._broadcast("state", self._snapshot())
            return True
        except InterruptedError:
            return False
        except Exception as exc:
            msg = f"Không khởi tạo được {vpn_label} ({targets_desc}): {exc}"
            with self._lock:
                self._last_message = msg
            self._broadcast("circuit_break", {"reason": msg})
            self._broadcast("state", self._snapshot())
            return False

    def _execute_nordvpn_rotation(self) -> None:
        vpn_label = self._vpn_label()
        try:
            with self._lock:
                in_flight = self._nord_in_flight
                reason = self._nord_rotate_reason
                self._last_message = (
                    f"🔄 {reason} — chờ {in_flight} luồng chạy xong để xoay {vpn_label}..."
                )
            self._broadcast("state", self._snapshot())

            deadline = time.time() + 90.0
            while not self._stop_event.is_set() and time.time() < deadline:
                if self._nord_drained.wait(timeout=0.4):
                    break
            if self._stop_event.is_set():
                return

            with self._lock:
                if self._nord_node_ok == 0:
                    self._nord_consecutive_empty += 1
                else:
                    self._nord_consecutive_empty = 0
                empty_streak = self._nord_consecutive_empty
                rotator = self._nord_rotator
                cur_node = rotator.state.node if rotator else ""
                node_ok = self._nord_node_ok

            max_empty = 18 if self._vpn_provider == "pia" else 12
            if empty_streak >= max_empty:
                self._trigger_pause_alert(
                    f"Đã xoay {max_empty} IP {vpn_label} liên tiếp đều bị chặn — tạm dừng để kiểm tra (bấm Tiếp tục sẽ tự nhảy sang IP mới)"
                )
                return

            if rotator is None:
                return
            if node_ok == 0 and (cur_node or rotator.state.ip):
                rotator.mark_bad(cur_node, rotator.state.ip)

            targets_desc = ",".join(self._pia_regions if self._vpn_provider == "pia" else rotator.countries)
            with self._lock:
                self._last_message = f"🔄 Đang chuyển sang IP {vpn_label} mới ({targets_desc})..."
            self._broadcast("state", self._snapshot())

            st = rotator.rotate_next(stop_event=self._stop_event)
            hist_id = db.log_nord_switch(st.node, st.ip, st.cc, st.city, reason or f"Xoay {vpn_label}")
            with self._lock:
                self._nord_hist_id = hist_id
                self._nord_node_ok = 0
                self._nord_epoch += 1
                self._ip_switches += 1
                self._last_message = f"🔄 Đã xoay sang {st.node} ({st.ip} · {st.cc})"
            logger.info(f"[auto_loop][{vpn_label}] Đổi IP -> {st.node} ({st.ip} {st.cc})")
        except InterruptedError:
            pass
        except Exception as exc:
            self._trigger_pause_alert(f"Xoay {vpn_label} thất bại: {exc}")
        finally:
            with self._lock:
                self._nord_rotate_needed = False
                self._nord_rotating = False
                self._nord_ready.set()
            self._broadcast("state", self._snapshot())

    def _wait_nordvpn_ready(self) -> bool:
        while not self._stop_event.is_set():
            if self._pause_event.is_set():
                return True
            start_rotate = False
            with self._lock:
                if self._nord_rotate_needed and not self._nord_rotating:
                    self._nord_rotating = True
                    self._nord_ready.clear()
                    start_rotate = True
                elif self._nord_ready.is_set() and not self._nord_rotate_needed:
                    return True
            if start_rotate:
                self._execute_nordvpn_rotation()
            else:
                self._nord_ready.wait(timeout=0.3)
        return False

    def _enter_nord_flight(self) -> tuple[bool, int]:
        with self._lock:
            if not self._nordvpn_rotate:
                return True, 0
            if self._nord_rotate_needed or self._nord_rotating or not self._nord_ready.is_set():
                return False, 0
            self._nord_in_flight += 1
            self._nord_drained.clear()
            return True, self._nord_epoch

    def _leave_nord_flight(self) -> None:
        with self._lock:
            if self._nord_in_flight > 0:
                self._nord_in_flight -= 1
            if self._nord_in_flight == 0:
                self._nord_drained.set()

    # ──────────────────────── 主控与 Worker 循环 ────────────────────────

    def _manage_loop(self):
        try:
            if self._nordvpn_rotate and not self._prepare_nordvpn_start():
                return
            workers = []
            for wid in range(self._concurrency):
                t = threading.Thread(
                    target=self._worker_loop,
                    args=(wid,),
                    daemon=True,
                    name=f"auto-loop-worker-{wid}",
                )
                t.start()
                workers.append(t)
                time.sleep(0.6)
            self._workers = workers
            for t in workers:
                t.join()
        except Exception as exc:
            logger.exception(f"manage_loop 异常: {exc}")
        finally:
            if self._nordvpn_rotate and self._vpn_provider == "pia":
                try:
                    piavpn.disconnect_pia(max_wait=10.0)
                except Exception:
                    pass
            with self._lock:
                self._state = AutoLoopState.STOPPED
                self._worker_status.clear()
                self._proxy_claims.clear()
                self._last_message = (
                    f"已结束 (成功 {self._registered_ok} / 地区受限 {self._registered_waitlist} "
                    f"/ 失败 {self._registered_fail} / 换IP {self._ip_switches} 次)"
                )
            self._broadcast("state", self._snapshot())

    def _worker_loop(self, worker_id: int):
        proxy_line: Optional[str] = None
        avoid_proxy: Optional[str] = None
        uses = 0
        retries = 0
        current_account: Optional[dict] = None
        idle_round = 0

        try:
            while True:
                if self._stop_event.is_set():
                    return

                if self._pause_event.is_set():
                    # 暂停期间先归还当前未消耗的邮箱与代理锁
                    if current_account is not None and current_account.get("pooled_claimed"):
                        db.release_unused(current_account["email"])
                        current_account = None
                        retries = 0
                    while self._pause_event.is_set() and not self._stop_event.is_set():
                        time.sleep(0.4)
                    if self._stop_event.is_set():
                        return

                if self._nordvpn_rotate and not self._wait_nordvpn_ready():
                    return

                mail_source = db.get_setting("mail_source", db.DEFAULT_MAIL_SOURCE)
                try:
                    pooled = get_provider_class(mail_source).pooled
                except MailProviderError as exc:
                    self._trigger_pause_alert(str(exc))
                    return

                # 领取新邮箱（若是 pre-send 重试则复用 current_account）
                if current_account is None:
                    with self._lock:
                        if self._target_count and (
                            self._registered_ok + len(self._worker_status) >= self._target_count
                        ):
                            return

                    if pooled:
                        acc = db.claim_next(kind=mail_source)
                        if acc:
                            acc["pooled_claimed"] = True
                    else:
                        acc = {
                            "email": f"{mail_source}_{int(time.time()*1000)}_{worker_id}@placeholder.local",
                            "password": "",
                            "client_id": "",
                            "refresh_token": "",
                            "relay_url": "",
                            "kind": mail_source,
                            "pooled_claimed": False,
                        }

                    if not acc:
                        idle_round += 1
                        if idle_round == 1:
                            with self._lock:
                                self._last_message = f"worker-{worker_id}: 邮箱池已空，等待补充..."
                            self._broadcast("state", self._snapshot())
                        if idle_round >= 6:
                            logger.info(f"[worker-{worker_id}] 邮箱池无可用号，退出")
                            return
                        for _ in range(20):
                            if self._stop_event.is_set() or self._pause_event.is_set():
                                break
                            time.sleep(0.15)
                        continue

                    idle_round = 0
                    current_account = acc
                    retries = 0

                # 选择或复用 sticky 代理 (NordVPN Split Tunneling mode runs direct)
                if self._nordvpn_rotate:
                    proxy_line = ""
                elif proxy_line is None:
                    proxy_line = self._pick_proxy(current=None, avoid=avoid_proxy)
                    avoid_proxy = None

                entered, worker_epoch = self._enter_nord_flight()
                if not entered:
                    continue

                run_options = dict(self._options)
                run_options["proxy"] = proxy_line or ""
                if self._nordvpn_rotate and self._nord_rotator:
                    run_options["_nord_ip"] = self._nord_rotator.state.ip
                    run_options["_nord_cc"] = self._nord_rotator.state.cc
                    run_options["_nord_node"] = self._nord_rotator.state.node
                hist_id_snapshot = self._nord_hist_id

                try:
                    try:
                        run_id = registrar.start_registration(current_account, run_options)
                    except Exception as exc:
                        logger.exception(f"[worker-{worker_id}] 启动注册异常: {exc}")
                        if pooled:
                            db.release_unused(current_account["email"])
                        current_account = None
                        time.sleep(1.5)
                        continue

                    with self._lock:
                        self._worker_status[worker_id] = {
                            "email": current_account["email"],
                            "run_id": run_id,
                            "proxy": (
                                self._nord_rotator.state.node
                                if self._nordvpn_rotate and self._nord_rotator and self._nord_rotator.state.node
                                else (proxy_endpoint(proxy_line) or "直连")
                            ),
                            "uses": self._nord_node_ok if self._nordvpn_rotate else uses,
                            "started_at": time.time(),
                        }
                    self._broadcast("state", self._snapshot())
                    self._broadcast("run_started", {
                        "worker_id": worker_id,
                        "email": current_account["email"],
                        "run_id": run_id,
                        "proxy": (
                            self._nord_rotator.state.node
                            if self._nordvpn_rotate and self._nord_rotator and self._nord_rotator.state.node
                            else (proxy_endpoint(proxy_line) or "直连")
                        ),
                    })

                    run_row = self._wait_run_finish(run_id)
                finally:
                    if self._nordvpn_rotate:
                        self._leave_nord_flight()

                with self._lock:
                    self._worker_status.pop(worker_id, None)

                st = run_row.get("status") or "failed"
                cat = run_row.get("error_category") or ""
                stage = run_row.get("stage") or ""
                err = run_row.get("error") or ""
                real_email = run_row.get("email") or current_account["email"]
                if self._nordvpn_rotate and hist_id_snapshot:
                    out_kind = "ok" if st == "done" else ("waitlist" if cat == "region_waitlist" else "fail")
                    db.bump_nord_history(hist_id_snapshot, out_kind, err)

                if st == "done":
                    with self._lock:
                        self._registered_ok += 1
                        if self._nordvpn_rotate and worker_epoch == self._nord_epoch:
                            self._nord_node_ok += 1
                            self._nord_consecutive_empty = 0
                            if (
                                self._nord_node_ok >= self._max_per_ip
                                and not self._nord_rotate_needed
                                and not (self._target_count and self._registered_ok >= self._target_count)
                            ):
                                self._request_nordvpn_rotation_locked(
                                    f"Đạt {self._nord_node_ok}/{self._max_per_ip} nick trên {self._nord_node_label_locked()}"
                                )
                        self._last_message = (
                            f"成功 {self._registered_ok} / 受限 {self._registered_waitlist} / 失败 {self._registered_fail}"
                        )
                    uses += 1
                    current_account = None
                    retries = 0

                    self._broadcast("run_finished", {
                        "worker_id": worker_id,
                        "email": real_email,
                        "run_id": run_id,
                        "ok": True,
                        "category": cat,
                    })

                    if cat == "pending_redemption" and self._stop_on_reject:
                        self._trigger_pause_alert(
                            f"账号 {real_email} 已激活保留，但邀请码未完成兑换 ({err})；已自动暂停以便补充邀请码"
                        )

                    if self._check_target_reached():
                        self._broadcast("state", self._snapshot())
                        return

                    # 达 max_per_ip 上限后优先通过 ZiOProxy API 原端口换 IP，否则释放当前代理换新代理
                    if not self._nordvpn_rotate and uses >= self._max_per_ip and not self._stop_event.is_set():
                        if self._try_rotate_zioproxy(worker_id, proxy_line):
                            uses = 0
                        elif self._proxy_pool:
                            self._release_proxy(proxy_line)
                            with self._lock:
                                self._ip_switches += 1
                            avoid_proxy = proxy_line
                            proxy_line = None
                            uses = 0

                elif self._nordvpn_rotate and cat == "pre_send_network" and retries < 3:
                    retries += 1
                    with self._lock:
                        if worker_epoch == self._nord_epoch and not self._nord_rotate_needed:
                            self._request_nordvpn_rotation_locked(
                                f"Node {self._nord_node_label_locked()} lỗi mạng trước OTP ({retries}/3)"
                            )
                        self._last_message = (
                            f"worker-{worker_id}: Lỗi mạng trước OTP, chờ xoay NordVPN thử lại ({retries}/3) -> {real_email}"
                        )
                    if pooled:
                        reclaimed = db.claim_account(current_account["email"])
                        if reclaimed:
                            reclaimed["pooled_claimed"] = True
                            current_account = reclaimed
                        else:
                            current_account = None
                    self._broadcast("state", self._snapshot())
                    continue

                elif cat == "pre_send_network" and retries < 3 and (
                    len(self._proxy_pool) > 1 or zioproxy.get_rotate_target(proxy_line)
                ):
                    # 发码前网络失败：registrar 已把邮箱 release 回 available，这里重新 claim 同邮箱换代理/换IP重试
                    retries += 1
                    rotated = False
                    if len(self._proxy_pool) <= 1 or zioproxy.get_rotate_target(proxy_line):
                        rotated = self._try_rotate_zioproxy(worker_id, proxy_line)
                    if not rotated:
                        bad_px = proxy_line
                        self._release_proxy(bad_px)
                        with self._lock:
                            if bad_px:
                                self._pool_bad.add(bad_px)
                            self._ip_switches += 1
                            self._last_message = f"worker-{worker_id}: Lỗi mạng trước OTP, đổi proxy thử lại ({retries}/3) -> {real_email}"
                        proxy_line = None
                    uses = 0
                    if pooled:
                        reclaimed = db.claim_account(current_account["email"])
                        if reclaimed:
                            reclaimed["pooled_claimed"] = True
                            current_account = reclaimed
                        else:
                            current_account = None
                    self._broadcast("state", self._snapshot())
                    continue

                elif cat == "region_waitlist":
                    with self._lock:
                        self._registered_waitlist += 1
                        if self._nordvpn_rotate and worker_epoch == self._nord_epoch and not self._nord_rotate_needed:
                            self._request_nordvpn_rotation_locked(
                                f"Node {self._nord_node_label_locked()} gặp giới hạn vùng (waitlist)"
                            )
                    current_account = None
                    retries = 0
                    self._broadcast("run_finished", {
                        "worker_id": worker_id,
                        "email": real_email,
                        "run_id": run_id,
                        "ok": False,
                        "category": "region_waitlist",
                    })
                    if self._nordvpn_rotate:
                        pass
                    elif self._stop_on_reject:
                        self._trigger_pause_alert(
                            f"触发地区受限 waitlist（账号 {real_email} 已入库保留）！请切换日本 (JP) 节点后点「恢复」"
                        )
                    elif not self._stop_event.is_set():
                        if self._try_rotate_zioproxy(worker_id, proxy_line):
                            uses = 0

                else:
                    # 若是 pre_send_network 但已耗尽重试，标记该号或暂停防死循环
                    if cat == "pre_send_network" and pooled and current_account:
                        if not self._stop_on_reject:
                            db.mark_failed(current_account["email"], f"[pre_send_network] 代理重试耗尽: {err}")

                    err_low = err.lower()
                    is_mail_err = (
                        "peemail" in err_low
                        or "mail_tm" in err_low
                        or "mail.tm" in err_low
                        or "otp_timeout" in cat
                        or "imap" in err_low
                        or "mail_provider" in err_low
                    )
                    is_ip_reject = (
                        cat in ("server_rejected", "checkpoint_required", "disclosure_conflict", "geo_gated", "http_error", "pre_send_network")
                        or "registrationblocked" in err_low
                        or "checkpoint_required" in err_low
                        or "age" in err_low
                        or "403" in err_low
                        or "429" in err_low
                        or (self._nordvpn_rotate and not is_mail_err)
                    )
                    with self._lock:
                        self._registered_fail += 1
                        self._last_message = f"最近失败 [{stage}]: {err[:80]}"
                        if (
                            self._nordvpn_rotate
                            and is_ip_reject
                            and worker_epoch == self._nord_epoch
                            and not self._nord_rotate_needed
                        ):
                            self._request_nordvpn_rotation_locked(
                                f"Node {self._nord_node_label_locked()} bị chặn [{stage}/{cat}]"
                            )
                    current_account = None
                    retries = 0
                    self._broadcast("run_finished", {
                        "worker_id": worker_id,
                        "email": real_email,
                        "run_id": run_id,
                        "ok": False,
                        "category": cat,
                    })
                    if self._nordvpn_rotate and is_ip_reject:
                        pass
                    elif self._stop_on_reject:
                        self._trigger_pause_alert(
                            f"停批保护已触发 [{stage}/{cat}]: {err[:120]}（检查环境后可点「恢复」继续）"
                        )
                    elif not self._nordvpn_rotate and not self._stop_event.is_set():
                        if self._try_rotate_zioproxy(worker_id, proxy_line):
                            uses = 0

                self._broadcast("state", self._snapshot())

                cool_down = float(self._options.get("cool_down_seconds") or 0)
                if cool_down > 0:
                    for _ in range(int(cool_down * 10)):
                        if self._stop_event.is_set() or self._pause_event.is_set():
                            break
                        time.sleep(0.1)
        finally:
            self._release_proxy(proxy_line)

    def _wait_run_finish(self, run_id: str, timeout: int = 900) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            row = db.get_run(run_id)
            if row and row.get("status") in ("done", "failed"):
                return row
            if self._stop_event.is_set():
                # 即使请求停止，也多等几秒让在途 run 写完状态
                time.sleep(0.5)
                row2 = db.get_run(run_id)
                if row2 and row2.get("status") in ("done", "failed"):
                    return row2
                return row2 or {"status": "failed", "error": "stopped"}
            time.sleep(0.6)
        return {"status": "failed", "error": f"run timeout {timeout}s", "error_category": "timeout"}


CONTROLLER = AutoLoopController()

"""Private Internet Access (PIA Desktop CLI) auto-rotation helper.

Điều khiển `piactl.exe` (mặc định `C:\\Program Files\\Private Internet Access\\piactl.exe`)
để xoay IP sạch theo region (ví dụ `taiwan`, `tw-streaming-optimized`).

Mỗi lần ngắt & kết nối lại (`disconnect` -> `set region` -> `connect`), PIA cấp một IP
thoát mới từ dải server của region đó. Do vậy `PIARotator` chỉ đưa **IP cụ thể** bị lỗi
vào sổ đen 6h (thay vì khóa cả region `taiwan`), giúp tự nhảy sang IP sạch kế tiếp.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from typing import Callable, Iterable, Optional

from . import nordvpn

logger = logging.getLogger("webui.piavpn")

PIA_DEFAULT_EXE = r"C:\Program Files\Private Internet Access\piactl.exe"
DEFAULT_PIA_REGIONS: tuple[str, ...] = ("taiwan", "tw-streaming-optimized")

AVAILABLE_PIA_REGIONS: list[dict[str, str]] = [
    {"slug": "taiwan", "cc": "TW", "label": "Taiwan (TW)"},
    {"slug": "tw-streaming-optimized", "cc": "TW", "label": "Taiwan Streaming (TW)"},
    {"slug": "hong-kong", "cc": "HK", "label": "Hong Kong"},
    {"slug": "jp-tokyo", "cc": "JP", "label": "Japan Tokyo (JP)"},
    {"slug": "jp-streaming-optimized", "cc": "JP", "label": "Japan Streaming (JP)"},
    {"slug": "singapore", "cc": "SG", "label": "Singapore (SG)"},
    {"slug": "sg-streaming-optimized", "cc": "SG", "label": "Singapore Streaming (SG)"},
    {"slug": "new-zealand", "cc": "NZ", "label": "New Zealand (NZ)"},
    {"slug": "au-sydney", "cc": "AU", "label": "Australia Sydney (AU)"},
    {"slug": "us-california", "cc": "US", "label": "US California"},
    {"slug": "uk-london", "cc": "GB", "label": "UK London"},
]

REGION_CC_MAP: dict[str, str] = {r["slug"]: r["cc"] for r in AVAILABLE_PIA_REGIONS}

_BAD_TTL_SECONDS = 6 * 3600


def parse_regions(raw) -> list[str]:
    if not raw:
        return list(DEFAULT_PIA_REGIONS)
    if isinstance(raw, (list, tuple, set)):
        items = [str(x).strip().lower() for x in raw]
    else:
        items = [x.strip().lower() for x in str(raw).split(",")]
    out: list[str] = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out or list(DEFAULT_PIA_REGIONS)


def find_pia_exe() -> Optional[str]:
    for cand in [os.environ.get("PIA_CLI_EXE") or "", PIA_DEFAULT_EXE, shutil.which("piactl") or ""]:
        if cand and os.path.isfile(cand):
            return cand
    return None


def is_pia_connected(allowed_regions: Optional[Iterable[str]] = None) -> tuple[bool, str]:
    """Check whether PIA Desktop daemon is actively connected (and optionally in allowed regions)."""
    exe = find_pia_exe()
    if not exe:
        return False, ""
    try:
        rc1, st, _ = _run_pia_cli(exe, ["get", "connectionstate"], timeout_s=6.0)
        rc2, reg, _ = _run_pia_cli(exe, ["get", "region"], timeout_s=6.0)
        if rc1 == 0 and st == "Connected" and rc2 == 0 and reg:
            if allowed_regions is not None:
                allowed = {str(r).strip().lower() for r in allowed_regions}
                if reg.strip().lower() not in allowed:
                    return False, reg.strip().lower()
            return True, reg.strip().lower()
    except Exception:
        pass
    return False, ""


def _run_pia_cli(exe: str, args: list[str], timeout_s: float = 20.0) -> tuple[int, str, str]:
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "timeout": timeout_s,
    }
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc = subprocess.run([exe, *args], **kwargs)
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def _wait_disconnected(
    exe: str,
    stop_event: Optional[threading.Event] = None,
    max_wait: float = 12.0,
) -> bool:
    deadline = time.time() + max_wait
    while time.time() < deadline:
        if stop_event is not None and stop_event.is_set():
            return False
        try:
            rc, out, _ = _run_pia_cli(exe, ["get", "connectionstate"], timeout_s=8.0)
            if rc == 0 and out == "Disconnected":
                return True
        except Exception:
            pass
        if not nordvpn._sleep_interruptible(0.6, stop_event):
            return False
    return False


def disconnect_pia(
    pia_exe: Optional[str] = None,
    *,
    stop_event: Optional[threading.Event] = None,
    max_wait: float = 12.0,
) -> None:
    exe = pia_exe or find_pia_exe()
    if not exe:
        return
    try:
        _run_pia_cli(exe, ["disconnect"], timeout_s=15.0)
        _wait_disconnected(exe, stop_event=stop_event, max_wait=max_wait)
        nordvpn._flush_windows_dns()
    except Exception as exc:
        logger.debug(f"[piavpn] disconnect_pia ignored: {exc}")


def rotate_to_pia_region(
    region: str,
    *,
    prev_ip: str = "",
    host_ip: str = "",
    stop_event: Optional[threading.Event] = None,
    timeout_s: float = 25.0,
    cli_runner: Optional[Callable[[str, list[str]], tuple[int, str, str] | None]] = None,
    exit_probe: Optional[Callable[[], dict]] = None,
) -> dict:
    reg = (region or "").strip().lower()
    if not reg:
        raise ValueError("Thiếu tên region PIA")

    exe = find_pia_exe() if cli_runner is None else (find_pia_exe() or PIA_DEFAULT_EXE)
    if not exe:
        raise RuntimeError(
            "Không tìm thấy piactl.exe — vui lòng cài Private Internet Access Desktop trên máy này."
        )

    def _call(args: list[str]) -> tuple[int, str, str]:
        if cli_runner is not None:
            res = cli_runner(exe, args)
            if isinstance(res, tuple) and len(res) >= 3:
                return int(res[0]), str(res[1]), str(res[2])
            return 0, "", ""
        return _run_pia_cli(exe, args, timeout_s=18.0)

    probe = exit_probe or (lambda: nordvpn.get_exit_info(timeout=5.0, fast=True))

    _call(["background", "enable"])
    _call(["disconnect"])
    if cli_runner is None:
        _wait_disconnected(exe, stop_event=stop_event, max_wait=10.0)

    rc_sr, out_sr, err_sr = _call(["set", "region", reg])
    if rc_sr != 0:
        raise RuntimeError(f"PIA set region {reg} thất bại: {err_sr or out_sr or rc_sr}")

    rc_cn, out_cn, err_cn = _call(["connect"])
    if rc_cn != 0:
        raise RuntimeError(f"PIA connect {reg} thất bại: {err_cn or out_cn or rc_cn}")

    deadline = time.time() + max(10.0, float(timeout_s))
    last_info: dict = {}
    flushed = False
    try:
        while time.time() < deadline:
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("Đã dừng xoay PIA")

            if cli_runner is None:
                _, st, _ = _call(["get", "connectionstate"])
                _, vip, _ = _call(["get", "vpnip"])
                _, cur_reg, _ = _call(["get", "region"])
                ready = st == "Connected" and vip not in ("", "Unknown") and cur_reg == reg
                if not ready:
                    if not nordvpn._sleep_interruptible(0.8, stop_event):
                        raise InterruptedError("Đã dừng xoay PIA")
                    continue
                if not flushed:
                    nordvpn._flush_windows_dns()
                    flushed = True
                    if not nordvpn._sleep_interruptible(0.6, stop_event):
                        raise InterruptedError("Đã dừng xoay PIA")

            info = probe()
            last_info = info
            ip = (info.get("ip") or "").strip()
            cc = (info.get("cc") or REGION_CC_MAP.get(reg) or "").upper()
            if ip and (not host_ip or ip != host_ip):
                if not prev_ip or ip != prev_ip or time.time() + 4.0 > deadline:
                    return {
                        "node": f"PIA: {reg}",
                        "region": reg,
                        "ip": ip,
                        "cc": cc,
                        "city": (info.get("city") or "").strip(),
                    }
            if not nordvpn._sleep_interruptible(0.9, stop_event):
                raise InterruptedError("Đã dừng xoay PIA")

        raise RuntimeError(
            f"PIA không lên được IP mới cho region {reg} trong {int(timeout_s)}s "
            f"(ip={last_info.get('ip') or '?'} cc={last_info.get('cc') or '?'})"
        )
    except BaseException:
        if cli_runner is None:
            disconnect_pia(exe, max_wait=6.0)
        raise


def _load_pia_memory() -> dict:
    try:
        from . import db

        raw = (db.get_setting("pia_rotator_state") or "").strip()
        if raw:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_pia_memory(data: dict) -> None:
    try:
        from . import db

        db.set_setting("pia_rotator_state", json.dumps(data, ensure_ascii=False))
    except Exception:
        pass


def reset_pia_memory() -> None:
    _save_pia_memory({"bad_ips": {}, "cursors": {}})


class PIARotator:
    """Thread-safe cursor cycling through PIA regions; blacklists only failing exit IPs."""

    provider: str = "pia"

    def __init__(
        self,
        regions: Iterable[str] = DEFAULT_PIA_REGIONS,
        *,
        persist: bool = True,
    ):
        self.regions = parse_regions(regions)
        ccs: list[str] = []
        for reg in self.regions:
            cc = REGION_CC_MAP.get(reg, reg.upper()[:4])
            if cc and cc not in ccs:
                ccs.append(cc)
        self.countries = ccs or ["TW"]
        self._lock = threading.Lock()
        self._persist = bool(persist)
        self._cursor_key = ",".join(self.regions)
        self._idx = 0
        self._bad_ips: dict[str, float] = {}
        if self._persist:
            self._load_persistent()
        self.state = nordvpn.NordRotationState()

    def _load_persistent(self) -> None:
        now = time.time()
        mem = _load_pia_memory()
        self._bad_ips = nordvpn._prune_bad_map(mem.get("bad_ips") or {}, now)
        cursors = mem.get("cursors") or {}
        try:
            self._idx = max(0, int(cursors.get(self._cursor_key) or 0))
        except Exception:
            self._idx = 0

    def _save_persistent_locked(self) -> None:
        if not self._persist:
            return
        mem = _load_pia_memory()
        now = time.time()
        bad_ips = nordvpn._prune_bad_map(mem.get("bad_ips") or {}, now)
        bad_ips.update(self._bad_ips)
        cursors = dict(mem.get("cursors") or {})
        cursors[self._cursor_key] = self._idx
        _save_pia_memory({"bad_ips": bad_ips, "cursors": cursors})

    @property
    def pool_size(self) -> int:
        return len(self.regions)

    @property
    def bad_count(self) -> int:
        now = time.time()
        with self._lock:
            self._bad_ips = nordvpn._prune_bad_map(self._bad_ips, now)
            return len(self._bad_ips)

    def is_ip_bad(self, ip: str) -> bool:
        ip_s = (ip or "").strip()
        if not ip_s:
            return False
        now = time.time()
        with self._lock:
            self._bad_ips = nordvpn._prune_bad_map(self._bad_ips, now)
            return ip_s in self._bad_ips

    def mark_bad(self, node_name: str = "", ip: str = "", ttl_s: float = _BAD_TTL_SECONDS) -> None:
        ip_s = (ip or "").strip()
        if not ip_s:
            return
        exp = time.time() + max(60.0, float(ttl_s))
        with self._lock:
            self._bad_ips[ip_s] = exp
            self._save_persistent_locked()

    def next_region(self) -> str:
        with self._lock:
            reg = self.regions[self._idx % len(self.regions)]
            self._idx += 1
            self._save_persistent_locked()
            return reg

    def rotate_next(
        self,
        *,
        stop_event: Optional[threading.Event] = None,
        host_ip: str = "",
        max_attempts: int = 6,
        cli_runner: Optional[Callable[[str, list[str]], tuple[int, str, str] | None]] = None,
        exit_probe: Optional[Callable[[], dict]] = None,
    ) -> nordvpn.NordRotationState:
        prev_ip = self.state.ip
        last_err: Optional[Exception] = None
        attempts = max(1, max_attempts)
        for attempt_idx in range(attempts):
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("Đã dừng xoay PIA")
            if attempt_idx > 0 and not nordvpn._sleep_interruptible(1.5, stop_event):
                raise InterruptedError("Đã dừng khi giãn nhịp xoay PIA")

            reg = self.next_region()
            try:
                res = rotate_to_pia_region(
                    reg,
                    prev_ip=prev_ip,
                    host_ip=host_ip,
                    stop_event=stop_event,
                    cli_runner=cli_runner,
                    exit_probe=exit_probe,
                )
                got_ip = (res.get("ip") or "").strip()
                if got_ip and self.is_ip_bad(got_ip):
                    raise RuntimeError(f"PIA {reg} ra lại IP {got_ip} đang trong sổ đen")
                self.state = nordvpn.NordRotationState(
                    node=res["node"],
                    ip=got_ip,
                    cc=res.get("cc") or REGION_CC_MAP.get(reg, ""),
                    city=res.get("city") or "",
                )
                return self.state
            except InterruptedError:
                raise
            except Exception as exc:
                last_err = exc
                logger.warning(f"[piavpn] Thử PIA region {reg} thất bại: {exc}")
        raise RuntimeError(f"Xoay PIA thất bại sau {attempts} lần thử: {last_err}")

    def disconnect(self) -> None:
        disconnect_pia(max_wait=10.0)

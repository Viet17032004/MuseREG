"""NordVPN Desktop CLI node rotation & exit-IP verification for Windows Split Tunneling.

Uses NordVPN's official CLI (`NordVPN.exe -d` / `-c -n "<server_name>"`) to rotate
across curated clean countries (`TW`, `HK`, `NZ`) without needing Access Tokens or
changing the host Windows machine's non-Python network traffic.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import threading
import time
import subprocess
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

import httpx

logger = logging.getLogger("webui.nordvpn")

NORD_DEFAULT_EXE = r"C:\Program Files\NordVPN\NordVPN.exe"
DEFAULT_COUNTRIES: tuple[str, ...] = ("TW", "HK", "NZ")

# NordVPN country IDs from https://api.nordvpn.com/v1/servers/countries
COUNTRY_IDS: dict[str, int] = {
    "TW": 211,
    "HK": 97,
    "NZ": 156,
}

# Verified single-hop server names per country (offline fallback if API lookup fails).
STATIC_NODES: dict[str, list[str]] = {
    "TW": [f"Taiwan #{i}" for i in range(214, 253)],
    "HK": (
        [f"Hong Kong #{i}" for i in range(311, 323)]
        + [f"Hong Kong #{i}" for i in range(331, 349)]
        + ["Hong Kong #389", "Hong Kong #390"]
    ),
    "NZ": (
        [f"New Zealand #{i}" for i in range(92, 108)]
        + ["New Zealand #123", "New Zealand #124", "New Zealand #134", "New Zealand #135"]
        + [f"New Zealand #{i}" for i in range(137, 146)]
        + ["New Zealand #155", "New Zealand #156"]
    ),
}

_NODE_NUM_RE = re.compile(r"#(\d+)")


def find_nordvpn_exe() -> str:
    """Locate NordVPN CLI executable on Windows."""
    env_path = (os.environ.get("NORDVPN_EXE") or "").strip()
    if env_path and os.path.isfile(env_path):
        return env_path
    if os.path.isfile(NORD_DEFAULT_EXE):
        return NORD_DEFAULT_EXE
    found = shutil.which("NordVPN.exe") or shutil.which("nordvpn")
    if found:
        return found
    raise FileNotFoundError(
        f"Không tìm thấy NordVPN.exe tại {NORD_DEFAULT_EXE}"
    )


def parse_countries(raw: str | Iterable[str] | None) -> list[str]:
    """Normalize country code input into ordered deduplicated list of supported codes."""
    if raw is None:
        items = list(DEFAULT_COUNTRIES)
    elif isinstance(raw, str):
        items = [p.strip().upper() for p in re.split(r"[\s,;]+", raw) if p.strip()]
    else:
        items = [str(p).strip().upper() for p in raw if str(p).strip()]
    out: list[str] = []
    for cc in items:
        if cc in STATIC_NODES and cc not in out:
            out.append(cc)
    return out or list(DEFAULT_COUNTRIES)


def _node_sort_key(item: dict) -> tuple[int, int, int, str]:
    load = int(item.get("load") or 50)
    m = _NODE_NUM_RE.search(item.get("name") or "")
    num = int(m.group(1)) if m else 0
    # Prefer healthy nodes (load <= 70) and newest/highest server numbers first so fresh IPs
    # at the tail of the list are tried instead of repeating burned low-number servers.
    tier = 0 if load <= 70 else 1
    return (tier, -num, load, item.get("name") or "")


def _direct_http_get(url: str, *, timeout: float = 4.0):
    """Fetch a URL directly without Windows proxy env, preferring curl_cffi + DoH 1.1.1.1.

    Under NordVPN Split Tunneling on Windows, stdlib/httpx system DNS frequently
    stalls or raises ``getaddrinfo failed``. Routing through ``curl_cffi`` with
    IPv4 + DoH (``1.1.1.1/dns-query``) bypasses OS DNS completely.
    """
    try:
        from curl_cffi import requests as curl_requests
        from musepy.client import direct_curl_options

        with curl_requests.Session(
            trust_env=False,
            timeout=timeout,
            curl_options=direct_curl_options(None),
        ) as sess:
            return sess.get(url, timeout=timeout)
    except ImportError:
        with httpx.Client(trust_env=False, timeout=timeout) as sess:
            return sess.get(url)


def _parse_cf_trace(text: str) -> tuple[str, str]:
    """Parse `ip=` and `loc=` fields from Cloudflare `/cdn-cgi/trace` output."""
    ip = ""
    cc = ""
    for line in (text or "").splitlines():
        if line.startswith("ip="):
            ip = line[3:].strip()
        elif line.startswith("loc="):
            cand = line[4:].strip().upper()
            if len(cand) == 2 and cand.isalpha() and cand not in ("XX", "T1"):
                cc = cand
    return ip, cc


def fetch_online_nodes(
    countries: Iterable[str] = DEFAULT_COUNTRIES,
    *,
    timeout: float = 10.0,
) -> list[dict]:
    """Fetch online single-hop NordVPN servers sorted by load per country, with static fallback."""
    codes = parse_countries(countries)
    nodes: list[dict] = []
    for cc in codes:
        cid = COUNTRY_IDS.get(cc)
        fetched: list[dict] = []
        if cid is not None:
            try:
                url = f"https://api.nordvpn.com/v1/servers?filters[country_id]={cid}&limit=500"
                resp = _direct_http_get(url, timeout=timeout)
                if resp.status_code == 200:
                    data = resp.json() or []
                    for srv in data:
                        name = (srv.get("name") or "").strip()
                        # Skip double-VPN/cross-border names like "Hong Kong - Taiwan#3"
                        if (
                            srv.get("status") == "online"
                            and name
                            and " - " not in name
                            and "#" in name
                        ):
                            fetched.append({
                                "name": name,
                                "cc": cc,
                                "station": srv.get("station") or "",
                                "load": int(srv.get("load") or 50),
                            })
            except Exception as exc:
                logger.warning(f"[nordvpn] Lỗi lấy danh sách server {cc}: {exc}")

        if fetched:
            fetched.sort(key=_node_sort_key)
            nodes.extend(fetched)
        else:
            for name in STATIC_NODES.get(cc, []):
                nodes.append({"name": name, "cc": cc, "station": "", "load": 50})
    return nodes


def get_exit_info(timeout: float = 4.0, *, fast: bool = False) -> dict:
    """Query current outbound IP + country metadata from the active Python route."""
    req_timeout = min(timeout, 2.0) if fast else timeout

    # 1.1.1.1 requires zero DNS lookup and has no VPN exit rate-limits.
    try:
        tr = _direct_http_get("https://1.1.1.1/cdn-cgi/trace", timeout=req_timeout)
        if tr.status_code == 200:
            ip, cc = _parse_cf_trace(tr.text or "")
            if ip and cc:
                return {"ip": ip, "cc": cc, "city": ""}
    except Exception:
        pass

    endpoints = (
        ("https://ipinfo.io/json", "ip", "country", "city"),
        ("http://ip-api.com/json", "query", "countryCode", "city"),
    ) if fast else (
        ("https://ipinfo.io/json", "ip", "country", "city"),
        ("http://ip-api.com/json", "query", "countryCode", "city"),
        ("https://ipwho.is/", "ip", "country_code", "city"),
    )
    for direct_url, ip_key, cc_key, city_key in endpoints:
        try:
            r = _direct_http_get(direct_url, timeout=req_timeout)
            if r.status_code == 200:
                data = r.json() or {}
                ip = str(data.get(ip_key) or "").strip()
                cc = str(data.get(cc_key) or "").upper()
                if ip and cc:
                    return {"ip": ip, "cc": cc, "city": str(data.get(city_key) or "")}
        except Exception:
            continue

    if fast:
        return {"ip": "", "cc": "", "city": ""}

    ip = ""
    for ip_url in ("https://api.ipify.org", "https://ifconfig.me/ip", "https://icanhazip.com"):
        try:
            r = _direct_http_get(ip_url, timeout=req_timeout)
            cand = (r.text or "").strip() if r.status_code == 200 else ""
            if cand and (cand.count(".") == 3 or ":" in cand) and len(cand) <= 64:
                ip = cand
                break
        except Exception:
            continue
    if not ip:
        return {"ip": "", "cc": "", "city": ""}

    for geo_url, cc_key, city_key in (
        (f"https://ipinfo.io/{ip}/json", "country", "city"),
        (f"http://ip-api.com/json/{ip}", "countryCode", "city"),
        (f"https://ipwho.is/{ip}", "country_code", "city"),
    ):
        try:
            gr = _direct_http_get(geo_url, timeout=req_timeout)
            if gr.status_code == 200:
                data = gr.json() or {}
                cc = str(data.get(cc_key) or "").upper()
                if cc:
                    return {
                        "ip": ip,
                        "cc": cc,
                        "city": str(data.get(city_key) or ""),
                    }
        except Exception:
            continue
    return {"ip": ip, "cc": "", "city": ""}


def _sleep_interruptible(seconds: float, stop_event: Optional[threading.Event]) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if stop_event is not None and stop_event.is_set():
            return False
        time.sleep(min(0.25, max(0.0, deadline - time.time())))
    return True


def _is_nord_adapter_connected() -> Optional[bool]:
    """Return True if NordVPN tunnel adapter (NordLynx / OpenVPN) is Connected on Windows."""
    if os.name != "nt":
        return None
    try:
        out = subprocess.check_output(
            ["netsh", "interface", "show", "interface"],
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=3,
        ).decode("utf-8", errors="ignore")
    except Exception:
        return None
    for line in out.splitlines():
        low = line.lower()
        if "nordlynx" in low or "nordvpn" in low:
            if "connected" in low and "disconnected" not in low:
                return True
    return False


def _wait_nord_disconnected(stop_event: Optional[threading.Event], max_wait: float = 8.0) -> bool:
    """Wait until NordLynx/NordDNS finishes tearing down before starting a new tunnel."""
    deadline = time.time() + max_wait
    while time.time() < deadline:
        if stop_event is not None and stop_event.is_set():
            return False
        if _is_nord_adapter_connected() is False:
            return _sleep_interruptible(1.5, stop_event)
        if not _sleep_interruptible(0.5, stop_event):
            return False
    return True


def _flush_windows_dns() -> None:
    """Flush stale Windows DNS cache after a failed/aborted VPN switch."""
    if os.name != "nt":
        return
    try:
        subprocess.run(
            ["ipconfig", "/flushdns"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=4,
            check=False,
        )
    except Exception:
        pass


def _run_nord_cli(nord_exe: str, args: list[str]) -> None:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(
        [nord_exe, *args],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )


def rotate_to_node(
    node_name: str,
    allowed_ccs: Iterable[str] = DEFAULT_COUNTRIES,
    *,
    prev_ip: str = "",
    host_ip: str = "",
    stop_event: Optional[threading.Event] = None,
    timeout_s: float = 18.0,
    cli_runner: Optional[Callable[[str, list[str]], None]] = None,
    exit_probe: Optional[Callable[[], dict]] = None,
) -> dict:
    """Switch NordVPN Desktop to `node_name` and verify outbound IP lands in `allowed_ccs`."""
    allowed = {c.upper() for c in parse_countries(allowed_ccs)}
    nord_exe = find_nordvpn_exe() if cli_runner is None else "NordVPN.exe"
    run_cli = cli_runner or _run_nord_cli
    probe = exit_probe or (lambda: get_exit_info(fast=True))

    run_cli(nord_exe, ["-d"])
    if not _sleep_interruptible(3.5, stop_event):
        raise InterruptedError("Đã dừng khi đang ngắt kết nối NordVPN")
    if cli_runner is None and not _wait_nord_disconnected(stop_event, max_wait=8.0):
        raise InterruptedError("Đã dừng khi chờ NordLynx/NordDNS ngắt hẳn")

    run_cli(nord_exe, ["-c", "-n", node_name])

    deadline = time.time() + timeout_s
    last_info = {"ip": "", "cc": "", "city": ""}
    same_ip_since: Optional[float] = None

    try:
        while time.time() < deadline:
            if not _sleep_interruptible(1.8, stop_event):
                raise InterruptedError("Đã dừng khi đang chờ kết nối node NordVPN")
            try:
                info = probe()
            except Exception:
                info = {"ip": "", "cc": "", "city": ""}
            last_info = info
            ip = info.get("ip") or ""
            cc = (info.get("cc") or "").upper()
            if not ip or (host_ip and ip == host_ip):
                continue
            if cc in allowed:
                if not prev_ip or ip != prev_ip:
                    return {"node": node_name, **info}
                # Two NordVPN server IDs can occasionally share an outbound NAT IP; wait briefly
                # in case routing is still settling before rejecting the node as unchanged.
                if same_ip_since is None:
                    same_ip_since = time.time()
                elif time.time() - same_ip_since >= 6.0:
                    raise RuntimeError(
                        f"Node {node_name} vẫn giữ IP cũ {ip} ({cc})"
                    )

        raise RuntimeError(
            f"Không đổi được sang {node_name} trong {int(timeout_s)}s "
            f"(ip={last_info.get('ip') or '?'} cc={last_info.get('cc') or '?'})"
        )
    except BaseException:
        # Cancel any stuck "Connecting..." handshake immediately and wait briefly + flush DNS
        # so NordDNS / NDivert releases cleanly without wedging host Windows internet.
        try:
            run_cli(nord_exe, ["-d"])
            if cli_runner is None:
                _wait_nord_disconnected(None, max_wait=6.0)
                _flush_windows_dns()
        except Exception:
            pass
        raise


@dataclass
class NordRotationState:
    node: str = ""
    ip: str = ""
    cc: str = ""
    city: str = ""


_BAD_TTL_SECONDS = 6 * 3600


def _load_nord_memory() -> dict:
    try:
        from . import db
        raw = (db.get_setting("nord_rotator_state") or "").strip()
        if raw:
            import json
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_nord_memory(data: dict) -> None:
    try:
        import json
        from . import db
        db.set_setting("nord_rotator_state", json.dumps(data, ensure_ascii=False))
    except Exception:
        pass


def reset_nord_memory() -> None:
    _save_nord_memory({"bad_nodes": {}, "bad_ips": {}, "cursors": {}})


def _prune_bad_map(m: dict, now: float) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, exp in (m or {}).items():
        try:
            exp_f = float(exp)
        except Exception:
            continue
        if k and exp_f > now:
            out[str(k)] = exp_f
    return out


class NordVPNRotator:
    """Thread-safe cursor cycling through online TW/HK/NZ NordVPN nodes with persistent bad-IP memory."""

    def __init__(
        self,
        countries: Iterable[str] = DEFAULT_COUNTRIES,
        *,
        nodes: Optional[list[dict]] = None,
        live_fetch: bool = True,
        persist: Optional[bool] = None,
    ):
        self.countries = parse_countries(countries)
        self._lock = threading.Lock()
        self._persist = (nodes is None) if persist is None else bool(persist)
        self._nodes: list[dict] = (
            list(nodes)
            if nodes is not None
            else (fetch_online_nodes(self.countries) if live_fetch else self._static_list())
        )
        self._cursor_key = ",".join(self.countries)
        self._idx = 0
        self._bad_nodes: dict[str, float] = {}
        self._bad_ips: dict[str, float] = {}
        if self._persist:
            self._load_persistent()
        self.state = NordRotationState()

    def _load_persistent(self) -> None:
        now = time.time()
        mem = _load_nord_memory()
        self._bad_nodes = _prune_bad_map(mem.get("bad_nodes") or {}, now)
        self._bad_ips = _prune_bad_map(mem.get("bad_ips") or {}, now)
        cursors = mem.get("cursors") or {}
        try:
            self._idx = max(0, int(cursors.get(self._cursor_key) or 0))
        except Exception:
            self._idx = 0

    def _save_persistent_locked(self) -> None:
        if not self._persist:
            return
        mem = _load_nord_memory()
        now = time.time()
        bad_nodes = _prune_bad_map(mem.get("bad_nodes") or {}, now)
        bad_ips = _prune_bad_map(mem.get("bad_ips") or {}, now)
        bad_nodes.update(self._bad_nodes)
        bad_ips.update(self._bad_ips)
        cursors = dict(mem.get("cursors") or {})
        cursors[self._cursor_key] = self._idx
        _save_nord_memory({
            "bad_nodes": bad_nodes,
            "bad_ips": bad_ips,
            "cursors": cursors,
        })

    def _static_list(self) -> list[dict]:
        out: list[dict] = []
        for cc in self.countries:
            for name in reversed(STATIC_NODES.get(cc, [])):
                out.append({"name": name, "cc": cc, "station": "", "load": 50})
        return out

    @property
    def pool_size(self) -> int:
        with self._lock:
            return len(self._nodes)

    @property
    def bad_count(self) -> int:
        now = time.time()
        with self._lock:
            self._bad_nodes = _prune_bad_map(self._bad_nodes, now)
            return len(self._bad_nodes)

    def is_ip_bad(self, ip: str) -> bool:
        ip_s = (ip or "").strip()
        if not ip_s:
            return False
        now = time.time()
        with self._lock:
            self._bad_ips = _prune_bad_map(self._bad_ips, now)
            return ip_s in self._bad_ips

    def mark_bad(self, node_name: str = "", ip: str = "", ttl_s: float = _BAD_TTL_SECONDS) -> None:
        exp = time.time() + max(60.0, float(ttl_s))
        with self._lock:
            if node_name and not node_name.startswith("Hiện tại"):
                self._bad_nodes[node_name] = exp
            ip_s = (ip or "").strip()
            if ip_s:
                self._bad_ips[ip_s] = exp
            self._save_persistent_locked()

    def next_node(self) -> dict:
        """Return next candidate node; remembers cursor and skips bad nodes/IPs across runs."""
        now = time.time()
        with self._lock:
            if not self._nodes:
                self._nodes = self._static_list()
            self._bad_nodes = _prune_bad_map(self._bad_nodes, now)
            self._bad_ips = _prune_bad_map(self._bad_ips, now)
            total = len(self._nodes)
            for _ in range(total):
                cand = self._nodes[self._idx % total]
                self._idx += 1
                st_ip = (cand.get("station") or "").strip()
                if cand["name"] not in self._bad_nodes and (not st_ip or st_ip not in self._bad_ips):
                    self._save_persistent_locked()
                    return dict(cand)
            # Full cycle completed: reset bad list so another pass can run cleanly
            self._bad_nodes.clear()
            self._bad_ips.clear()
            cand = self._nodes[self._idx % total]
            self._idx += 1
            self._save_persistent_locked()
            return dict(cand)

    def rotate_next(
        self,
        *,
        stop_event: Optional[threading.Event] = None,
        host_ip: str = "",
        max_attempts: int = 5,
        cli_runner: Optional[Callable[[str, list[str]], None]] = None,
        exit_probe: Optional[Callable[[], dict]] = None,
    ) -> NordRotationState:
        """Try up to `max_attempts` candidate nodes until one connects with a clean unseen exit IP."""
        prev_ip = self.state.ip
        last_err: Optional[Exception] = None
        attempts = max(1, max_attempts)
        for attempt_idx in range(attempts):
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("Đã dừng xoay NordVPN")
            if attempt_idx > 0 and not _sleep_interruptible(2.5, stop_event):
                raise InterruptedError("Đã dừng khi giãn nhịp xoay NordVPN")
            cand = self.next_node()
            try:
                res = rotate_to_node(
                    cand["name"],
                    self.countries,
                    prev_ip=prev_ip,
                    host_ip=host_ip,
                    stop_event=stop_event,
                    cli_runner=cli_runner,
                    exit_probe=exit_probe,
                )
                got_ip = (res.get("ip") or "").strip()
                if got_ip and self.is_ip_bad(got_ip):
                    raise RuntimeError(f"Node {cand['name']} ra IP {got_ip} vừa bị chặn trước đó")
                self.state = NordRotationState(
                    node=res["node"],
                    ip=got_ip,
                    cc=res.get("cc") or cand["cc"],
                    city=res.get("city") or "",
                )
                return self.state
            except InterruptedError:
                raise
            except Exception as exc:
                last_err = exc
                self.mark_bad(cand["name"], cand.get("station") or "")
                logger.warning(f"[nordvpn] Thử {cand['name']} thất bại: {exc}")
        raise RuntimeError(f"Xoay NordVPN thất bại sau {attempts} node: {last_err}")

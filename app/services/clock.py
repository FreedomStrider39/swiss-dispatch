"""Network-corrected UTC clock.

The desktop, the phone and other pilots' PCs must agree on the time even when one
PC's Windows clock is wrong (Windows Time service stopped, manual clock drift,
wrong timezone). We read the HTTP ``Date`` header from a few reliable HTTPS
endpoints, keep the offset against the local clock and expose ``now()``.

``services.times.now_utc()`` uses this corrected clock, so every timestamp the
app writes, pushes to the shared fleet or shows in the UI follows real UTC.
"""
from __future__ import annotations

import email.utils
import os
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx

SYNC_INTERVAL_SEC = 600.0
MIN_SKEW_SEC = 15.0
MAX_SKEW_SEC = 26 * 3600.0
_REQUEST_TIMEOUT_SEC = 2.5
_FALLBACK_ENDPOINTS = (
    "https://www.cloudflare.com/cdn-cgi/trace",
    "https://api.github.com/",
    "https://www.google.com/generate_204",
)

_lock = threading.Lock()
_offset_sec = 0.0
_last_sync_mono = 0.0
_last_error = ""
_sync_stop: threading.Event | None = None
_sync_thread: threading.Thread | None = None


def enabled() -> bool:
    value = os.getenv("DISPATCH_CLOCK_SYNC", "1").strip().lower()
    return value not in ("0", "off", "false", "no", "disabled")


def offset_seconds() -> float:
    return _offset_sec


def skew_seconds() -> float:
    """Seconds the corrected clock is ahead of the raw PC clock (negative = PC fast)."""
    return round(_offset_sec, 1)


def now() -> datetime:
    return datetime.now(timezone.utc) + timedelta(seconds=_offset_sec)


def last_error() -> str:
    return _last_error


def last_sync_mono() -> float:
    return _last_sync_mono


def offset_from_date_header(local_epoch: float, date_header: str | None) -> float | None:
    """Pure helper: server UTC epoch from an HTTP Date header minus the local epoch."""
    try:
        dt = email.utils.parsedate_to_datetime(str(date_header or ""))
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return float(dt.timestamp()) - float(local_epoch)
    except Exception:  # noqa: BLE001
        return None


def _apply_offset(seconds: float) -> float:
    global _offset_sec
    value = float(seconds or 0.0)
    if abs(value) < MIN_SKEW_SEC or abs(value) > MAX_SKEW_SEC:
        value = 0.0
    _offset_sec = value
    return _offset_sec


def set_offset_for_tests(seconds: float) -> None:
    """Force an offset (tests); use 0 to restore the raw system clock."""
    global _offset_sec
    _offset_sec = float(seconds or 0.0)


def _endpoints() -> list[str]:
    urls: list[str] = []
    try:
        from .. import config

        origin = (
            getattr(config, "SUPABASE_ORIGIN", "") or getattr(config, "SUPABASE_URL", "")
        ).rstrip("/")
        if origin:
            urls.append(f"{origin}/auth/v1/health")
    except Exception:  # noqa: BLE001
        pass
    urls.extend(_FALLBACK_ENDPOINTS)
    return urls


def sync(timeout: float = _REQUEST_TIMEOUT_SEC, endpoints: list[str] | tuple[str, ...] | None = None) -> float:
    """Read trusted HTTPS Date headers and store the medium offset against the local clock."""
    global _last_sync_mono, _last_error
    candidates: list[float] = []
    errors: list[str] = []
    headers = {"User-Agent": "SWISSDispatch clock sync", "Accept": "*/*"}
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            for url in (endpoints or _endpoints()):
                try:
                    t0 = time.time()
                    res = client.get(url, headers=headers)
                    t1 = time.time()
                    off = offset_from_date_header((t0 + t1) / 2.0, res.headers.get("date"))
                    if off is None:
                        errors.append(f"{url}: no Date header")
                        continue
                    candidates.append(off)
                    if len(candidates) >= 2:
                        break
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{url}: {type(exc).__name__}: {exc}"[:120])
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{type(exc).__name__}: {exc}"[:120])
    _last_sync_mono = time.monotonic()
    if candidates:
        candidates.sort()
        _apply_offset(candidates[len(candidates) // 2])
        _last_error = ""
    else:
        _last_error = "; ".join(errors)[:300]
    return _offset_sec


def describe_skew(seconds: float) -> str:
    sec = abs(float(seconds or 0.0))
    if sec < 60.0:
        return f"{int(round(sec))} s"
    total = int(round(sec / 60.0))
    if total < 60:
        return f"{total} min"
    return f"{total // 60} h {total % 60:02d} min"


def start_background_sync(run_initial: bool = True, interval: float = SYNC_INTERVAL_SEC) -> None:
    global _sync_stop, _sync_thread
    if _sync_thread is not None and _sync_thread.is_alive():
        return
    stop = threading.Event()
    _sync_stop = stop

    def _run() -> None:
        if run_initial:
            sync()
        while not stop.wait(interval):
            sync()

    thread = threading.Thread(target=_run, name="clock-sync", daemon=True)
    _sync_thread = thread
    thread.start()


def stop_background_sync() -> None:
    global _sync_stop, _sync_thread
    stop = _sync_stop
    _sync_stop = None
    _sync_thread = None
    if stop is not None:
        stop.set()

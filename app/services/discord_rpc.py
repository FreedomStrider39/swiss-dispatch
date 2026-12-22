"""Discord Rich Presence for SWISS Dispatch (desktop, Windows / Discord IPC).

Talks to the local Discord client over its named pipe (``discord-ipc-0..9``) using the
documented Discord RPC framing (opcode + length + JSON). No third-party package is needed.

The background thread watches the local database, picks the live flight (else the next
upcoming flight, else an idle presence) and updates Discord only when the activity changes.
Every failure is swallowed and reported through :func:`status` - Dispatch must keep working
when Discord is closed.
"""
from __future__ import annotations

import json
import math
import os
import struct
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from .. import config
from ..db import session
from . import settings as runtime_settings
from .times import iso, now_utc

OP_HANDSHAKE = 0
OP_FRAME = 1
OP_CLOSE = 2
OP_PING = 3
OP_PONG = 4

UPDATE_INTERVAL_SEC = 8.0
RESEND_INTERVAL_SEC = 35.0

_STATUS: dict[str, Any] = {
    "configured": bool(config.DISCORD_CLIENT_ID),
    "client_id": config.DISCORD_CLIENT_ID,
    "enabled": config.DISCORD_RPC_ENABLED,
    "connected": False,
    "last_error": None,
    "last_update_utc": None,
    "details": "",
    "state": "",
    "pipe": "",
}
_LOCK = threading.Lock()
_THREAD: threading.Thread | None = None
_STOP = threading.Event()


def _set_status(**updates: Any) -> None:
    with _LOCK:
        _STATUS.update(updates)


def status() -> dict:
    with _LOCK:
        return dict(_STATUS)


# ---------------------------------------------------------------------------
# Discord IPC transport
# ---------------------------------------------------------------------------


class DiscordIPC:
    """Minimal Discord local RPC client (handshake + SET_ACTIVITY)."""

    def __init__(self, client_id: str) -> None:
        self.client_id = str(client_id).strip()
        self._fh: Any = None
        self._sock: Any = None
        self._open_error: Exception | None = None
        self.pipe = ""

    @property
    def connected(self) -> bool:
        return self._fh is not None or self._sock is not None

    def _open_pipe(self) -> bool:
        self._open_error = None
        if os.name == "nt":
            import _winapi  # type: ignore[import-not-found]
            import msvcrt

            for i in range(10):
                path = rf"\\.\pipe\discord-ipc-{i}"
                try:
                    handle = _winapi.CreateFile(
                        path,
                        _winapi.GENERIC_READ | _winapi.GENERIC_WRITE,
                        0,
                        0,
                        _winapi.OPEN_EXISTING,
                        0,
                        0,
                    )
                except OSError as exc:
                    if self._open_error is None or isinstance(exc, PermissionError):
                        self._open_error = exc
                    continue
                try:
                    fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
                    self._fh = os.fdopen(fd, "r+b", buffering=0)
                    self.pipe = path
                    return True
                except OSError:
                    try:
                        _winapi.CloseHandle(handle)
                    except Exception:  # noqa: BLE001
                        pass
            return False

        # Unix fallback (useful for local development on macOS/Linux).
        import socket

        base = os.environ.get("XDG_RUNTIME_DIR") or os.environ.get("TMPDIR") or "/tmp"
        for i in range(10):
            path = os.path.join(base, f"discord-ipc-{i}")
            if not os.path.exists(path):
                continue
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                sock.connect(path)
                self._sock = sock
                self.pipe = path
                return True
            except OSError as exc:
                self._open_error = exc
                sock.close()
        return False

    def _write_all(self, data: bytes) -> None:
        if self._fh is not None:
            self._fh.write(data)
            try:
                self._fh.flush()
            except Exception:  # noqa: BLE001
                pass
            return
        if self._sock is not None:
            self._sock.sendall(data)
            return
        raise ConnectionError("Discord IPC is not connected")

    def _read_exact(self, size: int) -> bytes:
        chunks: list[bytes] = []
        remaining = size
        while remaining > 0:
            if self._fh is not None:
                chunk = self._fh.read(remaining)
            else:
                chunk = self._sock.recv(remaining)
            if not chunk:
                raise ConnectionError("Discord closed the IPC connection")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def _send_frame(self, opcode: int, payload: dict) -> None:
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self._write_all(struct.pack("<II", opcode, len(body)) + body)

    def _read_frame(self) -> tuple[int, Any]:
        opcode, length = struct.unpack("<II", self._read_exact(8))
        if length > 4 * 1024 * 1024:
            raise ConnectionError("Discord IPC frame too large")
        raw = self._read_exact(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ConnectionError("Discord IPC returned invalid JSON") from exc
        return opcode, payload

    def _read_response(self) -> tuple[int, Any]:
        while True:
            opcode, payload = self._read_frame()
            if opcode == OP_PING:
                self._send_frame(OP_PONG, payload if isinstance(payload, dict) else {})
                continue
            if opcode == OP_PONG:
                continue
            return opcode, payload

    def connect(self) -> None:
        if self.connected:
            return
        if not self.client_id:
            raise ConnectionError("Discord client ID is not configured")
        if not self._open_pipe():
            if isinstance(self._open_error, PermissionError):
                raise ConnectionError(
                    "Discord IPC access denied - restart Discord without administrator rights"
                )
            raise ConnectionError("Discord is not running")
        try:
            self._send_frame(OP_HANDSHAKE, {"v": 1, "client_id": self.client_id})
            opcode, payload = self._read_response()
            if opcode == OP_CLOSE:
                raise ConnectionError("Discord closed the IPC handshake")
            if isinstance(payload, dict) and str(payload.get("evt") or "").upper() == "ERROR":
                raise ConnectionError(str(payload.get("data", {}).get("message") or "Discord RPC error"))
        except Exception:
            self.close()
            raise

    def set_activity(self, activity: dict | None) -> None:
        if not self.connected:
            raise ConnectionError("Discord IPC is not connected")
        args: dict[str, Any] = {"pid": os.getpid()}
        if activity is not None:
            args["activity"] = activity
        payload = {
            "cmd": "SET_ACTIVITY",
            "args": args,
            "nonce": uuid.uuid4().hex,
        }
        self._send_frame(OP_FRAME, payload)
        opcode, response = self._read_response()
        if opcode == OP_CLOSE:
            raise ConnectionError("Discord closed the IPC connection")
        if isinstance(response, dict) and str(response.get("evt") or "").upper() == "ERROR":
            data = response.get("data") if isinstance(response.get("data"), dict) else {}
            raise ConnectionError(str(data.get("message") or "Discord rejected the activity"))

    def close(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except Exception:  # noqa: BLE001
                pass
            self._fh = None
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:  # noqa: BLE001
                pass
            self._sock = None
        self.pipe = ""


# ---------------------------------------------------------------------------
# Presence activity builder (pure, unit-testable)
# ---------------------------------------------------------------------------


def _num(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float("nan")
    return number if math.isfinite(number) else float("nan")


def _ms(value: Any) -> float:
    if not value:
        return float("nan")
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000.0
    except (TypeError, ValueError):
        return float("nan")


def _zulu(ms: float) -> str:
    if not math.isfinite(ms):
        return "N/A"
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%H:%MZ")


def _iata(airport: Any) -> str:
    if not isinstance(airport, dict):
        return "N/A"
    return str(airport.get("iata") or airport.get("icao") or "N/A").upper()


def _phase_label(f: dict, fc: dict) -> str:
    status = str(f.get("status") or "")
    t = f.get("track") or {}
    if status == "completed" or t.get("in_utc"):
        return "COMPLETED"
    if status == "cancelled":
        return "CANCELLED"
    if t.get("on_utc"):
        return "LANDED"
    if t.get("off_utc") or fc.get("airborne"):
        stage = str(fc.get("stage") or "").upper()
        if stage.startswith(("DSC", "APP")) or fc.get("todPassed"):
            return "DESCENT"
        if stage.startswith("CLB"):
            return "CLIMBING"
        if stage.startswith("CRZ"):
            return "CRUISE"
        return "CRUISE"
    track_status = str(t.get("status") or "").lower()
    if track_status == "taxi":
        return "TAXI"
    if track_status == "boarding":
        return "BOARDING"
    if track_status == "airborne":
        return "AIRBORNE"
    if t.get("out_utc"):
        return "PUSHING BACK"
    if status == "live":
        try:
            from ..tracking import gsx as gsx_service

            gsx = gsx_service.cached_status() or {}
            if gsx.get("available") and gsx.get("phase"):
                return str(gsx["phase"]).strip().upper()
        except Exception:  # noqa: BLE001
            pass
        return "ON STAND"
    return "SCHEDULED"


def _timing_label(f: dict) -> str:
    timing = f.get("timing") if isinstance(f.get("timing"), dict) else {}
    label = str(timing.get("label") or "").strip().upper()
    if label:
        return label
    return {"on_time": "ON TIME", "early": "EARLY", "delayed": "DELAYED", "late": "LATE"}.get(
        str(timing.get("code") or "on_time").lower(), "ON TIME"
    )


def _clip(text: str, limit: int = 128) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _assets() -> dict:
    return {
        "large_image": "swiss_dispatch",
        "large_text": "SWISS Dispatch",
    }


IDLE_LINES = (
    "Having a coffee in the Business Class lounge",
    "Flight planning the next sector",
    "Searching for my passport",
    "Reviewing the OFP one more time",
    "Waiting for the next dispatch release",
    "Briefing the crew at the gate",
    "Chasing the perfect departure",
    "Keeping the SWISS fleet on schedule",
    "Checking the weather at LSZH",
    "Polishing the pilot wings",
)


def _gate_text(f: dict) -> str:
    gates = f.get("gates") if isinstance(f.get("gates"), dict) else {}
    dep = str(gates.get("departure") or "").strip()
    arr = str(gates.get("arrival") or "").strip()
    if dep and arr:
        return f"Gate {dep} \u2192 {arr}"
    if dep:
        return f"Gate {dep}"
    if arr:
        return f"Gate {arr}"
    return ""


def idle_activity(now_ms: float | None = None) -> dict:
    now_ms = float(now_ms if now_ms is not None else time.time() * 1000.0)
    # Rotate the idle line every 45 s so Discord stays alive with a bit of personality.
    idx = int(now_ms // 45000) % len(IDLE_LINES)
    return {
        "details": "SWISS Dispatch",
        "state": _clip(IDLE_LINES[idx]),
        "assets": _assets(),
        "instance": False,
    }


def build_activity(flights: list[dict], now_ms: float | None = None) -> dict:
    """Build the Discord activity payload: live flight, else a rotating idle line."""
    now_ms = float(now_ms if now_ms is not None else time.time() * 1000.0)
    live = [f for f in flights if str(f.get("status") or "") == "live"]
    live.sort(key=lambda f: str(f.get("etd_utc") or ""))
    if not live:
        return idle_activity(now_ms)
    f = live[0]
    try:
        from .mobile import flight_forecast

        fc = flight_forecast(f, now_ms) or {}
    except Exception:  # noqa: BLE001
        fc = {}
    flight_no = f.get("flight_number") or "LX"
    details = f"Operating {flight_no} \u00b7 {_iata(f.get('origin'))} \u2192 {_iata(f.get('dest'))}"
    reg = str((f.get("aircraft") or {}).get("reg") or "").strip()
    if reg:
        details = f"{details} ? {reg}"
    bits = [_phase_label(f, fc), _timing_label(f)]
    gate = _gate_text(f)
    if gate:
        bits.append(gate)
    total_nm = _num(fc.get("totalNm"))
    along_nm = _num(fc.get("alongNm"))
    if fc.get("airborne") and math.isfinite(total_nm) and total_nm > 0 and math.isfinite(along_nm):
        pct = max(0, min(100, round(along_nm / total_nm * 100)))
        bits.append(f"{pct}%")
    eta_ms = _num(fc.get("etaMs"))
    if not math.isfinite(eta_ms):
        eta_ms = _ms(f.get("eta_utc"))
    if math.isfinite(eta_ms):
        bits.append(f"ETA {_zulu(eta_ms)}")
    activity: dict[str, Any] = {
        "details": _clip(details),
        "state": _clip(" ? ".join(b for b in bits if b)),
        "assets": _assets(),
        "instance": False,
    }
    if math.isfinite(eta_ms) and eta_ms > now_ms:
        activity["timestamps"] = {"end": int(eta_ms / 1000)}
    return activity


# ---------------------------------------------------------------------------
# Background worker
# ---------------------------------------------------------------------------


def _run() -> None:
    from . import flights as flights_service

    client = DiscordIPC(config.DISCORD_CLIENT_ID)
    last_payload: str | None = None
    last_sent = 0.0
    disabled_sent = False
    while not _STOP.is_set():
        now = now_utc()
        now_ms = now.timestamp() * 1000.0
        try:
            with session() as conn:
                enabled = runtime_settings.discord_rpc_enabled(conn)
                flights = flights_service.list_flights(conn, now) if enabled else []
            if not enabled:
                if client.connected and not disabled_sent:
                    try:
                        client.set_activity(None)
                    except Exception:  # noqa: BLE001
                        client.close()
                disabled_sent = True
                last_payload = None
                _set_status(
                    enabled=False,
                    connected=client.connected,
                    last_error=None,
                    details="",
                    state="Disabled in Settings",
                    pipe=client.pipe,
                )
            else:
                disabled_sent = False
                activity = build_activity(flights, now_ms)
                payload = json.dumps(activity, sort_keys=True, ensure_ascii=False)
                if not client.connected:
                    client.connect()
                    last_payload = None
                mono = time.monotonic()
                if payload != last_payload or mono - last_sent >= RESEND_INTERVAL_SEC:
                    client.set_activity(activity)
                    last_payload = payload
                    last_sent = mono
                    _set_status(
                        enabled=True,
                        connected=True,
                        last_error=None,
                        last_update_utc=iso(now),
                        details=str(activity.get("details") or ""),
                        state=str(activity.get("state") or ""),
                        pipe=client.pipe,
                    )
                else:
                    _set_status(enabled=True, connected=True, pipe=client.pipe)
        except Exception as exc:  # noqa: BLE001 - Discord is optional
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
            last_payload = None
            _set_status(
                enabled=True,
                connected=False,
                last_error=str(exc) or exc.__class__.__name__,
                pipe="",
            )
        _STOP.wait(UPDATE_INTERVAL_SEC)
    try:
        if client.connected:
            client.set_activity(None)
    except Exception:  # noqa: BLE001
        pass
    finally:
        client.close()


def start_background() -> None:
    global _THREAD
    if not config.DISCORD_CLIENT_ID:
        return
    # Do not launch the IPC worker from test suites.
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    if _THREAD is not None and _THREAD.is_alive():
        return
    _STOP.clear()
    _THREAD = threading.Thread(target=_run, name="swiss-dispatch-discord-rpc", daemon=True)
    _THREAD.start()


def stop_background() -> None:
    global _THREAD
    _STOP.set()
    thread = _THREAD
    if thread is not None:
        thread.join(timeout=1.5)
    _THREAD = None

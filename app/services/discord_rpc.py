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
import socket
import struct
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from .. import config
from ..db import session, setting
from . import settings as runtime_settings
from .times import iso, now_utc

OP_HANDSHAKE = 0
OP_FRAME = 1
OP_CLOSE = 2
OP_PING = 3
OP_PONG = 4

UPDATE_INTERVAL_SEC = 8.0
# Idle presence is event-driven (notify() wakes the worker when flights/settings change).
# While no flight is LIVE the worker does not query flights at all; it only sends the
# cached presence every IDLE_HEARTBEAT_SEC so Discord reconnects after a Discord restart.
IDLE_HEARTBEAT_SEC = 60.0
RESEND_INTERVAL_SEC = 35.0
# When music is playing while idle (no live flight), alternate between the Listening
# presence and the normal idle messages on this cadence. Only this idle-music state
# wakes the worker periodically; otherwise it stays event-driven.
MUSIC_ALTERNATION_SEC = 20.0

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
_WAKE = threading.Event()
_BRIDGE_LOCK = threading.Lock()
_BRIDGE_LAST_LAUNCH = 0.0
_BRIDGE_LAST_ERROR = ""
_MUSIC_PRESENCE: dict[str, Any] | None = None


def _set_status(**updates: Any) -> None:
    with _LOCK:
        _STATUS.update(updates)


def status() -> dict:
    with _LOCK:
        return dict(_STATUS)


def notify() -> None:
    """Wake the presence worker (flight changed, went LIVE, or settings toggled).

    Safe to call from any thread and cheap when the worker is already live: a LIVE
    flight keeps its own 8 s polling loop and ignores the wake-up flag.
    """
    _WAKE.set()


def set_music_presence(payload: dict | None) -> None:
    """Remember the player's current song and wake the idle presence worker.

    Only an actively playing track is stored; pausing/stopping clears it so the
    default idle messages come back. Live flight presence always takes priority.
    """
    global _MUSIC_PRESENCE
    if isinstance(payload, dict) and payload.get("playing"):
        title = " ".join(str(payload.get("title") or "").split())
        artist = " ".join(str(payload.get("artist") or "").split())
        provider = str(payload.get("provider") or "").strip().lower()
        _MUSIC_PRESENCE = {
            "playing": True,
            "title": title[:128],
            "artist": artist[:128],
            "provider": provider[:20],
        } if title else None
    else:
        _MUSIC_PRESENCE = None
    notify()


def music_presence() -> dict | None:
    return dict(_MUSIC_PRESENCE) if _MUSIC_PRESENCE else None


def _music_signature(music: dict | None) -> str:
    if not isinstance(music, dict) or not music.get("playing"):
        return ""
    return f"{music.get('title') or ''}\u001f{music.get('artist') or ''}\u001f{music.get('provider') or ''}"


# ---------------------------------------------------------------------------
# Discord IPC transport
# ---------------------------------------------------------------------------


def _pid_alive(pid: int) -> bool:
    """Best-effort check that a parent process is still running."""
    try:
        pid = int(pid or 0)
    except (TypeError, ValueError):
        return True
    if pid <= 0:
        return True
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok and code.value == 259)  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return True
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class DiscordIPC:
    """Minimal Discord local RPC client (handshake + SET_ACTIVITY).

    When Discord runs elevated (as administrator) and Dispatch does not, Windows
    denies direct access to the Discord IPC pipe. In that case a tiny elevated
    bridge process is started via the normal Windows UAC prompt and the IPC
    bytes are relayed over a token-protected 127.0.0.1 socket.
    """

    def __init__(self, client_id: str, *, allow_bridge: bool = True) -> None:
        self.client_id = str(client_id).strip()
        self._fh: Any = None
        self._sock: Any = None
        self._open_error: Exception | None = None
        self.allow_bridge = allow_bridge
        self.pipe = ""

    @property
    def connected(self) -> bool:
        return self._fh is not None or self._sock is not None

    def _open_pipe_direct(self) -> bool:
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

    def _open_bridge(self) -> bool:
        """Launch an elevated relay for a Discord client running as admin."""
        global _BRIDGE_LAST_LAUNCH, _BRIDGE_LAST_ERROR
        if os.name != "nt":
            return False
        now = time.monotonic()
        with _BRIDGE_LOCK:
            if now - _BRIDGE_LAST_LAUNCH < 45.0:
                return False
            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                probe.bind(("127.0.0.1", 0))
                port = int(probe.getsockname()[1])
            finally:
                probe.close()
            token = uuid.uuid4().hex
            repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
            if getattr(sys, "frozen", False):
                exe = sys.executable
                cwd = os.path.dirname(exe) or repo_root
                params = f"--discord-bridge --bridge-port {port} --bridge-token {token} --parent-pid {os.getpid()}"
            else:
                cwd = repo_root
                script = os.path.join(repo_root, "desktop.py")
                exe = sys.executable
                params = f'"{script}" --discord-bridge --bridge-port {port} --bridge-token {token} --parent-pid {os.getpid()}'
            _BRIDGE_LAST_LAUNCH = time.monotonic()
            _BRIDGE_LAST_ERROR = ""
            _set_status(
                connected=False,
                last_error="Discord is running as administrator - approve the Windows prompt to connect.",
            )
            try:
                import ctypes
                from ctypes import wintypes

                shell32 = ctypes.windll.shell32
                shell32.ShellExecuteW.argtypes = [
                    wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                    wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int,
                ]
                shell32.ShellExecuteW.restype = ctypes.c_void_p
                result = shell32.ShellExecuteW(None, "runas", exe, params, cwd, 0)
            except Exception as exc:  # noqa: BLE001
                _BRIDGE_LAST_ERROR = f"Windows administrator prompt failed: {exc}"
                _set_status(connected=False, last_error=_BRIDGE_LAST_ERROR)
                return False
            if int(result or 0) <= 32:
                _BRIDGE_LAST_ERROR = "Discord is running as administrator - the Windows administrator prompt was cancelled."
                _set_status(connected=False, last_error=_BRIDGE_LAST_ERROR)
                return False

        deadline = time.monotonic() + 30.0
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            try:
                sock = socket.create_connection(("127.0.0.1", port), timeout=0.6)
                sock.sendall((token + "\n").encode("ascii"))
                sock.settimeout(None)
                self._sock = sock
                self.pipe = "elevated-admin-bridge"
                self._open_error = None
                return True
            except OSError as exc:
                last_err = exc
                time.sleep(0.25)
        _BRIDGE_LAST_ERROR = (
            "Discord is running as administrator - approve the Windows administrator prompt, "
            "or restart Discord without administrator rights."
        )
        if last_err is not None:
            _BRIDGE_LAST_ERROR = f"{_BRIDGE_LAST_ERROR}"
        _set_status(connected=False, last_error=_BRIDGE_LAST_ERROR)
        return False

    def _open_pipe(self) -> bool:
        if self._open_pipe_direct():
            return True
        if os.name == "nt" and self.allow_bridge and self._open_error is not None:
            denied = isinstance(self._open_error, PermissionError) or getattr(self._open_error, "winerror", None) == 5
            if denied:
                return self._open_bridge()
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
            denied = isinstance(self._open_error, PermissionError) or getattr(self._open_error, "winerror", None) == 5
            if denied:
                raise ConnectionError(
                    _BRIDGE_LAST_ERROR
                    or "Discord is running as administrator - approve the Windows administrator prompt or restart Discord without administrator rights"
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
        # Always send the activity key; Discord expects activity:null to clear the
        # presence cleanly when Dispatch closes.
        args: dict[str, Any] = {"pid": os.getpid(), "activity": activity}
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


def run_bridge(port: int, token: str, parent_pid: int = 0) -> int:
    """Elevated helper: relay Discord IPC to the non-elevated Dispatch process."""
    if not port or not token:
        return 2
    ipc = DiscordIPC("", allow_bridge=False)
    if not ipc._open_pipe_direct():
        return 1
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        server.bind(("127.0.0.1", int(port)))
        server.listen(1)
        server.settimeout(40.0)
        try:
            conn, _addr = server.accept()
        except OSError:
            ipc.close()
            return 3
        conn.settimeout(5.0)
        data = b""
        try:
            while b"\n" not in data and len(data) < 512:
                chunk = conn.recv(256)
                if not chunk:
                    break
                data += chunk
        except OSError:
            pass
        if data.split(b"\n", 1)[0].decode("ascii", "ignore") != token:
            conn.close()
            ipc.close()
            return 4
        conn.settimeout(None)
        alive = threading.Event()
        alive.set()

        def pipe_to_tcp() -> None:
            try:
                while alive.is_set() and ipc._fh is not None:
                    chunk = ipc._fh.read(4096)
                    if not chunk:
                        break
                    conn.sendall(chunk)
            except Exception:  # noqa: BLE001
                pass
            finally:
                alive.clear()
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=pipe_to_tcp, name="discord-bridge-pipe", daemon=True).start()
        try:
            while alive.is_set():
                if parent_pid and not _pid_alive(parent_pid):
                    break
                conn.settimeout(1.0)
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                if ipc._fh is None:
                    break
                ipc._fh.write(chunk)
                try:
                    ipc._fh.flush()
                except Exception:  # noqa: BLE001
                    pass
        except OSError:
            pass
        finally:
            alive.clear()
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
            ipc.close()
        return 0
    finally:
        try:
            server.close()
        except Exception:  # noqa: BLE001
            pass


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
    return {"on_time": "ON TIME", "early": "ON TIME", "delayed": "DELAYED", "late": "LATE"}.get(
        str(timing.get("code") or "on_time").lower(), "ON TIME"
    )


def _clip(text: str, limit: int = 128) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


TRACKER_IMAGE_URLS = {
    "elevatex": "https://freedomstrider39.github.io/swiss-dispatch/assets/tracker-elevatex.png",
    "volanta": "https://freedomstrider39.github.io/swiss-dispatch/assets/tracker-volanta.png",
}
TRACKER_LABELS = {
    "elevatex": "ElevateX",
    "volanta": "Volanta",
}


def _tracker_key(value) -> str:
    text = str(value or "").strip().lower()
    if "volanta" in text:
        return "volanta"
    return "elevatex"


def _assets(tracker: str = "elevatex") -> dict:
    key = _tracker_key(tracker)
    assets = {
        "large_image": "mweb-swiss_1_",
        "large_text": "SWISS Operations Control",
        "small_image": TRACKER_IMAGE_URLS[key],
        "small_text": f"Live track by {TRACKER_LABELS[key]}",
    }
    return assets


IDLE_LINES = (
    "Walking around the terminal",
    "Having a coffee by the window",
    "Enjoying a hot chocolate",
    "Watching planes take off",
    "Plane spotting from the lounge",
    "Browsing the duty free",
    "Finding a quiet seat in departures",
    "Admiring the aircraft on stand",
    "People-watching in the terminal",
    "Stretching my legs before the next gate",
    "Checking out the view from the observation deck",
    "Taking a slow stroll past the gates",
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


def _hm_utc(ms: float) -> str:
    if not math.isfinite(ms) or ms <= 0:
        return "N/A"
    return datetime.fromtimestamp(ms / 1000.0, timezone.utc).strftime("%H:%M") + "Z"


def _duration_text(minutes: float) -> str:
    total = max(0, int(round(minutes)))
    h, m = divmod(total, 60)
    if h and m:
        return f"{h}h {m:02d}m"
    if h:
        return f"{h}h"
    return f"{m}m"


def music_activity(music: dict | None) -> dict | None:
    """Discord 'Listening to <title>' card (activity type 2) for the in-flight player."""
    if not isinstance(music, dict) or not music.get("playing"):
        return None
    title = " ".join(str(music.get("title") or "").split())
    artist = " ".join(str(music.get("artist") or "").split())
    if not title:
        return None
    provider = str(music.get("provider") or "").strip().lower()
    provider_label = {"youtube": "YouTube Music", "audiomack": "Audiomack"}.get(provider, "In-flight music")
    return {
        "type": 2,  # Discord ActivityType.Listening -> renders as "Listening to <details>"
        "details": _clip(title),
        "state": _clip(artist or provider_label),
        "assets": {
            "large_image": "mweb-swiss_1_",
            "large_text": f"SWISS Dispatch \u00b7 {provider_label}",
        },
        "instance": False,
    }


def idle_activity(now_ms: float | None = None, flights: list[dict] | None = None,
                  tracker_name: str = "elevatex", music: dict | None = None,
                  music_phase: bool = False) -> dict:
    now_ms = float(now_ms if now_ms is not None else time.time() * 1000.0)
    # While a song plays and no flight is live, the worker alternates between this
    # Listening card and the normal idle/next-flight messages.
    if music_phase:
        listening = music_activity(music)
        if listening:
            return listening
    upcoming = []
    for f in flights or []:
        if not isinstance(f, dict) or str(f.get("status") or "") != "upcoming":
            continue
        etd_ms = _ms(f.get("etd_utc"))
        if math.isfinite(etd_ms):
            upcoming.append((etd_ms, f))
    upcoming.sort(key=lambda item: item[0])
    if upcoming:
        etd_ms, f = upcoming[0]
        flight_no = str(f.get("flight_number") or f.get("callsign") or "LX").strip()
        origin = _iata(f.get("origin"))
        dest = _iata(f.get("dest"))
        ac = f.get("aircraft") if isinstance(f.get("aircraft"), dict) else {}
        ac_type = str(ac.get("type_icao") or ac.get("type") or "").strip()
        reg = str(ac.get("reg") or "").strip()
        aircraft_txt = f"{ac_type} ({reg})" if ac_type and reg else (reg or ac_type)
        details = f"Next: {flight_no} \u00b7 {origin}-{dest}"
        if aircraft_txt:
            details = f"{details} \u00b7 {aircraft_txt}"
        gate = _gate_text(f)
        mins = max(0.0, (etd_ms - now_ms) / 60000.0)
        when = f"Departs in {_duration_text(mins)}" if mins >= 1 else "Departure due now"
        states = []
        states.append(f"{when} \u00b7 {gate}" if gate else when)
        sched = f"Scheduled {_hm_utc(etd_ms)}"
        if aircraft_txt:
            sched = f"{sched} \u00b7 {aircraft_txt}"
        states.append(sched)
        timing = _timing_label(f)
        states.append(f"{timing} \u00b7 {origin} to {dest}")
        track = f.get("track") if isinstance(f.get("track"), dict) else {}
        tracker = _tracker_key(track.get("source") or tracker_name)
        state = states[int(now_ms // 10000) % len(states)]
        return {
            "details": _clip(details),
            "state": _clip(state),
            "assets": _assets(tracker),
            "instance": False,
        }
    # Between flights: put something lively on BOTH lines instead of repeating the app name.
    idx = int(now_ms // 45000) % len(IDLE_LINES)
    local_hm = datetime.now().strftime("%H:%M")
    details = f"At the terminal \u00b7 {config.HOME_AIRPORT} \u00b7 {local_hm} LT"
    return {
        "details": _clip(details),
        "state": _clip(IDLE_LINES[idx]),
        "assets": _assets(tracker_name),
        "instance": False,
    }


_GEO_CACHE: dict[tuple[float, float], tuple[float, str]] = {}


def _reverse_geocode(lat: float, lon: float) -> str:
    """Reverse-geocoded place for 'Overhead ?': city + country, or the sea/ocean name.

    Cached by a 0.5-degree grid cell (~30 nm) so the Discord worker does not hammer
    Nominatim; failures are cached briefly and fall back to the OFP waypoint / dest city.
    """
    key = (round(lat * 2) / 2, round(lon * 2) / 2)
    now = time.time()
    cached = _GEO_CACHE.get(key)
    if cached and now - cached[0] < (3600 if cached[1] else 300):
        return cached[1]
    label = ""
    try:
        import httpx

        res = httpx.get(
            "https://nominatim.openstreetmap.org/reverse",
            params={
                "format": "jsonv2", "lat": key[0], "lon": key[1],
                "zoom": 10, "addressdetails": 1, "accept-language": "en",
            },
            headers={"User-Agent": "SWISSDispatch/0.15 (personal sim dispatch)"},
            timeout=2.5,
            follow_redirects=True,
        )
        if res.status_code == 200:
            data = res.json()
            addr = data.get("address") if isinstance(data.get("address"), dict) else {}
            cat = str(data.get("category") or "").lower()
            typ = str(data.get("type") or "").lower()
            sea_types = {"sea", "ocean", "bay", "strait", "channel", "gulf", "lagoon", "sound"}
            if cat in ("natural", "waterway") and typ in sea_types:
                label = str(data.get("name") or addr.get("sea") or "").strip()
            else:
                city = (
                    addr.get("city") or addr.get("town") or addr.get("village")
                    or addr.get("municipality") or addr.get("city_district")
                    or addr.get("county") or addr.get("state") or ""
                )
                country = addr.get("country") or ""
                if city and country:
                    label = f"{city}, {country}"
                else:
                    label = str(city or country or data.get("name") or "").strip()
    except Exception:  # noqa: BLE001 - offline / rate limited: use waypoint fallback
        label = ""
    _GEO_CACHE[key] = (now, label)
    return label


def _location_label(f: dict) -> str:
    """'Overhead ?' place: city + country, sea name, or nearest OFP waypoint fallback."""
    pos = (f.get("track") or {}).get("position") or {}
    lat, lon = _num(pos.get("lat")), _num(pos.get("lon"))
    if math.isfinite(lat) and math.isfinite(lon):
        place = _reverse_geocode(lat, lon)
        if place:
            return place
    fixes = ((f.get("ofp_plan") or {}).get("fixes") or []) if isinstance(f.get("ofp_plan"), dict) else []
    if math.isfinite(lat) and math.isfinite(lon) and isinstance(fixes, list):
        best = None
        best_d = float("inf")
        for fix in fixes:
            if not isinstance(fix, dict):
                continue
            flat, flon = _num(fix.get("lat")), _num(fix.get("lon"))
            if not (math.isfinite(flat) and math.isfinite(flon)):
                continue
            d = (flat - lat) ** 2 + ((flon - lon) * math.cos(math.radians(lat))) ** 2
            if d < best_d:
                best_d = d
                best = fix
        if best is not None and best_d < 4.0:
            return str(best.get("name") or best.get("id") or "").strip()
    dest = f.get("dest") or {}
    return str(dest.get("city") or dest.get("name") or _iata(dest) or "").strip()

def _is_live(f: dict) -> bool:
    """True while the app shows this flight LIVE (on stand, boarding, taxi, airborne, landed)."""
    if not isinstance(f, dict):
        return False
    status = str(f.get("status") or "").lower()
    if status == "live":
        return True
    if status in ("completed", "cancelled", "diverted"):
        return False
    track = f.get("track") if isinstance(f.get("track"), dict) else {}
    if track.get("off_utc") and not track.get("on_utc") and not track.get("in_utc"):
        return True
    if track.get("out_utc") and not track.get("in_utc"):
        return True
    pos = track.get("position") if isinstance(track.get("position"), dict) else {}
    if pos.get("on_ground") in (False, 0, "0", "false", "False"):
        return True
    fc = f.get("forecast") if isinstance(f.get("forecast"), dict) else {}
    return bool(fc.get("airborne"))


def _flying(f: dict, fc: dict | None) -> bool:
    """True ONLY when the aircraft is actually in the air (not parked on stand / taxiing).

    Uses the same airborne rule as the app (flight_forecast): not landed and not on the ground
    with a take-off time / airborne tracker state. A flight that is live only because the
    tracker sees the aircraft parked on stand before pushback is NOT flying.
    """
    if not isinstance(f, dict):
        return False
    if str(f.get("status") or "").lower() in ("completed", "cancelled", "diverted"):
        return False
    track = f.get("track") if isinstance(f.get("track"), dict) else {}
    if track.get("on_utc") or track.get("in_utc"):
        return False
    if isinstance(fc, dict) and fc.get("airborne"):
        return True
    pos = track.get("position") if isinstance(track.get("position"), dict) else {}
    if pos.get("on_ground") in (True, 1, "1", "true", "True"):
        return False
    track_status = str(track.get("status") or "").lower()
    if track_status == "airborne":
        return True
    return bool(track.get("off_utc"))


def _track_ms(f: dict, key: str) -> float:
    t = f.get("track") if isinstance(f.get("track"), dict) else {}
    return _ms(t.get(key))


def _gsx_payload(gsx: dict | None) -> dict:
    """GSX status dict: the injected one, or the in-process live cache (best effort)."""
    if isinstance(gsx, dict):
        return gsx
    if gsx is not None:
        return {}
    try:
        from ..tracking import gsx as gsx_service

        data = gsx_service.cached_status()
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _gsx_deboarding(gsx: dict | None) -> bool:
    """True while GSX is actively deboarding (same signal the app uses for its DEBOARDING chip)."""
    g = _gsx_payload(gsx)
    if not (g.get("available") and g.get("running")):
        return False
    if "deboard" in str(g.get("phase") or "").strip().lower():
        return True
    services = g.get("services") if isinstance(g.get("services"), list) else []
    for svc in services:
        if not isinstance(svc, dict):
            continue
        if str(svc.get("id") or "").strip().lower() != "deboarding":
            continue
        state = str(svc.get("state") or "").strip().lower()
        if svc.get("active") or state in ("requested", "in progress", "completing"):
            return True
    return False


def _ground_phase(f: dict, gsx: dict | None = None) -> str:
    """Ground status word for a LIVE flight that is not airborne — the same words the app's
    My flight header shows: ON STAND / BOARDING / PUSHBACK / TAXI / LANDED / AT STAND (+ GSX).

    ``gsx`` is the GSX status dict (available / running / phase); when omitted the in-process
    live GSX cache is read (best effort)."""
    t = f.get("track") if isinstance(f.get("track"), dict) else {}
    track_status = str(t.get("status") or "").lower()
    out_ms, off_ms = _track_ms(f, "out_utc"), _track_ms(f, "off_utc")
    on_ms, in_ms = _track_ms(f, "on_utc"), _track_ms(f, "in_utc")
    if math.isfinite(in_ms) or track_status == "in_block":
        return "DEBOARDING" if _gsx_deboarding(gsx) else "AT STAND"
    if math.isfinite(on_ms):
        return "TAXI" if track_status == "taxi" else "LANDED"
    if math.isfinite(off_ms):
        # Take-off time recorded but the forecast has not flipped to airborne yet.
        return "CLIMBING"
    if math.isfinite(out_ms):
        return "TAXI" if track_status == "taxi" else "PUSHBACK"
    if track_status == "taxi":
        return "TAXI"
    if track_status == "airborne":
        return "CLIMBING"
    if track_status == "boarding":
        return "BOARDING"
    # GSX's live ground phase (same source the app uses while the aircraft is on stand).
    gsx_data = _gsx_payload(gsx)
    if (
        gsx_data.get("available")
        and gsx_data.get("running")
        and gsx_data.get("phase")
    ):
        p = str(gsx_data["phase"]).strip()
        low = p.lower()
        if low in ("services completed", "gsx ready"):
            return "PRE-BOARDING"
        if low in ("pushback", "push-back"):
            return "PUSHBACK"
        if low in ("taxiing", "taxi"):
            return "TAXI"
        if low == "landing":
            return "LANDING"
        if low == "on blocks":
            return "AT STAND"
        if low not in ("on stand", "gpu", "jetway", "stairs"):
            return p.upper()
    if str(f.get("status") or "").lower() == "live":
        return "ON STAND"
    return "SCHEDULED"


def _ground_states(f: dict, now_ms: float, gsx: dict | None = None) -> list[str]:
    """Rotating lines for a live flight on the ground: status word (+ gate) and timing line."""
    phase = _ground_phase(f, gsx)
    gates = f.get("gates") if isinstance(f.get("gates"), dict) else {}
    dep_gate = str(gates.get("departure") or "").strip()
    arr_gate = str(gates.get("arrival") or "").strip()
    timing = _timing_label(f)
    on_ms, in_ms = _track_ms(f, "on_utc"), _track_ms(f, "in_utc")
    landed = math.isfinite(on_ms) or math.isfinite(in_ms)
    if landed:
        first = phase
        arrival_hm = _hm_utc(in_ms if math.isfinite(in_ms) else on_ms)
        second = f"Arrived {arrival_hm}" + (f" \u00b7 Gate {arr_gate}" if arr_gate else "")
        if timing and timing != "ON TIME":
            second = f"{second} \u00b7 {timing}"
    else:
        first = f"{phase} \u00b7 Gate {dep_gate}" if dep_gate and phase in ("ON STAND", "BOARDING", "PRE-BOARDING") else phase
        etd_ms = _ms(f.get("etd_utc"))
        if math.isfinite(etd_ms):
            second = f"{timing} \u00b7 Departs {_hm_utc(etd_ms)}"
        else:
            second = timing
    states: list[str] = []
    for s in (first, second):
        text = str(s or "").strip()
        if text and text not in states:
            states.append(text)
    return states or [phase]


def build_activity(flights: list[dict], now_ms: float | None = None,
                   tracker_name: str = "elevatex", gsx: dict | None = None,
                   music: dict | None = None, music_phase: bool = False) -> dict:
    """Discord presence, tuned to the app's own live status:

    * aircraft actually in the air -> live flight (remaining NM / Overhead place / ETE + timer)
    * flight live on the ground (on stand, boarding, pushback, taxi, landed) -> ground status
      words (never "Overhead ..."); GSX's live ground phase is used while on stand
    * no live flight -> idle: next flight info, or the idle messages between flights.
    """
    now_ms = float(now_ms if now_ms is not None else time.time() * 1000.0)
    try:
        from .mobile import flight_forecast
    except Exception:  # noqa: BLE001
        flight_forecast = None  # type: ignore[assignment]

    def forecast_for(flight: dict) -> dict:
        if flight_forecast is None:
            return {}
        try:
            return flight_forecast(flight, now_ms) or {}
        except Exception:  # noqa: BLE001
            return {}

    active: list[tuple[dict, dict]] = []
    for candidate in flights or []:
        if not _is_live(candidate):
            continue
        active.append((candidate, forecast_for(candidate)))
    if not active:
        return idle_activity(now_ms, flights, tracker_name=tracker_name,
                             music=music, music_phase=music_phase)
    flying = [pair for pair in active if _flying(pair[0], pair[1])]
    flying.sort(key=lambda pair: (str(pair[0].get("etd_utc") or ""), int(pair[0].get("id") or 0)))
    if not flying:
        # Live, but on the ground (on stand / boarding / pushback / taxi / landed).
        ground = sorted(
            active,
            key=lambda pair: (str(pair[0].get("status") or "") != "live", str(pair[0].get("etd_utc") or "")),
        )
        f, fc = ground[0]
        flight_no = str(f.get("flight_number") or f.get("callsign") or "LX").strip()
        origin = _iata(f.get("origin"))
        dest = _iata(f.get("dest"))
        ac = f.get("aircraft") if isinstance(f.get("aircraft"), dict) else {}
        ac_type = str(ac.get("type_icao") or ac.get("type") or "").strip()
        reg = str(ac.get("reg") or "").strip()
        aircraft_txt = f"{ac_type} ({reg})" if ac_type and reg else (reg or ac_type)
        details = f"{flight_no} \u00b7 {origin}-{dest}"
        if aircraft_txt:
            details = f"{details} \u00b7 {aircraft_txt}"
        states = _ground_states(f, now_ms, gsx)
        state = states[int(now_ms // 10000) % len(states)]
        t = f.get("track") or {}
        tracker = _tracker_key(t.get("source") or tracker_name)
        return {
            "details": _clip(details),
            "state": _clip(state),
            "assets": _assets(tracker),
            "instance": False,
        }
    f, fc = flying[0]
    flight_no = str(f.get("flight_number") or f.get("callsign") or "LX").strip()
    origin = _iata(f.get("origin"))
    dest = _iata(f.get("dest"))
    ac = f.get("aircraft") if isinstance(f.get("aircraft"), dict) else {}
    ac_type = str(ac.get("type_icao") or ac.get("type") or "").strip()
    reg = str(ac.get("reg") or "").strip()
    aircraft_txt = f"{ac_type} ({reg})" if ac_type and reg else (reg or ac_type)
    details = f"{flight_no} · {origin}-{dest}"
    if aircraft_txt:
        details = f"{details} · {aircraft_txt}"

    total_nm = _num(fc.get("totalNm"))
    along_nm = _num(fc.get("alongNm"))
    remaining_nm = _num(fc.get("remainingNm"))
    if not math.isfinite(remaining_nm) and math.isfinite(total_nm) and math.isfinite(along_nm):
        remaining_nm = max(0.0, total_nm - along_nm)
    if math.isfinite(remaining_nm):
        state_remaining = f"{int(round(remaining_nm)):,} NM remaining"
    else:
        state_remaining = f"En route to {dest}"
    location = _location_label(f)
    state_location = f"Overhead {location}" if location else ""
    ete_min = _num(fc.get("eteMin"))
    if not math.isfinite(ete_min):
        eta_now = _num(fc.get("etaMs"))
        if not math.isfinite(eta_now):
            eta_now = _ms(f.get("eta_utc"))
        ete_min = max(0.0, (eta_now - now_ms) / 60000.0) if math.isfinite(eta_now) else float("nan")
    if math.isfinite(ete_min):
        total_min = max(0, int(round(ete_min)))
        state_ete = f"Estimated time en-route: {total_min // 60}h {total_min % 60}m"
    else:
        state_ete = ""
    # Rotate like ElevateX: remaining distance -> overhead location -> estimated en-route time.
    states = [s for s in (state_remaining, state_location, state_ete) if s]
    state = states[int(now_ms // 10000) % len(states)] if states else state_remaining

    t = f.get("track") or {}
    tracker = _tracker_key(t.get("source") or tracker_name)
    activity: dict[str, Any] = {
        "details": _clip(details),
        "state": _clip(state),
        "assets": _assets(tracker),
        "instance": False,
    }
    started_ms = _ms(t.get("off_utc"))
    if not math.isfinite(started_ms):
        started_ms = _ms(t.get("out_utc"))
    if math.isfinite(started_ms) and started_ms < now_ms:
        activity["timestamps"] = {"start": int(started_ms / 1000)}
    return activity


# ---------------------------------------------------------------------------
# Background worker
# ---------------------------------------------------------------------------


def _own_flights_for_presence(flights: list[dict], user_id: str | None) -> list[dict]:
    """Keep only flights belonging to the signed-in pilot (legacy ownerless flights count as own)."""
    uid = str(user_id or "").strip()
    own: list[dict] = []
    for f in flights or []:
        if not isinstance(f, dict):
            continue
        pilot = f.get("pilot") if isinstance(f.get("pilot"), dict) else {}
        pilot_id = str(pilot.get("id") or "").strip()
        if not pilot_id or (uid and pilot_id == uid):
            own.append(f)
    return own


def _run() -> None:
    from . import flights as flights_service

    client = DiscordIPC(config.DISCORD_CLIENT_ID)
    last_payload: str | None = None
    last_sent = 0.0
    disabled_sent = False
    enabled = False
    live_mode = False
    cached_activity: dict[str, Any] | None = None
    cached_payload: str | None = None
    refresh = True
    music_show = False
    music_sig = ""
    music_due = 0.0
    music_alternation = False
    while not _STOP.is_set():
        now = now_utc()
        now_ms = now.timestamp() * 1000.0
        delay = UPDATE_INTERVAL_SEC
        force_refresh = False
        music_alternation = False
        try:
            if not refresh and not live_mode:
                # Idle heartbeat: NO database or flight polling. Only keep the Discord IPC
                # socket warm and restore the cached idle presence after a Discord restart.
                if enabled and cached_activity is not None:
                    if not client.connected:
                        client.connect()
                        last_payload = None
                    mono = time.monotonic()
                    if cached_payload != last_payload or mono - last_sent >= RESEND_INTERVAL_SEC:
                        client.set_activity(cached_activity)
                        last_payload = cached_payload
                        last_sent = mono
                    _set_status(enabled=True, connected=True, pipe=client.pipe)
                elif not enabled:
                    _set_status(enabled=False, connected=client.connected, pipe=client.pipe)
                delay = IDLE_HEARTBEAT_SEC
            else:
                tracker_name = "elevatex"
                music = None
                with session() as conn:
                    enabled = runtime_settings.discord_rpc_enabled(conn)
                    if enabled:
                        cloud_uid = str(setting(conn, "cloud_user_id", "") or "").strip()
                        all_flights = flights_service.list_flights(conn, now)
                        flights = _own_flights_for_presence(all_flights, cloud_uid)
                        follow_id = str(setting(conn, "follow_flight_id", "") or "").strip()
                        if follow_id and not any(str(f.get("id")) == follow_id for f in flights):
                            followed = next(
                                (f for f in all_flights
                                 if str(f.get("id")) == follow_id
                                 and str(f.get("status") or "") != "cancelled"),
                                None,
                            )
                            if followed:
                                flights.append(followed)
                    else:
                        flights = []
                    if enabled:
                        tracker_name = runtime_settings.tracker_name(conn)
                        music = music_presence()
                # LIVE means an own/followed flight is actually live. Then presence polls
                # every 8 s as before; otherwise it sleeps until notify() wakes it.
                live_mode = bool(
                    enabled and any(
                        str(f.get("status") or "").lower() in ("live", "airborne")
                        for f in flights
                    )
                )
                if enabled:
                    # Idle + music: show Listening immediately when the song changes, then
                    # alternate with the normal idle messages every MUSIC_ALTERNATION_SEC.
                    now_mono = time.monotonic()
                    sig = _music_signature(music)
                    if not sig:
                        music_show = False
                        music_sig = ""
                        music_due = 0.0
                    elif sig != music_sig:
                        music_sig = sig
                        music_show = True
                        music_due = now_mono + MUSIC_ALTERNATION_SEC
                    elif not live_mode and now_mono >= music_due:
                        music_show = not music_show
                        music_due = now_mono + MUSIC_ALTERNATION_SEC
                    music_alternation = bool(not live_mode and sig)
                else:
                    music_show = False
                    music_sig = ""
                    music_due = 0.0
                if not enabled:
                    if client.connected and not disabled_sent:
                        try:
                            client.set_activity(None)
                        except Exception:  # noqa: BLE001
                            client.close()
                    disabled_sent = True
                    last_payload = None
                    cached_activity = None
                    cached_payload = None
                    live_mode = False
                    delay = IDLE_HEARTBEAT_SEC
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
                    activity = build_activity(
                        flights, now_ms, tracker_name=tracker_name,
                        music=music, music_phase=music_show,
                    )
                    payload = json.dumps(activity, sort_keys=True, ensure_ascii=False)
                    cached_activity = activity
                    cached_payload = payload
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
                    if live_mode:
                        delay = UPDATE_INTERVAL_SEC
                    elif music_alternation:
                        delay = max(0.25, min(IDLE_HEARTBEAT_SEC, music_due - time.monotonic()))
                    else:
                        delay = IDLE_HEARTBEAT_SEC
        except Exception as exc:  # noqa: BLE001 - Discord is optional
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
            last_payload = None
            live_mode = False
            music_alternation = False
            force_refresh = True
            _set_status(
                enabled=True,
                connected=False,
                last_error=str(exc) or exc.__class__.__name__,
                pipe="",
            )
        if _STOP.is_set():
            break
        if live_mode or force_refresh or music_alternation:
            # LIVE polling (or a failed refresh retry) runs on its own clock; notify() wakes
            # are only meaningful while idle, so never shorten the LIVE polling interval.
            # Idle + music wakes on the alternation cadence (no flight polling is added
            # beyond this short idle refresh, and it stops as soon as music/live state ends).
            _STOP.wait(delay)
            _WAKE.clear()
            refresh = True
        else:
            # Idle: sleep until notify() or the IPC heartbeat. A timeout keeps using the
            # cached presence (refresh stays False); a wake-up re-reads flights/settings.
            woke = _WAKE.wait(delay)
            _WAKE.clear()
            refresh = bool(woke)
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
    _WAKE.clear()
    _THREAD = threading.Thread(target=_run, name="swiss-dispatch-discord-rpc", daemon=True)
    _THREAD.start()


def stop_background() -> None:
    global _THREAD
    _STOP.set()
    _WAKE.set()
    thread = _THREAD
    if thread is not None:
        thread.join(timeout=1.5)
    _THREAD = None
    _WAKE.clear()

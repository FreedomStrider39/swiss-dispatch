"""GSX ground status for the active flight (FSDreamTeam GSX Pro / Couatl on this PC).

Two ways to know what GSX is doing on the ground:

1. **GSX Remote API** (primary): GSX Pro runs a small WebSocket server on
   ``ws://127.0.0.1:8744`` (GSX Settings -> Network -> *Remote control server*). After
   subscribing, GSX sends a small ``snapshot`` (menu/message) followed by a burst of
   ``patch`` frames with the live state: ``/stateText`` ("Our airplane is cruising",
   "Our airplane is at the gate", ...), ``/statusHtml``, ``/services`` (Boarding,
   Deboarding, Catering, Refueling, Cleaning, Lavatory, Water, GPU, OperateJetways,
   OperateStairs, DeIce, Departure/Pushback, each with state + progressText),
   ``/aircraft`` and ``/operators``. The state is the snapshot with all patches applied.
2. **Couatl log** (fallback when the remote server is off or not answering): reads the
   tail of ``%APPDATA%\\Virtuali\\Couatl.err`` for the latest GSX message and whether a
   GSX sim session is currently running (``GSX SimStart`` / ``GSX SimStop``), plus
   ``CouatlAddons.ini`` for the remote-server setting.

Nothing here needs SimConnect or the internet. Everything degrades gracefully: no GSX
installed -> ``installed: False``; GSX not running -> ``running: False``.
"""
from __future__ import annotations

import asyncio
import base64
import html as html_lib
import json
import os
import re
import socket
import struct
import threading
import time
from datetime import datetime
from typing import Any

from ..services.times import iso, now_utc

DEFAULT_PORT = 8744
CACHE_TTL_SEC = 2.0
API_TIMEOUT_SEC = 2.5
QUIET_SEC = 0.45

SERVICE_NAMES = {
    "Deboarding": "Deboarding",
    "Catering": "Catering",
    "Refueling": "Refueling",
    "Boarding": "Boarding",
    "Departure": "Pushback",
    "OperateJetways": "Jetway",
    "OperateStairs": "Stairs",
    "GPU": "GPU",
    "DeIce": "De-icing",
    "Lavatory": "Lavatory",
    "Water": "Water",
    "Cleaning": "Cleaning",
}
# GsxServiceState: 1 Available/Callable, 2 Not available, 3 Bypassed, 4 Requested,
# 5 Active (in progress), 6 Completed, 7 Completing. GSX also sends the state as a word.
SERVICE_STATE_BY_RAW = {1: "Available", 2: "Not available", 3: "Bypassed", 4: "Requested",
                        5: "In progress", 6: "Completed", 7: "Completing"}
SERVICE_STATE_LABELS = {
    "available": "Available", "callable": "Available", "notavailable": "Not available",
    "unavailable": "Not available", "bypassed": "Bypassed", "requested": "Requested",
    "active": "In progress", "inprogress": "In progress", "performing": "In progress",
    "completing": "Completing", "completed": "Completed", "complete": "Completed",
}
RUNNING_LABELS = ("Requested", "In progress", "Completing")
# Which service defines the headline phase when several are running.
PHASE_PRIORITY = ("Departure", "Boarding", "Deboarding", "Refueling", "Catering", "DeIce",
                  "Cleaning", "Lavatory", "Water", "GPU", "OperateJetways", "OperateStairs")
PHASE_BY_ID = {"Departure": "Pushback", "OperateJetways": "Jetway", "OperateStairs": "Stairs",
               "Refueling": "Refueling", "DeIce": "De-icing", "Cleaning": "Cleaning",
               "Boarding": "Boarding", "Deboarding": "Deboarding", "Catering": "Catering",
               "Lavatory": "Lavatory", "Water": "Water", "GPU": "GPU"}

_cache: dict[str, Any] = {"at": 0.0, "data": None}
_collect_lock = threading.Lock()


def clear_cache() -> None:
    with _collect_lock:
        _cache["at"] = 0.0
        _cache["data"] = None


def virtuali_dir() -> str:
    """GSX / Couatl data folder (``%APPDATA%\\Virtuali``; overridable for tests)."""
    override = os.getenv("DISPATCH_GSX_DIR", "").strip()
    if override:
        return override
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(appdata, "Virtuali")


def gsx_installed(base: str | None = None) -> bool:
    base = base or virtuali_dir()
    return any(
        os.path.exists(os.path.join(base, name))
        for name in ("GSX", "Couatl.err", "CouatlAddons.ini", "couatl64_boot.log")
    )


def read_settings(base: str | None = None) -> dict:
    """Remote-server setting from ``CouatlAddons.ini`` (only these two keys are read)."""
    base = base or virtuali_dir()
    enabled = True  # GSX ships with the remote server enabled; only an explicit 0 disables it
    port = DEFAULT_PORT
    path = os.path.join(base, "CouatlAddons.ini")
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return {"remote_enabled": enabled, "port": port}
    for line in text.splitlines():
        key, _, value = line.partition("=")
        key = key.strip().lower()
        value = value.strip()
        if key == "remote_server_enabled":
            enabled = value not in ("0", "false", "no", "off", "")
        elif key in ("remote_server_port", "remote_port"):
            try:
                number = int(value)
                if 1 <= number <= 65535:
                    port = number
            except ValueError:
                pass
    return {"remote_enabled": enabled, "port": port}


_MSG_RE = re.compile(r"AssistanceServices\.showMessage\(\)\s+(.+?)\s+(?:WHITE|GREEN|YELLOW|RED|BLUE|ORANGE|GREY|GRAY)\s*$")
_TIME_RE = re.compile(r"^\[(\d{1,2}:\d{2}:\d{2}(?:\.\d+)?)\]\s*(.*)$")


def cached_status() -> dict | None:
    """Last normalized GSX status (if the poller has fetched one)."""
    data = _cache.get("data")
    return data if isinstance(data, dict) else None


def read_couatl_log(base: str | None = None, tail_bytes: int = 160_000) -> dict:
    """Latest GSX message and whether a GSX sim session is running, from ``Couatl.err``."""
    base = base or virtuali_dir()
    info = {"sim_running": False, "last_message": "", "last_message_time": "", "active": False}
    path = os.path.join(base, "Couatl.err")
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as handle:
            trimmed = size > tail_bytes
            if trimmed:
                handle.seek(size - tail_bytes)
            raw = handle.read()
    except OSError:
        return info
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if trimmed and lines:
        lines = lines[1:]  # the first line may be cut in the middle of the file
    sim_running = False
    last_message = ""
    last_time = ""
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if "GSX SimStart" in stripped:
            sim_running = True
        elif "GSX SimStop" in stripped or "Stopping Application" in stripped or "cleanup:" in stripped:
            if "GSX SimStop" in stripped or "Stopping Application" in stripped:
                sim_running = False
        match = _MSG_RE.search(stripped)
        if match:
            last_message = match.group(1).strip()
            time_match = _TIME_RE.match(stripped)
            last_time = time_match.group(1) if time_match else ""
    info.update({
        "sim_running": sim_running,
        "last_message": last_message,
        "last_message_time": last_time,
    })
    return info


# ---------------------------------------------------------------------------
# GSX Remote API: WebSocket on ws://127.0.0.1:8744
# ---------------------------------------------------------------------------

class _WsClosed(RuntimeError):
    pass


class _WsClient:
    def __init__(self, host: str, port: int, timeout: float = API_TIMEOUT_SEC):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode("ascii"))
        buffer = b""
        while b"\r\n\r\n" not in buffer:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("GSX API closed during handshake")
            buffer += chunk
        head, self.buffer = buffer.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise ConnectionError("GSX API refused the WebSocket handshake")

    def _read(self, size: int) -> bytes:
        while len(self.buffer) < size:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("GSX API connection closed")
            self.buffer += chunk
        out, self.buffer = self.buffer[:size], self.buffer[size:]
        return out

    def _send(self, opcode: int, data: bytes = b"") -> None:
        mask = os.urandom(4)
        header = bytearray([0x80 | opcode])
        length = len(data)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", length)
        header += mask
        payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(data))
        self.sock.sendall(bytes(header) + payload)

    def send_json(self, obj: Any) -> None:
        self._send(0x1, json.dumps(obj).encode("utf-8"))

    def recv_json(self, deadline: float) -> Any | None:
        parts: list[bytes] = []
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise TimeoutError("GSX API message timeout")
            if not self.buffer:
                try:
                    self.sock.settimeout(min(remaining, 1.0))
                except OSError:
                    pass
            try:
                first, second = self._read(2)
            except socket.timeout as exc:
                raise TimeoutError("GSX API message timeout") from exc
            final, opcode = first & 0x80, first & 0x0F
            length = second & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if (second & 0x80) else None
            payload = self._read(length)
            if mask:
                payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
            if opcode == 0x9:  # ping -> pong
                self._send(0xA, payload)
                continue
            if opcode == 0x8:
                raise _WsClosed("GSX API closed the connection")
            if opcode in (0x1, 0x0):
                parts.append(payload)
                if final:
                    text = b"".join(parts).decode("utf-8", "replace")
                    try:
                        return json.loads(text)
                    except ValueError:
                        return None

    def close(self) -> None:
        try:
            self._send(0x8)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.sock.close()
        except Exception:  # noqa: BLE001
            pass


def fetch_gsx_snapshot(port: int = DEFAULT_PORT, timeout: float = API_TIMEOUT_SEC) -> dict:
    """Connect to the GSX Remote API, subscribe, request the state and apply patches.

    GSX answers a subscribe with a hello + a small snapshot; the full state (stateText,
    statusHtml, services, aircraft, operators ...) arrives as a snapshot in reply to the
    ``state.get`` command, and later changes arrive as ``patch`` frames. We keep reading
    until the stream has been quiet for a moment and return the merged state.
    """
    deadline = time.time() + timeout
    client = _WsClient("127.0.0.1", port, timeout=timeout)
    hello: dict | None = None
    state: dict[str, Any] = {}
    quiet_until: float | None = None
    got_full = False
    try:
        client.send_json({"type": "subscribe", "id": "subscribe", "channels": ["state", "prompts", "toasts"]})
        client.send_json({"type": "command", "id": "state.get.0", "verb": "state.get", "args": {}})
        while time.time() < deadline:
            now = time.time()
            if got_full and quiet_until is not None and now >= quiet_until:
                break
            wait_until = min(deadline, now + 0.5)
            if got_full and quiet_until is not None:
                wait_until = min(wait_until, quiet_until)
            try:
                message = client.recv_json(wait_until)
            except TimeoutError:
                if got_full and quiet_until is not None and time.time() >= quiet_until:
                    break
                continue
            except (_WsClosed, ConnectionError, OSError):
                break
            if not isinstance(message, dict):
                continue
            kind = str(message.get("type") or "").lower()
            if kind == "hello":
                hello = message
            elif kind == "snapshot":
                state.update({k: v for k, v in message.items() if k not in ("v", "type", "ts", "id")})
                got_full = got_full or any(k in state for k in ("services", "statusHtml", "stateText"))
                quiet_until = time.time() + QUIET_SEC
            elif kind == "patch":
                key = str(message.get("path") or "").lstrip("/")
                if key:
                    value = message.get("value")
                    if value is None:
                        state.pop(key, None)
                    else:
                        state[key] = value
                quiet_until = time.time() + QUIET_SEC
            elif kind == "event":
                quiet_until = time.time() + QUIET_SEC
    finally:
        client.close()
    return {"hello": hello or {}, "snapshot": state if (hello is not None or state) else None}


def _clean_html_lines(html: Any) -> list[str]:
    """Visible text lines of GSX's statusHtml fragment."""
    lines: list[str] = []
    for chunk in re.split(r"(?i)</div>|<br\s*/?>|</p>|</li>|</h[1-6]>", str(html or "")):
        text = html_lib.unescape(re.sub(r"<[^>]+>", " ", chunk))
        text = " ".join(text.split())
        if text:
            lines.append(text)
    return lines


_AIRBORNE_TEXT_RE = re.compile(
    r"^(?:our\s+(?:airplane|aircraft|[\w-]+(?:\s+[\w-]+){0,2})\s+is\s+)?(?:cruising|in\s+flight|enroute|en\s+route|flying)\b",
    re.I,
)


def _friendly_state_text(state_text: str) -> str:
    """Dispatch's own wording for GSX's status sentence.

    GSX describes the airborne phase as "Our airplane is cruising" / "Our airplane is in
    flight"; Dispatch shows that as "Aircraft airborne".
    """
    text = " ".join(str(state_text or "").split())
    if _AIRBORNE_TEXT_RE.match(text):
        return "Aircraft airborne"
    return text


def _phase_from_state_text(state_text: str, aircraft: str = "") -> str:
    """Short headline label from GSX's own status sentence."""
    low = (state_text or "").lower()
    rules = (
        ("cruis", "Airborne"), ("in flight", "Airborne"), ("enroute", "Airborne"), ("en route", "Airborne"),
        ("flying", "Airborne"), ("airborne", "Airborne"),
        ("pushback", "Pushback"), ("push-back", "Pushback"), ("pushing", "Pushback"),
        ("taxi", "Taxiing"), ("deboarding", "Deboarding"), ("boarding", "Boarding"),
        ("refuel", "Refueling"), ("catering", "Catering"), ("cleaning", "Cleaning"),
        ("de-ic", "De-icing"), ("deice", "De-icing"), ("takeoff", "Departing"),
        ("take-off", "Departing"), ("take off", "Departing"), ("departing", "Departing"),
        ("landing", "Landing"), ("approach", "Landing"), ("on blocks", "On blocks"),
        ("at the gate", "On stand"), ("at the stand", "On stand"), ("on stand", "On stand"),
        ("on the ground", "On stand"), ("parked", "On stand"),
    )
    for needle, phase in rules:
        if needle in low:
            return phase
    text = state_text or ""
    if aircraft:
        text = re.sub(rf"^our\s+{re.escape(aircraft)}\s+is\s+", "", text, flags=re.I)
    text = re.sub(r"^our (airplane|aircraft) is\s+", "", text, flags=re.I)
    text = text.strip(" .")
    if not text:
        return "GSX ready"
    return " ".join(word.capitalize() for word in text.split()[:4])[:28]


_PAX_TEXT_RE = re.compile(r"\bpax\s+(\d+)\s*/\s*(\d+)\b", re.I)


def _service_progress(item: dict) -> str:
    """Progress text for a GSX service, with the real passenger total.

    GSX Pro 4.1.2 reports the same boarding/deboarding count in several places and its
    ``progress`` / ``progressText`` is misleading for passengers: the Deboarding service
    carries ``progress = {current: 76, total: 76, unit: "pax"}`` -> ``progressText "76/76"``
    even when 173 passengers are on board. The real figures sit in
    ``detail.pax = {done: 76, total: 173}`` (and the ``statusText`` line ``pax 76/173``).
    Prefer those so the card reads ``76/173 pax``; other services keep GSX's progressText.
    """
    detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
    pax = detail.get("pax") if isinstance(detail.get("pax"), dict) else None
    status_text = str(item.get("statusText") or "")
    done = total = None
    if pax and pax.get("done") is not None and pax.get("total") is not None:
        try:
            done, total = int(pax.get("done") or 0), int(pax.get("total") or 0)
        except (TypeError, ValueError):
            done = total = None
    if done is None:
        match = _PAX_TEXT_RE.search(status_text)
        if match:
            done, total = int(match.group(1)), int(match.group(2))
    if done is not None and total and total > 0:
        return f"{done}/{total} pax"
    text = str(item.get("progressText") or "").strip()
    if text:
        return text
    progress = item.get("progress") if isinstance(item.get("progress"), dict) else {}
    if progress:
        try:
            current, whole = int(progress.get("current") or 0), int(progress.get("total") or 0)
        except (TypeError, ValueError):
            current = whole = 0
        unit = str(progress.get("unit") or "").strip()
        if whole > 0 and unit and unit.lower() != "pax":
            return f"{current}/{whole} {unit}"
    return ""


_GATE_PREFIX_RE = re.compile(
    r"^(?:gate|stand|parking(?:\s+position)?|position|apron|ramp)\s+", re.I
)


def normalize_gate_name(raw: Any) -> str:
    """Short gate/stand code from GSX's ``parking`` label.

    Real GSX examples: ``"Dock A | Gate A 48"`` -> ``"A48"``; ``"Stand 24"`` -> ``"24"``;
    ``"Gate B12"`` -> ``"B12"``. The result fits the 12-character gate input.
    """
    text = " ".join(str(raw or "").split())
    if not text:
        return ""
    # Drop the dock/apron prefix ("Dock A | Gate A 48") and keep the actual stand part.
    if "|" in text:
        text = text.rsplit("|", 1)[-1].strip()
    text = _GATE_PREFIX_RE.sub("", text, count=1).strip()
    # "A 48" -> "A48" (common GSX spacing); leave pure numeric or already compact codes alone.
    text = re.sub(r"^([A-Za-z]{1,3})\s+(\d+[A-Za-z]?)$", r"\1\2", text)
    return text[:12]


def _parking_from_lines(lines: list[str]) -> str:
    """Fallback when ``parking`` is absent: find a 'Dock ... | Gate ...' status line."""
    for line in lines:
        for part in line.split("\u2022"):
            part = part.strip()
            if "|" in part and re.search(r"\b(?:gate|stand|dock|parking|ramp|apron)\b", part, re.I):
                return part
    return ""


def normalize_snapshot(hello: dict | None, snapshot: dict | None) -> dict:
    """Turn the GSX state (snapshot + patches) into the compact status the UI shows."""
    hello = hello or {}
    state = snapshot or {}
    raw_services = state.get("services")
    if not isinstance(raw_services, list):
        raw_services = []
    services: list[dict] = []
    for item in raw_services:
        if not isinstance(item, dict):
            continue
        service_id = str(item.get("id") or "")
        if not service_id:
            continue
        try:
            state_raw = int(item.get("stateRaw") or 0)
        except (TypeError, ValueError):
            state_raw = 0
        label = SERVICE_STATE_LABELS.get(re.sub(r"[^a-z]", "", str(item.get("state") or "").lower()))
        if not label:
            label = SERVICE_STATE_BY_RAW.get(state_raw, "Unknown")
        if label in ("Available", "Not available", "Bypassed", "Unknown"):
            continue  # services that are only offered / not available are not "in play"
        services.append({
            "id": service_id,
            "name": str(item.get("displayName") or SERVICE_NAMES.get(service_id) or service_id),
            "state": label,
            "state_raw": state_raw,
            "active": label in RUNNING_LABELS,
            "progress": _service_progress(item),
            "state_text": str(item.get("stateText") or "").strip(),
            "status_text": str(item.get("statusText") or "").strip(),
            "operator": str(item.get("operator") or "").strip(),
            "can_trigger": bool(item.get("canTrigger")),
        })

    def order(service: dict) -> tuple[int, int]:
        priority = PHASE_PRIORITY.index(service["id"]) if service["id"] in PHASE_PRIORITY else len(PHASE_PRIORITY)
        return (0 if service["active"] else 1, priority)

    services.sort(key=order)
    running = [s for s in services if s["active"]]
    state_text = _friendly_state_text(state.get("stateText"))
    lines = [_friendly_state_text(line) for line in _clean_html_lines(state.get("statusHtml"))]
    aircraft = str(state.get("aircraft") or "").strip()
    raw_parking = str(state.get("parking") or "").strip() or _parking_from_lines(lines)
    gate = normalize_gate_name(raw_parking)
    airport_raw = state.get("airport") if isinstance(state.get("airport"), dict) else {}
    airport_icao = str(airport_raw.get("icao") or "").strip().upper()
    airport = {
        "icao": airport_icao or None,
        "name": str(airport_raw.get("name") or "").strip() or None,
        "country": str(airport_raw.get("country") or "").strip() or None,
    } if (airport_icao or airport_raw.get("name")) else None
    props_raw = state.get("gateProperties") if isinstance(state.get("gateProperties"), list) else []
    gate_properties = [str(p) for p in props_raw if p is not None][:8]
    phase = ""
    detail = ""
    if running:
        priority = {sid: index for index, sid in enumerate(PHASE_PRIORITY)}
        main = min(running, key=lambda s: priority.get(s["id"], len(priority)))
        phase = PHASE_BY_ID.get(main["id"], main["name"])
        detail = main["progress"] or main["state_text"] or state_text
    elif services:
        phase = "Services completed"
        detail = state_text or services[0].get("progress") or services[0].get("state_text") or ""
    if not phase:
        if state_text:
            phase = _phase_from_state_text(state_text, aircraft)
            detail = state_text
        elif lines:
            phase = _phase_from_state_text(lines[0], aircraft)
            detail = _friendly_state_text(lines[0])
        else:
            phase = "On stand"
    return {
        "running": bool(hello.get("gsxRunning", bool(state))),
        "phase": phase,
        "detail": detail,
        "state_text": state_text,
        "lines": lines[:4],
        "services": services,
        "state": state.get("state"),
        "aircraft": aircraft,
        "operators": state.get("operators") if isinstance(state.get("operators"), dict) else {},
        "airport": airport,
        "gate": gate,
        "gate_raw": raw_parking,
        "gate_properties": gate_properties,
    }


def _collect(now: datetime) -> dict:
    base = virtuali_dir()
    installed = gsx_installed(base)
    if not installed:
        return {
            "installed": False, "available": False, "source": "off", "running": False,
            "remote_enabled": False, "port": DEFAULT_PORT, "phase": "Not detected", "detail": "",
            "services": [], "message": "", "note": None, "observed_at": iso(now),
            "airport": None, "gate": "", "gate_raw": "", "gate_properties": [],
        }
    settings = read_settings(base)
    log = read_couatl_log(base)
    result = {
        "installed": True, "available": False, "source": "gsx-log",
        "running": bool(log.get("sim_running")),
        "remote_enabled": bool(settings.get("remote_enabled")),
        "port": int(settings.get("port") or DEFAULT_PORT),
        "phase": "", "detail": "", "services": [],
        "message": log.get("last_message") or "",
        "message_time": log.get("last_message_time") or "",
        "note": None, "observed_at": iso(now),
        "airport": None, "gate": "", "gate_raw": "", "gate_properties": [],
    }
    if settings.get("remote_enabled"):
        try:
            fetched = fetch_gsx_snapshot(result["port"], timeout=API_TIMEOUT_SEC)
        except Exception:  # noqa: BLE001 - GSX not running / port closed
            fetched = {"hello": {}, "snapshot": None}
        if fetched.get("snapshot") is not None:
            status = normalize_snapshot(fetched.get("hello"), fetched.get("snapshot"))
            result.update(status)
            result["source"] = "gsx-api"
            result["available"] = True
            return result
        result["note"] = "GSX Remote API is not answering — start MSFS with GSX running."
    else:
        result["note"] = "GSX Remote control server is off — enable it in GSX Settings → Network."
    if result["running"]:
        result["phase"] = "GSX running"
        result["detail"] = result["message"] or "GSX is running"
    else:
        result["phase"] = "GSX not running"
    return result


def _collect_and_cache(now: datetime) -> dict:
    """Single-flight GSX collection: concurrent cache misses share one build."""
    with _collect_lock:
        cached = _cache.get("data")
        ttl = float(_cache.get("ttl") or CACHE_TTL_SEC)
        if cached is not None and time.time() - float(_cache.get("at") or 0.0) < ttl:
            return dict(cached)
        try:
            data = _collect(now)
        except Exception:  # noqa: BLE001
            data = {
                "installed": False, "available": False, "source": "off", "running": False,
                "remote_enabled": False, "port": DEFAULT_PORT, "phase": "Not detected", "detail": "",
                "services": [], "message": "", "note": None, "observed_at": iso(now),
                "airport": None, "gate": "", "gate_raw": "", "gate_properties": [],
            }
        _cache["at"] = time.time()
        # Desktop polls GSX every 3 s but the server only has fresh state when GSX is
        # actually active; idle GSX can wait much longer (no repeated socket timeouts).
        active = bool(data.get("available") or data.get("running"))
        _cache["ttl"] = 3.5 if active else 30.0
        _cache["data"] = data
        return dict(data)


async def get_gsx_status(now: datetime | None = None) -> dict:
    """Cached GSX ground status (never raises)."""
    now = now or now_utc()
    cached = _cache.get("data")
    ttl = float(_cache.get("ttl") or CACHE_TTL_SEC)
    if cached is not None and time.time() - float(_cache.get("at") or 0.0) < ttl:
        return dict(cached)
    return await asyncio.to_thread(_collect_and_cache, now)

"""Live real-world Zurich Airport (LSZH) departures & arrivals board.

Uses the official Zurich Airport public flight feed that powers the airport
website: https://flightdata.flughafen-zuerich.ch/flights?date=YYYY-MM-DD

Only Swiss carriers are kept: SWISS (LX), Edelweiss (WK), Helvetic (2L) and
Chair Airlines (CS).
Responses are cached briefly server-side and the last good board is kept when the
airport feed is temporarily unreachable.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from .times import iso, now_utc, parse_iso
from ..version import app_version

BOARD_URL = "https://flightdata.flughafen-zuerich.ch/flights"
ZURICH_TZ = ZoneInfo("Europe/Zurich")
CARRIER_CODES = frozenset({"LX", "WK", "2L", "CS"})
CARRIER_NAME_HINTS = ("swiss", "edelweiss", "helvetic", "chair")
CARRIER_ALIASES = {
    "LX": "LX", "SWR": "LX", "SWISS": "LX",
    "WK": "WK", "EDW": "WK", "EDELWEISS": "WK",
    "2L": "2L", "OAW": "2L", "HVL": "2L", "HELVETIC": "2L", "HELVETIC AIRWAYS": "2L",
    # Chair Airlines: IATA CS, ICAO CSW, radio callsign EIGER (ICAO CSW / IATA CS).
    "CS": "CS", "CSW": "CS", "CHAIR": "CS", "CHAIR AIRLINES": "CS", "EIGER": "CS",
}
CARRIER_DISPLAY = {"LX": "SWISS", "WK": "Edelweiss", "2L": "Helvetic", "CS": "Chair"}
CACHE_SECONDS = 45.0
REQUEST_TIMEOUT = 12.0
USER_AGENT = f"SWISSDispatch/{app_version()} (personal sim dispatch)"
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_STATUS_BY_CODE = {
    2: "Closed",
    3: "Boarding",
    4: "Departed",
    7: "Landed",
    8: "Cancelled",
    13: "Go to Gate",
    200: "Rolling",
    201: "Approach",
    202: "En Route",
}

_CACHE: dict[str, dict[str, Any]] = {}
_LOCK = threading.RLock()


def clear_cache() -> None:
    with _LOCK:
        _CACHE.clear()


def _fetch_day(day: str) -> list[dict]:
    res = httpx.get(
        BOARD_URL,
        params={"date": day},
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        timeout=REQUEST_TIMEOUT,
        follow_redirects=True,
    )
    res.raise_for_status()
    data = res.json()
    return data if isinstance(data, list) else []


def _utc_text(value) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return iso(parse_iso(text))
    except Exception:  # noqa: BLE001
        return None


def _local_time(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return parse_iso(text).astimezone(ZURICH_TZ).strftime("%H:%M")
    except Exception:  # noqa: BLE001
        return ""


def _canonical_carrier(raw: dict) -> str:
    """Map any SWISS Group spelling (LX/SWR, WK/EDW, 2L/OAW/HVL or airline name)
    to the canonical IATA code used by the live timetable."""
    code = str(raw.get("FLC") or "").strip().upper()
    if code in CARRIER_ALIASES:
        return CARRIER_ALIASES[code]
    name = str(raw.get("airline") or "").strip().lower()
    if "edelweiss" in name:
        return "WK"
    if "helvetic" in name:
        return "2L"
    if "chair" in name:
        return "CS"
    if "swiss" in name:
        return "LX"
    return ""


def _is_group_carrier(raw: dict) -> bool:
    return bool(_canonical_carrier(raw))


def _flight_number(code: str, raw_number) -> str:
    number = str(raw_number or "").strip()
    if number.isdigit():
        number = str(int(number))
    return f"{code}{number}" if code and number else (code or number or "LX")


def _status_text(raw: dict, direction: str) -> str:
    text = str(raw.get("statusTextEn") or raw.get("statusTextDe") or "").strip()
    if text:
        return text
    code = raw.get("statusCode")
    try:
        code_int = int(code) if code is not None and str(code).strip() != "" else None
    except (TypeError, ValueError):
        code_int = None
    if code_int in _STATUS_BY_CODE:
        return _STATUS_BY_CODE[code_int]
    if direction == "A" and (raw.get("ATA") or raw.get("ATD")):
        return "Landed"
    if direction == "D" and (raw.get("ATD") or raw.get("ATD")):
        return "Departed"
    if raw.get("ETA") or raw.get("ETD"):
        return "Estimated"
    return "Scheduled"


def _normalize(raw: dict, day: str) -> dict | None:
    if not isinstance(raw, dict):
        return None
    sdt = str(raw.get("SDT") or "").strip()
    if sdt and sdt[:10] != day:
        return None
    direction = str(raw.get("flightType") or "").strip().upper()
    if direction not in ("D", "A"):
        return None
    code = _canonical_carrier(raw)
    if not code:
        return None
    if direction == "D":
        scheduled_raw = raw.get("STD")
        estimated_raw = raw.get("ETD")
        actual_raw = raw.get("ATD")
        airport_iata = str(raw.get("PDS") or "").strip().upper()
    else:
        scheduled_raw = raw.get("STA")
        estimated_raw = raw.get("ETA")
        actual_raw = raw.get("ATA")
        airport_iata = str(raw.get("POR") or "").strip().upper()
    scheduled_utc = _utc_text(scheduled_raw)
    estimated_utc = _utc_text(estimated_raw)
    actual_utc = _utc_text(actual_raw)
    belt = raw.get("BDC")
    # Only pass through a real callsign if the airport feed ever supplies one.
    # Never invent one from the flight number; the board UI simply leaves it out.
    callsign = str(
        raw.get("callsign") or raw.get("callSign") or raw.get("CS") or raw.get("atcCallsign") or ""
    ).strip()
    return {
        "id": str(raw.get("id") or ""),
        "type": direction,
        "flight_number": _flight_number(code, raw.get("FLN")),
        "callsign": callsign,
        "carrier_code": code,
        "airline": CARRIER_DISPLAY.get(code, str(raw.get("airline") or "").strip()),
        "codeshares": str(raw.get("codeShare") or "").strip(),
        "airport_iata": airport_iata,
        "city": str(raw.get("cityEn") or raw.get("cityDe") or "").strip(),
        "airport_name": str(raw.get("airportName") or "").strip(),
        "scheduled_utc": scheduled_utc,
        "estimated_utc": estimated_utc,
        "actual_utc": actual_utc,
        "scheduled_local": _local_time(scheduled_raw),
        "estimated_local": _local_time(estimated_raw),
        "actual_local": _local_time(actual_raw),
        "gate": str(raw.get("GAT") or "").strip(),
        "terminal": str(raw.get("TER") or "").strip(),
        "belt": str(belt).strip() if belt is not None and str(belt).strip() else "",
        "checkin": str(raw.get("CAM") or "").strip(),
        "checkin_self_bag_drop": str(raw.get("checkinSelfBagDrop") or "").strip(),
        "status": _status_text(raw, direction),
        "status_code": raw.get("statusCode"),
        "aircraft": str(raw.get("ICT") or raw.get("model") or "").strip(),
        "registration": str(raw.get("REG") or "").strip(),
        "airline_logo": str(raw.get("airlineLogo") or "").strip(),
        "_sort": scheduled_utc or "",
    }


def _normalize_day(raw_flights: list[dict], day: str) -> tuple[list[dict], list[dict]]:
    departures: list[dict] = []
    arrivals: list[dict] = []
    for raw in raw_flights or []:
        if not _is_group_carrier(raw):
            continue
        row = _normalize(raw, day)
        if not row:
            continue
        if row["type"] == "D":
            departures.append(row)
        else:
            arrivals.append(row)
    departures.sort(key=lambda r: (r["_sort"], r["flight_number"]))
    arrivals.sort(key=lambda r: (r["_sort"], r["flight_number"]))
    for row in departures + arrivals:
        row.pop("_sort", None)
    return departures, arrivals


def _resolve_day(date: str | None, now: datetime) -> str:
    local_now = now.astimezone(ZURICH_TZ)
    if date and _DATE_RE.match(str(date).strip()):
        candidate = str(date).strip()
        try:
            datetime.strptime(candidate, "%Y-%m-%d")
            return candidate
        except ValueError:
            pass
    return local_now.strftime("%Y-%m-%d")


def board_payload(date: str | None = None, now: datetime | None = None,
                  force: bool = False) -> dict:
    now = now or now_utc()
    day = _resolve_day(date, now)
    mono = time.monotonic()
    with _LOCK:
        cached = _CACHE.get(day)
        if cached and not force and mono - cached["_mono"] < CACHE_SECONDS:
            payload = dict(cached["payload"])
            payload["cached"] = True
            return payload
    try:
        raw_flights = _fetch_day(day)
        departures, arrivals = _normalize_day(raw_flights, day)
        payload = {
            "date": day,
            "timezone": "Europe/Zurich",
            "source": "Zurich Airport official flight data",
            "source_url": BOARD_URL,
            "updated_at": iso(now),
            "stale": False,
            "cached": False,
            "error": None,
            "carriers": ["LX", "WK", "2L", "CS"],
            "departures": departures,
            "arrivals": arrivals,
        }
        with _LOCK:
            _CACHE[day] = {"_mono": mono, "payload": payload}
        return dict(payload)
    except Exception as exc:  # noqa: BLE001 - airport feed is optional
        message = str(exc) or exc.__class__.__name__
        with _LOCK:
            cached = _CACHE.get(day)
        if cached:
            payload = dict(cached["payload"])
            payload.update({
                "stale": True,
                "cached": True,
                "error": message,
            })
            return payload
        return {
            "date": day,
            "timezone": "Europe/Zurich",
            "source": "Zurich Airport official flight data",
            "source_url": BOARD_URL,
            "updated_at": iso(now),
            "stale": True,
            "cached": False,
            "error": message,
            "carriers": ["LX", "WK", "2L", "CS"],
            "departures": [],
            "arrivals": [],
        }


_AIRLINE_BY_CARRIER = {"LX": "SWR", "WK": "EDW", "2L": "OAW", "CS": "CSW"}
_ZURICH_AIRPORT = {
    "icao": "LSZH", "iata": "ZRH", "name": "Zurich Airport",
    "city": "Zurich", "country": "Switzerland", "tz": "Europe/Zurich",
}


def _lookup_code(raw: str) -> tuple[str, str]:
    text = re.sub(r"[^A-Z0-9]", "", str(raw or "").upper())
    if not text:
        return "", ""
    for prefix in ("SWR", "EDW", "OAW", "HVL", "CSW", "EIGER", "LX", "WK", "2L", "CS"):
        if text.startswith(prefix):
            rest = text[len(prefix):]
            m = re.match(r"^(\d+)", rest)
            if m:
                return CARRIER_ALIASES.get(prefix, ""), m.group(1)
    m = re.match(r"^(\d+)$", text)
    if m:
        return "", m.group(1)
    return "", ""


def flight_suggestion(
    flight_number: str = "",
    callsign: str | None = None,
    date: str | None = None,
    origin: str | None = None,
    dest: str | None = None,
    now: datetime | None = None,
    force: bool = False,
) -> dict:
    """Autofill suggestion from the real-world Zurich timetable (LSZH departures/arrivals).

    Matches a SWISS (LX/SWR), Edelweiss (WK/EDW), Helvetic (2L/OAW/HVL) or Chair
    (CS/CSW/EIGER) flight number or callsign on the selected date and returns route data
    for the manual filing form.
    The aircraft is deliberately not part of the suggestion.
    """
    now = now or now_utc()
    fn_text = re.sub(r"[^A-Z0-9]", "", str(flight_number or "").upper())
    cs_text = re.sub(r"[^A-Z0-9]", "", str(callsign or "").upper())
    code, digits = _lookup_code(fn_text)
    if not code or not digits:
        cs_code, cs_digits = _lookup_code(cs_text)
        if cs_code and cs_digits and (not digits or cs_digits == digits):
            code, digits = cs_code, cs_digits
    wanted = f"{code}{digits}" if code and digits else ""
    day = _resolve_day(date, now)
    empty = {
        "found": False, "flight_number": wanted or fn_text, "date": day,
        "origin": None, "dest": None, "airline": "", "airline_icao": "",
        "carrier_code": "", "airport_iata": "", "city": "", "airport_name": "",
        "gate": "", "terminal": "", "status": "", "direction": "",
        "scheduled_utc": "", "estimated_utc": "", "scheduled_local": "",
        "estimated_local": "", "aircraft": "",
    }
    if not wanted:
        return empty
    payload = board_payload(date=date, now=now, force=force)
    if payload.get("error") and not (payload.get("departures") or payload.get("arrivals")):
        empty["error"] = payload.get("error")
        return empty
    hint_o = str(origin or "").strip().upper()
    hint_d = str(dest or "").strip().upper()
    prefer_dir = ""
    if hint_o == "LSZH" and hint_d != "LSZH":
        prefer_dir = "D"
    elif hint_d == "LSZH" and hint_o != "LSZH":
        prefer_dir = "A"
    cands: list[tuple[str, dict]] = []
    for direction, rows in (("D", payload.get("departures") or []), ("A", payload.get("arrivals") or [])):
        for row in rows:
            row_no = re.sub(r"[^A-Z0-9]", "", str(row.get("flight_number") or "").upper())
            row_cs = re.sub(r"[^A-Z0-9]", "", str(row.get("callsign") or "").upper())
            if row_no != wanted and not (cs_text and row_cs and row_cs == cs_text):
                continue
            cands.append((direction, row))
    if not cands:
        return empty
    now_ms = now.timestamp() * 1000.0

    def rank(item: tuple[str, dict]) -> tuple:
        direction, row = item
        cancelled = 1 if "cancel" in str(row.get("status") or "").lower() else 0
        dir_rank = 0 if (not prefer_dir or direction == prefer_dir) else 1
        try:
            sched_ms = parse_iso(str(row.get("scheduled_utc") or "")).timestamp() * 1000.0
            diff = abs(sched_ms - now_ms)
        except Exception:  # noqa: BLE001
            diff = float("inf")
        return (cancelled, dir_rank, diff)

    direction, row = min(cands, key=rank)
    other = {
        "icao": "",
        "iata": str(row.get("airport_iata") or "").strip().upper(),
        "name": str(row.get("airport_name") or "").strip(),
        "city": str(row.get("city") or "").strip(),
        "country": "",
        "tz": "",
    }
    origin_ap = dict(_ZURICH_AIRPORT) if direction == "D" else other
    dest_ap = other if direction == "D" else dict(_ZURICH_AIRPORT)
    carrier = str(row.get("carrier_code") or "").upper()
    return {
        "found": True,
        "date": payload.get("date") or day,
        "direction": direction,
        "type": direction,
        "flight_number": row.get("flight_number") or wanted,
        "callsign": row.get("callsign") or "",
        "carrier_code": carrier,
        "airline": row.get("airline") or CARRIER_DISPLAY.get(carrier, ""),
        "airline_icao": _AIRLINE_BY_CARRIER.get(carrier, "SWR"),
        "origin": origin_ap,
        "dest": dest_ap,
        "origin_iata": origin_ap.get("iata") or "",
        "dest_iata": dest_ap.get("iata") or "",
        "airport_iata": other["iata"],
        "city": other["city"],
        "airport_name": other["name"],
        "scheduled_utc": row.get("scheduled_utc") or "",
        "estimated_utc": row.get("estimated_utc") or "",
        "actual_utc": row.get("actual_utc") or "",
        "scheduled_local": row.get("scheduled_local") or "",
        "estimated_local": row.get("estimated_local") or "",
        "gate": row.get("gate") or "",
        "terminal": row.get("terminal") or "",
        "status": row.get("status") or "",
        "aircraft": row.get("aircraft") or "",
        "registration": row.get("registration") or "",
    }


def gate_suggestion(flight_number: str, date: str | None = None,
                    now: datetime | None = None, force: bool = False) -> dict:
    """Suggested departure gate from today's real-world Zurich departures."""
    wanted = re.sub(r"[^A-Z0-9]", "", str(flight_number or "").upper())
    payload = board_payload(date=date, now=now, force=force)
    base = {
        "found": False,
        "flight_number": wanted,
        "gate": "",
        "city": "",
        "airport_iata": "",
        "scheduled_local": "",
        "actual_local": "",
        "status": "",
        "date": payload.get("date"),
    }
    if not wanted:
        return base
    matches = []
    for row in payload.get("departures") or []:
        row_no = re.sub(r"[^A-Z0-9]", "", str(row.get("flight_number") or "").upper())
        if row_no != wanted or not row.get("gate"):
            continue
        departed = bool(row.get("actual_utc")) or "departed" in str(row.get("status") or "").lower()
        if not departed:
            continue
        matches.append(row)
    if not matches:
        return base
    matches.sort(key=lambda r: str(r.get("scheduled_utc") or ""), reverse=True)
    row = matches[0]
    return {
        "found": True,
        "flight_number": row.get("flight_number") or wanted,
        "gate": row.get("gate") or "",
        "city": row.get("city") or "",
        "airport_iata": row.get("airport_iata") or "",
        "scheduled_local": row.get("scheduled_local") or "",
        "actual_local": row.get("actual_local") or "",
        "status": row.get("status") or "",
        "date": payload.get("date"),
    }

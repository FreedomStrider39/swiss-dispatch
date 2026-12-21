"""Dispatcher Assistant powered by NVIDIA NIM (OpenAI-compatible chat + tools)."""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from .. import config
from ..db import row, rows, set_setting
from . import chain
from . import flights as flights_service
from . import settings as runtime_settings
from .times import now_utc

DEFAULT_MODEL = "meta/llama-3.3-70b-instruct"
DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"
MAX_TOOL_STEPS = 6

MILESTONE_KEYS = (
    "ofp_offset_min",
    "gsx_offset_min",
    "boarding_offset_min",
    "close_offset_min",
    "push_offset_min",
)
_SETTING_TEXT_KEYS = (
    "pilot_name",
    "simbrief_user",
    "elevatex_user_id",
    "elevatex_url",
    "volanta_username",
    "nvidia_model",
)
_FLIGHT_FIELDS = (
    "aircraft",
    "flight_number",
    "origin",
    "dest",
    "date",
    "etd_local",
    "block_min",
    "notes",
    "alternate",
    "route",
    "flight_level",
    "cost_index",
    "pax",
)

SYSTEM_PROMPT = """You are the Dispatcher Assistant inside SWISS Dispatch, a personal OCC-style dispatch tool for a virtual SWISS pilot.
Help the pilot plan and organise flights, understand delays, turnarounds, airport requirements, fleet choices, timing codes, or anything else they ask.
You have tools and CAN make changes in Dispatch on the pilot's behalf:
- file a flight (create_flight), amend it (update_flight), cancel it (delete_flight)
- change non-secret settings such as pilot name, SimBrief/ElevateX/Volanta IDs, feed URL, NVIDIA model and milestone offsets (update_settings)
- change an aircraft's minimum gap, category or active status (update_aircraft)
- look up airports and runways (search_airports, get_airport) and list current flights (list_flights)
When the pilot asks you to change, fix, file, move, cancel or organise something, use the tools directly and then briefly summarise what changed. For normal questions, chat or advice, just reply conversationally without calling tools. Do not ask for confirmation when the request is clear; if something important is ambiguous, ask one short question.
Rules:
- Use the LIVE DISPATCH CONTEXT below as the source of truth. Flight IDs shown as [id=...] are the IDs to pass to update_flight/delete_flight; never invent an ID.
- Be practical, concise and friendly. Use short paragraphs or bullet lists.
- Times: give UTC/Zulu and local times clearly when relevant (e.g. 09:00 ZRH LT / 08:00Z).
- Turnaround rules: light A220 35 min base, medium-haul A320/A321 45 min, heavy A330/A340 75 min, B777 90 min; outstations add +10 min (light/medium) or +15 min (heavy), and +5 more at small/unscheduled airports. Delays cascade automatically to later flights on the same aircraft.
- Timing codes: ON TIME under 15 min delay, DELAYED 15-44 min, LATE 45+ min.
- Never claim a change succeeded unless the tool result says ok. If a tool returns an error (for example an unknown airport or the live-flight filing lock), explain it briefly and suggest the fix.
- You cannot change API keys or secrets with tools; ask the pilot to do that in Settings.
- Flight releases (OFP review + PIC signature) can only be signed by the pilot in the Flight release section; you cannot sign or void one. Amending an operational detail voids a signed release and it must be signed again.
- When filing a flight, the date is the origin-local calendar date and etd_local is origin-local HH:MM.
"""


def _fn(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
            },
        },
    }


TOOL_DEFINITIONS = [
    _fn(
        "search_airports",
        "Search the worldwide airport database by ICAO, IATA, name, city or country.",
        {
            "query": {"type": "string", "description": "ICAO, IATA, airport name, city or country"},
            "limit": {"type": "integer", "description": "Max results (1-25)", "default": 10},
        },
        ["query"],
    ),
    _fn(
        "get_airport",
        "Get details and open runways for one airport by ICAO or IATA code.",
        {"icao": {"type": "string", "description": "ICAO or IATA code, e.g. LSZH or ZRH"}},
        ["icao"],
    ),
    _fn(
        "list_flights",
        "List all currently filed flights with IDs, status, timing codes and turnaround info.",
        {},
    ),
    _fn(
        "create_flight",
        "File a new flight in Dispatch. Applies validation, live-flight filing lock and automatic turnaround coordination.",
        {
            "aircraft": {"type": "string", "description": "SWISS registration from the fleet, e.g. HB-IJB"},
            "flight_number": {"type": "string", "description": "e.g. LX1022 (or 1022)"},
            "origin": {"type": "string", "description": "Departure ICAO, e.g. LSZH"},
            "dest": {"type": "string", "description": "Arrival ICAO, e.g. EDDB"},
            "date": {"type": "string", "description": "Origin-local date YYYY-MM-DD"},
            "etd_local": {"type": "string", "description": "Origin-local off-blocks HH:MM"},
            "block_min": {"type": "integer", "description": "Gate-to-gate minutes (optional; auto-estimated if omitted)"},
            "alternate": {"type": "string", "description": "Alternate ICAO (optional)"},
            "route": {"type": "string", "description": "Route string (optional)"},
            "flight_level": {"type": "string", "description": "Initial altitude e.g. FL350 (optional)"},
            "cost_index": {"type": "string", "description": "Cost index (optional)"},
            "pax": {"type": "integer", "description": "Passengers (optional)"},
            "notes": {"type": "string", "description": "Dispatcher remarks (optional)"},
        },
        ["aircraft", "flight_number", "origin", "dest", "date", "etd_local"],
    ),
    _fn(
        "update_flight",
        "Amend an existing flight by its numeric ID. Provide only the fields that should change.",
        {
            "flight_id": {"type": "integer", "description": "Flight ID from the context/list_flights"},
            **{
                key: {"type": "string", "description": f"New {key} (optional)"}
                for key in _FLIGHT_FIELDS
                if key not in ("block_min", "pax")
            },
            "block_min": {"type": "integer", "description": "New block time in minutes (optional)"},
            "pax": {"type": "integer", "description": "New passenger count (optional)"},
        },
        ["flight_id"],
    ),
    _fn(
        "delete_flight",
        "Cancel and remove a flight by its numeric ID; later flights of that aircraft are recalculated.",
        {"flight_id": {"type": "integer", "description": "Flight ID from the context/list_flights"}},
        ["flight_id"],
    ),
    _fn(
        "update_settings",
        "Change non-secret Dispatch settings: pilot display name, SimBrief/ElevateX/Volanta IDs, ElevateX feed URL, NVIDIA model, or milestone offsets.",
        {
            "pilot_name": {"type": "string"},
            "simbrief_user": {"type": "string", "description": "Numeric SimBrief Pilot ID, or empty to clear"},
            "elevatex_user_id": {"type": "string", "description": "ElevateX user ID or username"},
            "elevatex_url": {"type": "string", "description": "Feed URL starting http(s)://"},
            "volanta_username": {"type": "string", "description": "Volanta username (public profile)"},
            "nvidia_model": {"type": "string", "description": "NVIDIA NIM model ID"},
            "ofp_offset_min": {"type": "integer", "description": "-480..120"},
            "gsx_offset_min": {"type": "integer", "description": "-480..120"},
            "boarding_offset_min": {"type": "integer", "description": "-480..120"},
            "close_offset_min": {"type": "integer", "description": "-480..120"},
            "push_offset_min": {"type": "integer", "description": "-480..120"},
        },
    ),
    _fn(
        "update_aircraft",
        "Change a fleet aircraft's minimum gap (minutes at base), category (light/medium/heavy) or active status (1/0).",
        {
            "reg": {"type": "string", "description": "Registration, e.g. HB-IJB"},
            "min_turn": {"type": "integer", "description": "Minimum base gap in minutes (10-240)"},
            "category": {"type": "string", "enum": ["light", "medium", "heavy"]},
            "active": {"type": "integer", "enum": [0, 1]},
        },
        ["reg"],
    ),
]


class AssistantError(RuntimeError):
    """NVIDIA NIM request/config error; ``status_code`` maps to HTTP."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


def _local_hhmm(dt: datetime, tz_name: str | None) -> str:
    try:
        return dt.astimezone(ZoneInfo(tz_name or "UTC")).strftime("%H:%M")
    except Exception:  # noqa: BLE001
        return "--:--"


def build_context(conn: sqlite3.Connection, now: datetime | None = None) -> str:
    """Compact live snapshot of fleet + flights for the assistant system prompt."""
    now = now or now_utc()
    home = rows(
        conn,
        "SELECT icao, iata, name, city, country, tz FROM airport WHERE icao = ?",
        (config.HOME_AIRPORT,),
    )
    home = home[0] if home else {"icao": config.HOME_AIRPORT, "tz": "UTC"}
    tz_name = home.get("tz") or "UTC"

    lines: list[str] = []
    pilot = runtime_settings.pilot_name(conn) or "Pilot"
    lines.append(f"Pilot: {pilot}")
    lines.append(
        f"Airline: SWISS International Air Lines (SWR / LX), home base "
        f"{home.get('icao')} ({tz_name})"
    )
    lines.append(
        f"Current time: {now.strftime('%Y-%m-%d %H:%M')}Z / "
        f"{_local_hhmm(now, tz_name)} {home.get('iata') or ''} local".rstrip()
    )

    fleet = rows(
        conn,
        "SELECT ac.reg, ac.type_icao, ac.type_name, ac.min_turn, ac.category, ac.active "
        "FROM aircraft ac ORDER BY CASE ac.category WHEN 'light' THEN 0 "
        "WHEN 'medium' THEN 1 ELSE 2 END, ac.reg",
    )
    category_extra = {"light": 10, "medium": 10, "heavy": 15}
    lines.append(f"\nFleet ({len(fleet)} aircraft):")
    for ac in fleet:
        cat = str(ac.get("category") or "medium").strip().lower()
        extra = category_extra.get(cat, 10)
        status = "" if ac.get("active", 1) else " [INACTIVE]"
        lines.append(
            f"- {ac['reg']} {ac.get('type_name') or ac.get('type_icao')} "
            f"({ac.get('type_icao')}, {cat}); min gap {ac.get('min_turn')} min base, "
            f"+{extra} min outstation{status}"
        )

    flights = flights_service.list_flights(conn, now)
    lines.append(f"\nFiled flights ({len(flights)}):")
    if not flights:
        lines.append("- None filed yet.")
    for flight in flights[:40]:
        timing = flight.get("timing") or {}
        aircraft = flight.get("aircraft") or {}
        origin = flight.get("origin") or {}
        dest = flight.get("dest") or {}
        coord = "coordinated" if flight.get("coordinated") else "as filed"
        line = (
            f"- [id={flight['id']}] {flight['flight_number']} | {aircraft.get('reg')} "
            f"{aircraft.get('type_icao')} ({aircraft.get('category', 'medium')}) | "
            f"{origin.get('icao')}→{dest.get('icao')} | "
            f"filed {flight['filed_etd_utc']} → ETD {flight['etd_local']} "
            f"{origin.get('iata') or origin.get('icao')} LT / {flight['etd_utc']} | ETA "
            f"{flight['eta_local']} {dest.get('iata') or dest.get('icao')} LT / "
            f"{flight['eta_utc']} | {str(flight.get('status', '')).upper()} | timing "
            f"{timing.get('label', '?')} {timing.get('delay_min', 0)} min "
            f"({timing.get('basis', '?')}), {coord}"
        )
        turn = flight.get("turn")
        if turn:
            line += (
                f"; turnaround before: {turn['min_turn']} min at {turn.get('turn_airport')} "
                f"({turn['base_turn_min']} base + {turn['outstation_extra_min']} outstation; "
                f"previous {turn['from_flight']} lands {turn['in_utc']})"
            )
        briefing = flight.get("arrival_briefing") or {}
        b_airport = briefing.get("airport") or {}
        b_turn = briefing.get("turnaround") or {}
        if b_airport:
            role = "home base" if b_turn.get("is_home_base") else "outstation"
            line += (
                f"; arrival {b_airport.get('icao')} ({role}), turnaround there "
                f"{b_turn.get('min_turn')} min"
            )
            plan = briefing.get("turnaround_plan") or {}
            if plan:
                basis = plan.get("basis") or {}
                if basis.get("label"):
                    line += f" [{basis['label']}]"
                line += (
                    f": {plan.get('power', {}).get('badge', '?')}, "
                    f"{plan.get('catering', {}).get('name', '?')}, "
                    f"{plan.get('cleaning', {}).get('label', '?')} clean, "
                    f"{plan.get('lavatory', {}).get('badge', '?')}, "
                    f"{plan.get('potable_water', {}).get('badge', '?')}, "
                    f"{plan.get('fuel', {}).get('badge', '?')}, "
                    f"baggage {plan.get('baggage', {}).get('method', '?')}"
                )
        if flight.get("released"):
            line += (
                f"; flight release SIGNED by PIC {flight.get('released_by')} "
                f"at {flight.get('released_at_utc')}"
            )
        elif str(flight.get("status") or "") != "completed":
            line += "; flight release NOT SIGNED (OFP review & PIC sign-off pending)"
        lines.append(line)
    if len(flights) > 40:
        lines.append(f"- ... {len(flights) - 40} more flights not shown")

    lines.append(
        "\nIntegrations: SimBrief "
        + ("configured" if runtime_settings.simbrief_user(conn) else "not configured")
        + "; ElevateX "
        + (
            "configured"
            if runtime_settings.elevatex_user_id(conn)
            else "needs user ID in Settings"
        )
        + "; Volanta "
        + (
            "configured"
            if runtime_settings.volanta_username(conn)
            else "needs username in Settings"
        )
        + "; active tracker: "
        + runtime_settings.tracker_name(conn)
        + "."
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Tools available to the assistant
# ---------------------------------------------------------------------------


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _airport_summary(item: dict) -> dict:
    return {
        "icao": item.get("icao"),
        "iata": item.get("iata"),
        "name": item.get("name"),
        "city": item.get("city"),
        "country": item.get("country"),
        "tz": item.get("tz"),
        "elevation_ft": item.get("elevation_ft"),
        "airport_type": item.get("airport_type"),
        "scheduled_service": bool(item.get("scheduled_service")),
    }


def _tool_search_airports(conn: sqlite3.Connection, args: dict) -> dict:
    query = str(args.get("query") or "").strip()
    try:
        limit = max(1, min(int(args.get("limit") or 10), 25))
    except (TypeError, ValueError):
        limit = 10
    if not query:
        raise ValueError("query is required")
    upper = query.upper()
    escaped = _like_escape(upper)
    contains = f"%{escaped}%"
    prefix = f"{escaped}%"
    found = rows(
        conn,
        """SELECT icao, iata, name, city, country, tz, elevation_ft, airport_type,
                  scheduled_service
           FROM airport
           WHERE UPPER(icao) LIKE ? ESCAPE '\\'
              OR UPPER(COALESCE(iata, '')) LIKE ? ESCAPE '\\'
              OR UPPER(name) LIKE ? ESCAPE '\\'
              OR UPPER(COALESCE(city, '')) LIKE ? ESCAPE '\\'
              OR UPPER(COALESCE(country, '')) LIKE ? ESCAPE '\\'
           ORDER BY
             CASE WHEN UPPER(icao) = ? OR UPPER(COALESCE(iata, '')) = ? THEN 0
                  WHEN UPPER(icao) LIKE ? ESCAPE '\\'
                    OR UPPER(COALESCE(iata, '')) LIKE ? ESCAPE '\\' THEN 1
                  WHEN scheduled_service = 1 AND COALESCE(iata, '') <> '' THEN 2
                  ELSE 3 END,
             LENGTH(name), name COLLATE NOCASE
           LIMIT ?""",
        (contains, contains, contains, contains, contains, upper, upper, prefix, prefix, limit),
    )
    return {"ok": True, "airports": [_airport_summary(a) for a in found]}


def _tool_get_airport(conn: sqlite3.Connection, args: dict) -> dict:
    code = str(args.get("icao") or "").strip().upper()
    if not code:
        raise ValueError("icao is required")
    airport = row(
        conn,
        """SELECT icao, iata, name, city, country, tz, lat, lon, elevation_ft,
                  airport_type, scheduled_service
           FROM airport WHERE UPPER(icao) = ? OR UPPER(COALESCE(iata, '')) = ? LIMIT 1""",
        (code, code),
    )
    if not airport:
        raise LookupError(f"Unknown airport: {code}")
    runways = rows(
        conn,
        """SELECT le_ident, he_ident, length_ft, width_ft, surface, lighted
           FROM runway WHERE airport_id = (SELECT id FROM airport WHERE icao = ?)
             AND closed = 0
           ORDER BY COALESCE(length_ft, 0) DESC, le_ident, he_ident""",
        (airport["icao"],),
    )
    result = _airport_summary(airport)
    result["home_base"] = airport["icao"] == config.HOME_AIRPORT
    result["runways"] = runways
    return {"ok": True, "airport": result}


def _flight_summary(flight: dict) -> dict:
    return {
        "id": flight["id"],
        "flight_number": flight["flight_number"],
        "aircraft": flight["aircraft"]["reg"],
        "type": flight["aircraft"]["type_icao"],
        "origin": flight["origin"]["icao"],
        "dest": flight["dest"]["icao"],
        "filed_etd_utc": flight["filed_etd_utc"],
        "etd_utc": flight["etd_utc"],
        "eta_utc": flight["eta_utc"],
        "etd_local": flight["etd_local"],
        "eta_local": flight["eta_local"],
        "coordinated": flight["coordinated"],
        "status": flight["status"],
        "timing": flight["timing"],
        "turn_min": (flight["turn"] or {}).get("min_turn"),
    }


def _tool_list_flights(conn: sqlite3.Connection, args: dict, now: datetime) -> dict:
    flights = flights_service.list_flights(conn, now)
    return {"ok": True, "flights": [_flight_summary(f) for f in flights]}


def _tool_create_flight(conn: sqlite3.Connection, args: dict, now: datetime) -> dict:
    data = {k: args[k] for k in _FLIGHT_FIELDS if k in args and args[k] is not None}
    # Normalise numeric strings the model may send.
    for numeric in ("block_min", "pax"):
        if numeric in data and isinstance(data[numeric], str) and data[numeric].strip().isdigit():
            data[numeric] = int(data[numeric])
    result = flights_service.create_flight(conn, data, now)
    flight = result["flight"]
    coord = (
        f" (filed {flight['filed_etd_utc']}, moved +{flight['turn']['shift_min']} min)"
        if flight.get("coordinated") and flight.get("turn")
        else ""
    )
    return {
        "ok": True,
        "message": (
            f"Filed {flight['flight_number']} {flight['origin']['icao']}→{flight['dest']['icao']} "
            f"on {flight['aircraft']['reg']}, ETD {flight['etd_utc']} / {flight['etd_local']} local, "
            f"ETA {flight['eta_utc']}{coord}."
        ),
        "flight": _flight_summary(flight),
        "shifts": result.get("shifts") or [],
    }


def _tool_update_flight(conn: sqlite3.Connection, args: dict, now: datetime) -> dict:
    raw_id = args.get("flight_id")
    try:
        flight_id = int(raw_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("flight_id must be an integer") from exc
    patch = {k: args[k] for k in _FLIGHT_FIELDS if k in args and args[k] is not None}
    if not patch:
        raise ValueError("No fields to update were provided")
    for numeric in ("block_min", "pax"):
        if numeric in patch and isinstance(patch[numeric], str) and patch[numeric].strip().isdigit():
            patch[numeric] = int(patch[numeric])
    result = flights_service.update_flight(conn, flight_id, patch, now)
    flight = result["flight"]
    return {
        "ok": True,
        "message": (
            f"Updated {flight['flight_number']} ({flight['aircraft']['reg']} "
            f"{flight['origin']['icao']}→{flight['dest']['icao']}): ETD {flight['etd_utc']}, "
            f"ETA {flight['eta_utc']}."
        ),
        "flight": _flight_summary(flight),
        "shifts": result.get("shifts") or [],
    }


def _tool_delete_flight(conn: sqlite3.Connection, args: dict, now: datetime) -> dict:
    try:
        flight_id = int(args.get("flight_id"))
    except (TypeError, ValueError) as exc:
        raise ValueError("flight_id must be an integer") from exc
    result = flights_service.delete_flight(conn, flight_id, now)
    return {
        "ok": True,
        "message": f"Cancelled flight #{flight_id}.",
        "shifts": result.get("shifts") or [],
    }


def _tool_update_settings(conn: sqlite3.Connection, args: dict) -> dict:
    changed: list[str] = []
    for key, value in args.items():
        if value is None:
            continue
        if key in MILESTONE_KEYS:
            try:
                number = int(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{key} must be a whole number of minutes") from exc
            if number < -480 or number > 120:
                raise ValueError(f"{key} must be between -480 and 120 minutes")
            set_setting(conn, key, str(number))
            changed.append(key)
            continue
        if key not in _SETTING_TEXT_KEYS:
            raise ValueError(f"Unknown or unsupported setting: {key}")
        text = str(value).strip()
        if key == "simbrief_user" and text and not text.isdigit():
            raise ValueError("SimBrief user ID must be numeric (Pilot ID).")
        if key == "elevatex_url" and text and not text.startswith(("http://", "https://")):
            raise ValueError("ElevateX feed URL must start with http:// or https://")
        if key == "volanta_username":
            text = text.lstrip("@").strip()
            if text and not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", text):
                raise ValueError(
                    "Volanta username may only contain letters, numbers, dots, underscores and hyphens."
                )
        if key == "nvidia_model" and len(text) > 100:
            raise ValueError("NVIDIA model ID must be at most 100 characters.")
        if not text:
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        else:
            set_setting(conn, key, text)
        changed.append(key)
    if not changed:
        raise ValueError("No supported settings were provided")
    effective = runtime_settings.effective(conn)
    return {
        "ok": True,
        "message": f"Updated settings: {', '.join(changed)}.",
        "changed": changed,
        "settings": effective,
    }


def _tool_update_aircraft(conn: sqlite3.Connection, args: dict, now: datetime) -> dict:
    reg = str(args.get("reg") or "").strip().upper()
    if not reg:
        raise ValueError("reg is required")
    aircraft = row(conn, "SELECT * FROM aircraft WHERE UPPER(reg) = ?", (reg,))
    if not aircraft:
        raise LookupError(f"Unknown aircraft registration: {reg}")
    updates: list[str] = []
    params: list = []
    if "min_turn" in args and args["min_turn"] is not None:
        try:
            min_turn = int(args["min_turn"])
        except (TypeError, ValueError) as exc:
            raise ValueError("min_turn must be an integer") from exc
        if min_turn < 10 or min_turn > 240:
            raise ValueError("min_turn must be between 10 and 240 minutes")
        conn.execute("UPDATE aircraft SET min_turn = ? WHERE id = ?", (min_turn, aircraft["id"]))
        updates.append(f"min gap {min_turn} min")
    if "category" in args and args["category"] is not None:
        category = str(args["category"]).strip().lower()
        if category not in ("light", "medium", "heavy"):
            raise ValueError("category must be light, medium or heavy")
        conn.execute("UPDATE aircraft SET category = ? WHERE id = ?", (category, aircraft["id"]))
        updates.append(f"category {category}")
    if "active" in args and args["active"] is not None:
        active = 1 if int(args["active"]) else 0
        conn.execute("UPDATE aircraft SET active = ? WHERE id = ?", (active, aircraft["id"]))
        updates.append("active" if active else "inactive")
    if not updates:
        raise ValueError("Provide min_turn, category or active to change")
    updated = chain.aircraft_record(conn, aircraft["id"])
    shifts = []
    if any(u.startswith("min gap") or u.startswith("category") for u in updates):
        shifts = chain.coordinate_chain(conn, updated, now)
    return {
        "ok": True,
        "message": f"Updated {reg}: {', '.join(updates)}.",
        "aircraft": {
            "reg": updated["reg"],
            "type": updated["type_icao"],
            "category": updated.get("category"),
            "min_turn": updated.get("min_turn"),
            "active": bool(updated.get("active", 1)),
        },
        "shifts": shifts,
    }


def _execute_tool(
    conn: sqlite3.Connection, name: str, args: dict, now: datetime
) -> dict:
    try:
        if name == "search_airports":
            return _tool_search_airports(conn, args)
        if name == "get_airport":
            return _tool_get_airport(conn, args)
        if name == "list_flights":
            return _tool_list_flights(conn, args, now)
        if name == "create_flight":
            return _tool_create_flight(conn, args, now)
        if name == "update_flight":
            return _tool_update_flight(conn, args, now)
        if name == "delete_flight":
            return _tool_delete_flight(conn, args, now)
        if name == "update_settings":
            return _tool_update_settings(conn, args)
        if name == "update_aircraft":
            return _tool_update_aircraft(conn, args, now)
        return {"ok": False, "error": f"Unknown tool: {name}"}
    except (ValueError, LookupError, TypeError, KeyError) as exc:
        return {"ok": False, "error": str(exc)}
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"Database error: {exc}"}


async def _post_completion(api_key: str, base_url: str, payload: dict) -> dict:
    """POST to NVIDIA NIM's OpenAI-compatible chat completions endpoint."""
    try:
        async with httpx.AsyncClient(timeout=90, follow_redirects=True) as client:
            response = await client.post(
                f"{base_url.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                json=payload,
            )
    except httpx.TimeoutException as exc:
        raise AssistantError("NVIDIA NIM did not answer in time. Please try again.", 504) from exc
    except httpx.HTTPError as exc:
        raise AssistantError(f"Could not reach NVIDIA NIM: {exc}", 502) from exc

    if response.status_code >= 400:
        detail = ""
        try:
            data = response.json()
            error = data.get("error") if isinstance(data, dict) else None
            if isinstance(error, dict):
                detail = error.get("message") or error.get("detail") or ""
            elif isinstance(error, str):
                detail = error
            elif isinstance(data, dict):
                detail = data.get("detail") or data.get("message") or ""
        except ValueError:
            detail = response.text[:300]
        raise AssistantError(
            f"NVIDIA NIM error {response.status_code}: {detail or 'request failed'}",
            502,
        )
    try:
        data = response.json()
    except ValueError as exc:
        raise AssistantError("NVIDIA NIM returned non-JSON data.", 502) from exc
    if not isinstance(data, dict) or not data.get("choices"):
        raise AssistantError("NVIDIA NIM returned an unexpected response.", 502)
    return data


async def chat(
    conn: sqlite3.Connection,
    messages: list[dict],
    now: datetime | None = None,
) -> dict:
    now = now or now_utc()
    api_key = runtime_settings.nvidia_api_key(conn)
    if not api_key:
        raise AssistantError(
            "NVIDIA NIM API key is not set. Open Settings → Dispatcher Assistant "
            "and paste your NVIDIA API key (from build.nvidia.com).",
            400,
        )
    model = runtime_settings.nvidia_model(conn) or DEFAULT_MODEL
    base_url = config.NVIDIA_BASE_URL or DEFAULT_BASE_URL
    context = build_context(conn, now)
    wire_messages: list[dict] = [
        {
            "role": "system",
            "content": (
                SYSTEM_PROMPT
                + "\n\n--- LIVE DISPATCH CONTEXT ---\n"
                + context
                + "\n--- END CONTEXT ---"
            ),
        },
        *[{"role": m["role"], "content": m["content"]} for m in messages],
    ]
    executed: list[dict] = []

    for step in range(MAX_TOOL_STEPS):
        payload = {
            "model": model,
            "messages": wire_messages,
            "tools": TOOL_DEFINITIONS,
            "tool_choice": "auto",
            "temperature": 0.3,
            "top_p": 0.9,
            "max_tokens": 1000,
            "stream": False,
        }
        data = await _post_completion(api_key, base_url, payload)
        try:
            message = data["choices"][0].get("message") or {}
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise AssistantError("NVIDIA NIM returned an unexpected response.", 502) from exc

        tool_calls = message.get("tool_calls") or []
        if not tool_calls and isinstance(message.get("function_call"), dict):
            legacy = message["function_call"]
            tool_calls = [
                {
                    "id": f"call_{step}",
                    "type": "function",
                    "function": {
                        "name": legacy.get("name") or "",
                        "arguments": legacy.get("arguments") or "{}",
                    },
                }
            ]
        if tool_calls:
            normalized = []
            for index, call in enumerate(tool_calls):
                fn = call.get("function") if isinstance(call, dict) else None
                fn = fn if isinstance(fn, dict) else {}
                normalized.append(
                    {
                        "id": call.get("id") or f"call_{step}_{index}",
                        "type": "function",
                        "function": {
                            "name": str(fn.get("name") or ""),
                            "arguments": fn.get("arguments") or "{}",
                        },
                    }
                )
            wire_messages.append(
                {
                    "role": "assistant",
                    "content": message.get("content") or "",
                    "tool_calls": normalized,
                }
            )
            for call in normalized:
                name = call["function"]["name"]
                raw_args = call["function"]["arguments"]
                try:
                    args = (
                        json.loads(raw_args)
                        if isinstance(raw_args, str)
                        else (raw_args or {})
                    )
                    if not isinstance(args, dict):
                        raise ValueError("arguments must be a JSON object")
                except (ValueError, TypeError) as exc:
                    result = {"ok": False, "error": f"Invalid tool arguments: {exc}"}
                    args = {}
                else:
                    result = _execute_tool(conn, name, args, now)
                wire_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": json.dumps(result, default=str),
                    }
                )
                executed.append(
                    {
                        "name": name,
                        "arguments": args,
                        "ok": bool(result.get("ok")),
                        "detail": result.get("message") or result.get("error") or "",
                    }
                )
            continue

        content = message.get("content")
        if isinstance(content, list):
            content = " ".join(
                str(part.get("text") or "") if isinstance(part, dict) else str(part)
                for part in content
            )
        reply = str(content or "").strip()
        if not reply and executed:
            reply = "Done."
        if not reply:
            raise AssistantError("NVIDIA NIM returned an empty reply.", 502)
        return {
            "reply": reply,
            "model": data.get("model") or model,
            "usage": data.get("usage"),
            "actions": executed,
            "changed": any(item.get("ok") for item in executed),
        }

    raise AssistantError(
        "The assistant made too many tool calls without finishing. "
        "Please ask again more specifically.",
        502,
    )

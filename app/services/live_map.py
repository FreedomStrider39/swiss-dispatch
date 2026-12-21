"""Combined live traffic map: ElevateX + Volanta public live feeds.

Both feeds come from the public live-traffic endpoints already used by the own-flight
trackers, but without the own-pilot filter, so the Home live map can show every sim
aircraft that is currently flying or parked with a reported position:

* ElevateX: ``GET https://api.elevatex.app/live/elvtx-traffic.json`` (public, optional
  bearer token from Settings).  Items carry ``origin``/``destination`` objects with
  coordinates and names, a ``position`` block (metres, m/s) and ``atcRoute``.
* Volanta: ``GET {volanta_api_url}/api/v1/Flights/Volanta/Slim`` (public, optional
  bearer token).  Items carry ``originIcao``/``destinationIcao`` (looked up in our
  bundled airport database), a ``position`` block (feet, knots) and ``atcRoute``.

The merged, compact payload is cached for a few seconds so the Home map can refresh
without hammering the feeds.  Source failures are reported per source and the last
successful snapshot of that source is kept when available.
"""
from __future__ import annotations

import asyncio
import math
import sqlite3
import time
from datetime import UTC, datetime

import httpx

from ..db import rows
from . import settings as runtime_settings
from .times import iso, now_utc

CACHE_TTL_SEC = 15.0
MAX_POSITION_GAP_SEC = 900
M_TO_FT = 3.28084
MPS_TO_KT = 1.943844

_cache: dict = {"at": 0.0, "key": None, "data": None}
_last_good: dict[str, list[dict]] = {"elevatex": [], "volanta": []}


def clear_cache() -> None:
    _cache.update({"at": 0.0, "key": None, "data": None})
    _last_good["elevatex"] = []
    _last_good["volanta"] = []


def _safe_float(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _safe_int(value) -> int | None:
    number = _safe_float(value)
    return int(round(number)) if number is not None else None


def _valid_latlon(lat, lon) -> bool:
    return lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180


def _items(payload) -> list[dict]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("data", "flights", "results", "items"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        if payload.get("id"):
            return [payload]
    return []


def _parse_iso(value) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return iso(datetime.fromtimestamp(ts, UTC))
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return iso(parsed)


def _airport_lookup(conn: sqlite3.Connection, codes: set[str]) -> dict[str, dict]:
    wanted = sorted({str(code or "").strip().upper() for code in codes if code})
    found: dict[str, dict] = {}
    for start in range(0, len(wanted), 400):
        chunk = wanted[start:start + 400]
        placeholders = ",".join("?" for _ in chunk)
        for rec in rows(
            conn,
            f"SELECT icao, iata, name, city, lat, lon FROM airport "
            f"WHERE UPPER(icao) IN ({placeholders})",
            tuple(chunk),
        ):
            found[str(rec["icao"]).upper()] = rec
    return found


def _airport_brief(
    icao: str | None,
    airports: dict[str, dict],
    *,
    info: dict | None = None,
) -> dict | None:
    code = str(icao or (info or {}).get("icao") or "").strip().upper()
    if not code and not info:
        return None
    rec = airports.get(code) or {}
    src = info if isinstance(info, dict) else {}
    lat = _safe_float(src.get("latitude"))
    lon = _safe_float(src.get("longitude"))
    if lat is None or lon is None:
        lat = _safe_float(rec.get("lat"))
        lon = _safe_float(rec.get("lon"))
    return {
        "icao": code or None,
        "iata": str(src.get("iata") or rec.get("iata") or "").strip().upper() or None,
        "name": src.get("name") or rec.get("name") or None,
        "city": src.get("municipality") or src.get("city") or rec.get("city") or None,
        "lat": round(lat, 4) if lat is not None else None,
        "lon": round(lon, 4) if lon is not None else None,
    }


def great_circle_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius_nm = 3440.065
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius_nm * math.asin(min(1.0, math.sqrt(a)))


def normalize_elevatex(
    payload, airports: dict[str, dict] | None = None
) -> list[dict]:
    """Turn an ElevateX live-traffic payload into map aircraft records."""
    airports = airports or {}
    out: list[dict] = []
    for item in _items(payload):
        if item.get("cancelled"):
            continue
        position = item.get("position") if isinstance(item.get("position"), dict) else {}
        lat = _safe_float(position.get("latitude"))
        lon = _safe_float(position.get("longitude"))
        if not _valid_latlon(lat, lon):
            continue
        origin = item.get("origin") if isinstance(item.get("origin"), dict) else {}
        dest = item.get("destination") if isinstance(item.get("destination"), dict) else {}
        aircraft = item.get("aircraft") if isinstance(item.get("aircraft"), dict) else {}
        user = item.get("user") if isinstance(item.get("user"), dict) else {}

        out_utc = item.get("aobt") or item.get("offBlocks")
        off_utc = item.get("atot")
        on_utc = item.get("aldt")
        in_utc = item.get("aibt") or item.get("onBlocks")
        on_ground = bool(in_utc or on_utc or item.get("completed")) or not off_utc

        alt_m = _safe_float(position.get("altitude"))
        gs_mps = _safe_float(position.get("groundSpeed"))
        vs_mps = _safe_float(position.get("verticalSpeed"))
        callsign = str(item.get("callsign") or "").strip() or None
        flight = str(item.get("flightNumber") or "").strip() or callsign
        reg = str(
            item.get("aircraftRegistration") or aircraft.get("registration") or ""
        ).strip().upper() or None
        updated = _parse_iso(item.get("updatedAt")) or _parse_iso(position.get("createdAt"))
        raw_route = str(item.get("atcRoute") or "").strip()
        out.append({
            "id": "e:" + str(item.get("id") or f"{reg or ''}-{callsign or flight or len(out)}"),
            "source": "elevatex",
            "callsign": callsign,
            "flight": flight,
            "reg": reg,
            "type": str(item.get("aircraftIcao") or aircraft.get("typeCode") or "").strip().upper() or None,
            "lat": round(lat, 5),
            "lon": round(lon, 5),
            "alt_ft": int(round(alt_m * M_TO_FT)) if alt_m is not None else None,
            "gs_kt": int(round(gs_mps * MPS_TO_KT)) if gs_mps is not None else None,
            "heading": round(_safe_float(position.get("heading")) or 0.0, 1),
            "vertical_fpm": int(round(vs_mps * M_TO_FT * 60)) if vs_mps is not None else None,
            "on_ground": on_ground,
            "simulator": str(item.get("simulator") or "").strip() or None,
            "pilot": str(user.get("username") or item.get("username") or "").strip() or None,
            "origin": _airport_brief(origin.get("icao"), airports, info=origin),
            "dest": _airport_brief(dest.get("icao"), airports, info=dest),
            "route": raw_route[:600] or None,
            "updated_at": updated,
        })
    return out


def normalize_volanta(
    payload, airports: dict[str, dict] | None = None
) -> list[dict]:
    """Turn a Volanta ``Flights/Volanta/Slim`` payload into map aircraft records."""
    airports = airports or {}
    out: list[dict] = []
    for item in _items(payload):
        position = item.get("position") if isinstance(item.get("position"), dict) else {}
        lat = _safe_float(position.get("latitude"))
        lon = _safe_float(position.get("longitude"))
        if not _valid_latlon(lat, lon):
            continue
        on_ground_raw = position.get("onGround")
        if isinstance(on_ground_raw, bool):
            on_ground = on_ground_raw
        else:
            speed = _safe_float(position.get("groundSpeed")) or 0.0
            alt = _safe_float(position.get("altitude")) or 0.0
            on_ground = alt <= 500 and speed < 60
        callsign = str(item.get("callsign") or "").strip() or None
        flight = str(item.get("flightNumber") or "").strip() or callsign
        reg = str(item.get("aircraftRegistration") or "").strip().upper() or None
        raw_route = str(item.get("atcRoute") or "").strip()
        out.append({
            "id": "v:" + str(item.get("id") or f"{reg or ''}-{callsign or flight or len(out)}"),
            "source": "volanta",
            "callsign": callsign,
            "flight": flight,
            "reg": reg,
            "type": str(item.get("aircraftIcao") or "").strip().upper() or None,
            "lat": round(lat, 5),
            "lon": round(lon, 5),
            "alt_ft": _safe_int(position.get("altitude")),
            "gs_kt": _safe_int(position.get("groundSpeed")),
            "heading": round(_safe_float(position.get("headingTrue")) or 0.0, 1),
            "vertical_fpm": _safe_int(position.get("verticalSpeed")),
            "on_ground": on_ground,
            "simulator": str(item.get("simulatorAbbreviation") or "").strip() or None,
            "pilot": str(item.get("networkUserName") or "").strip() or None,
            "origin": _airport_brief(item.get("originIcao"), airports),
            "dest": _airport_brief(item.get("destinationIcao"), airports),
            "route": raw_route[:600] or None,
            "updated_at": _parse_iso(position.get("time")) or _parse_iso(position.get("simZuluTime")),
        })
    return out


async def fetch_elevatex(conn: sqlite3.Connection) -> object:
    """Fetch the raw ElevateX public live-traffic JSON."""
    url = runtime_settings.elevatex_url(conn)
    headers = {"Accept": "application/json"}
    api_key = runtime_settings.elevatex_api_key(conn)
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    async with httpx.AsyncClient(timeout=25, follow_redirects=True) as client:
        response = await client.get(url, headers=headers)
        response.raise_for_status()
        return response.json()


async def fetch_volanta(conn: sqlite3.Connection) -> object:
    """Fetch the raw Volanta public live-traffic JSON."""
    base = runtime_settings.volanta_api_url(conn)
    headers = {"Accept": "application/json"}
    token = runtime_settings.volanta_api_token(conn)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(timeout=35, follow_redirects=True) as client:
        response = await client.get(
            f"{base}/api/v1/Flights/Volanta/Slim", headers=headers
        )
        response.raise_for_status()
        return response.json()


def _codes_from_raw(payload) -> set[str]:
    codes: set[str] = set()
    for item in _items(payload):
        for key in ("originIcao", "destinationIcao"):
            if item.get(key):
                codes.add(str(item[key]).strip().upper())
        for key in ("origin", "destination"):
            value = item.get(key)
            if isinstance(value, dict) and value.get("icao"):
                codes.add(str(value["icao"]).strip().upper())
    return codes


def _cache_key(conn: sqlite3.Connection) -> tuple:
    return (
        runtime_settings.elevatex_url(conn),
        runtime_settings.volanta_api_url(conn),
    )


async def get_live_map(
    conn: sqlite3.Connection, *, refresh: bool = False, now: datetime | None = None
) -> dict:
    """Merged ElevateX + Volanta live traffic (cached for CACHE_TTL_SEC seconds)."""
    now = now or now_utc()
    key = _cache_key(conn)
    monotonic = time.monotonic()
    if (
        not refresh
        and _cache["data"] is not None
        and _cache["key"] == key
        and monotonic - _cache["at"] < CACHE_TTL_SEC
    ):
        data = dict(_cache["data"])
        data["cached"] = True
        return data

    results = await asyncio.gather(
        fetch_elevatex(conn), fetch_volanta(conn), return_exceptions=True
    )
    raw_by_source = {"elevatex": results[0], "volanta": results[1]}
    codes: set[str] = set()
    for raw in raw_by_source.values():
        if not isinstance(raw, Exception):
            codes |= _codes_from_raw(raw)
    airports = _airport_lookup(conn, codes)

    aircraft: list[dict] = []
    sources: dict[str, dict] = {}
    for source, normalizer in (
        ("elevatex", normalize_elevatex),
        ("volanta", normalize_volanta),
    ):
        raw = raw_by_source[source]
        if isinstance(raw, Exception):
            kept = _last_good.get(source) or []
            aircraft.extend(kept)
            sources[source] = {
                "ok": False,
                "count": len(kept),
                "stale": bool(kept),
                "error": str(raw)[:200],
            }
            continue
        normalized = normalizer(raw, airports)
        _last_good[source] = normalized
        aircraft.extend(normalized)
        sources[source] = {"ok": True, "count": len(normalized), "stale": False, "error": None}

    aircraft.sort(key=lambda a: (a["on_ground"], a["source"], a.get("flight") or a.get("callsign") or ""))
    airborne = sum(1 for a in aircraft if not a["on_ground"])
    data = {
        "updated_at": iso(now),
        "cached": False,
        "counts": {
            "total": len(aircraft),
            "airborne": airborne,
            "elevatex": sources["elevatex"]["count"],
            "volanta": sources["volanta"]["count"],
        },
        "sources": sources,
        "aircraft": aircraft,
    }
    _cache.update({"at": monotonic, "key": key, "data": data})
    return data

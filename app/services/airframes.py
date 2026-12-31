"""Airframe reference database, live lookup and fleet registration.

The local ``airframe_db`` table is seeded from the bundled Swiss-registry /
SWISS-fleet snapshot (OpenSky Network data). Online lookup adds fresher
operator data from ADSBDB and a photo from Planespotters, then caches the
result back into ``airframe_db`` so subsequent lookups stay instant.
"""
from __future__ import annotations

import asyncio
import os
import re
import sqlite3
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx

from .. import config
from ..db import row, rows, session
from . import chain
from .times import iso, now_utc, parse_iso

ADSBDB_URL = "https://api.adsbdb.com/v0/aircraft"
PLANESPOTTERS_URL = "https://api.planespotters.net/pub/photos/reg"
PLANELOGGER_URL = "https://www.planelogger.com/Aircraft/Registration"
# Planespotters asks API clients for a descriptive User-Agent with contact info.
HTTP_USER_AGENT = (
    "SWISSDispatch/1.0 (personal SWISS virtual pilot dispatch app; "
    "+https://localhost/swiss-dispatch)"
)
HTTP_TIMEOUT_SEC = 8.0
ENRICH_TTL_DAYS = 14

CATEGORIES = ("light", "medium", "heavy")
MIN_TURN_RANGE = (10, 240)

TYPE_NAMES = {
    "BCS1": "Airbus A220-100",
    "BCS2": "Airbus A220-300",
    "BCS3": "Airbus A220-300",
    "A318": "Airbus A318",
    "A319": "Airbus A319",
    "A320": "Airbus A320",
    "A321": "Airbus A321",
    "A332": "Airbus A330-200",
    "A333": "Airbus A330-300",
    "A338": "Airbus A330-800",
    "A339": "Airbus A330-900",
    "A342": "Airbus A340-200",
    "A343": "Airbus A340-300",
    "A345": "Airbus A340-500",
    "A346": "Airbus A340-600",
    "A359": "Airbus A350-900",
    "A35K": "Airbus A350-1000",
    "A388": "Airbus A380-800",
    "B733": "Boeing 737-300",
    "B734": "Boeing 737-400",
    "B735": "Boeing 737-500",
    "B736": "Boeing 737-600",
    "B737": "Boeing 737-700",
    "B738": "Boeing 737-800",
    "B739": "Boeing 737-900",
    "B744": "Boeing 747-400",
    "B748": "Boeing 747-8",
    "B752": "Boeing 757-200",
    "B753": "Boeing 757-300",
    "B762": "Boeing 767-200",
    "B763": "Boeing 767-300",
    "B764": "Boeing 767-400",
    "B772": "Boeing 777-200",
    "B77L": "Boeing 777-200LR",
    "B773": "Boeing 777-300",
    "B77W": "Boeing 777-300ER",
    "B788": "Boeing 787-8",
    "B789": "Boeing 787-9",
    "B78X": "Boeing 787-10",
    "E170": "Embraer E170",
    "E175": "Embraer E175",
    "E190": "Embraer E190",
    "E195": "Embraer E195",
    "E290": "Embraer E190-E2",
    "E295": "Embraer E195-E2",
    "CRJ2": "Bombardier CRJ-200",
    "CRJ7": "Bombardier CRJ-700",
    "CRJ9": "Bombardier CRJ-900",
    "CRJX": "Bombardier CRJ-1000",
    "AT45": "ATR 42-500",
    "AT72": "ATR 72",
    "AT76": "ATR 72-600",
    "DH8D": "De Havilland Dash 8-400",
    "PC12": "Pilatus PC-12",
    "PC24": "Pilatus PC-24",
    "C56X": "Cessna Citation Excel",
    "C525": "Cessna CitationJet",
}

_LIGHT_TYPES = {
    "BCS1", "BCS2", "BCS3", "E170", "E175", "E190", "E195", "E290", "E295",
    "CRJ2", "CRJ7", "CRJ9", "CRJX", "AT45", "AT72", "AT76", "DH8D",
    "PC12", "PC24", "C56X", "C525",
}
_MEDIUM_TYPES = {
    "A318", "A319", "A320", "A321", "B733", "B734", "B735", "B736", "B737",
    "B738", "B739", "B752", "B753",
}
_HEAVY_TYPES = {
    "A332", "A333", "A338", "A339", "A342", "A343", "A345", "A346", "A359",
    "A35K", "A388", "B744", "B748", "B762", "B763", "B764", "B772", "B77L",
    "B773", "B77W", "B788", "B789", "B78X",
}

_AIRFLEETS_APPS = {
    "BCS1": "csr", "BCS2": "csr", "BCS3": "csr",
    "A318": "a318", "A319": "a319", "A320": "a320", "A321": "a321",
    "A332": "a330", "A333": "a330", "A338": "a330", "A339": "a330",
    "A342": "a340", "A343": "a340", "A345": "a340", "A346": "a340",
    "A359": "a350", "A35K": "a350", "A388": "a380",
    "B733": "b737", "B734": "b737", "B735": "b737", "B736": "b737",
    "B737": "b737", "B738": "b737", "B739": "b737",
    "B744": "b747", "B748": "b747", "B752": "b757", "B753": "b757",
    "B762": "b767", "B763": "b767", "B764": "b767",
    "B772": "b777", "B77L": "b777", "B773": "b777", "B77W": "b777",
    "B788": "b787", "B789": "b787", "B78X": "b787",
    "E170": "e170", "E175": "e175", "E190": "e190", "E195": "e195",
    "CRJ2": "crj", "CRJ7": "crj", "CRJ9": "crj", "CRJX": "crj",
}

_DB_STATIC_FIELDS = (
    "icao24", "manufacturer", "model", "type_icao", "msn", "line_number",
    "operator", "operator_icao", "owner", "registered", "built",
    "first_flight", "engines", "aircraft_type", "country",
)
_DB_PHOTO_FIELDS = ("photo_url", "photo_thumb_url", "photo_credit", "photo_page_url")
_DB_COLUMNS = ("reg", *_DB_STATIC_FIELDS, *_DB_PHOTO_FIELDS, "source", "enriched_at")
_SEARCH_COLUMNS = (
    "reg", "icao24", "manufacturer", "model", "type_icao", "msn", "line_number",
    "operator", "operator_icao", "owner", "registered", "built", "first_flight",
    "engines", "aircraft_type", "country", "photo_url", "photo_thumb_url",
    "photo_credit", "photo_page_url", "source", "enriched_at",
)

_REG_RE = re.compile(r"^[A-Z0-9]+(?:-[A-Z0-9]+)?$")


class AirframeError(RuntimeError):
    """Airframe lookup/registration error; ``status_code`` maps to HTTP."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def _clean(value: Any) -> str:
    return str(value or "").strip()


def normalize_reg(value: Any) -> str:
    """Normalise a registration for lookup (uppercase, tolerate missing hyphen)."""
    reg = re.sub(r"\s+", "", _clean(value)).upper()
    if "-" not in reg and reg.startswith("HB") and 4 <= len(reg) <= 6:
        reg = f"HB-{reg[2:]}"
    return reg


def validate_reg(reg: str) -> str:
    reg = normalize_reg(reg)
    if len(reg) < 3 or len(reg) > 10 or not _REG_RE.match(reg):
        raise ValueError(
            "Registration must be 3-10 letters/digits with an optional hyphen (e.g. HB-JLQ)."
        )
    return reg


def friendly_type_name(type_icao: str | None, model: str | None, manufacturer: str | None) -> str:
    t = _clean(type_icao).upper()
    model = _clean(model)
    manufacturer = _clean(manufacturer)
    # Keep specific Airbus narrowbody variants (A320-214 etc.) when known.
    if t in {"A318", "A319", "A320", "A321"} and model:
        normalised = re.sub(r"^(A3\d\d)\s+(\d)", r"\1-\2", model.upper())
        if normalised.startswith(t):
            return f"Airbus {normalised}"
    if t in TYPE_NAMES:
        return TYPE_NAMES[t]
    if manufacturer and model:
        if model.lower().startswith(manufacturer.lower()):
            return model
        return f"{manufacturer} {model}"
    return model or manufacturer or t or "Unknown aircraft"


def suggest_category(type_icao: str | None, model: str | None = "") -> str:
    t = _clean(type_icao).upper()
    if t in _LIGHT_TYPES:
        return "light"
    if t in _HEAVY_TYPES:
        return "heavy"
    if t in _MEDIUM_TYPES:
        return "medium"
    text = f"{t} {_clean(model)}".upper()
    if any(key in text for key in ("777", "A330", "A340", "A350", "A380", "747", "787", "767")):
        return "heavy"
    if any(key in text for key in ("A220", "CS1", "CS3", "E170", "E175", "E190", "E195", "CRJ", "ATR", "DASH")):
        return "light"
    if any(key in text for key in ("A318", "A319", "A320", "A321", "737")):
        return "medium"
    return "medium"


def suggested_min_turn(type_icao: str | None, category: str) -> int:
    t = _clean(type_icao).upper()
    if category == "heavy":
        return 90 if t in {"B77W", "B773", "B77L"} else 75
    return 45 if category == "medium" else 35


def airfleets_url(reg: str, type_icao: str | None = None, msn: str | None = None) -> str:
    app = _AIRFLEETS_APPS.get(_clean(type_icao).upper())
    digits = re.sub(r"\D", "", _clean(msn))
    if app and digits:
        return f"https://www.airfleets.net/ficheapp/plane-{app}-{digits}.htm"
    return f"https://www.airfleets.net/recherche/?key={quote(reg)}"


def _year_of(value: Any) -> int | None:
    match = re.match(r"^(\d{4})", _clean(value))
    return int(match.group(1)) if match else None


def age_years(
    built: Any, first_flight: Any = None, registered: Any = None, now: datetime | None = None
) -> int | None:
    year = _year_of(first_flight) or _year_of(built) or _year_of(registered)
    if not year:
        return None
    return max(0, (now or now_utc()).year - year)


def profile_from_rows(
    fleet: dict | None, airframe: dict | None, now: datetime | None = None
) -> dict:
    """Merge a fleet aircraft row with its airframe_db profile."""
    fleet = fleet or {}
    airframe = airframe or {}
    now = now or now_utc()
    reg = _clean(fleet.get("reg") or airframe.get("reg")).upper()
    type_icao = _clean(fleet.get("type_icao") or airframe.get("type_icao")).upper()
    manufacturer = _clean(airframe.get("manufacturer")) or None
    model = _clean(airframe.get("model")) or None
    type_name = (
        _clean(fleet.get("type_name"))
        or friendly_type_name(type_icao, model, manufacturer)
    )
    category = _clean(fleet.get("category")).lower() or suggest_category(type_icao, model)
    icao24 = _clean(fleet.get("icao24") or airframe.get("icao24")).lower() or None
    msn = _clean(airframe.get("msn")) or None
    built = _clean(airframe.get("built")) or None
    first_flight = _clean(airframe.get("first_flight")) or None
    registered = _clean(airframe.get("registered")) or None
    country = _clean(airframe.get("country")) or ("Switzerland" if reg.startswith("HB-") else None)
    in_fleet = bool(fleet.get("id"))
    suggested_cat = suggest_category(type_icao, model)
    profile = {
        "reg": reg,
        "icao24": icao24,
        "type_icao": type_icao or None,
        "type_name": type_name,
        "manufacturer": manufacturer,
        "model": model,
        "msn": msn,
        "line_number": _clean(airframe.get("line_number")) or None,
        "engines": _clean(airframe.get("engines")) or None,
        "built": built,
        "first_flight": first_flight,
        "registered": registered,
        "operator": _clean(airframe.get("operator")) or None,
        "operator_icao": _clean(airframe.get("operator_icao")).upper() or None,
        "owner": _clean(airframe.get("owner")) or None,
        "country": country,
        "aircraft_type": _clean(airframe.get("aircraft_type")).upper() or None,
        "age_years": age_years(built, first_flight, registered, now),
        "photo_url": _clean(airframe.get("photo_url")) or None,
        "photo_thumb_url": _clean(airframe.get("photo_thumb_url")) or None,
        "photo_credit": _clean(airframe.get("photo_credit")) or None,
        "photo_page_url": _clean(airframe.get("photo_page_url")) or None,
        "photo_custom": bool(_clean(fleet.get("custom_photo"))),
        "airfleets_url": airfleets_url(reg, type_icao, msn),
        "recommended_name": friendly_type_name(type_icao, model, manufacturer),
        "profile_source": _clean(airframe.get("source")) or None,
        "profile_updated_at": _clean(airframe.get("enriched_at")) or None,
        "in_fleet": in_fleet,
        "suggested_category": suggested_cat,
        "suggested_min_turn": suggested_min_turn(type_icao, suggested_cat),
        # Fleet-specific fields (present only when in the fleet)
        "airline_icao": (_clean(fleet.get("airline_icao")).upper() or None) if in_fleet else None,
        "airline_iata": (_clean(fleet.get("airline_iata")).upper() or None) if in_fleet else None,
        "airline_name": (_clean(fleet.get("airline_name")) or None) if in_fleet else None,
        "livery": fleet.get("livery"),
        "min_turn": fleet.get("min_turn"),
        "category": category if in_fleet else None,
        "active": bool(fleet.get("active", 1)) if in_fleet else None,
        "notes": fleet.get("notes") or "",
        "maint_location": fleet.get("maint_location") or "",
        "location_override": (_clean(fleet.get("location_override")).upper() or None) if in_fleet else None,
    }
    custom_photo = _clean(fleet.get("custom_photo"))
    if custom_photo:
        # Manual fleet photo always wins over the database / Planespotters photo.
        profile["photo_url"] = custom_photo
        profile["photo_thumb_url"] = custom_photo
        profile["photo_credit"] = "Custom photo"
        profile["photo_page_url"] = None
        profile["photo_custom"] = True
    return profile


def _row_dict(row_data: dict) -> dict:
    return {key: row_data.get(key) for key in _SEARCH_COLUMNS}


def upsert_airframe_row(
    conn: sqlite3.Connection,
    reg: str,
    data: dict,
    *,
    source_tags: tuple[str, ...] | list[str] = (),
    mark_enriched: bool = False,
    now: datetime | None = None,
) -> dict:
    reg = normalize_reg(reg)
    existing = row(conn, "SELECT * FROM airframe_db WHERE reg = ?", (reg,)) or {}
    merged = {key: existing.get(key) for key in _DB_COLUMNS}
    merged["reg"] = reg
    for key in _DB_STATIC_FIELDS:
        value = _clean(data.get(key))
        if value:
            merged[key] = value
        elif merged.get(key) is None:
            merged[key] = ""
    for key in _DB_PHOTO_FIELDS:
        value = _clean(data.get(key))
        if value:
            merged[key] = value
        elif merged.get(key) is None:
            merged[key] = ""

    tags: list[str] = []

    def add_tag(tag: Any) -> None:
        tag = _clean(tag)
        if tag and tag not in tags:
            tags.append(tag)

    for tag in _clean(existing.get("source")).split(" + "):
        add_tag(tag)
    for tag in _clean(data.get("source")).split(" + "):
        add_tag(tag)
    for tag in source_tags:
        add_tag(tag)
    if tags:
        merged["source"] = " + ".join(tags)
    else:
        merged["source"] = merged.get("source") or "Manual entry"
    if mark_enriched:
        merged["enriched_at"] = iso(now or now_utc())

    values = [merged.get(col) or None for col in _DB_COLUMNS]
    placeholders = ", ".join("?" for _ in _DB_COLUMNS)
    updates = ", ".join(
        f"{col} = excluded.{col}" for col in _DB_COLUMNS if col != "reg"
    )
    conn.execute(
        f"INSERT INTO airframe_db ({', '.join(_DB_COLUMNS)}) VALUES ({placeholders}) "
        f"ON CONFLICT(reg) DO UPDATE SET {updates}",
        values,
    )
    return row(conn, "SELECT * FROM airframe_db WHERE reg = ?", (reg,)) or merged


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_airframes(conn: sqlite3.Connection, q: str, limit: int = 12) -> list[dict]:
    """Instant local search by registration, MSN, type, operator or owner."""
    query = _clean(q).upper()
    if not query:
        return []
    try:
        limit_n = max(1, min(int(limit), 25))
    except (TypeError, ValueError):
        limit_n = 12
    variants = [query]
    alternate = normalize_reg(query)
    if alternate and alternate != query:
        variants.append(alternate)
    like_clauses: list[str] = []
    like_params: list[str] = []
    prefix_clauses: list[str] = []
    prefix_params: list[str] = []
    for variant in variants:
        escaped = _like_escape(variant)
        contains = f"%{escaped}%"
        for column in (
            "ad.reg", "ad.msn", "ad.type_icao", "ad.model",
            "ad.manufacturer", "ad.operator", "ad.owner",
        ):
            expr = f"UPPER(COALESCE({column}, ''))"
            like_clauses.append(f"{expr} LIKE ? ESCAPE '\\'")
            like_params.append(contains)
        prefix_clauses.append("UPPER(ad.reg) LIKE ? ESCAPE '\\'")
        prefix_params.append(f"{escaped}%")
    # Match friendly type names too ("A220" → BCS1/BCS3, "777" → B77W, ...).
    compact = re.sub(r"[^A-Z0-9]", "", query)
    type_matches = sorted({
        code for code, name in TYPE_NAMES.items()
        if compact and compact in re.sub(r"[^A-Z0-9]", "", name.upper())
    })
    if type_matches:
        marks = ", ".join("?" for _ in type_matches)
        like_clauses.append(f"UPPER(COALESCE(ad.type_icao, '')) IN ({marks})")
        like_params.extend(type_matches)
    exact_placeholders = ", ".join("?" for _ in variants)
    order_params: list[str] = [
        *variants, *prefix_params, *variants, *variants,
    ]
    found = rows(
        conn,
        f"""SELECT ad.*, CASE WHEN ac.reg IS NOT NULL THEN 1 ELSE 0 END AS in_fleet
            FROM airframe_db ad
            LEFT JOIN aircraft ac ON ac.reg = ad.reg
            WHERE {' OR '.join(like_clauses)}
            ORDER BY
              CASE
                WHEN UPPER(ad.reg) IN ({exact_placeholders}) THEN 0
                WHEN {' OR '.join(prefix_clauses)} THEN 1
                WHEN UPPER(COALESCE(ad.msn, '')) IN ({exact_placeholders}) THEN 2
                WHEN UPPER(COALESCE(ad.type_icao, '')) IN ({exact_placeholders}) THEN 3
                ELSE 4
              END,
              CASE WHEN ad.operator_icao = 'SWR' THEN 0 ELSE 1 END,
              CASE WHEN COALESCE(ad.photo_url, '') <> '' THEN 0 ELSE 1 END,
              LENGTH(ad.reg), ad.reg
            LIMIT ?""",
        (*like_params, *order_params, limit_n),
    )
    items = []
    for item in found:
        manufacturer = _clean(item.get("manufacturer")) or None
        model = _clean(item.get("model")) or None
        type_icao = _clean(item.get("type_icao")).upper()
        items.append(
            {
                "reg": item["reg"],
                "icao24": _clean(item.get("icao24")) or None,
                "type_icao": type_icao or None,
                "type_name": friendly_type_name(type_icao, model, manufacturer),
                "manufacturer": manufacturer,
                "model": model,
                "msn": _clean(item.get("msn")) or None,
                "operator": _clean(item.get("operator")) or None,
                "operator_icao": _clean(item.get("operator_icao")) or None,
                "built": _clean(item.get("built")) or None,
                "photo_thumb_url": _clean(item.get("photo_thumb_url")) or None,
                "in_fleet": bool(item.get("in_fleet")),
            }
        )
    return items


# ---------------------------------------------------------------------------
# Online enrichment (ADSBDB + Planespotters)
# ---------------------------------------------------------------------------


async def _fetch_adsbdb(client: httpx.AsyncClient, reg: str) -> tuple[dict | None, str | None]:
    try:
        response = await client.get(
            f"{ADSBDB_URL}/{quote(reg)}",
            headers={"Accept": "application/json", "User-Agent": HTTP_USER_AGENT},
        )
    except httpx.HTTPError as exc:
        return None, f"ADSBDB unreachable ({exc.__class__.__name__})"
    if response.status_code == 404:
        return None, None
    if response.status_code >= 400:
        return None, f"ADSBDB returned {response.status_code}"
    try:
        payload = response.json()
    except ValueError:
        return None, "ADSBDB returned invalid JSON"
    aircraft = payload.get("aircraft") if isinstance(payload, dict) else None
    if not isinstance(aircraft, dict) or not aircraft.get("registration"):
        return None, None
    return {
        "reg": _clean(aircraft.get("registration") or reg).upper(),
        "icao24": _clean(aircraft.get("mode_s")).lower() or None,
        "type_icao": _clean(aircraft.get("icao_type")).upper() or None,
        "manufacturer": _clean(aircraft.get("manufacturer")) or None,
        "model": _clean(aircraft.get("type")) or None,
        "operator": _clean(aircraft.get("registered_owner")) or None,
        "operator_icao": _clean(aircraft.get("registered_owner_operator_flag_code")).upper() or None,
        "owner": _clean(aircraft.get("registered_owner")) or None,
        "country": _clean(aircraft.get("registered_owner_country_name")) or None,
        "photo_url": _clean(aircraft.get("url_photo")) or None,
        "photo_thumb_url": _clean(aircraft.get("url_photo_thumbnail")) or None,
    }, None


async def _fetch_planespotters(client: httpx.AsyncClient, reg: str) -> dict | None:
    try:
        response = await client.get(
            f"{PLANESPOTTERS_URL}/{quote(reg)}",
            headers={"Accept": "application/json", "User-Agent": HTTP_USER_AGENT},
        )
    except httpx.HTTPError:
        return None
    if response.status_code != 200:
        return None
    try:
        payload = response.json()
    except ValueError:
        return None
    photos = payload.get("photos") if isinstance(payload, dict) else None
    if not isinstance(photos, list) or not photos or not isinstance(photos[0], dict):
        return None
    photo = photos[0]
    large = photo.get("thumbnail_large") if isinstance(photo.get("thumbnail_large"), dict) else {}
    thumb = photo.get("thumbnail") if isinstance(photo.get("thumbnail"), dict) else {}
    url = _clean(large.get("src") or thumb.get("src"))
    if not url:
        return None
    link = _clean(photo.get("link")).split("?")[0] or None
    credit = _clean(photo.get("photographer"))
    return {
        "photo_url": url,
        "photo_thumb_url": _clean(thumb.get("src")) or url,
        "photo_credit": f"{credit} / Planespotters" if credit else "Planespotters",
        "photo_page_url": link,
    }


def _planelogger_date(text: Any) -> str:
    raw = _clean(text)
    for fmt in ("%d.%m.%y", "%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


async def _fetch_planelogger(client: httpx.AsyncClient, reg: str) -> dict | None:
    """PlaneLogger profile: first-flight date, construction serial, model and line number."""
    try:
        response = await client.get(
            f"{PLANELOGGER_URL}/{quote(reg)}",
            headers={"Accept": "text/html", "User-Agent": HTTP_USER_AGENT},
        )
    except httpx.HTTPError:
        return None
    if response.status_code != 200:
        return None
    html = response.text or ""

    def pick(element_id: str) -> str:
        m = re.search(
            r'id=["\']' + re.escape(element_id) + r'["\'][^>]*>(.*?)<',
            html, re.I | re.S,
        )
        return _clean(re.sub(r"<[^>]+>", "", m.group(1))) if m else ""

    out: dict[str, Any] = {}
    first = _planelogger_date(pick("firstFlight"))
    if first:
        out["first_flight"] = first
    serial = pick("serial")
    if serial:
        digits = re.sub(r"^0+(?=\d)", "", serial)
        out["msn"] = digits if digits else serial
    model = pick("modelLink")
    if model:
        out["model"] = model
    line = pick("lineNumber")
    if line:
        out["line_number"] = line
    return out or None


async def _live_enrich(reg: str) -> tuple[dict | None, dict | None, dict | None, str | None]:
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_SEC, follow_redirects=True) as client:
        adsb_result, photo_result, logger_result = await asyncio.gather(
            _fetch_adsbdb(client, reg),
            _fetch_planespotters(client, reg),
            _fetch_planelogger(client, reg),
            return_exceptions=True,
        )
    adsb: dict | None = None
    error: str | None = None
    if isinstance(adsb_result, Exception):
        error = f"ADSBDB lookup failed ({adsb_result.__class__.__name__})"
    else:
        adsb, error = adsb_result
    photo = photo_result if isinstance(photo_result, dict) else None
    logger = logger_result if isinstance(logger_result, dict) else None
    return adsb, photo, logger, error


def _fresh_enough(item: dict | None, now: datetime, days: float = ENRICH_TTL_DAYS) -> bool:
    if not item or not item.get("enriched_at"):
        return False
    try:
        enriched = parse_iso(item["enriched_at"])
    except (TypeError, ValueError):
        return False
    return (now - enriched).total_seconds() < days * 86400


async def lookup_airframe(
    conn: sqlite3.Connection,
    reg: str,
    *,
    allow_live: bool = True,
    force: bool = False,
    now: datetime | None = None,
) -> dict:
    """Look up one registration: local database first, live enrichment on demand."""
    reg = validate_reg(reg)
    now = now or now_utc()
    local = row(conn, "SELECT * FROM airframe_db WHERE reg = ?", (reg,))
    missing_first_flight = bool(local) and not _clean(local.get("first_flight"))
    need_live = allow_live and (
        force
        or not _fresh_enough(local, now)
        # Older cached profiles were enriched before first-flight data was available:
        # retry them (at most once a day) so opening the profile fills the missing dates.
        or (missing_first_flight and not _fresh_enough(local, now, 1))
    )

    if need_live:
        live = await _live_enrich(reg)
        if len(live) == 4:
            adsb, photo, planelogger, adsb_error = live
        else:  # backwards-compatible 3-tuple (older mocks/tests)
            adsb, photo, adsb_error = live
            planelogger = None
        updates: dict[str, Any] = {}
        tags: list[str] = []
        existing = local or {}
        if adsb:
            tags.append("ADSBDB")
            for key in ("icao24", "operator", "operator_icao"):
                if adsb.get(key):
                    updates[key] = adsb[key]
            for key in ("type_icao", "manufacturer", "model"):
                if adsb.get(key) and not existing.get(key):
                    updates[key] = adsb[key]
            if local is None:
                for key in ("owner", "country"):
                    if adsb.get(key) and not existing.get(key):
                        updates[key] = adsb[key]
        if planelogger:
            filled = False
            for key in ("first_flight", "msn", "model", "line_number"):
                if planelogger.get(key) and not _clean(existing.get(key)):
                    updates[key] = planelogger[key]
                    filled = True
            if filled:
                tags.append("PlaneLogger")
        if photo:
            tags.append("Planespotters")
            updates.update(photo)
        elif adsb and adsb.get("photo_url") and not existing.get("photo_url"):
            tags.append("Airport-Data")
            updates["photo_url"] = adsb["photo_url"]
            updates["photo_thumb_url"] = adsb.get("photo_thumb_url") or adsb["photo_url"]
            updates["photo_credit"] = "Airport-Data.com"
        if tags or updates:
            local = upsert_airframe_row(
                conn, reg, updates, source_tags=tags, mark_enriched=True, now=now
            )
        elif local is not None and not adsb_error:
            # Live lookup answered but had no extra data (or no photo): remember
            # the attempt so opening the profile does not hammer the APIs.
            local = upsert_airframe_row(conn, reg, {}, mark_enriched=True, now=now)

        if local is None:
            if adsb_error:
                raise AirframeError(
                    f"Could not look up {reg} online: {adsb_error}. "
                    "You can still register it manually with its aircraft type.",
                    502,
                )
            raise AirframeError(
                f"No airframe found for {reg} in the local database or online lookup. "
                "You can register it manually with its aircraft type.",
                404,
            )

    if local is None:
        raise AirframeError(f"No airframe found for {reg}.", 404)

    fleet = row(conn, "SELECT * FROM aircraft WHERE reg = ?", (reg,))
    profile = profile_from_rows(fleet, local, now=now)
    profile["in_fleet"] = bool(fleet)
    return profile


def refresh_profile(conn: sqlite3.Connection, reg: str) -> dict | None:
    """Current profile for a fleet aircraft (used after updates)."""
    reg = normalize_reg(reg)
    fleet = row(
        conn,
        """SELECT ac.*, al.icao AS airline_icao, al.iata AS airline_iata, al.name AS airline_name
           FROM aircraft ac LEFT JOIN airline al ON al.id = ac.airline_id
           WHERE ac.reg = ?""",
        (reg,),
    )
    airframe = row(conn, "SELECT * FROM airframe_db WHERE reg = ?", (reg,))
    if not fleet:
        return None
    fleet = dict(fleet)
    custom = row(conn, "SELECT photo FROM aircraft_photo WHERE reg = ?", (reg,))
    if custom and custom["photo"]:
        fleet["custom_photo"] = custom["photo"]
    return profile_from_rows(fleet, airframe)


def fleet_for_airline(
    conn: sqlite3.Connection, airline_id: int, now: datetime | None = None
) -> list[dict]:
    """Active fleet with merged airframe profile data, grouped light → heavy."""
    now = now or now_utc()
    records = rows(
        conn,
        """SELECT ac.id AS ac_id, ac.reg, ac.icao24 AS ac_icao24,
                  ac.type_icao AS ac_type_icao, ac.type_name AS ac_type_name,
                  ac.livery AS ac_livery, ac.min_turn AS ac_min_turn,
                  ac.category AS ac_category, ac.active AS ac_active,
                  ac.notes AS ac_notes, ac.maint_location AS ac_maint_location,
                  ac.location_override AS ac_location_override,
                  ad.icao24 AS ad_icao24, ad.manufacturer, ad.model,
                  ad.type_icao AS ad_type_icao, ad.msn, ad.line_number, ad.engines,
                  ad.built, ad.first_flight, ad.registered, ad.operator,
                  ad.operator_icao, ad.owner, ad.country, ad.aircraft_type,
                  ad.photo_url, ad.photo_thumb_url, ad.photo_credit,
                  ad.photo_page_url, ad.source AS ad_source, ad.enriched_at,
                  ap.photo AS custom_photo
           FROM aircraft ac
           LEFT JOIN airframe_db ad ON ad.reg = ac.reg
           LEFT JOIN aircraft_photo ap ON ap.reg = ac.reg
           WHERE ac.airline_id = ? AND ac.active = 1
           ORDER BY CASE ac.category WHEN 'light' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                    ac.reg""",
        (airline_id,),
    )
    fleet_items: list[dict] = []
    for rec in records:
        fleet_row = {
            "id": rec["ac_id"],
            "reg": rec["reg"],
            "icao24": rec["ac_icao24"],
            "type_icao": rec["ac_type_icao"],
            "type_name": rec["ac_type_name"],
            "livery": rec["ac_livery"],
            "min_turn": rec["ac_min_turn"],
            "category": rec["ac_category"],
            "active": rec["ac_active"],
            "notes": rec["ac_notes"],
            "maint_location": rec["ac_maint_location"],
            "location_override": rec["ac_location_override"],
            "custom_photo": rec["custom_photo"],
        }
        airframe_row = {
            "reg": rec["reg"],
            "icao24": rec["ad_icao24"],
            "manufacturer": rec["manufacturer"],
            "model": rec["model"],
            "type_icao": rec["ad_type_icao"],
            "msn": rec["msn"],
            "line_number": rec["line_number"],
            "engines": rec["engines"],
            "built": rec["built"],
            "first_flight": rec["first_flight"],
            "registered": rec["registered"],
            "operator": rec["operator"],
            "operator_icao": rec["operator_icao"],
            "owner": rec["owner"],
            "country": rec["country"],
            "aircraft_type": rec["aircraft_type"],
            "photo_url": rec["photo_url"],
            "photo_thumb_url": rec["photo_thumb_url"],
            "photo_credit": rec["photo_credit"],
            "photo_page_url": rec["photo_page_url"],
            "source": rec["ad_source"],
            "enriched_at": rec["enriched_at"],
        }
        fleet_items.append(profile_from_rows(fleet_row, airframe_row, now=now))
    return fleet_items


# ---------------------------------------------------------------------------
# Background enrichment of missing fleet ages
# ---------------------------------------------------------------------------

_enrich_bg_task: asyncio.Task | None = None
_enrich_bg_attempted: set[str] = set()


def background_enrich_enabled() -> bool:
    val = os.getenv("DISPATCH_AIRFRAMES_BACKGROUND", "1").strip().lower()
    return val not in ("0", "off", "false", "no", "disabled")


async def _background_enrich_loop() -> None:
    """Slowly fill first-flight/age data for active fleet rows that never got enriched."""
    await asyncio.sleep(3.0)
    while True:
        try:
            with session() as conn:
                candidates = rows(
                    conn,
                    """SELECT ac.reg FROM aircraft ac
                       LEFT JOIN airframe_db ad ON UPPER(ad.reg) = UPPER(ac.reg)
                       WHERE ac.active = 1
                         AND COALESCE(ad.first_flight, '') = ''
                         AND COALESCE(ad.built, '') = ''
                         AND COALESCE(ad.registered, '') = ''
                       ORDER BY ac.reg""",
                )
            reg = next(
                (str(r["reg"]) for r in candidates if str(r["reg"]) not in _enrich_bg_attempted),
                None,
            )
            if not reg:
                return
            _enrich_bg_attempted.add(reg)
            with session() as conn:
                try:
                    await lookup_airframe(conn, reg, allow_live=True, now=now_utc())
                except Exception:  # noqa: BLE001 - best effort background fill
                    pass
                conn.commit()
            await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            await asyncio.sleep(5.0)


def start_background_enrichment() -> asyncio.Task | None:
    global _enrich_bg_task
    if not background_enrich_enabled():
        return None
    if _enrich_bg_task is not None and not _enrich_bg_task.done():
        return _enrich_bg_task
    try:
        _enrich_bg_task = asyncio.create_task(
            _background_enrich_loop(), name="airframe-age-enrich"
        )
    except RuntimeError:
        return None
    return _enrich_bg_task


def stop_background_enrichment() -> None:
    global _enrich_bg_task
    task = _enrich_bg_task
    if task is not None and not task.done():
        task.cancel()
    _enrich_bg_task = None


# ---------------------------------------------------------------------------
# Fleet registration / updates
# ---------------------------------------------------------------------------


async def register_aircraft(
    conn: sqlite3.Connection, payload: dict, now: datetime | None = None
) -> dict:
    """Register a new airframe in the SWISS fleet."""
    now = now or now_utc()
    reg = validate_reg(payload.get("reg"))
    if row(conn, "SELECT id FROM aircraft WHERE reg = ?", (reg,)):
        raise AirframeError(f"{reg} is already registered in your fleet.", 409)

    manual_fields: dict[str, str] = {}
    for key in ("type_icao", "manufacturer", "model", "msn", "line_number", "engines",
                "built", "first_flight", "registered", "operator", "owner", "country", "icao24"):
        value = _clean(payload.get(key))
        if value:
            manual_fields[key] = value.upper() if key in {"type_icao", "icao24"} else value

    local = row(conn, "SELECT * FROM airframe_db WHERE reg = ?", (reg,))
    lookup_error: AirframeError | None = None
    if not payload.get("skip_lookup") and (local is None or not local.get("type_icao")):
        try:
            await lookup_airframe(conn, reg, allow_live=True, force=True, now=now)
        except AirframeError as exc:
            lookup_error = exc
        local = row(conn, "SELECT * FROM airframe_db WHERE reg = ?", (reg,))

    if local is None and not manual_fields.get("type_icao"):
        if lookup_error and lookup_error.status_code == 502:
            raise AirframeError(
                f"No local airframe data for {reg} and online lookup failed: {lookup_error}. "
                "Enter the aircraft type to register it manually.",
                502,
            ) from lookup_error
        raise AirframeError(
            f"No airframe found for {reg}. Enter the aircraft type to register it manually.",
            400,
        ) from lookup_error

    if manual_fields:
        local = upsert_airframe_row(
            conn,
            reg,
            manual_fields,
            source_tags=("Manual entry",),
            mark_enriched=False,
            now=now,
        )
    local = local or row(conn, "SELECT * FROM airframe_db WHERE reg = ?", (reg,))

    type_icao = _clean(payload.get("type_icao") or (local or {}).get("type_icao")).upper()
    if not type_icao:
        raise ValueError(
            f"Could not determine the aircraft type for {reg}. Please enter the ICAO type."
        )
    if len(type_icao) > 8:
        raise ValueError("Aircraft ICAO type code must be at most 8 characters.")
    type_name = (
        _clean(payload.get("type_name"))
        or friendly_type_name(type_icao, (local or {}).get("model"), (local or {}).get("manufacturer"))
    )
    category = _clean(payload.get("category")).lower() or suggest_category(
        type_icao, (local or {}).get("model") or ""
    )
    if category not in CATEGORIES:
        raise ValueError("Category must be light, medium or heavy.")
    min_turn = payload.get("min_turn")
    if min_turn is None or min_turn == "":
        min_turn = suggested_min_turn(type_icao, category)
    try:
        min_turn = int(min_turn)
    except (TypeError, ValueError) as exc:
        raise ValueError("Minimum gap must be a whole number of minutes.") from exc
    if not MIN_TURN_RANGE[0] <= min_turn <= MIN_TURN_RANGE[1]:
        raise ValueError(
            f"Minimum gap must be between {MIN_TURN_RANGE[0]} and {MIN_TURN_RANGE[1]} minutes."
        )
    notes = _clean(payload.get("notes"))[:500] or None
    livery = _clean(payload.get("livery"))[:80] or None
    icao24 = _clean(
        (local or {}).get("icao24") or payload.get("icao24")
    ).lower() or None

    airline_icao = _clean(payload.get("airline_icao")).upper() or config.DEFAULT_AIRLINE
    airline = row(
        conn,
        "SELECT id, icao, iata, name FROM airline WHERE UPPER(icao) = ?",
        (airline_icao,),
    )
    if not airline:
        raise AirframeError(f"Unknown airline: {airline_icao}.", 400)
    conn.execute(
        """INSERT INTO aircraft
           (airline_id, reg, icao24, type_icao, type_name, livery, min_turn, category, active, notes)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)""",
        (airline["id"], reg, icao24, type_icao, type_name, livery, min_turn, category, notes),
    )
    fleet = row(conn, "SELECT * FROM aircraft WHERE reg = ?", (reg,))
    # Initialise the four maintenance checks for the new airframe.
    try:
        from . import maintenance as maintenance_service
        maintenance_service.init_checks_for_aircraft(conn, fleet["id"], type_icao, now)
        conn.commit()
    except Exception:  # noqa: BLE001 - never block registration on maintenance init
        pass
    fleet = {
        **dict(fleet),
        "airline_icao": airline["icao"],
        "airline_iata": airline["iata"],
        "airline_name": airline["name"],
    }
    profile = profile_from_rows(fleet, local, now=now)
    profile["in_fleet"] = True
    return profile


def update_aircraft(
    conn: sqlite3.Connection, reg: str, patch: dict, now: datetime | None = None
) -> dict:
    """Update fleet-specific fields (airline, gap, category, active, notes, livery)."""
    now = now or now_utc()
    reg = normalize_reg(reg)
    aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = ?", (reg,))
    if not aircraft:
        raise LookupError(f"Unknown registration: {reg}")
    sets: list[str] = []
    params: list[Any] = []
    recalc = False
    if "airline_icao" in patch and patch["airline_icao"] is not None:
        airline_icao = _clean(patch["airline_icao"]).upper()
        if not airline_icao:
            raise ValueError("Choose an airline for this airframe.")
        airline = row(
            conn,
            "SELECT id, icao FROM airline WHERE UPPER(icao) = ?",
            (airline_icao,),
        )
        if not airline:
            raise ValueError(f"Unknown airline: {airline_icao}.")
        sets.append("airline_id = ?")
        params.append(airline["id"])
        # The operating airline decides the home base, callsign series and turn rules,
        # so a fleet move re-coordinates this aircraft's downstream flights.
        if int(airline["id"]) != int(aircraft.get("airline_id") or 0):
            recalc = True
    if "category" in patch and patch["category"] is not None:
        category = _clean(patch["category"]).lower()
        if category not in CATEGORIES:
            raise ValueError("Category must be light, medium or heavy.")
        sets.append("category = ?")
        params.append(category)
        recalc = True
    if "min_turn" in patch and patch["min_turn"] is not None:
        try:
            min_turn = int(patch["min_turn"])
        except (TypeError, ValueError) as exc:
            raise ValueError("Minimum gap must be a whole number of minutes.") from exc
        if not MIN_TURN_RANGE[0] <= min_turn <= MIN_TURN_RANGE[1]:
            raise ValueError(
                f"Minimum gap must be between {MIN_TURN_RANGE[0]} and {MIN_TURN_RANGE[1]} minutes."
            )
        sets.append("min_turn = ?")
        params.append(min_turn)
        recalc = True
    if "active" in patch and patch["active"] is not None:
        sets.append("active = ?")
        params.append(1 if bool(patch["active"]) else 0)
        recalc = True
    for key, limit in (("notes", 500), ("livery", 80), ("maint_location", 80)):
        if key in patch and patch[key] is not None:
            sets.append(f"{key} = ?")
            params.append(_clean(patch[key])[:limit] or None)
    if "location_override" in patch and patch["location_override"] is not None:
        loc = _clean(patch["location_override"]).upper()
        if loc:
            if len(loc) != 4 or not row(conn, "SELECT icao FROM airport WHERE UPPER(icao) = ?", (loc,)):
                raise ValueError(f"Unknown airport: {loc}. Use a valid 4-letter ICAO code.")
            sets.append("location_override = ?")
            params.append(loc)
        else:
            sets.append("location_override = NULL")
    if not sets:
        raise ValueError("No changes were provided.")

    params.extend([reg])
    conn.execute(f"UPDATE aircraft SET {', '.join(sets)} WHERE reg = ?", params)
    updated = chain.aircraft_record(conn, aircraft["id"])
    shifts: list[dict] = []
    if recalc:
        shifts = chain.coordinate_chain(conn, updated, now)
    profile = refresh_profile(conn, reg) or {}
    return {"aircraft": profile, "shifts": shifts}


MAX_AIRCRAFT_PHOTO_CHARS = 1_200_000
_AIRCRAFT_PHOTO_RE = re.compile(
    r"^data:image/(?:png|jpeg|jpg|webp);base64,[A-Za-z0-9+/=\s]+$"
)


def clean_aircraft_photo(value: Any) -> str:
    """Validate a manually uploaded airframe photo (data URL); empty clears it."""
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) > MAX_AIRCRAFT_PHOTO_CHARS:
        raise ValueError("That photo is too large. Please use a smaller image.")
    if not _AIRCRAFT_PHOTO_RE.match(text):
        raise ValueError("Photo must be a JPG, PNG or WebP image.")
    return text


def set_aircraft_photo(
    conn: sqlite3.Connection, reg: str, data_url: str, now: datetime | None = None
) -> dict:
    """Save (or clear) the manual fleet photo for an airframe."""
    reg = normalize_reg(reg)
    aircraft = row(conn, "SELECT reg FROM aircraft WHERE reg = ?", (reg,))
    if not aircraft:
        raise LookupError(f"Unknown registration: {reg}")
    photo = clean_aircraft_photo(data_url)
    if photo:
        conn.execute(
            """INSERT INTO aircraft_photo (reg, photo, updated_at) VALUES (?, ?, ?)
               ON CONFLICT(reg) DO UPDATE SET
                 photo = excluded.photo, updated_at = excluded.updated_at""",
            (reg, photo, iso(now or now_utc())),
        )
    else:
        conn.execute("DELETE FROM aircraft_photo WHERE reg = ?", (reg,))
    return {"aircraft": refresh_profile(conn, reg) or {}, "custom_photo": bool(photo)}


def delete_aircraft(conn: sqlite3.Connection, reg: str) -> dict:
    reg = normalize_reg(reg)
    aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = ?", (reg,))
    if not aircraft:
        raise LookupError(f"Unknown registration: {reg}")
    flight_count = conn.execute(
        "SELECT COUNT(*) FROM flight WHERE aircraft_id = ?", (aircraft["id"],)
    ).fetchone()[0]
    if flight_count:
        noun = "flight is" if flight_count == 1 else "flights are"
        raise AirframeError(
            f"Cannot remove {reg}: {flight_count} {noun} filed on this airframe. "
            "Cancel or move those flights first.",
            409,
        )
    conn.execute("DELETE FROM aircraft WHERE id = ?", (aircraft["id"],))
    conn.execute("DELETE FROM aircraft_photo WHERE reg = ?", (reg,))
    return {"ok": True, "removed": reg}

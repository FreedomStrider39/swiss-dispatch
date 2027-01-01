from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx

from ..db import row, rows
from . import opsmeta
from .times import iso, parse_iso

PREFILL_BASE = "https://dispatch.simbrief.com/options/custom"
OFP_FETCH_BASE = "https://www.simbrief.com/api/xml.fetcher.php"

# Extra SimBrief "New Flight" form parameters stored per flight and sent back
# to dispatch.simbrief.com/options/custom with the same input names.
# Core parameters (airline, fltnum, type, reg, orig, dest, date, steh/stem, pax,
# civalue, taxiout, taxiin, altn, fl, route, static_id, manualrmk) are built
# from the dedicated flight columns / arguments.
SIMBRIEF_EXTRA_KEYS = (
    "callsign",
    "fin",
    "selcal",
    "hexcode",
    "equipment",
    "transponder",
    "pbn",
    "extrarmk",
    "climb",
    "cruisemode",
    "descent",
    "fuelfactor",
    "planformat",
    "pounds",
    "maps",
    "flightrules",
    "flighttype",
    "altncount",
    "navlog",
    "etops",
    "stepclimbs",
    "tlr",
    "notams",
    "firnot",
    "origrwy",
    "destrwy",
    "cargo",
    "manualpayload",
    "manualzfw",
    "contpct",
    "resvrule",
    "taxifuel",
    "minfob",
    "minfob_units",
    "minfod",
    "minfod_units",
    "melfuel",
    "melfuel_units",
    "atcfuel",
    "atcfuel_units",
    "wxxfuel",
    "wxxfuel_units",
    "addedfuel_label",
    "addedfuel",
    "addedfuel_units",
    "tankering",
    "tankering_units",
    "pid",
    "cpt",
    "fo",
    "dxname",
    "taxiout",
    "taxiin",
)

_PREFILL_RESERVED = frozenset(
    {
        "airline",
        "fltnum",
        "type",
        "reg",
        "orig",
        "dest",
        "date",
        "deph",
        "depm",
        "steh",
        "stem",
        "stehour",
        "stemin",
        "pax",
        "civalue",
        "taxiout",
        "taxiin",
        "static_id",
        "altn",
        "fl",
        "route",
        "manualrmk",
    }
)


class SimBriefError(RuntimeError):
    """A SimBrief request or OFP parse failed; ``status_code`` maps to HTTP."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


def build_prefill_url(
    *,
    planned_id: int,
    flight_number: str,
    airline_icao: str,
    type_icao: str,
    reg: str,
    orig: str,
    dest: str,
    etd_utc,
    origin_tz: str,
    block_min: int | None = None,
    pax: int | None = None,
    cost_index: str | int = 25,
    taxi_out: int = 20,
    taxi_in: int = 8,
    route: str | None = None,
    flight_level: str | None = None,
    alternate: str | None = None,
    manualrmk: str | None = None,
    extra_params: dict | None = None,
) -> str:
    """SimBrief prefill URL using the SimBrief dispatch-option input names."""
    etd = parse_iso(etd_utc).astimezone(ZoneInfo(origin_tz))
    etd_z = parse_iso(etd_utc).astimezone(UTC)
    digits = "".join(ch for ch in flight_number if ch.isdigit()) or flight_number
    block_total = int(block_min or 0)
    if block_total <= 0 and extra_params:
        try:
            block_total = int(str(extra_params.get("stehour") or "0")) * 60 + int(
                str(extra_params.get("stemin") or "0")
            )
        except (TypeError, ValueError):
            block_total = 0
    block_total = max(0, block_total)
    # Official SimBrief redirect parameters: deph/depm = departure time UTC,
    # steh/stem = scheduled time enroute (hours/minutes), date = UTC date.
    params = [
        ("airline", airline_icao),
        ("fltnum", digits),
        ("type", type_icao),
        ("reg", reg),
        ("orig", orig),
        ("dest", dest),
        ("date", etd_z.strftime("%d%b%y").upper()),
        ("deph", str(etd_z.hour)),
        ("depm", str(etd_z.minute)),
        ("steh", str(block_total // 60)),
        ("stem", str(block_total % 60)),
        ("civalue", str(cost_index)),
        ("taxiout", str(int(taxi_out))),
        ("taxiin", str(int(taxi_in))),
        ("static_id", f"DISPATCH_{planned_id}"),
        ("notams", "1"),
    ]
    # PAX is only sent when the flight specifies it; otherwise SimBrief keeps it AUTO.
    if pax is not None:
        params.insert(9, ("pax", str(int(pax))))
    if alternate:
        params.append(("altn", alternate))
    if flight_level:
        params.append(("fl", flight_level))
    if route:
        params.append(("route", route))
    if manualrmk:
        params.append(("manualrmk", manualrmk))
    if extra_params:
        for key in SIMBRIEF_EXTRA_KEYS:
            value = extra_params.get(key)
            if value in (None, "") or key in _PREFILL_RESERVED:
                continue
            text_value = str(value).strip()
            if key in ("origrwy", "destrwy"):
                text_value = text_value.upper()
            if not text_value:
                continue
            params.append((key, text_value))
    # Always request the detailed navlog and SimBrief Runway Analysis/TLR so the imported
    # OFP carries waypoints + exact takeoff/landing PERF data for the PERF tabs.
    sent_keys = {key for key, _ in params}
    if "navlog" not in sent_keys:
        params.append(("navlog", "1"))
    if "tlr" not in sent_keys:
        params.append(("tlr", "1"))
    # Flight planner default: kilograms everywhere unless the flight explicitly says pounds.
    pounds_value = ""
    for key, value in params:
        if key == "pounds":
            pounds_value = str(value)
    if not pounds_value:
        params.append(("pounds", "0"))
        pounds_value = "0"
    params.append(("units", "LBS" if pounds_value.strip() == "1" else "KGS"))
    return f"{PREFILL_BASE}?{urlencode(params)}"


def build_ofp_url(static_id: str, userid: str) -> str | None:
    if not userid:
        return None
    query = urlencode({"json": "1", "userid": userid, "static_id": static_id})
    return f"{OFP_FETCH_BASE}?{query}"


def static_id_for(planned_id: int) -> str:
    return f"DISPATCH_{planned_id}"


# ------------------------------------------------------------------
# Importing the latest SimBrief OFP (the reverse direction)
# ------------------------------------------------------------------


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value) -> str:
    if value is None or isinstance(value, (dict, list)):
        return ""
    return str(value).strip()


def _as_int(value) -> int | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    try:
        return int(round(float(str(value).strip())))
    except (TypeError, ValueError):
        return None


def _as_float(value) -> float | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def normalize_fl(raw) -> str | None:
    """Normalise SimBrief initial_altitude / hand-entered altitude to FL###."""
    text = _text(raw).upper().replace(" ", "")
    if not text:
        return None
    if text.startswith("FL") and text[2:].isdigit():
        number = int(text[2:])
        if number >= 1000:
            number = int(round(number / 100))
        return f"FL{number:03d}"
    if text.isdigit():
        number = int(text)
        if number >= 1000:
            number = int(round(number / 100))
        if 1 <= number <= 999:
            return f"FL{number:03d}"
    return text[:12]


def _flight_number(general: dict, aircraft: dict, atc: dict) -> tuple[str, str]:
    """SimBrief stores the airline ICAO and bare flight number separately."""
    airline_icao = _text(general.get("icao_airline")).upper()
    raw = _text(general.get("flight_number")).upper().replace(" ", "")
    callsign = _text(atc.get("callsign")).upper()
    if raw.isdigit():
        if airline_icao == "SWR":
            return f"LX{raw}", airline_icao
        if airline_icao:
            return f"{airline_icao}{raw}", airline_icao
        return raw, airline_icao
    if raw.startswith("SWR") and raw[3:].isdigit():
        return f"LX{raw[3:]}", "SWR"
    if raw:
        return raw, airline_icao
    if callsign:
        return callsign, airline_icao
    return _text(aircraft.get("reg")).upper(), airline_icao


# Airline spellings used by Dispatch / SimBrief / Zurich board. Carrier aliases are
# normalised to one form so SWR1022 == LX1022 and EDW214A == WK214A, while LX214A and
# WK214A stay different flights.
_CARRIER_ALIASES = {
    "SWR": "LX",
    "LX": "LX",
    "SWISS": "LX",
    "EDW": "WK",
    "WK": "WK",
    "EDELWEISS": "WK",
    "OAW": "2L",
    "HVL": "2L",
    "2L": "2L",
    "HELVETIC": "2L",
    "CSW": "CS",
    "CS": "CS",
    "CHAIR": "CS",
    "CHAIRAIRLINES": "CS",
    "EIGER": "CS",
}
_CARRIER_RE = re.compile(
    r"^(SWISS|EDELWEISS|HELVETIC|CHAIRAIRLINES|CHAIR|EIGER|SWR|EDW|OAW|HVL|CSW|LX|WK|2L|CS)\s*(\d.*)$"
)


def normalize_flight_number(raw) -> str:
    """Full flight designator with carrier alias + numeric suffix kept exact."""
    text = re.sub(r"\s+", "", _text(raw)).upper()
    if not text:
        return ""
    match = _CARRIER_RE.match(text)
    if match:
        carrier = _CARRIER_ALIASES.get(match.group(1), match.group(1))
        rest = match.group(2)
        rest = re.sub(r"^0+(\d)", r"\1", rest)
        return f"{carrier}{rest}"
    return text


def _flight_numbers_match(dispatch_number, sim_number) -> bool:
    """Exact flight identity, allowing SimBrief's numeric-only prefill result.

    Dispatch sends SimBrief only the numeric ``fltnum``, so a Dispatch flight like
    ``WK214A`` legitimately comes back from SimBrief as ``WK214`` (same carrier + digits,
    no suffix). A different carrier, different digits, or a different SimBrief suffix is
    still rejected. A SimBrief suffix when Dispatch has none is also rejected.
    """
    a = normalize_flight_number(dispatch_number)
    b = normalize_flight_number(sim_number)
    if not a or not b:
        return False
    if a == b:
        return True
    dispatch_parts = re.match(r"^([A-Z0-9]{2})(\d+)([A-Z]+)$", a)
    sim_plain = re.match(r"^([A-Z0-9]{2})(\d+)$", b)
    return bool(
        dispatch_parts and sim_plain
        and dispatch_parts.group(1) == sim_plain.group(1)
        and dispatch_parts.group(2) == sim_plain.group(2)
    )


def _date_in_zone(dt: datetime, tz_name: str | None) -> str:
    try:
        if tz_name:
            return dt.astimezone(ZoneInfo(tz_name)).date().isoformat()
    except Exception:  # noqa: BLE001 - fall back to UTC date
        pass
    return dt.astimezone(UTC).date().isoformat()


def ofp_matches_flight(
    payload: dict,
    *,
    flight_number: str,
    origin_icao: str,
    dest_icao: str,
    etd_utc: str | None,
    filed_etd_utc: str | None = None,
    origin_tz: str | None = None,
    require_date: bool = True,
) -> bool:
    """True only when this SimBrief OFP is for the exact Dispatch flight.

    Exact means same carrier + flight number (including any letter suffix such as
    214A), same origin and destination, and same departure date in the origin's
    local timezone. Recurring flights on another date or a same-number flight from
    another SWISS Group carrier must never be loaded over the flight's own OFP.

    ``require_date=False`` is only used for an OFP requested with this flight's own
    ``DISPATCH_<id>`` static_id: that id is unique to this Dispatch flight, so a
    midnight/date mismatch between the filed date and SimBrief's schedule must not
    block loading it. Flight number, carrier and route are still checked.
    """
    if not isinstance(payload, dict):
        return False
    origin = _text(_dict(payload.get("origin")).get("icao_code")).upper()
    dest = _text(_dict(payload.get("destination")).get("icao_code")).upper()
    if not origin or not dest:
        return False
    if origin != _text(origin_icao).upper() or dest != _text(dest_icao).upper():
        return False
    general = _dict(payload.get("general"))
    aircraft = _dict(payload.get("aircraft"))
    atc = _dict(payload.get("atc"))
    sim_number, _airline = _flight_number(general, aircraft, atc)
    if not _flight_numbers_match(flight_number, sim_number):
        return False
    if not require_date:
        return True

    times = _dict(payload.get("times"))
    sched_out = None
    for key in ("sched_out", "est_out", "est_off"):
        epoch = _as_int(times.get(key))
        if epoch and epoch > 0:
            try:
                sched_out = datetime.fromtimestamp(epoch, tz=UTC)
            except (OverflowError, OSError, ValueError):
                sched_out = None
            if sched_out is not None:
                break
    if sched_out is None:
        return False
    flight_dates = set()
    for raw in (etd_utc, filed_etd_utc):
        if not raw:
            continue
        try:
            parsed = parse_iso(str(raw))
        except Exception:  # noqa: BLE001
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        flight_dates.add(_date_in_zone(parsed, origin_tz))
    if not flight_dates:
        return False
    return _date_in_zone(sched_out, origin_tz) in flight_dates


def _local_time(
    dt_utc: datetime, tz_name: str | None, offset_hours: float | None
) -> datetime:
    if tz_name:
        try:
            return dt_utc.astimezone(ZoneInfo(tz_name))
        except Exception:  # noqa: BLE001 - fall back to SimBrief's offset
            pass
    return dt_utc.astimezone(timezone(timedelta(hours=offset_hours or 0)))


async def fetch_latest_ofp(pilot: str) -> dict:
    """Fetch the user's most recent OFP JSON from SimBrief's XML/JSON fetcher."""
    pilot = (pilot or "").strip()
    if not pilot:
        raise SimBriefError(
            "SimBrief Pilot ID is not set. Enter your Pilot ID on the Flight Plan "
            "tab or in Settings.",
            400,
        )
    params = {"json": "1"}
    if pilot.isdigit():
        params["userid"] = pilot
    else:
        params["username"] = pilot
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            response = await client.get(
                OFP_FETCH_BASE,
                params=params,
                headers={"Accept": "application/json"},
            )
    except httpx.HTTPError as exc:
        raise SimBriefError(f"SimBrief request failed: {exc}") from exc

    try:
        payload = response.json()
    except ValueError as exc:
        raise SimBriefError("SimBrief returned non-JSON data.", 502) from exc

    fetch = payload.get("fetch") if isinstance(payload, dict) else None
    status = ""
    if isinstance(fetch, dict):
        raw_status = fetch.get("status")
        status = raw_status if isinstance(raw_status, str) else ""
    if response.status_code >= 400 or (status and not status.lower().startswith("success")):
        detail = status or f"HTTP {response.status_code}"
        raise SimBriefError(
            f"SimBrief: {detail}. Check your SimBrief Pilot ID / username.", 400
        )
    if not isinstance(payload, dict) or not isinstance(payload.get("general"), dict):
        raise SimBriefError("SimBrief returned no flight plan data.", 400)
    return payload


async def _fetch_ofp_json(pilot: str, static_id: str | None = None) -> dict:
    """Fetch a SimBrief OFP JSON payload for a pilot (optionally a static_id flight)."""
    pilot = (pilot or "").strip()
    params = {"json": "1"}
    if pilot.isdigit():
        params["userid"] = pilot
    else:
        params["username"] = pilot
    if static_id:
        params["static_id"] = static_id
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            response = await client.get(
                OFP_FETCH_BASE, params=params, headers={"Accept": "application/json"}
            )
    except httpx.HTTPError as exc:
        raise SimBriefError(f"SimBrief request failed: {exc}", 502) from exc
    try:
        payload = response.json()
    except ValueError as exc:
        # SimBrief replies with plain text such as "Error: No flight plan on file..." on 4xx.
        detail = response.text.strip()[:160] or f"HTTP {response.status_code}"
        raise SimBriefError(f"SimBrief: {detail}", 400) from exc
    fetch = payload.get("fetch") if isinstance(payload, dict) else None
    status = ""
    if isinstance(fetch, dict):
        raw_status = fetch.get("status")
        status = raw_status if isinstance(raw_status, str) else ""
    if response.status_code >= 400 or (status and not status.lower().startswith("success")):
        raise SimBriefError(
            f"SimBrief: {status or f'HTTP {response.status_code}'}", 400
        )
    if not isinstance(payload, dict) or not isinstance(payload.get("general"), dict):
        raise SimBriefError("SimBrief returned no flight plan data.", 400)
    return payload


def _ofp_pdf_url(payload: dict) -> str | None:
    files = payload.get("files") if isinstance(payload, dict) else None
    if not isinstance(files, dict):
        return None
    pdf = files.get("pdf")
    if not isinstance(pdf, dict):
        return None
    link = str(pdf.get("link") or "").strip()
    if not link:
        return None
    if link.startswith(("http://", "https://")):
        return link
    directory = str(
        files.get("directory") or "https://www.simbrief.com/ofp/flightplans/"
    ).strip()
    return directory.rstrip("/") + "/" + link.lstrip("/")


async def fetch_briefing(conn: sqlite3.Connection, flight: dict) -> dict:
    """Locate the SimBrief briefing PDF for this flight (its static_id) or the latest OFP."""
    from . import settings as runtime_settings

    pilot = runtime_settings.simbrief_user(conn)
    if not pilot:
        raise SimBriefError(
            "SimBrief Pilot ID is not set. Enter your Pilot ID in Settings to fetch "
            "the briefing PDF.",
            400,
        )
    flight_id = int(flight["id"])
    static_id = static_id_for(flight_id)
    origin_row = row(conn, "SELECT icao, tz FROM airport WHERE id = ?", (flight.get("origin_id"),)) or {}
    dest_row = row(conn, "SELECT icao FROM airport WHERE id = ?", (flight.get("dest_id"),)) or {}
    origin_info = flight.get("origin") or {}
    flight_match = {
        "flight_number": flight.get("flight_number"),
        "origin_icao": flight.get("origin_icao") or origin_row.get("icao") or origin_info.get("icao"),
        "dest_icao": flight.get("dest_icao") or dest_row.get("icao") or (flight.get("dest") or {}).get("icao"),
        "etd_utc": flight.get("etd_utc"),
        "filed_etd_utc": flight.get("filed_etd_utc"),
        "origin_tz": origin_row.get("tz") or origin_info.get("tz"),
    }
    payload: dict | None = None
    source = "flight"
    first_error = ""
    try:
        payload = await _fetch_ofp_json(pilot, static_id=static_id)
        if not ofp_matches_flight(payload, **flight_match):
            first_error = "The SimBrief OFP for this flight does not match the filed flight plan."
            payload = None
    except SimBriefError as exc:
        first_error = str(exc)
    if payload is None:
        source = "latest"
        try:
            payload = await _fetch_ofp_json(pilot, None)
        except SimBriefError as exc:
            detail = first_error or str(exc)
            raise SimBriefError(
                f"No SimBrief briefing found for {flight.get('flight_number') or 'this flight'} "
                f"({detail}). Generate the OFP from the SimBrief prefill link first.",
                404,
            ) from exc
        if not ofp_matches_flight(payload, **flight_match):
            raise SimBriefError(
                f"No matching SimBrief briefing found for {flight.get('flight_number') or 'this flight'} "
                f"({flight_match['origin_icao'] or '?'} -> {flight_match['dest_icao'] or '?'}, "
                f"{str(flight_match['filed_etd_utc'] or flight_match['etd_utc'] or '')[:10]}). "
                "The latest SimBrief OFP is for a different flight plan; the existing OFP was kept.",
                404,
            )
    url = _ofp_pdf_url(payload)
    if not url:
        raise SimBriefError("SimBrief has no PDF briefing file attached to this OFP.", 404)

    origin = str((payload.get("origin") or {}).get("icao_code") or "").upper()
    dest = str((payload.get("destination") or {}).get("icao_code") or "").upper()
    general = payload.get("general") or {}
    aircraft_raw = payload.get("aircraft") or {}
    atc = payload.get("atc") or {}
    try:
        sim_number, _airline = _flight_number(general, aircraft_raw, atc)
    except Exception:  # noqa: BLE001
        sim_number = ""
    sim_number = str(sim_number or "").upper()
    flight_number = str(flight.get("flight_number") or "").upper()
    matches = ofp_matches_flight(payload, **flight_match)
    label = f"{origin or '?'} → {dest or '?'}" + (f" · {sim_number}" if sim_number else "")
    return {
        "url": url,
        "source": source,
        "matches": matches,
        "label": label,
        "origin_icao": origin,
        "dest_icao": dest,
        "flight_number": sim_number,
        "static_id": static_id,
    }


async def download_briefing_pdf(url: str) -> bytes:
    """Download the SimBrief PDF briefing and verify that it really is a PDF."""
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=True) as client:
            response = await client.get(url, headers={"Accept": "application/pdf"})
    except httpx.HTTPError as exc:
        raise SimBriefError(f"SimBrief briefing download failed: {exc}", 502) from exc
    if response.status_code >= 400:
        raise SimBriefError(
            f"SimBrief briefing PDF returned HTTP {response.status_code}.", 502
        )
    if not response.content.startswith(b"%PDF"):
        raise SimBriefError("SimBrief did not return a PDF briefing.", 502)
    return response.content


def _extract_notams(payload: dict, orig_icao: str, dest_icao: str, altn_icao: str = "") -> dict:
    """Collect airport NOTAMs from the SimBrief OFP payload keyed by ICAO."""
    out: dict[str, list[str]] = {}
    targets = [x for x in (orig_icao, dest_icao) if x]

    def norm(text) -> str:
        s = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if not s:
            return ""
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in s.split("\n")]
        return "\n".join(line for line in lines if line)[:1800]

    def dtg_iso(value) -> str:
        digits = re.sub(r"\D", "", str(value or ""))
        if len(digits) == 12:
            # SimBrief NOTAM DTG is YYYYMMDDHHMM (e.g. 202612091227 = 2026-12-09 12:27Z)
            return f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}T{digits[8:10]}:{digits[10:12]}:00Z"
        return ""

    def structured_notam(item: dict, default_icao: str) -> dict | str:
        """One SimBrief notamdrec record -> structured NOTAM dict (or plain raw text)."""
        text = norm(item.get("notam_text") or "")
        report = norm(item.get("notam_report") or "")
        if not text and not report:
            return ""
        raw = text or report
        rec = {
            "id": str(item.get("notam_id") or "").strip(),
            "icao": str(item.get("icao_id") or default_icao or "").strip().upper(),
            "name": str(item.get("icao_name") or "").strip()[:80],
            "kind": "SNOWTAM" if "SNOWTAM" in raw.upper()[:200] else "NOTAM",
            "nrc": str(item.get("notam_nrc") or "").strip(),
            "qcode": str(item.get("notam_qcode") or "").strip(),
            "effective": dtg_iso(item.get("notam_effective_dtg")),
            "expire": dtg_iso(item.get("notam_expire_dtg_estimated")),
            "text": raw[:1800],
            "report": report[:900],
        }
        return {k: v for k, v in rec.items() if v}

    def add(icao, item) -> None:
        key = str(icao or "").strip().upper()
        if key not in targets:
            return
        if isinstance(item, dict):
            clean = {k: v for k, v in item.items() if v}
            if not clean.get("text"):
                return
        else:
            clean = norm(item)
            if not clean:
                return
        bucket = out.setdefault(key, [])
        if clean not in bucket and len(bucket) < 20:
            bucket.append(clean)

    def icao_of(item) -> str:
        if not isinstance(item, dict):
            return ""
        for key in ("icao_id", "icao", "icao_code", "airport", "airport_icao", "station", "location", "ident"):
            value = item.get(key)
            if isinstance(value, str) and re.fullmatch(r"[A-Za-z]{4}", value.strip()):
                return value.strip().upper()
        return ""

    def text_of(item) -> str:
        if isinstance(item, str):
            return norm(item)
        if not isinstance(item, dict):
            return ""
        for key in ("notam", "raw", "text", "message", "body", "description", "summary", "title"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return norm(value)
        return ""

    def parse(value, default_icao="") -> None:
        if value is None:
            return
        if isinstance(value, str):
            m = re.match(r"^\s*!?([A-Za-z]{4})\b", value)
            if not default_icao and m and m.group(1).upper() in targets:
                add(m.group(1), value[m.end():].lstrip(" :/-"))
            else:
                for chunk in re.split(r"\n{2,}", value):
                    add(default_icao, chunk)
            return
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    icao = icao_of(item) or default_icao
                    if "notam_text" in item or "notam_report" in item or "notam_id" in item:
                        add(icao, structured_notam(item, icao))
                        continue
                    text = text_of(item)
                    if text:
                        add(icao, text)
                    else:
                        parse(item, icao)
                else:
                    parse(item, default_icao)
            return
        if isinstance(value, dict):
            if "notam_text" in value or "notam_report" in value or "notam_id" in value:
                add(icao_of(value) or default_icao, structured_notam(value, icao_of(value) or default_icao))
                return
            direct = text_of(value)
            if direct:
                add(icao_of(value) or default_icao, direct)
                return
            for k, v in value.items():
                kl = str(k).lower()
                if kl in ("origin", "orig", "departure", "dep"):
                    parse(v, orig_icao or default_icao)
                elif kl in ("destination", "dest", "arrival", "arr"):
                    parse(v, dest_icao or default_icao)
                elif kl in ("alternate", "altn", "alternates"):
                    parse(v, altn_icao or default_icao)
                elif kl in ("enroute", "fir", "firnotams", "fir_notams"):
                    continue
                elif kl in ("notam", "notams", "list", "items"):
                    parse(v, default_icao)
                elif re.fullmatch(r"[A-Za-z]{4}", str(k)):
                    parse(v, str(k).upper())
                elif kl not in ("icao", "icao_code", "airport", "airport_icao", "station", "location", "ident",
                                "raw", "text", "message", "body", "description", "summary", "title", "type"):
                    parse(v, default_icao)
            return

    if isinstance(payload, dict):
        parse(payload.get("notams"))
        for raw_ap, icao in (
            (payload.get("origin"), orig_icao),
            (payload.get("destination"), dest_icao),
            (payload.get("alternate"), altn_icao),
        ):
            if isinstance(raw_ap, dict):
                for key in ("notams", "notam"):
                    if key in raw_ap:
                        parse(raw_ap.get(key), icao)
    return out


def extract_ofp_plan(payload: dict) -> dict | None:
    """Compact OFP navlog snapshot for the wind-aware ETA / top-of-descent forecast.

    Each fix keeps its coordinates, cumulative route distance (nm) and flight time (seconds
    from take-off), planned ground speed, wind, altitude and stage. ``tod`` is the index of
    the top-of-descent fix (or None). Stored in ``flight.simbrief_params_json["_ofp_plan"]``.
    """
    if not isinstance(payload, dict):
        return None
    times = _dict(payload.get("times"))
    nav = payload.get("navlog")
    raw_fixes = nav.get("fix") if isinstance(nav, dict) else None
    if not isinstance(raw_fixes, list) or len(raw_fixes) < 2:
        return None
    fixes: list[dict] = []
    cum_nm = 0.0
    tod_index: int | None = None
    for raw in raw_fixes:
        if not isinstance(raw, dict):
            continue
        ident = (_text(raw.get("ident")) or _text(raw.get("name"))).upper()
        lat = _as_float(raw.get("pos_lat"))
        lon = _as_float(raw.get("pos_long"))
        leg_nm = _as_float(raw.get("distance")) or 0.0
        cum_nm += max(0.0, leg_nm)
        stage = _text(raw.get("stage")).upper()
        is_tod = ident == "TOD"
        if is_tod and tod_index is None:
            tod_index = len(fixes)
        fixes.append({
            "id": ident[:16],
            "lat": round(lat, 5) if lat is not None else None,
            "lon": round(lon, 5) if lon is not None else None,
            "d": round(cum_nm, 1),
            "t": _as_int(raw.get("time_total")) or 0,
            "gs": _as_int(raw.get("groundspeed")),
            "wd": _as_int(raw.get("wind_dir")),
            "ws": _as_int(raw.get("wind_spd")),
            "alt": _as_int(raw.get("altitude_feet")),
            "oat": _as_int(raw.get("oat")),
            "st": "TOD" if is_tod else stage[:3],
            "via": _text(raw.get("via_airway"))[:12],
            "freq": _text(raw.get("frequency"))[:12],
        })
    if len(fixes) < 2:
        return None
    est_off = _as_int(times.get("est_off"))
    est_on = _as_int(times.get("est_on"))
    est_in = _as_int(times.get("est_in"))
    taxi_in_s = max(0, est_in - est_on) if est_in and est_on else None
    taxi_out_s = max(0, est_off - _as_int(times.get("est_out"))) if est_off and _as_int(times.get("est_out")) else None

    # ILS / LOC frequencies per runway from SimBrief's takeoff (origin) and landing
    # (destination) runway tables; values are MHz. Used by the airport briefing cards.
    tlr = _dict(payload.get("tlr"))

    def _ils_freqs(phase: str) -> list[dict]:
        raw_rw = _dict(tlr.get(phase)).get("runway")
        out: list[dict] = []
        if isinstance(raw_rw, list):
            for item in raw_rw:
                if not isinstance(item, dict):
                    continue
                rwy = _text(item.get("identifier")).upper()
                freq = _text(item.get("ils_frequency"))
                if rwy and freq and freq not in ("0", "{}"):
                    out.append({"rwy": rwy, "freq": freq[:12]})
        return out

    freqs = {
        "orig": {
            "icao": _text(_dict(payload.get("origin")).get("icao_code")).upper(),
            "ils": _ils_freqs("takeoff"),
        },
        "dest": {
            "icao": _text(_dict(payload.get("destination")).get("icao_code")).upper(),
            "ils": _ils_freqs("landing"),
        },
    }
    # Compact operational briefing data for the My flight "Briefing" section:
    # fuel, weights, pax, cruise level, cost index, runways and alternates.
    def _num_or_none(value) -> int | float | None:
        raw = _as_float(value)
        if raw is None:
            return None
        return int(round(raw)) if abs(raw - round(raw)) < 0.05 else round(raw, 1)

    general = _dict(payload.get("general"))
    times = _dict(payload.get("times"))
    weights = _dict(payload.get("weights"))
    fuel = _dict(payload.get("fuel"))
    ac = _dict(payload.get("aircraft"))
    atc = _dict(payload.get("atc"))
    params = _dict(payload.get("params"))
    origin_raw = _dict(payload.get("origin"))
    dest_raw = _dict(payload.get("destination"))
    altn_raw = _dict(payload.get("alternate"))
    orig_icao = _text(origin_raw.get("icao_code")).upper()
    dest_icao = _text(dest_raw.get("icao_code")).upper()
    altn_icao = _text(altn_raw.get("icao_code")).upper()
    plan_notams = _extract_notams(payload, orig_icao, dest_icao, altn_icao)

    def _airport_brief(raw: dict, include_altn: bool = False) -> dict:
        out_ap = {
            "icao": _text(raw.get("icao_code")).upper(),
            "iata": _text(raw.get("iata_code")).upper(),
            "name": _text(raw.get("name")),
            "rwy": _text(raw.get("plan_rwy")),
            "elev_ft": _num_or_none(raw.get("elevation")),
            "trans_alt_ft": _num_or_none(raw.get("trans_alt")),
            "trans_level_ft": _num_or_none(raw.get("trans_level")),
        }
        if include_altn:
            out_ap.update({
                "distance_nm": _num_or_none(raw.get("distance")),
                "burn": _num_or_none(raw.get("burn")),
                "route": _text(raw.get("route")),
            })
        return {k: v for k, v in out_ap.items() if v not in (None, "")}

    units = _text(params.get("units")).lower()
    weight_unit = "lbs" if units == "lbs" else "kg"
    briefing = {
        "airline": _text(general.get("icao_airline")).upper(),
        "flight_number": _text(general.get("flight_number")),
        "callsign": _text(atc.get("callsign")),
        "route": _text(general.get("route")),
        "route_ifps": _text(general.get("route_ifps")),
        "sid": _text(general.get("sid_ident")),
        "star": _text(general.get("star_ident")),
        "cruise_alt_ft": _num_or_none(general.get("initial_altitude")),
        "cruise_profile": _text(general.get("cruise_profile")),
        "cost_index": _text(general.get("costindex")),
        "flight_rules": _text(atc.get("flight_rules")).upper() or _text(general.get("flight_rules")).upper(),
        "flight_type": _text(atc.get("flight_type")).upper(),
        "passengers": _num_or_none(general.get("passengers")) if _num_or_none(general.get("passengers")) is not None
        else _num_or_none(weights.get("pax_count")),
        "pax_actual": _num_or_none(weights.get("pax_count_actual")),
        "climb_profile": _text(general.get("climb_profile")),
        "descent_profile": _text(general.get("descent_profile")),
        "reserve_profile": _text(general.get("reserve_profile")),
        "cont_rule": _text(general.get("cont_rule")),
        "route_distance_nm": _num_or_none(general.get("route_distance")),
        "air_distance_nm": _num_or_none(general.get("air_distance")),
        "gc_distance_nm": _num_or_none(general.get("gc_distance")),
        "cruise_tas_kt": _num_or_none(general.get("cruise_tas")),
        "cruise_mach": _text(general.get("cruise_mach")),
        "avg_wind_comp_kt": _num_or_none(general.get("avg_wind_comp")),
        "avg_wind_dir": _text(general.get("avg_wind_dir")),
        "avg_wind_kt": _num_or_none(general.get("avg_wind_spd")),
        "total_burn": _num_or_none(general.get("total_burn")),
        "stepclimb": _text(general.get("stepclimb_string")),
        "fir_orig": _text(atc.get("fir_orig")),
        "fir_dest": _text(atc.get("fir_dest")),
        "fir_enroute": _text(atc.get("fir_enroute")),
        "units": weight_unit,
        "fuel": {
            "taxi": _num_or_none(fuel.get("taxi")),
            "trip": _num_or_none(fuel.get("enroute_burn") or fuel.get("trip")),
            "contingency": _num_or_none(fuel.get("contingency")),
            "alternate": _num_or_none(fuel.get("alternate_burn") or fuel.get("alternate")),
            "reserve": _num_or_none(fuel.get("reserve")),
            "extra": _num_or_none(fuel.get("extra")),
            "min_takeoff": _num_or_none(fuel.get("min_takeoff")),
            "takeoff": _num_or_none(fuel.get("plan_takeoff") or fuel.get("takeoff")),
            "ramp": _num_or_none(fuel.get("plan_ramp") or fuel.get("ramp")),
            "landing": _num_or_none(fuel.get("plan_landing") or fuel.get("landing")),
            "avg_flow": _num_or_none(fuel.get("avg_fuel_flow")),
            "max_tanks": _num_or_none(fuel.get("max_tanks")),
        },
        "weights": {
            "oew": _num_or_none(weights.get("oew")),
            "payload": _num_or_none(weights.get("payload")),
            "cargo": _num_or_none(weights.get("cargo")),
            "pax_count": _num_or_none(weights.get("pax_count")),
            "bag_count": _num_or_none(weights.get("bag_count")),
            "pax_weight": _num_or_none(weights.get("pax_weight")),
            "bag_weight": _num_or_none(weights.get("bag_weight")),
            "est_zfw": _num_or_none(weights.get("est_zfw")),
            "max_zfw": _num_or_none(weights.get("max_zfw")),
            "est_tow": _num_or_none(weights.get("est_tow")),
            "max_tow": _num_or_none(weights.get("max_tow")),
            "est_ldw": _num_or_none(weights.get("est_ldw")),
            "max_ldw": _num_or_none(weights.get("max_ldw")),
            "est_ramp": _num_or_none(weights.get("est_ramp")),
        },
        "times": {
            "taxi_out_s": _num_or_none(times.get("taxi_out")),
            "taxi_in_s": _num_or_none(times.get("taxi_in")),
            "enroute_s": _num_or_none(times.get("est_time_enroute")),
            "sched_enroute_s": _num_or_none(times.get("sched_time_enroute")),
            "block_s": _num_or_none(times.get("est_block")),
            "reserve_s": _num_or_none(times.get("reserve_time")),
            "endurance_s": _num_or_none(times.get("endurance")),
        },
        "aircraft": {
            "reg": _text(ac.get("reg")),
            "fin": _text(ac.get("fin")),
            "type_icao": _text(ac.get("icao_code") or ac.get("icaocode")),
            "type_name": _text(ac.get("name")),
            "engines": _text(ac.get("engines")),
            "equip_navigation": _text(ac.get("equip_navigation")),
            "transponder": _text(ac.get("equip_transponder")),
            "max_passengers": _num_or_none(ac.get("max_passengers")),
        },
        "origin": _airport_brief(origin_raw),
        "dest": _airport_brief(dest_raw),
        "alternate": _airport_brief(altn_raw, include_altn=True),
    }
    if plan_notams:
        briefing["notams"] = plan_notams
        if plan_notams.get(orig_icao):
            briefing["origin"]["notams"] = plan_notams[orig_icao]
        if plan_notams.get(dest_icao):
            briefing["dest"]["notams"] = plan_notams[dest_icao]
    # SimBrief TLR performance data (takeoff/landing runways, V-speeds, flex/thrust,
    # field lengths and landing distances) for the My flight Departure/Arrival PERF tabs.
    def _perf_text(value) -> str | None:
        if isinstance(value, dict):
            return None
        text_value = _text(value)
        return text_value or None

    def _perf_num(value):
        if isinstance(value, dict):
            return None
        return _num_or_none(value)

    tlr_takeoff = _dict(tlr.get("takeoff"))
    tlr_landing = _dict(tlr.get("landing"))
    to_cond_raw = _dict(tlr_takeoff.get("conditions"))
    ld_cond_raw = _dict(tlr_landing.get("conditions"))
    takeoff_conditions = {
        "airport": _perf_text(to_cond_raw.get("airport_icao")),
        "runway": _perf_text(to_cond_raw.get("planned_runway")),
        "weight": _perf_num(to_cond_raw.get("planned_weight")),
        "wind_dir": _perf_num(to_cond_raw.get("wind_direction")),
        "wind_kt": _perf_num(to_cond_raw.get("wind_speed")),
        "temp_c": _perf_num(to_cond_raw.get("temperature")),
        "altimeter": _perf_text(to_cond_raw.get("altimeter")),
        "surface": _perf_text(to_cond_raw.get("surface_condition")),
    }
    takeoff_runways = []
    for item in tlr_takeoff.get("runway") or []:
        if not isinstance(item, dict):
            continue
        takeoff_runways.append({
            "id": _perf_text(item.get("identifier")),
            "length_ft": _perf_num(item.get("length")),
            "tora_ft": _perf_num(item.get("length_tora")),
            "toda_ft": _perf_num(item.get("length_toda")),
            "asda_ft": _perf_num(item.get("length_asda")),
            "lda_ft": _perf_num(item.get("length_lda")),
            "elev_ft": _perf_num(item.get("elevation")),
            "gradient": _perf_num(item.get("gradient")),
            "mag_course": _perf_text(item.get("magnetic_course")),
            "headwind_kt": _perf_num(item.get("headwind_component")),
            "crosswind_kt": _perf_num(item.get("crosswind_component")),
            "ils": _perf_text(item.get("ils_frequency")),
            "flap": _perf_text(item.get("flap_setting")),
            "thrust": _perf_text(item.get("thrust_setting")),
            "bleed": _perf_text(item.get("bleed_setting")),
            "anti_ice": _perf_text(item.get("anti_ice_setting")),
            "flex_temp": _perf_num(item.get("flex_temperature")),
            "max_temp": _perf_num(item.get("max_temperature")),
            "max_weight": _perf_num(item.get("max_weight")),
            "limit_code": _perf_text(item.get("limit_code")),
            "v1": _perf_num(item.get("speeds_v1")),
            "vr": _perf_num(item.get("speeds_vr")),
            "v2": _perf_num(item.get("speeds_v2")),
            "v2_id": _perf_text(item.get("speeds_v2_id")),
            "other": _perf_num(item.get("speeds_other")),
            "other_id": _perf_text(item.get("speeds_other_id")),
            "thrust_value": _perf_text(item.get("thrust_value")),
            "thrust_id": _perf_text(item.get("thrust_value_id")),
            "dist_decide": _perf_num(item.get("distance_decide")),
            "dist_reject": _perf_num(item.get("distance_reject")),
            "dist_margin": _perf_num(item.get("distance_margin")),
            "dist_continue": _perf_num(item.get("distance_continue")),
        })
    landing_conditions = {
        "airport": _perf_text(ld_cond_raw.get("airport_icao")),
        "runway": _perf_text(ld_cond_raw.get("planned_runway")),
        "weight": _perf_num(ld_cond_raw.get("planned_weight")),
        "flap": _perf_text(ld_cond_raw.get("flap_setting")),
        "wind_dir": _perf_num(ld_cond_raw.get("wind_direction")),
        "wind_kt": _perf_num(ld_cond_raw.get("wind_speed")),
        "temp_c": _perf_num(ld_cond_raw.get("temperature")),
        "altimeter": _perf_text(ld_cond_raw.get("altimeter")),
        "surface": _perf_text(ld_cond_raw.get("surface_condition")),
    }

    def _landing_distance(raw: dict) -> dict:
        return {
            "weight": _perf_num(raw.get("weight")),
            "flap": _perf_text(raw.get("flap_setting")),
            "brake": _perf_text(raw.get("brake_setting")),
            "reverser": _perf_text(raw.get("reverser_credit")),
            "vref": _perf_num(raw.get("speeds_vref")),
            "actual_ft": _perf_num(raw.get("actual_distance")),
            "factored_ft": _perf_num(raw.get("factored_distance")),
        } if raw else {}

    landing_runways = []
    for item in tlr_landing.get("runway") or []:
        if not isinstance(item, dict):
            continue
        landing_runways.append({
            "id": _perf_text(item.get("identifier")),
            "length_ft": _perf_num(item.get("length")),
            "tora_ft": _perf_num(item.get("length_tora")),
            "toda_ft": _perf_num(item.get("length_toda")),
            "asda_ft": _perf_num(item.get("length_asda")),
            "lda_ft": _perf_num(item.get("length_lda")),
            "elev_ft": _perf_num(item.get("elevation")),
            "gradient": _perf_num(item.get("gradient")),
            "mag_course": _perf_text(item.get("magnetic_course")),
            "headwind_kt": _perf_num(item.get("headwind_component")),
            "crosswind_kt": _perf_num(item.get("crosswind_component")),
            "ils": _perf_text(item.get("ils_frequency")),
            "max_weight_dry": _perf_num(item.get("max_weight_dry")),
            "max_weight_wet": _perf_num(item.get("max_weight_wet")),
        })
    perf = {}
    if takeoff_conditions or takeoff_runways:
        perf["takeoff"] = {
            "conditions": takeoff_conditions,
            "runways": takeoff_runways,
        }
    if landing_conditions or landing_runways or tlr_landing.get("distance_dry") or tlr_landing.get("distance_wet"):
        perf["landing"] = {
            "conditions": landing_conditions,
            "dry": _landing_distance(_dict(tlr_landing.get("distance_dry"))),
            "wet": _landing_distance(_dict(tlr_landing.get("distance_wet"))),
            "runways": landing_runways,
        }
    return {
        "src": "simbrief",
        "off_utc": iso(datetime.fromtimestamp(est_off, UTC)) if est_off else None,
        "on_utc": iso(datetime.fromtimestamp(est_on, UTC)) if est_on else None,
        "in_utc": iso(datetime.fromtimestamp(est_in, UTC)) if est_in else None,
        # The last navlog fix (destination airport) is touchdown; SimBrief's on-blocks ETA is
        # est_in = est_on + taxi-in. ``taxi_in_s`` bridges the two for the live on-blocks ETA.
        "taxi_in_s": taxi_in_s,
        "taxi_out_s": taxi_out_s,
        "tod": tod_index,
        "fixes": fixes,
        "freqs": freqs,
        "briefing": briefing,
        "notams": plan_notams or None,
        "perf": perf or None,
    }


def parse_latest_ofp(
    payload: dict,
    *,
    fleet: list[dict],
    airports: dict[str, dict],
) -> dict:
    """Map a SimBrief OFP JSON payload onto Dispatch's filing fields."""
    general = _dict(payload.get("general"))
    origin_raw = _dict(payload.get("origin"))
    dest_raw = _dict(payload.get("destination"))
    altn_raw = _dict(payload.get("alternate"))
    aircraft_raw = _dict(payload.get("aircraft"))
    times = _dict(payload.get("times"))
    params = _dict(payload.get("params"))
    atc = _dict(payload.get("atc"))
    weights = _dict(payload.get("weights"))

    orig_icao = (_text(origin_raw.get("icao_code")) or _text(params.get("orig"))).upper()
    dest_icao = (_text(dest_raw.get("icao_code")) or _text(params.get("dest"))).upper()
    altn_icao = _text(altn_raw.get("icao_code")).upper() or None
    if not orig_icao or not dest_icao:
        raise SimBriefError("SimBrief OFP is missing departure or arrival airport.", 400)

    flight_number, airline_icao = _flight_number(general, aircraft_raw, atc)
    if not flight_number:
        raise SimBriefError("SimBrief OFP is missing a flight number or registration.", 400)

    airline_iata = ""
    for ac in fleet:
        if str(ac.get("airline_icao") or "").upper() == airline_icao and ac.get("airline_iata"):
            airline_iata = str(ac["airline_iata"]).upper()
            break
    if airline_icao == "SWR" and not airline_iata:
        airline_iata = "LX"

    reg = _text(aircraft_raw.get("reg")).upper()
    type_icao = (
        _text(aircraft_raw.get("icao_code")) or _text(aircraft_raw.get("icaocode"))
    ).upper()
    type_name = _text(aircraft_raw.get("name"))
    fleet_match = next(
        (ac for ac in fleet if str(ac.get("reg", "")).upper() == reg), None
    )

    sched_out = _as_int(times.get("sched_out"))
    est_out = _as_int(times.get("est_out")) or sched_out
    sched_in = _as_int(times.get("sched_in"))
    est_in = _as_int(times.get("est_in")) or sched_in
    if est_out is None:
        raise SimBriefError("SimBrief OFP has no departure time.", 400)

    sched_block = _as_int(times.get("sched_block")) or 0
    est_block = _as_int(times.get("est_block")) or sched_block
    if not est_block:
        est_block = (
            (_as_int(times.get("est_time_enroute")) or 0)
            + (_as_int(times.get("taxi_out")) or 0)
            + (_as_int(times.get("taxi_in")) or 0)
        )
    # SimBrief displays block time as whole minutes (HH:MM); floor the seconds so
    # Dispatch's block time and ETA match the SimBrief OFP instead of rounding up 1 min.
    block_min = max(10, int(est_block // 60)) if est_block else None

    etd_dt = datetime.fromtimestamp(est_out, UTC)
    std_dt = datetime.fromtimestamp(sched_out, UTC) if sched_out else None
    eta_dt = (
        datetime.fromtimestamp(est_in, UTC)
        if est_in
        else etd_dt + timedelta(minutes=block_min or 0)
    )

    origin_known = orig_icao in airports
    dest_known = dest_icao in airports
    orig_tz = _text((airports.get(orig_icao) or {}).get("tz")) or None
    dest_tz = _text((airports.get(dest_icao) or {}).get("tz")) or None
    orig_offset = _as_float(times.get("orig_timezone"))
    dest_offset = _as_float(times.get("dest_timezone"))

    etd_local_dt = _local_time(etd_dt, orig_tz, orig_offset)
    eta_local_dt = _local_time(eta_dt, dest_tz, dest_offset)
    std_local_dt = _local_time(std_dt, orig_tz, orig_offset) if std_dt else None
    date_local = etd_local_dt.strftime("%Y-%m-%d")
    etd_local = etd_local_dt.strftime("%H:%M")
    std_local = std_local_dt.strftime("%H:%M") if std_local_dt else None
    eta_local = eta_local_dt.strftime("%H:%M")

    route = _text(general.get("route")) or _text(general.get("route_ifps")) or None
    flight_level = normalize_fl(general.get("initial_altitude"))
    cost_index = _text(general.get("costindex")).upper() or None
    pax = _as_int(general.get("passengers"))
    if pax is None:
        pax = _as_int(weights.get("pax_count"))
    if pax is not None and not (0 <= pax <= 999):
        pax = None

    generated_epoch = _as_int(params.get("time_generated"))
    generated_at = (
        iso(datetime.fromtimestamp(generated_epoch, UTC)) if generated_epoch else None
    )

    # Carry the remaining SimBrief form parameters so an imported plan is
    # indistinguishable from one generated by SimBrief's own New Flight form.
    extras: dict[str, str] = {}

    def put_extra(key: str, value) -> None:
        text = _text(value)
        if text:
            extras[key] = text

    put_extra("callsign", atc.get("callsign"))
    # Ignore SimBrief's aircraft registration, fin, hex, SELCAL and equipment: Dispatch
    # always uses one of its own fleet airframes and derives those values from it.
    put_extra("climb", general.get("climb_profile"))
    put_extra("descent", general.get("descent_profile"))
    put_extra("origrwy", origin_raw.get("plan_rwy"))
    put_extra("destrwy", dest_raw.get("plan_rwy"))
    rules = _text(atc.get("flight_rules")).lower()
    if rules in ("i", "v", "y", "z"):
        extras["flightrules"] = rules
    ftype = _text(atc.get("flight_type")).lower()
    if ftype in ("s", "n", "g", "m", "x"):
        extras["flighttype"] = ftype
    taxi_out_sec = _as_int(times.get("taxi_out"))
    taxi_in_sec = _as_int(times.get("taxi_in"))
    if taxi_out_sec is not None and taxi_out_sec >= 0:
        extras["taxiout"] = str(int(round(taxi_out_sec / 60)))
    if taxi_in_sec is not None and taxi_in_sec >= 0:
        extras["taxiin"] = str(int(round(taxi_in_sec / 60)))
    sched_block_sec = _as_int(times.get("sched_block"))
    if not sched_block_sec and sched_out and sched_in and sched_in > sched_out:
        sched_block_sec = sched_in - sched_out
    if sched_block_sec:
        sched_min = max(0, int(round(sched_block_sec / 60)))
        extras["stehour"] = str(sched_min // 60)
        extras["stemin"] = f"{sched_min % 60:02d}"
    units = _text(params.get("units")).lower()
    if units in ("kgs", "lbs"):
        extras["pounds"] = "1" if units == "lbs" else "0"
    # Navlog snapshot (fixes, winds, TOD) travels with the flight for the live ETA/TOD
    # forecast; it is a Dispatch-only key inside simbrief_params.
    ofp_plan = extract_ofp_plan(payload)
    if ofp_plan:
        extras[opsmeta.PLAN_KEY] = json.dumps(ofp_plan, separators=(",", ":"), ensure_ascii=True)

    issues: list[str] = []
    warnings: list[str] = []
    if not origin_known:
        issues.append(
            f"Departure airport {orig_icao} is not in Dispatch's airport database."
        )
    if not dest_known:
        issues.append(
            f"Arrival airport {dest_icao} is not in Dispatch's airport database."
        )
    filing_altn = altn_icao
    if altn_icao and altn_icao not in airports:
        filing_altn = None
        warnings.append(
            f"Alternate {altn_icao} is not in Dispatch's airport database — "
            "it will be left blank when filed."
        )
    # SimBrief's aircraft registration is simply ignored when it is not in the Dispatch
    # fleet (the pilot picks a Dispatch airframe); do not show a warning banner for it.

    return {
        "source": "simbrief",
        "flight_number": flight_number,
        "airline_icao": airline_icao or None,
        "airline_iata": airline_iata or None,
        "callsign": _text(atc.get("callsign")) or None,
        "origin": {
            "icao": orig_icao,
            "iata": _text(origin_raw.get("iata_code"))
            or (airports.get(orig_icao) or {}).get("iata"),
            "name": _text(origin_raw.get("name"))
            or (airports.get(orig_icao) or {}).get("name"),
            "city": (airports.get(orig_icao) or {}).get("city"),
            "country": (airports.get(orig_icao) or {}).get("country") or None,
            "tz": (airports.get(orig_icao) or {}).get("tz"),
            "known": origin_known,
        },
        "dest": {
            "icao": dest_icao,
            "iata": _text(dest_raw.get("iata_code"))
            or (airports.get(dest_icao) or {}).get("iata"),
            "name": _text(dest_raw.get("name"))
            or (airports.get(dest_icao) or {}).get("name"),
            "city": (airports.get(dest_icao) or {}).get("city"),
            "country": (airports.get(dest_icao) or {}).get("country") or None,
            "tz": (airports.get(dest_icao) or {}).get("tz"),
            "known": dest_known,
        },
        "alternate": (
            {
                "icao": altn_icao,
                "iata": _text(altn_raw.get("iata_code")) or None,
                "name": _text(altn_raw.get("name")) or None,
            }
            if altn_icao
            else None
        ),
        "aircraft": {
            "reg": reg or None,
            "type_icao": type_icao or None,
            "type_name": type_name or None,
            "in_fleet": bool(fleet_match),
            "fleet_reg": fleet_match["reg"] if fleet_match else None,
        },
        "date": date_local,
        "etd_local": etd_local,
        "std_local": std_local,
        "etd_utc": iso(etd_dt),
        "std_utc": iso(std_dt) if std_dt else None,
        "eta_utc": iso(eta_dt),
        "eta_local": eta_local,
        "block_min": block_min,
        "route": route,
        "flight_level": flight_level,
        "cost_index": cost_index,
        "pax": pax,
        "generated_at": generated_at,
        "ofp_plan": ofp_plan,
        "can_file": bool(origin_known and dest_known),
        "issues": issues,
        "warnings": warnings,
        "simbrief_params": extras,
        "filing": {
            "flight_number": flight_number,
            "origin": orig_icao,
            "dest": dest_icao,
            "date": date_local,
            "etd_local": etd_local,
            "block_min": block_min,
            "alternate": filing_altn,
            "route": route,
            "flight_level": flight_level,
            "cost_index": cost_index,
            "pax": pax,
            "simbrief_params": extras,
        },
    }


async def latest_preview(conn: sqlite3.Connection, pilot: str) -> dict:
    """Fetch the latest SimBrief OFP and return it mapped for Dispatch."""
    fleet = rows(
        conn,
        "SELECT ac.reg, ac.icao24, ac.type_icao, ac.type_name, ac.livery, ac.min_turn, "
        "al.icao AS airline_icao, al.iata AS airline_iata "
        "FROM aircraft ac LEFT JOIN airline al ON al.id = ac.airline_id "
        "WHERE ac.active = 1 ORDER BY ac.reg",
    )
    airports = {
        r["icao"]: r
        for r in rows(conn, "SELECT icao, iata, name, city, tz FROM airport")
    }
    payload = await fetch_latest_ofp(pilot)
    return parse_latest_ofp(payload, fleet=fleet, airports=airports)

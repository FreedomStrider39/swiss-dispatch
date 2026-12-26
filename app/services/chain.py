"""Turnaround coordination for manually filed flights.

Each filed flight carries the pilot's target off-blocks (``filed_etd_utc``). For
every aircraft the app keeps the flights in filed order and makes sure a flight
never pushes before the previous flight's in-block plus the minimum turnaround::

    coordinated_etd(i) = max(filed_etd(i), in_block(i - 1) + min_turn)

``etd_utc`` / ``eta_utc`` are the coordinated times; ``filed_etd_utc`` is never
rewritten, so a flight returns to its filed push as soon as the constraint allows.

In-block comes from the tracker's actuals when present (actual in-block, or
projected from actual landing / take-off / off-blocks); otherwise the previous
flight's coordinated ETA is used.
"""
from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timedelta

from .. import config
from ..db import row, rows
from .times import iso, minutes_between, now_utc, parse_iso

LIVE_PROPAGATION_MARGIN_MIN = 5
# A scheduled return-leg ground gap only counts as an "automatic return turnaround" for a
# real short turnaround. Overnight / next-day gaps must not carry a previous day's delay
# into a completely separate flight.
AUTO_RETURN_MAX_GAP_MIN = 240
PROJECTED_BASES = frozenset({"projected_live", "projected_on", "projected_off", "projected_out"})
# Only an airborne (or already landed/in-block) previous flight gives a reliable enough
# ETA to delay or re-time the next flight. Boarding/taxi (projected_out from off-blocks) and
# purely planned flights never propagate anything to the rest of the airframe's rotation.
PROPAGATION_BASES = frozenset({"projected_live", "projected_on", "projected_off", "actual_in", "actual_on"})

BASIS_LABELS = {
    "actual_in": "actual in-block",
    "projected_live": "projected from live tracking",
    "projected_on": "projected from landing",
    "projected_off": "projected from take-off",
    "projected_out": "projected from off-blocks",
    "planned": "coordinated ETA",
}

# SWISS-style minimum ground times by size category (minutes at home base).
CATEGORY_LABELS = {
    "light": "Light aircraft",
    "medium": "Medium-haul aircraft",
    "heavy": "Heavy / long-haul aircraft",
}
OUTSTATION_BUFFER_MIN = {"light": 10, "medium": 10, "heavy": 15}
_LIMITED_AIRPORT_TYPES = frozenset({"small_airport", "seaplane_base", "heliport", "closed"})


def aircraft_category(aircraft: dict | None) -> str:
    category = str((aircraft or {}).get("category") or "medium").strip().lower()
    return category if category in CATEGORY_LABELS else "medium"


def category_label(category: str) -> str:
    return CATEGORY_LABELS.get(category, CATEGORY_LABELS["medium"])


def home_bases_for(
    conn: sqlite3.Connection, aircraft: dict | None = None
) -> tuple[str, ...]:
    """SWISS home bases: Zurich (main) and Geneva (secondary)."""
    bases: list[str] = []
    if aircraft and aircraft.get("airline_id"):
        airline = row(
            conn, "SELECT home_base FROM airline WHERE id = ?", (aircraft["airline_id"],)
        ) or {}
        if airline.get("home_base"):
            bases.append(str(airline["home_base"]).strip().upper())
    bases.extend([config.HOME_AIRPORT.upper(), config.SECONDARY_HOME_AIRPORT.upper()])
    return tuple(dict.fromkeys(base for base in bases if base))


def home_base_for(conn: sqlite3.Connection, aircraft: dict | None = None) -> str:
    """Primary home base (Zurich); use ``home_bases_for`` for both bases."""
    return home_bases_for(conn, aircraft)[0]


def aircraft_record(conn: sqlite3.Connection, aircraft_id: int) -> dict:
    found = row(conn, "SELECT * FROM aircraft WHERE id = ?", (aircraft_id,))
    if not found:
        raise LookupError(f"Aircraft {aircraft_id} not found")
    return found


def base_min_turn(conn: sqlite3.Connection, aircraft: dict) -> int:
    """Minimum turnaround at the home base for this aircraft (minutes)."""
    if aircraft.get("min_turn"):
        return int(aircraft["min_turn"])
    airline = row(
        conn, "SELECT turn_min FROM airline WHERE id = ?", (aircraft.get("airline_id"),)
    ) or {}
    return int(airline.get("turn_min") or 45)


def _home_base_set(home_base: str | tuple[str, ...] | list[str]) -> set[str]:
    if isinstance(home_base, str):
        bases = {home_base.strip().upper()}
    else:
        bases = {str(base).strip().upper() for base in home_base}
    for configured in getattr(config, "HOME_AIRPORTS", ()):
        if configured:
            bases.add(str(configured).strip().upper())
    return bases


def outstation_extra(
    airport: dict | None, category: str, home_base: str | tuple[str, ...] | list[str]
) -> int:
    """Extra ground time at a non-base airport (0 at LSZH, LSGG or any base)."""
    if not airport:
        return 0
    if str(airport.get("icao") or "").upper() in _home_base_set(home_base):
        return 0
    extra = OUTSTATION_BUFFER_MIN.get(category, OUTSTATION_BUFFER_MIN["medium"])
    airport_type = str(airport.get("airport_type") or "").strip().lower()
    scheduled = bool(airport.get("scheduled_service"))
    if airport_type in _LIMITED_AIRPORT_TYPES or not scheduled:
        extra += 5
    return extra


def turnaround_for(
    conn: sqlite3.Connection, aircraft: dict, airport_id=None
) -> dict:
    """Full turnaround context for an aircraft at a given airport.

    The base minimum depends on the aircraft category; non-base airports add an
    outstation buffer (another +5 min at smaller/unscheduled airports).
    """
    category = aircraft_category(aircraft)
    base = base_min_turn(conn, aircraft)
    home_bases = home_bases_for(conn, aircraft)
    home_base = home_bases[0]
    airport = None
    if airport_id is not None:
        airport = row(conn, "SELECT * FROM airport WHERE id = ?", (airport_id,))
    is_home = bool(airport and str(airport.get("icao") or "").upper() in home_bases)
    extra = outstation_extra(airport, category, home_bases)
    airport_type = str((airport or {}).get("airport_type") or "").strip().lower()
    scheduled = bool((airport or {}).get("scheduled_service"))
    limited = bool(airport) and (
        airport_type in _LIMITED_AIRPORT_TYPES or not scheduled
    )
    return {
        "airport_id": airport["id"] if airport else None,
        "airport_icao": airport["icao"] if airport else None,
        "home_base": home_base,
        "home_bases": list(home_bases),
        "is_home_base": is_home,
        "role": "home_base" if is_home else ("outstation" if airport else "unknown"),
        "base_turn_min": base,
        "outstation_extra_min": extra,
        "min_turn": base + extra,
        "category": category,
        "category_label": CATEGORY_LABELS[category],
        "limited_handling": limited,
    }


def min_turn_for(
    conn: sqlite3.Connection, aircraft: dict, airport_id=None
) -> int:
    """Total minimum turnaround (base only when no airport is supplied)."""
    if airport_id is None:
        return base_min_turn(conn, aircraft)
    return int(turnaround_for(conn, aircraft, airport_id)["min_turn"])


def chain_flights(conn: sqlite3.Connection, aircraft_id: int) -> list[dict]:
    """All active (non-cancelled) flights of one aircraft in filed order (chain order)."""
    from . import opsmeta

    items = rows(
        conn,
        "SELECT * FROM flight WHERE aircraft_id = ? ORDER BY filed_etd_utc, id",
        (aircraft_id,),
    )
    return [f for f in items if not opsmeta.is_cancelled(f.get("simbrief_params_json"))]


def _airport_minutes(
    conn: sqlite3.Connection, airport_id, column: str, default: int
) -> int:
    found = row(
        conn, f"SELECT {column} AS value FROM airport WHERE id = ?", (airport_id,)
    ) or {}
    try:
        value = int(found.get("value"))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _label(flight: dict) -> str:
    return flight.get("flight_number") or flight.get("callsign") or f"#{flight['id']}"


def turn_override_min(flight: dict | None) -> int | None:
    """Per-flight minimum turnaround override (minutes) set after this flight, if any."""
    from . import opsmeta

    if not flight:
        return None
    return opsmeta.turn_override_from_params(opsmeta.parse_params(flight.get("simbrief_params_json")))


def _haversine_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius_nm = 3440.065
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius_nm * math.asin(min(1.0, math.sqrt(a)))


def _num(value) -> float:
    try:
        if value is None or value == "":
            return float("nan")
        return float(value)
    except (TypeError, ValueError):
        return float("nan")


def live_in_block_projection(
    conn: sqlite3.Connection, flight: dict, now: datetime | None = None
) -> tuple[datetime, str] | None:
    """Project in-block from live tracking.

    When the flight has a SimBrief OFP navlog, follow the real-world EFB/FMS
    method: locate the aircraft along the planned route and use the remaining
    planned leg times (including the slow climb legs), adjusted for the live
    wind anomaly and performance ratio (see ``app.services.eta``). That keeps
    the ETA stable while the aircraft is still climbing and accelerating.

    Without an OFP navlog, fall back to great-circle distance from the current
    aircraft position to the destination airport divided by the current ground
    speed, plus taxi-in. Rounded to the nearest minute so downstream chain
    updates stay stable.
    """
    if not flight:
        return None
    if flight.get("actual_in_utc") or flight.get("actual_on_utc"):
        return None
    track_status = str(flight.get("track_status") or "").strip().lower()
    if track_status in ("scheduled", "boarding", "taxi", "landed", "in_block", "cancelled", "diverted"):
        return None
    if track_status != "airborne" and not flight.get("actual_off_utc"):
        return None
    try:
        pos = json.loads(flight.get("position_json") or "{}")
    except (TypeError, ValueError):
        pos = {}
    if not isinstance(pos, dict):
        return None
    on_ground = pos.get("on_ground")
    if on_ground in (True, 1, "1", "true", "True"):
        return None
    lat, lon = _num(pos.get("lat")), _num(pos.get("lon"))
    gs = _num(pos.get("gs_kt"))
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    now = now or now_utc()
    # The position was observed at track_updated_at. Anchor the projection to that instant
    # so a stale feed counts down to a fixed arrival instead of sliding it later on every poll.
    ref = now
    if flight.get("track_updated_at"):
        try:
            ref = min(now, parse_iso(flight["track_updated_at"]))
        except (TypeError, ValueError):
            ref = now
    # Real-world EFB/FMS method: follow the SimBrief OFP navlog trajectory
    # (climb/cruise/descent leg times + live wind & performance) whenever the
    # flight has one. It naturally handles the slow initial climb without
    # extrapolating the low climb ground speed over the whole route.
    from . import eta as eta_service
    from . import opsmeta

    plan = opsmeta.plan_from_params(flight.get("simbrief_params_json"))
    if plan:
        projected = eta_service.project_in_block(plan, flight, pos, ref)
        if projected is not None:
            return projected, "projected_live"
    if not (math.isfinite(gs) and gs >= 40):
        return None
    # No OFP navlog (manual flight plan): fall back to distance / current GS.
    # During the initial climb that raw formula inflates the ETA by hours, so
    # leave it to the stable take-off + planned air-time fallback until the
    # aircraft is established (below 15,000 ft or climbing > 600 fpm inside
    # the first 20 minutes, or still slow early).
    off_raw = flight.get("actual_off_utc")
    if off_raw:
        try:
            elapsed_min = (ref - parse_iso(off_raw)).total_seconds() / 60.0
            alt_ft = _num(pos.get("alt_ft"))
            vs_fpm = _num(pos.get("vs_fpm"))
            still_climbing = elapsed_min < 20.0 and (
                (math.isfinite(alt_ft) and alt_ft < 15000.0)
                or (math.isfinite(vs_fpm) and vs_fpm > 600.0)
            )
            if still_climbing or (elapsed_min < 12.0 and gs < 250.0):
                return None
        except (TypeError, ValueError):
            pass
    dest = row(conn, "SELECT lat, lon FROM airport WHERE id = ?", (flight.get("dest_id"),)) or {}
    dlat, dlon = _num(dest.get("lat")), _num(dest.get("lon"))
    if not (math.isfinite(dlat) and math.isfinite(dlon)):
        return None
    dist_nm = _haversine_nm(lat, lon, dlat, dlon)
    if not math.isfinite(dist_nm):
        return None
    landing = ref + timedelta(hours=dist_nm / gs)
    taxi_in = _airport_minutes(conn, flight.get("dest_id"), "max_taxi_in", 10)
    projected = landing + timedelta(minutes=taxi_in)
    secs = projected.second + projected.microsecond / 1_000_000
    projected = projected.replace(second=0, microsecond=0)
    if secs >= 30:
        projected += timedelta(minutes=1)
    return projected, "projected_live"


def in_block(
    conn: sqlite3.Connection, flight: dict, now: datetime | None = None
) -> tuple[datetime, str]:
    """Best in-block estimate for a filed flight.

    Priority: actual in-block, projected from actual landing (plus taxi-in),
    live tracked position + ground speed (plus taxi-in), projected from actual
    take-off (plus remaining planned air time), projected from actual off-blocks
    (plus block time), else coordinated ETA.
    """
    if flight.get("actual_in_utc"):
        return parse_iso(flight["actual_in_utc"]), "actual_in"
    if flight.get("actual_on_utc"):
        taxi_in = _airport_minutes(conn, flight.get("dest_id"), "max_taxi_in", 8)
        return (
            parse_iso(flight["actual_on_utc"]) + timedelta(minutes=taxi_in),
            "projected_on",
        )
    live = live_in_block_projection(conn, flight, now)
    if live is not None:
        return live
    block = max(1, int(flight.get("block_min") or 0))
    if flight.get("actual_off_utc"):
        taxi_out = _airport_minutes(conn, flight.get("origin_id"), "max_taxi_out", 12)
        remaining = max(0, block - taxi_out)
        return (
            parse_iso(flight["actual_off_utc"]) + timedelta(minutes=remaining),
            "projected_off",
        )
    if flight.get("actual_out_utc"):
        return (
            parse_iso(flight["actual_out_utc"]) + timedelta(minutes=block),
            "projected_out",
        )
    return parse_iso(flight["eta_utc"]), "planned"


def is_return_leg(
    conn: sqlite3.Connection | None,
    previous: dict | None,
    next_flight: dict | None,
) -> bool:
    """True when ``next_flight`` returns the same aircraft from ``previous``'s arrival airport.

    A return leg is either the exact reverse of the previous flight, or any flight
    departing the previous arrival airport and going back to Zurich (LSZH) — the main
    SWISS home base — even when the outbound started somewhere else (e.g. GVA-STR-ZRH).
    """
    if not previous or not next_flight:
        return False
    try:
        if int(previous.get("dest_id") or 0) != int(next_flight.get("origin_id") or 0):
            return False
        if int(previous.get("origin_id") or 0) == int(next_flight.get("dest_id") or 0):
            return True
    except (TypeError, ValueError):
        return False
    if conn is None:
        return False
    dest = row(
        conn, "SELECT icao FROM airport WHERE id = ?", (next_flight.get("dest_id"),)
    ) or {}
    return str(dest.get("icao") or "").strip().upper() == config.HOME_AIRPORT.upper()


def previous_flight(conn: sqlite3.Connection, flight: dict) -> dict | None:
    """The previous active flight on the same aircraft in filed order."""
    flights = chain_flights(conn, flight["aircraft_id"])
    index = next((i for i, item in enumerate(flights) if item["id"] == flight["id"]), None)
    if index is None or index == 0:
        return None
    return flights[index - 1]


def return_turn_gap_min(
    previous: dict | None,
    next_flight: dict | None,
    conn: sqlite3.Connection | None = None,
) -> int | None:
    """Scheduled ground gap when ``next_flight`` is the return leg of ``previous`` on the same aircraft."""
    if not is_return_leg(conn, previous, next_flight):
        return None
    prev_eta = previous.get("eta_utc")
    next_filed = next_flight.get("filed_etd_utc")
    if not prev_eta or not next_filed:
        return None
    gap = minutes_between(parse_iso(prev_eta), parse_iso(next_filed))
    return gap if gap > 0 else None


def coordinate_chain(
    conn: sqlite3.Connection, aircraft: dict, now: datetime
) -> list[dict]:
    """Recalculate coordinated ETD/ETA of one aircraft's flights in sequence.

    Returns the flights whose coordinated times or note changed.
    """
    flights = chain_flights(conn, aircraft["id"])
    if not flights:
        return []
    from . import opsmeta

    changes: list[dict] = []
    previous = None
    for flight in flights:
        filed = parse_iso(flight["filed_etd_utc"])
        etd = filed
        note = None
        early_override = opsmeta.is_early_turn_override(flight.get("simbrief_params_json"))
        if previous is not None and not early_override:
            ready, _basis = in_block(conn, previous, now)
            # Do not coordinate the next leg from the previous flight's scheduled ETA or
            # from boarding/taxi off-blocks: wait until the previous flight is actually
            # airborne (or landed/in-block) with a reliable ETA so the turnaround and ETD
            # are based on real operations.
            if _basis in PROPAGATION_BASES:
                # The turnaround happens at the departure airport of this flight
                # (normally the destination of the previous flight).
                turn = turnaround_for(conn, aircraft, flight["origin_id"])
                min_turn = int(turn["min_turn"])
                override = turn_override_min(previous)
                auto_return_gap = None if override else return_turn_gap_min(previous, flight, conn)
                auto_return_turn = bool(auto_return_gap and min_turn <= auto_return_gap <= AUTO_RETURN_MAX_GAP_MIN)
                if override:
                    min_turn = override
                elif auto_return_turn:
                    min_turn = auto_return_gap
                # Keep a 5-minute propagation margin on top of the estimated turnaround +
                # return-flight estimate for every projected in-block (airborne, landed or
                # off-blocks); it drops away only once the previous flight has actual in-block.
                margin = LIVE_PROPAGATION_MARGIN_MIN if _basis in PROJECTED_BASES else 0
                earliest = ready + timedelta(minutes=min_turn + margin)
                if etd < earliest:
                    shift = max(0, minutes_between(filed, earliest))
                    if override:
                        where = f" after {_label(previous)} (custom ground time)"
                    elif auto_return_turn:
                        where = f" after {_label(previous)} (automatic return turnaround)"
                    elif turn["outstation_extra_min"]:
                        where = (
                            f" at {turn['airport_icao']} outstation: "
                            f"{turn['base_turn_min']}' {turn['category']} + "
                            f"{turn['outstation_extra_min']}' outstation"
                        )
                    else:
                        where = (
                            f" at {turn['airport_icao']} home base "
                            f"({turn['base_turn_min']}' {turn['category']})"
                        )
                    margin_txt = f" + {margin}' margin" if margin else ""
                    note = (
                        f"Turn after {_label(previous)}: earliest push {iso(earliest)} "
                        f"(in-block {iso(ready)} + {min_turn}' min turn{margin_txt}{where}), "
                        f"coordinated +{shift}' from filed {iso(filed)}"
                    )
                    etd = earliest
        eta = etd + timedelta(minutes=int(flight["block_min"]))
        new_etd, new_eta = iso(etd), iso(eta)
        old_note = flight.get("recalc_note") or None
        was_coordinated = old_note is not None or flight["etd_utc"] != flight["filed_etd_utc"]
        if (
            flight["etd_utc"] != new_etd
            or flight["eta_utc"] != new_eta
            or old_note != note
        ):
            conn.execute(
                "UPDATE flight SET etd_utc = ?, eta_utc = ?, recalc_note = ? WHERE id = ?",
                (new_etd, new_eta, note, flight["id"]),
            )
            if note:
                detail = note
            elif was_coordinated:
                detail = "Back on filed push time; turnaround now has enough slack"
            else:
                detail = "Coordinated times refreshed"
            if note or was_coordinated:
                conn.execute(
                    "INSERT INTO flight_event (flight_id, at_utc, kind, detail) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        flight["id"],
                        iso(now),
                        "chain_recalc" if note else "restored",
                        detail,
                    ),
                )
            changes.append(
                {
                    "flight_id": flight["id"],
                    "flight_number": flight["flight_number"],
                    "filed_etd_utc": flight["filed_etd_utc"],
                    "old_etd_utc": flight["etd_utc"],
                    "new_etd_utc": new_etd,
                    "old_eta_utc": flight["eta_utc"],
                    "new_eta_utc": new_eta,
                    "shift_min": max(0, minutes_between(filed, etd)),
                    "note": note,
                }
            )
            flight["etd_utc"], flight["eta_utc"], flight["recalc_note"] = (
                new_etd,
                new_eta,
                note,
            )
        previous = flight
    return changes


def turn_for(
    conn: sqlite3.Connection, flight: dict, aircraft: dict, now: datetime | None = None
) -> dict | None:
    """Turnaround context for one flight against the previous flight of its aircraft."""
    from . import opsmeta

    flights = chain_flights(conn, flight["aircraft_id"])
    index = next((i for i, item in enumerate(flights) if item["id"] == flight["id"]), None)
    if index is None or index == 0:
        return None
    previous = flights[index - 1]
    turn = turnaround_for(conn, aircraft, flight["origin_id"])
    override = turn_override_min(previous)
    early_override = opsmeta.is_early_turn_override(flight.get("simbrief_params_json"))
    ready, basis = in_block(conn, previous, now)
    # Do not plan any turnaround for the next flight while the previous flight is still
    # only scheduled, boarding or taxiing: wait until it is actually airborne (or landed /
    # in-block) with a reliable ETA to base the turnaround and ETD on.
    if basis not in PROPAGATION_BASES:
        return None
    auto_return_gap = None if (override or early_override) else return_turn_gap_min(previous, flight, conn)
    auto_return_turn = bool(auto_return_gap and int(turn["min_turn"]) <= auto_return_gap <= AUTO_RETURN_MAX_GAP_MIN)
    etd = parse_iso(flight["etd_utc"])
    filed = parse_iso(flight["filed_etd_utc"])
    early_gap = None
    if early_override:
        early_gap = max(0, minutes_between(ready, filed))
        min_turn = early_gap
    elif override:
        min_turn = override
    elif auto_return_turn:
        min_turn = auto_return_gap
    else:
        min_turn = int(turn["min_turn"])
    margin = 0 if early_override else (LIVE_PROPAGATION_MARGIN_MIN if basis in PROJECTED_BASES else 0)
    earliest = ready + timedelta(minutes=min_turn + margin)
    return {
        "from_flight_id": previous["id"],
        "from_flight": _label(previous),
        "basis": basis,
        "basis_label": BASIS_LABELS.get(basis, basis),
        "in_utc": iso(ready),
        "earliest_push_utc": iso(earliest),
        "min_turn": min_turn,
        "propagation_margin_min": margin,
        "base_turn_min": turn["base_turn_min"],
        "outstation_extra_min": turn["outstation_extra_min"],
        "custom_min_turn": override,
        "auto_return_turn": auto_return_turn,
        "auto_return_turn_min": auto_return_gap if auto_return_turn else None,
        "early_turnaround": early_override,
        "early_turnaround_min": early_gap,
        "turn_airport": turn["airport_icao"],
        "home_base": turn["home_base"],
        "home_bases": turn.get("home_bases") or [turn["home_base"]],
        "is_home_base": turn["is_home_base"],
        "airport_role": turn["role"],
        "category": turn["category"],
        "category_label": turn["category_label"],
        "limited_handling": turn["limited_handling"],
        "slack_min": minutes_between(earliest, etd),
        "filed_slack_min": minutes_between(earliest, filed),
        "coordinated": etd != filed,
        "shift_min": max(0, minutes_between(filed, etd)),
    }

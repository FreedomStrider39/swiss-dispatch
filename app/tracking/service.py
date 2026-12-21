from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta

from ..db import rows
from ..services import chain
from ..services import settings as runtime_settings
from ..services.times import iso, now_utc, parse_iso
from .base import TrackState, TrackerError, get_tracker

TIME_FIELDS = (
    ("out_utc", "actual_out_utc"),
    ("off_utc", "actual_off_utc"),
    ("on_utc", "actual_on_utc"),
    ("in_utc", "actual_in_utc"),
)
# Position / live-indication snapshot stored as JSON in flight.position_json.
POSITION_FIELDS = (
    ("lat", "lat"),
    ("lon", "lon"),
    ("alt_ft", "alt_ft"),
    ("ground_speed_kt", "gs_kt"),
    ("heading_deg", "hdg"),
    ("vertical_speed_fpm", "vs_fpm"),
    ("wind_dir_deg", "wind_dir"),
    ("wind_speed_kt", "wind_kt"),
    ("temperature_c", "oat_c"),
    ("transponder", "xpdr"),
    ("est_on_utc", "est_on_utc"),
    ("est_in_utc", "est_in_utc"),
    ("on_ground", "on_ground"),
    ("delay_min", "delay_min"),
)


# Actuals far away from a planned flight's window never belong to it. This
# stops a Volanta logbook flight from yesterday (same flight number) from
# being applied to a freshly planned flight tomorrow.
MATCH_TOLERANCE = timedelta(hours=18)


def _state_window(state: TrackState) -> tuple[datetime, datetime] | None:
    values = []
    for attr in ("out_utc", "off_utc", "on_utc", "in_utc"):
        raw = getattr(state, attr)
        if not raw:
            continue
        try:
            values.append(parse_iso(raw))
        except ValueError:
            continue
    if not values:
        return None
    return min(values), max(values)


def _planned_window(candidate: dict) -> tuple[datetime, datetime]:
    etd = parse_iso(candidate["etd_utc"])
    filed = parse_iso(candidate.get("filed_etd_utc") or candidate["etd_utc"])
    eta = parse_iso(candidate["eta_utc"])
    start = min(etd, filed)
    return start, max(eta, start)


def _window_gap(candidate: dict, window: tuple[datetime, datetime]) -> timedelta:
    start, end = _planned_window(candidate)
    w0, w1 = window
    if w1 < start:
        return start - w1
    if w0 > end:
        return w0 - end
    return timedelta(0)


def _pick_candidate(
    hits: list[dict], state_window: tuple[datetime, datetime] | None, now: datetime
) -> dict:
    reference = state_window if state_window is not None else (now, now)
    return min(
        hits,
        key=lambda c: (_window_gap(c, reference), c["filed_etd_utc"], c["id"]),
    )


def _match_flight(
    conn: sqlite3.Connection, aircraft: dict, state: TrackState, now: datetime
) -> dict | None:
    from ..services import opsmeta

    candidates = [
        f
        for f in rows(
            conn,
            "SELECT * FROM flight WHERE aircraft_id = ? ORDER BY filed_etd_utc, id",
            (aircraft["id"],),
        )
        if not opsmeta.is_cancelled(f.get("simbrief_params_json"))
    ]
    if not candidates:
        return None
    state_window = _state_window(state)

    def compatible(candidate: dict) -> bool:
        if state_window is None:
            return True
        return _window_gap(candidate, state_window) <= MATCH_TOLERANCE

    if state.callsign:
        wanted = state.callsign.strip().upper()
        hits = [
            c
            for c in candidates
            if (c.get("callsign") or "").strip().upper() == wanted and compatible(c)
        ]
        if hits:
            return _pick_candidate(hits, state_window, now)

    if state.flight_number:
        digits = "".join(ch for ch in state.flight_number if ch.isdigit())
        if digits:
            hits = [
                c
                for c in candidates
                if digits in "".join(ch for ch in (c.get("flight_number") or "") if ch.isdigit())
                and compatible(c)
            ]
            if hits:
                return _pick_candidate(hits, state_window, now)

    # No identity in the feed: only match if exactly one flight is in its active window.
    active = []
    for candidate in candidates:
        start, end = _planned_window(candidate)
        if start - timedelta(minutes=60) <= now <= end + timedelta(minutes=120):
            active.append(candidate)
    return active[0] if len(active) == 1 else None


def apply_state(
    conn: sqlite3.Connection,
    aircraft: dict,
    state: TrackState,
    now: datetime,
) -> dict | None:
    flight = _match_flight(conn, aircraft, state, now)
    if flight is None:
        return None

    updates: dict = {}
    # Before off-blocks the tracker reports no actual times. Clear any actuals
    # left from an earlier observation (e.g. the sim clock moved backwards, or
    # the flight was amended to a later ETD).
    predeparture = state.status in ("scheduled", "boarding")
    for attr, column in TIME_FIELDS:
        value = getattr(state, attr)
        if value:
            if flight.get(column) != value:
                updates[column] = value
        elif predeparture and flight.get(column):
            updates[column] = None

    if state.status and flight.get("track_status") != state.status:
        updates["track_status"] = state.status

    position = {}
    for attr, key in POSITION_FIELDS:
        value = getattr(state, attr)
        if value is not None:
            position[key] = int(value) if key == "on_ground" else value
    position_json = json.dumps(position, sort_keys=True) if position else None
    if position_json and position_json != flight.get("position_json"):
        updates["position_json"] = position_json
    elif predeparture and not position_json and flight.get("position_json"):
        updates["position_json"] = None

    if not updates and flight.get("track_source") == state.source:
        return None

    updates["track_source"] = state.source
    updates["track_updated_at"] = iso(now)

    assignments = ", ".join(f"{column} = ?" for column in updates)
    conn.execute(
        f"UPDATE flight SET {assignments} WHERE id = ?",
        (*updates.values(), flight["id"]),
    )

    conn.execute(
        """INSERT INTO track_snapshot
           (aircraft_id, flight_id, source, observed_at, status,
            out_utc, off_utc, on_utc, in_utc, lat, lon, alt_ft, on_ground, delay_min, raw_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            aircraft["id"],
            flight["id"],
            state.source,
            iso(now),
            state.status,
            state.out_utc,
            state.off_utc,
            state.on_utc,
            state.in_utc,
            state.lat,
            state.lon,
            state.alt_ft,
            None if state.on_ground is None else int(state.on_ground),
            state.delay_min,
            json.dumps(state.raw) if state.raw else None,
        ),
    )

    event = {
        "flight_id": flight["id"],
        "flight_number": flight["flight_number"],
        "callsign": flight["callsign"],
        "status": state.status,
        "changed": sorted(updates.keys()),
    }
    # Any actual time can move this flight's in-block or the next flight's turnaround.
    if any(column in updates for _, column in TIME_FIELDS):
        shifts = chain.coordinate_chain(conn, aircraft, now)
        if shifts:
            event["recalc"] = shifts
    return event


# GSX phases that mean the aircraft is parked at the stand (not pushing, taxiing or flying).
GSX_AT_STAND_PHASES = frozenset({
    "on stand", "deboarding", "boarding", "refueling", "catering", "cleaning", "lavatory",
    "water", "de-icing", "services completed", "gsx ready", "gpu", "jetway", "stairs",
})


def gsx_at_stand(gsx: dict | None) -> bool:
    """True when a live GSX answer says the aircraft is parked on stand."""
    if not gsx or not gsx.get("available"):
        return False
    return str(gsx.get("phase") or "").strip().lower() in GSX_AT_STAND_PHASES


def apply_gsx_in_block(
    conn: sqlite3.Connection,
    aircraft: dict,
    gsx: dict | None,
    now: datetime,
) -> dict | None:
    """Complete a landed flight once GSX reports the aircraft parked at the stand.

    GSX is "On stand" at the origin gate too, so only a flight that has already landed
    (actual landing time recorded, or tracker status "landed") qualifies. The in-block time
    becomes the first GSX observation at the stand; a later tracker AIBT overwrites it as
    usual. Without this the flight would stay LIVE until ETA + 90 min even though the
    aircraft is parked and being serviced.
    """
    if not gsx_at_stand(gsx):
        return None
    landed = rows(
        conn,
        """SELECT * FROM flight
           WHERE aircraft_id = ? AND actual_in_utc IS NULL
             AND LOWER(COALESCE(track_status, '')) NOT IN ('cancelled', 'diverted')
             AND (actual_on_utc IS NOT NULL OR LOWER(COALESCE(track_status, '')) = 'landed')
           ORDER BY etd_utc DESC, id DESC""",
        (aircraft["id"],),
    )
    if not landed:
        return None
    flight = landed[0]
    at = iso(now)
    conn.execute(
        "UPDATE flight SET actual_in_utc = ?, track_updated_at = ? WHERE id = ?",
        (at, at, flight["id"]),
    )
    # An in-block moves this aircraft's next turnaround, exactly like a tracker AIBT.
    shifts = chain.coordinate_chain(conn, aircraft, now)
    conn.commit()
    event = {
        "flight_id": flight["id"],
        "flight_number": flight["flight_number"],
        "callsign": flight["callsign"],
        "status": "in_block",
        "changed": ["actual_in_utc"],
        "source": "gsx",
    }
    if shifts:
        event["recalc"] = shifts
    return event


async def poll_tracker(
    conn: sqlite3.Connection, aircraft: dict, now: datetime | None = None
) -> dict:
    now = now or now_utc()
    tracker = get_tracker(runtime_settings.tracker_name(conn))
    states = await tracker.get_states(conn, aircraft, now)
    events = []
    for state in states:
        event = apply_state(conn, aircraft, state, now)
        if event:
            events.append(event)
    if events:
        conn.commit()
    return {"tracker": tracker.name, "states": len(states), "events": events}

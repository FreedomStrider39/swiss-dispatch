from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from datetime import datetime, timedelta

from ..db import row, rows
from ..services import chain
from ..services import settings as runtime_settings
from ..services.times import iso, now_utc, parse_iso
from . import gsx as gsx_service
from .base import TrackState, TrackerError, callsign_matches, get_tracker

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


def _actual_times_impossible(flight: dict) -> bool:
    """True when stored arrivals happen at/before off-blocks (a stale/bogus tracker state)."""
    raw_out = flight.get("actual_out_utc")
    if not raw_out:
        return False
    try:
        out = parse_iso(str(raw_out))
    except (TypeError, ValueError):
        return False
    for key in ("actual_on_utc", "actual_in_utc"):
        raw = flight.get(key)
        if not raw:
            continue
        try:
            arrival = parse_iso(str(raw))
        except (TypeError, ValueError):
            continue
        if arrival <= out:
            return True
    return False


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

    # The tracker on this desktop belongs to this pilot's sim: only ever match own /
    # unowned flights, never another pilot's shared flight that happens to use the same
    # airframe. Friends' flights arrive through cloud sync, not our local tracker.
    try:
        owner_row = rows(conn, "SELECT value FROM settings WHERE key = 'cloud_user_id'")
        local_uid = str(owner_row[0]["value"] or "") if owner_row else ""
    except Exception:  # noqa: BLE001
        local_uid = ""
    if local_uid:
        owner_sql = "AND (owner_id IS NULL OR owner_id = '' OR owner_id = ?)"
        owner_params: tuple = (aircraft["id"], local_uid)
    else:
        owner_sql = ""
        owner_params = (aircraft["id"],)
    candidates = [
        f
        for f in rows(
            conn,
            f"SELECT * FROM flight WHERE aircraft_id = ? {owner_sql} ORDER BY filed_etd_utc, id",
            owner_params,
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

    # Rotation guard: the tracker can only drive the aircraft's CURRENT leg. While an earlier
    # flight of the same aircraft is still open (not completed / cancelled), a later flight
    # cannot match the live feed — the aircraft is not at that flight's departure airport yet
    # (e.g. the BEG->ZRH return cannot go live while the ZRH->BEG outbound is still open).
    # One chain scan for the whole aircraft (same helper the flight status uses).
    from ..services import flights as flights_service

    blocked_ids = flights_service.blocked_rotation_ids(conn, aircraft.get("id"), now)
    blocked = [c for c in candidates if c.get("id") in blocked_ids]
    if blocked_ids:
        candidates = [c for c in candidates if c.get("id") not in blocked_ids]
        if not candidates:
            return None

    state_reg = str(state.reg or "").strip().upper()
    ac_reg = str(aircraft.get("reg") or "").strip().upper()
    reg_mismatch = bool(state_reg and ac_reg and state_reg != ac_reg)

    def blocked_identity_hit() -> bool:
        """The feed's callsign / flight number names a blocked later rotation of this aircraft."""
        if not blocked_ids:
            return False
        wanted_callsign = str(state.callsign or "").strip().upper()
        if wanted_callsign:
            for c in blocked:
                if callsign_matches(c.get("callsign"), wanted_callsign):
                    return True
        wanted_digits = "".join(ch for ch in str(state.flight_number or "") if ch.isdigit())
        if wanted_digits:
            for c in blocked:
                c_digits = "".join(ch for ch in (c.get("flight_number") or "") if ch.isdigit())
                if not c_digits:
                    continue
                if (wanted_digits == c_digits) if reg_mismatch else (wanted_digits in c_digits):
                    return True
        return False

    if state.callsign:
        wanted = state.callsign.strip().upper()
        hits = [
            c
            for c in candidates
            if callsign_matches(c.get("callsign"), wanted) and compatible(c)
        ]
        if hits:
            return _pick_candidate(hits, state_window, now)

    if state.flight_number:
        digits = "".join(ch for ch in state.flight_number if ch.isdigit())
        if digits:
            hits = [
                c
                for c in candidates
                if (digits == "".join(ch for ch in (c.get("flight_number") or "") if ch.isdigit())
                    if reg_mismatch else
                    digits in "".join(ch for ch in (c.get("flight_number") or "") if ch.isdigit()))
                and compatible(c)
            ]
            if hits:
                return _pick_candidate(hits, state_window, now)

    # A state from a different registration (the pilot's own sim livery/airframe) must
    # never fall through to the blind active-window fallback: it needs an explicit match.
    if reg_mismatch:
        return None
    # The feed's identity names a blocked later rotation of this aircraft: never hand that
    # state to the current leg through the window fallback.
    if blocked_identity_hit():
        return None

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
    # Once a flight has actually departed, a tracker reconnect / stale predeparture
    # report ("scheduled"/"boarding") must never erase its departure or downgrade it
    # back to scheduled. Resetting a flight is only done by an explicit amendment.
    # Exception: if the stored arrivals are physically impossible (at/before the
    # recorded off-blocks, e.g. stale aibt/aldt from a previous leg), let the
    # predeparture report below clear them instead of sticking LIVE in_block.
    if (
        state.status in ("scheduled", "boarding")
        and (flight.get("actual_out_utc") or flight.get("actual_off_utc"))
        and not _actual_times_impossible(flight)
    ):
        return None

    # The sim only ever has ONE flight of a registration loaded. Any other flight of the same
    # aircraft still marked "scheduled"/"boarding" by the tracker is a stale predeparture
    # report (e.g. the pilot switched to another flight of the rotation without departing the
    # previous one): clear it so it does not stay LIVE from the gate until its ETA.
    # Only write when there actually is something to clear: an UPDATE would open a write
    # transaction even when it matches no row, and callers commit only when there is an event.
    if flight.get("aircraft_id"):
        clear_sql = (
            "WHERE aircraft_id = ? AND id <> ? "
            "AND LOWER(COALESCE(track_status, '')) IN ('scheduled', 'boarding') "
            "AND actual_out_utc IS NULL AND actual_off_utc IS NULL"
        )
        stale = conn.execute(
            f"SELECT id FROM flight {clear_sql}", (flight["aircraft_id"], flight["id"])
        ).fetchall()
        if stale:
            conn.execute(
                f"UPDATE flight SET track_status = NULL {clear_sql}",
                (flight["aircraft_id"], flight["id"]),
            )

    # Some feeds (notably ElevateX) report verticalSpeed = 0 even in a real climb or
    # descent. Derive it from the altitude change since the previous sample so the
    # phase/timeline logic sees CLIMBING / DESCENT accurately.
    if state.alt_ft is not None and (
        state.vertical_speed_fpm is None or abs(float(state.vertical_speed_fpm)) < 1
    ):
        try:
            prev_pos = json.loads(flight.get("position_json") or "{}")
            prev_alt = prev_pos.get("alt_ft") if isinstance(prev_pos, dict) else None
            prev_at = flight.get("track_updated_at")
            if prev_alt is not None and prev_at:
                dt_s = (now - parse_iso(prev_at)).total_seconds()
                if 0.5 <= dt_s <= 120:
                    delta_alt = float(state.alt_ft) - float(prev_alt)
                    if abs(delta_alt) >= 5:
                        state.vertical_speed_fpm = int(round((delta_alt / dt_s) * 60))
        except Exception:  # noqa: BLE001 - derived VS is best effort
            pass

    updates: dict = {}
    # Before off-blocks the tracker reports no actual times. Clear any actuals
    # left from an earlier observation (e.g. the sim clock moved backwards, or
    # the flight was amended to a later ETD).
    predeparture = state.status in ("scheduled", "boarding")
    for attr, column in TIME_FIELDS:
        value = getattr(state, attr)
        if value:
            existing = flight.get(column)
            chosen = value
            if column in ("actual_out_utc", "actual_off_utc"):
                # Off-blocks/take-off are "first observed wins": a tracker reconnect
                # mid-flight must never overwrite the real departure with "now". Heal a
                # previously corrupted later value from the earliest track snapshot too.
                snap_col = "out_utc" if column == "actual_out_utc" else "off_utc"
                snap_value = None
                try:
                    # Ignore corrupt snapshots where the arrival is at/before the departure
                    # (those out/off times came from stale previous-leg arrival timestamps).
                    bad_snap = (
                        f"AND NOT ((on_utc IS NOT NULL AND on_utc <= {snap_col}) "
                        f"OR (in_utc IS NOT NULL AND in_utc <= {snap_col}))"
                    )
                    snap = conn.execute(
                        f"SELECT MIN({snap_col}) AS v FROM track_snapshot "
                        f"WHERE flight_id = ? AND {snap_col} IS NOT NULL {bad_snap}",
                        (flight["id"],),
                    ).fetchone()
                    if snap and snap["v"]:
                        snap_value = snap["v"]
                except Exception:  # noqa: BLE001 - healing is best effort
                    pass
                if column == "actual_out_utc":
                    # For off-blocks the earliest VALID snapshot is authoritative: a stored
                    # off-blocks older than that is the stale-arrival fallback from the old bug.
                    if snap_value:
                        candidates = [snap_value]
                    elif _actual_times_impossible(flight):
                        candidates = []
                    else:
                        candidates = [existing]
                else:
                    candidates = [existing] + ([snap_value] if snap_value else [])
                try:
                    for cand in candidates:
                        if cand and parse_iso(str(cand)) < parse_iso(str(chosen)):
                            chosen = cand
                except Exception:  # noqa: BLE001
                    pass
            if existing != chosen:
                updates[column] = chosen
        elif predeparture and flight.get(column):
            updates[column] = None

    # Taxi/airborne observation with no arrival times: stored landing/in-block times at or
    # before the actual departure are stale leftovers from a previous leg — clear them so
    # the flight is not stuck showing landed/deboarding while it is pushing back.
    if state.status in ("taxi", "airborne") and not (state.on_utc or state.in_utc):
        dep_candidates = (
            [state.out_utc, state.off_utc] if (state.out_utc or state.off_utc)
            else [flight.get("actual_out_utc"), flight.get("actual_off_utc")]
        )
        earliest_dep = None
        for raw in dep_candidates:
            if not raw:
                continue
            try:
                parsed = parse_iso(str(raw))
            except (TypeError, ValueError):
                continue
            if earliest_dep is None or parsed < earliest_dep:
                earliest_dep = parsed
        if earliest_dep is not None:
            for attr, column in (("on_utc", "actual_on_utc"), ("in_utc", "actual_in_utc")):
                if getattr(state, attr):
                    continue
                raw = flight.get(column)
                if not raw:
                    continue
                try:
                    if parse_iso(str(raw)) <= earliest_dep:
                        updates[column] = None
                except (TypeError, ValueError):
                    pass

    # First movement (pushback / taxi) without an explicit AOBT still marks the actual
    # off-blocks time so the UI can strike out the estimate and show the actual time.
    if (
        not state.out_utc
        and state.status in ("taxi", "airborne", "landed", "in_block")
        and not flight.get("actual_out_utc")
    ):
        updates["actual_out_utc"] = state.off_utc or state.on_utc or iso(now)

    if state.status and flight.get("track_status") != state.status:
        updates["track_status"] = state.status

    # Once the aircraft has landed / gone in-block and GSX is available, completion waits
    # for GSX's Deboarding service to finish.
    gsx_live = gsx_service.cached_status()
    if (
        gsx_live
        and gsx_live.get("available")
        and (state.in_utc or state.on_utc or state.status in ("landed", "in_block"))
        and not flight.get("deboarding_required")
    ):
        updates["deboarding_required"] = 1
    effective_on = updates["actual_on_utc"] if "actual_on_utc" in updates else flight.get("actual_on_utc")
    effective_in = updates["actual_in_utc"] if "actual_in_utc" in updates else flight.get("actual_in_utc")
    deboarding_clear = predeparture or (
        state.status in ("taxi", "airborne") and effective_on is None and effective_in is None
    )
    if deboarding_clear and (flight.get("deboarding_required") or flight.get("deboarding_done_utc")):
        # No landing has happened for this leg yet; clear any stale deboarding reminder
        # left from a bogus/previous in-block state.
        updates["deboarding_required"] = 0
        if flight.get("deboarding_done_utc"):
            updates["deboarding_done_utc"] = None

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
            out_utc, off_utc, on_utc, in_utc, lat, lon, alt_ft, on_ground, delay_min,
            speed_kt, vs_fpm, heading_deg, wind_dir_deg, wind_speed_kt, oat_c, raw_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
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
            state.ground_speed_kt,
            state.vertical_speed_fpm,
            state.heading_deg,
            state.wind_dir_deg,
            state.wind_speed_kt,
            state.temperature_c,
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
    # Any actual time or live position/status change can move this flight's projected
    # in-block or the next flight's turnaround / expected departure.
    changed_live = any(column in updates for _, column in TIME_FIELDS) or any(
        key in updates for key in ("position_json", "track_status")
    )
    if changed_live:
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


_DEBOARDING_DONE_RE = re.compile(
    r"deboarding(?:\s+service)?(?:\s+has\s+been)?\s+(?:completed|complete|finished)"
)


def _gsx_deboarding_done(gsx: dict | None) -> bool:
    """True when GSX reports its Deboarding service completed for the parked aircraft.

    GSX keeps the completed service in ``services`` only briefly; afterwards the
    service list can drop Deboarding while the GSX log/message still reads
    "Deboarding completed" and the phase stays at/after stand services. Accept both.
    """
    if not gsx:
        return False
    for item in gsx.get("services") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("id") or "").strip().lower() != "deboarding":
            continue
        state = str(item.get("state") or "").strip().lower()
        try:
            raw = int(item.get("state_raw") or 0)
        except (TypeError, ValueError):
            raw = 0
        if state in ("completed", "complete") or raw == 6:
            return True
    texts = [gsx.get("message"), gsx.get("state_text"), gsx.get("detail")]
    lines = gsx.get("lines")
    if isinstance(lines, list):
        texts.extend(lines[:6])
    for text in texts:
        clean = " ".join(str(text or "").lower().split())
        if clean and _DEBOARDING_DONE_RE.search(clean):
            return True
    return False


_DEBOARDING_ACTIVE_RE = re.compile(
    r"deboarding(?:\s+service)?(?:\s+(?:is|has))?\s+"
    r"(?:in progress|started|begun|being performed|performing|requested|ongoing|underway)"
)


def gsx_deboarding_signal(gsx: dict | None) -> str:
    """'done', 'active' or '' from the live GSX state (Deboarding service or message)."""
    if not gsx:
        return ""
    state = ""
    for item in gsx.get("services") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("id") or "").strip().lower() != "deboarding":
            continue
        label = str(item.get("state") or "").strip().lower()
        try:
            raw = int(item.get("state_raw") or 0)
        except (TypeError, ValueError):
            raw = 0
        if label in ("completed", "complete") or raw == 6:
            return "done"
        if label in ("requested", "in progress", "performing", "completing", "active") or raw in (4, 5, 7):
            state = "active"
    texts = [gsx.get("message"), gsx.get("state_text"), gsx.get("detail")]
    lines = gsx.get("lines")
    if isinstance(lines, list):
        texts.extend(lines[:6])
    for text in texts:
        clean = " ".join(str(text or "").lower().split())
        if not clean:
            continue
        if _DEBOARDING_DONE_RE.search(clean):
            return "done"
        if _DEBOARDING_ACTIVE_RE.search(clean):
            state = "active"
    return state


def apply_gsx_in_block(
    conn: sqlite3.Connection,
    aircraft: dict,
    gsx: dict | None,
    now: datetime,
) -> dict | None:
    """Track GSX stand/deboarding for a landed flight.

    GSX is "On stand" at the origin gate too, so only a flight that has already landed
    (actual landing time recorded or tracker status "landed"/"in_block") qualifies. The
    in-block time becomes the first GSX observation at the stand; a later tracker AIBT
    overwrites it as usual. The flight stays LIVE until GSX reports the Deboarding service
    completed, then it becomes COMPLETED immediately.
    """
    if not gsx or not gsx.get("available"):
        return None
    # GSX runs on THIS pilot's sim only: never let our local stand/deboarding state
    # touch another pilot's shared flight (e.g. marking a friend's landed flight as
    # awaiting our deboarding and keeping it live on the phone map).
    try:
        owner_row = rows(conn, "SELECT value FROM settings WHERE key = 'cloud_user_id'")
        local_uid = str(owner_row[0]["value"] or "") if owner_row else ""
    except Exception:  # noqa: BLE001
        local_uid = ""
    if local_uid:
        owner_sql = "AND (owner_id IS NULL OR owner_id = '' OR owner_id = ?)"
        owner_params: tuple = (aircraft["id"], local_uid)
    else:
        owner_sql = ""
        owner_params = (aircraft["id"],)
    landed = rows(
        conn,
        f"""SELECT * FROM flight
           WHERE aircraft_id = ?
             AND LOWER(COALESCE(track_status, '')) NOT IN ('cancelled', 'diverted')
             AND (
               actual_on_utc IS NOT NULL
               OR LOWER(COALESCE(track_status, '')) IN ('landed', 'in_block')
               OR actual_in_utc IS NOT NULL
             )
             {owner_sql}
           ORDER BY etd_utc DESC, id DESC""",
        owner_params,
    )
    if not landed:
        return None
    flight = landed[0]
    # Do not resurrect/ancient completed flights from before deboarding tracking existed.
    if not flight.get("deboarding_required") and flight.get("actual_in_utc"):
        try:
            landed_ms = parse_iso(flight.get("actual_on_utc") or flight.get("actual_in_utc"))
            if (now - landed_ms) > timedelta(hours=24):
                return None
        except (TypeError, ValueError):
            pass
    at_stand = gsx_at_stand(gsx)
    deboarding_done = _gsx_deboarding_done(gsx) if at_stand else False
    deboarding_signal = gsx_deboarding_signal(gsx)
    at = iso(now)
    changed: list[str] = []
    if at_stand and not flight.get("actual_in_utc"):
        conn.execute(
            "UPDATE flight SET actual_in_utc = ?, track_updated_at = ?, updated_at = ?, "
            "deboarding_required = 1 WHERE id = ?",
            (at, at, at, flight["id"]),
        )
        changed.append("actual_in_utc")
        flight["actual_in_utc"] = at
        flight["deboarding_required"] = 1
    elif not flight.get("deboarding_required"):
        # Tracker may have reported the in-block time before GSX did. When GSX is in use
        # (available) and this flight just landed - or GSX clearly shows Deboarding for it
        # (service requested / in progress / completed) - deboarding is MANDATORY: the
        # flight stays LIVE at the stand until GSX Deboarding completes (or the pilot
        # clicks "Complete now", which sets deboarding_done_utc directly).
        actual_in_raw = flight.get("actual_in_utc")
        recent_arrival = False
        if actual_in_raw:
            try:
                recent_arrival = (now - parse_iso(actual_in_raw)) <= timedelta(minutes=15)
            except (TypeError, ValueError):
                recent_arrival = False
        dest = row(conn, "SELECT icao FROM airport WHERE id = ?", (flight.get("dest_id"),)) or {}
        dest_icao = str(dest.get("icao") or "").strip().upper()
        airport = gsx.get("airport") if isinstance(gsx.get("airport"), dict) else {}
        gsx_ap = str(airport.get("icao") or "").strip().upper()
        airport_ok = not gsx_ap or not dest_icao or gsx_ap == dest_icao
        mandatory = bool(
            actual_in_raw and (
                (recent_arrival and airport_ok)
                or deboarding_signal in ("active", "done")
            )
        )
        if not mandatory:
            if changed:
                conn.commit()
            return None
        conn.execute(
            "UPDATE flight SET deboarding_required = 1, track_updated_at = ?, updated_at = ? "
            "WHERE id = ?",
            (at, at, flight["id"]),
        )
        changed.append("deboarding_required")
        flight["deboarding_required"] = 1
    elif not at_stand:
        # Still waiting for GSX to park / deboard: remember the requirement and stay live.
        if changed:
            conn.commit()
        return None
    if deboarding_done and not flight.get("deboarding_done_utc"):
        conn.execute(
            "UPDATE flight SET deboarding_done_utc = ?, deboarding_required = 1, "
            "track_updated_at = ?, updated_at = ? WHERE id = ?",
            (at, at, at, flight["id"]),
        )
        changed.append("deboarding_done_utc")
    if not changed:
        return None
    if changed == ["deboarding_required"]:
        conn.commit()
        return None
    shifts = chain.coordinate_chain(conn, aircraft, now) if "actual_in_utc" in changed else []
    conn.commit()
    if "deboarding_done_utc" in changed:
        # Flight just became completed via GSX deboarding: credit its hours/landings
        # to the airframe's maintenance totals (idempotent).
        try:
            from ..services import maintenance as maintenance_service
            maintenance_service.accrue_completed_flight(conn, flight["id"], now)
        except Exception:  # noqa: BLE001 - maintenance accrual is best-effort here
            pass
    event = {
        "flight_id": flight["id"],
        "flight_number": flight["flight_number"],
        "callsign": flight["callsign"],
        "status": "completed" if deboarding_done else "in_block",
        "changed": changed,
        "source": "gsx",
    }
    if shifts:
        event["recalc"] = shifts
    return event


# Last tracker observation, shared by the desktop UI and the mobile snapshot so both can
# tell the pilot when ElevateX / Volanta is not running (no live states in the feed).
TRACKER_SIGNAL_WINDOW_SEC = 90.0
_TRACKER_HEALTH: dict = {
    "name": "",
    "last_poll_utc": None,
    "last_poll_mono": 0.0,
    "last_state_utc": None,
    "last_state_mono": 0.0,
    "last_states": 0,
    "error": None,
}


def reset_tracker_health() -> None:
    _TRACKER_HEALTH.update({
        "name": "", "last_poll_utc": None, "last_poll_mono": 0.0,
        "last_state_utc": None, "last_state_mono": 0.0, "last_states": 0, "error": None,
    })


def _record_tracker(name: str, states: int, error: str | None, now: datetime) -> None:
    if _TRACKER_HEALTH.get("name") != name:
        reset_tracker_health()
        _TRACKER_HEALTH["name"] = name
    mono = time.monotonic()
    _TRACKER_HEALTH["last_poll_utc"] = iso(now)
    _TRACKER_HEALTH["last_poll_mono"] = mono
    _TRACKER_HEALTH["last_states"] = int(states or 0)
    _TRACKER_HEALTH["error"] = error
    if error is None and states:
        _TRACKER_HEALTH["last_state_utc"] = iso(now)
        _TRACKER_HEALTH["last_state_mono"] = mono


def tracker_health() -> dict:
    """Whether the selected tracker recently returned live states (i.e. is running)."""
    rec = dict(_TRACKER_HEALTH)
    fresh = bool(
        rec.get("last_state_mono")
        and (time.monotonic() - float(rec["last_state_mono"])) <= TRACKER_SIGNAL_WINDOW_SEC
    )
    detected = bool(rec.get("name") and not rec.get("error") and fresh)
    return {
        "name": rec.get("name") or "",
        "detected": detected,
        "last_poll_utc": rec.get("last_poll_utc"),
        "last_state_utc": rec.get("last_state_utc"),
        "last_states": int(rec.get("last_states") or 0),
        "error": rec.get("error"),
    }


async def detect_live_flight(
    conn: sqlite3.Connection, now: datetime | None = None
) -> dict | None:
    """Ask the selected tracker for the pilot's current sim flight (even if not filed).

    Best-effort read-only detection used by the flight-plan form to offer autofill.
    """
    now = now or now_utc()
    tracker = get_tracker(runtime_settings.tracker_name(conn))
    detector = getattr(tracker, "detect_live", None)
    if detector is None:
        return None
    try:
        return await asyncio.wait_for(detector(conn, now), timeout=8.0)
    except Exception:  # noqa: BLE001 - detection is best effort
        return None


async def poll_tracker(
    conn: sqlite3.Connection, aircraft: dict, now: datetime | None = None
) -> dict:
    now = now or now_utc()
    tracker = get_tracker(runtime_settings.tracker_name(conn))
    try:
        states = await tracker.get_states(conn, aircraft, now)
    except TrackerError as exc:
        _record_tracker(tracker.name, 0, str(exc), now)
        raise
    _record_tracker(tracker.name, len(states), None, now)
    events = []
    for state in states:
        event = apply_state(conn, aircraft, state, now)
        if event:
            events.append(event)
    if states:
        # Commit whenever states were processed, not only when an event was returned:
        # apply_state may have cleared a stale predeparture flag on a sibling flight without
        # producing an event, and an uncommitted write would keep SQLite's write lock for the
        # rest of the caller's session (network awaits inside it) → "database is locked".
        conn.commit()
    return {"tracker": tracker.name, "states": len(states), "events": events}

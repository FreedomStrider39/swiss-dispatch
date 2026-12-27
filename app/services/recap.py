"""Completed-flight recap: landing stats, winds and track chart data."""
from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime

from ..db import rows
from . import chain
from .times import iso, now_utc, parse_iso


def _float_or_none(value) -> float | None:
    try:
        if value is None or value == "":
            return None
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _round_or_none(value, digits: int = 1):
    num = _float_or_none(value)
    return round(num, digits) if num is not None else None


def _legacy_snapshot_values(source: str, raw_json) -> dict:
    """Extract speed/V-S/wind from old tracker raw_json snapshots (pre-column rows)."""
    try:
        raw = json.loads(raw_json) if raw_json else {}
    except (TypeError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    pos = raw.get("position") if isinstance(raw.get("position"), dict) else {}
    speed = _float_or_none(pos.get("groundSpeed"))
    vs = _float_or_none(pos.get("verticalSpeed"))
    wind = _float_or_none(pos.get("windSpeed"))
    heading = _float_or_none(pos.get("heading") if pos.get("heading") is not None else raw.get("heading"))
    wind_dir = _float_or_none(
        pos.get("windDirection") if pos.get("windDirection") is not None else raw.get("windDirection")
    )
    oat = _float_or_none(pos.get("temperature"))
    if source == "elevatex":
        # ElevateX reports SI speeds (m/s); the UI columns are kt / fpm / °C.
        if speed is not None:
            speed *= 1.943844
        if vs is not None:
            vs *= 196.8504
        if wind is not None:
            wind *= 1.943844
    return {
        "gs_kt": _round_or_none(speed),
        "vs_fpm": _round_or_none(vs, 0),
        "hdg": _round_or_none(heading),
        "wind_dir": _round_or_none(wind_dir, 0),
        "wind_kt": _round_or_none(wind),
        "oat_c": _round_or_none(oat),
    }


def track_points(
    conn: sqlite3.Connection, flight_id: int, limit: int = 5000
) -> list[dict]:
    """Chronological tracker samples with altitude, speed, vertical speed and wind."""
    raw_rows = rows(
        conn,
        """SELECT observed_at AS t, status, lat, lon, alt_ft, on_ground, source,
                  speed_kt, vs_fpm, heading_deg, wind_dir_deg, wind_speed_kt, oat_c, raw_json
           FROM track_snapshot
           WHERE flight_id = ?
           ORDER BY observed_at ASC, id ASC
           LIMIT ?""",
        (flight_id, max(1, min(int(limit), 20000))),
    )
    points: list[dict] = []
    for item in raw_rows:
        legacy = _legacy_snapshot_values(str(item.get("source") or ""), item.get("raw_json"))
        gs = item.get("speed_kt")
        vs = item.get("vs_fpm")
        hdg = item.get("heading_deg")
        wind_dir = item.get("wind_dir_deg")
        wind_kt = item.get("wind_speed_kt")
        oat = item.get("oat_c")
        points.append({
            "t": item.get("t"),
            "status": item.get("status"),
            "lat": item.get("lat"),
            "lon": item.get("lon"),
            "alt_ft": item.get("alt_ft"),
            "on_ground": item.get("on_ground"),
            "gs_kt": _round_or_none(gs if gs is not None else legacy["gs_kt"]),
            "vs_fpm": _round_or_none(vs if vs is not None else legacy["vs_fpm"], 0),
            "hdg": _round_or_none(hdg if hdg is not None else legacy["hdg"]),
            "wind_dir": _round_or_none(
                wind_dir if wind_dir is not None else legacy["wind_dir"], 0
            ),
            "wind_kt": _round_or_none(wind_kt if wind_kt is not None else legacy["wind_kt"]),
            "oat_c": _round_or_none(oat if oat is not None else legacy["oat_c"]),
        })
    return points


def _parse_ms(value) -> float | None:
    if not value:
        return None
    try:
        return parse_iso(value).timestamp() * 1000.0
    except (TypeError, ValueError, AttributeError):
        return None


def _nearest_wind(points: list[dict], target_ms: float | None) -> dict | None:
    candidates = []
    for point in points:
        t_ms = _parse_ms(point.get("t"))
        if t_ms is None:
            continue
        if point.get("wind_dir") is None and point.get("wind_kt") is None:
            continue
        candidates.append((abs(t_ms - target_ms) if target_ms is not None else 0.0, t_ms, point))
    if not candidates:
        return None
    if target_ms is None:
        candidates.sort(key=lambda item: item[1])
        point = candidates[-1][2]
    else:
        candidates.sort(key=lambda item: item[0])
        point = candidates[0][2]
    return {
        "dir": round(point["wind_dir"]) if point.get("wind_dir") is not None else None,
        "speed_kt": round(point["wind_kt"]) if point.get("wind_kt") is not None else None,
        "source": "tracker",
    }


def _plan_wind(flight: dict, side: str) -> dict | None:
    fixes = (flight.get("ofp_plan") or {}).get("fixes") or []
    if not isinstance(fixes, list) or not fixes:
        return None
    fix = fixes[0] if side == "departure" else fixes[-1]
    if not isinstance(fix, dict):
        return None
    wd, ws = fix.get("wd"), fix.get("ws")
    if wd is None and ws is None:
        return None
    return {
        "dir": round(wd) if isinstance(wd, (int, float)) else None,
        "speed_kt": round(ws) if isinstance(ws, (int, float)) else None,
        "source": "plan",
    }


def _landing_fpm(points: list[dict], on_ms: float | None) -> int | None:
    if on_ms is None:
        return None
    # Prefer a real (non-zero) tracker vertical speed close to touchdown.
    candidates = []
    for point in points:
        t_ms = _parse_ms(point.get("t"))
        vs = _float_or_none(point.get("vs_fpm"))
        if t_ms is None or vs is None or abs(vs) < 20:
            continue
        if on_ms - 240000 <= t_ms <= on_ms + 90000:
            candidates.append((on_ms - t_ms, t_ms, vs))
    if candidates:
        candidates.sort(key=lambda item: item[1])
        return int(round(candidates[-1][2]))
    # Fall back to altitude slope over the final descent samples before touchdown.
    pts = []
    for point in points:
        t_ms = _parse_ms(point.get("t"))
        alt = _float_or_none(point.get("alt_ft"))
        if t_ms is None or alt is None:
            continue
        if on_ms - 360000 <= t_ms <= on_ms + 60000:
            pts.append((t_ms, alt))
    pts.sort()
    best = None
    for i in range(1, len(pts)):
        t1, alt1 = pts[i - 1]
        t2, alt2 = pts[i]
        dt_min = (t2 - t1) / 60000.0
        if not (1.0 / 30.0 <= dt_min <= 3.0):
            continue
        drop = alt1 - alt2
        if drop < 20:
            continue
        fpm = int(round(-drop / dt_min))
        if -6500 <= fpm <= -20:
            best = (t2, fpm)
    return best[1] if best else None


# Keyed by (database file, flight_id) -> {"id", "raw", "metrics"}. A cache hit is
# only trusted after re-reading the newest snapshot that contains a Landing event,
# so refreshed/deleted snapshots, re-used flight ids across DBs (tests) and changed
# landing events are always detected while steady-state polling stays cheap.
_LANDING_METRICS_CACHE: dict[tuple[str, int], dict] = {}


def _landing_cache_key(conn: sqlite3.Connection, flight_id: int) -> tuple[str, int]:
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
        db_file = str(row[2]) if row and row[2] else ""
    except sqlite3.Error:
        db_file = ""
    return (db_file, int(flight_id))


def _parse_landing_raw(raw_text: str) -> dict:
    try:
        raw = json.loads(raw_text) if isinstance(raw_text, str) else raw_text
    except (TypeError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    events = raw.get("events")
    if isinstance(events, str):
        try:
            events = json.loads(events)
        except ValueError:
            events = []
    if not isinstance(events, list):
        return {}
    found: dict = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        kind = str(event.get("eventType") or event.get("type") or "").strip().lower()
        if kind != "landing":
            continue
        args = event.get("args")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                continue
        if not isinstance(args, dict):
            continue
        if args.get("verticleSpeed") is not None:
            val = _float_or_none(args.get("verticleSpeed"))
            if val is not None:
                found["fpm"] = int(round(-abs(val)))
        elif args.get("verticalSpeed") is not None:
            val = _float_or_none(args.get("verticalSpeed"))
            if val is not None:
                found["fpm"] = int(round(-abs(val / 0.3048)))
        g = _float_or_none(args.get("gforce"))
        if g is not None:
            found["g"] = round(abs(g), 2)
        speed = _float_or_none(args.get("groundSpeed"))
        if speed is not None:
            # ElevateX event groundSpeed is m/s; convert to knots.
            found["speed_kt"] = round(abs(speed) * 1.943844, 1)
    return found


def tracker_landing_metrics(conn: sqlite3.Connection, flight_id: int) -> dict:
    """Landing metrics from the tracker's own Landing event.

    ElevateX stores Landing events with args JSON containing verticalSpeed (or the
    misspelled verticleSpeed), gforce and groundSpeed (m/s). Its client computes:
        fpm = round(-abs(verticleSpeed ?? verticalSpeed / 0.3048))
    We use the same conversion so the recap FPM matches ElevateX, and also expose
    touchdown G and touchdown ground speed converted to knots.
    """
    key = _landing_cache_key(conn, flight_id)
    cached = _LANDING_METRICS_CACHE.get(key)
    try:
        latest = conn.execute(
            "SELECT id, raw_json FROM track_snapshot WHERE flight_id = ? "
            "AND raw_json IS NOT NULL AND raw_json LIKE '%Landing%' "
            "ORDER BY id DESC LIMIT 1",
            (flight_id,),
        ).fetchone()
    except sqlite3.Error:
        latest = None
    if latest is not None:
        snap_id, raw_text = latest[0], latest[1]
        if cached and cached.get("id") == snap_id and cached.get("raw") == raw_text:
            return dict(cached.get("metrics") or {})
        found = _parse_landing_raw(raw_text)
        if found:
            _LANDING_METRICS_CACHE[key] = {"id": snap_id, "raw": raw_text, "metrics": dict(found)}
            return found
    snapshots = rows(
        conn,
        "SELECT id, raw_json FROM track_snapshot WHERE flight_id = ? AND raw_json IS NOT NULL "
        "ORDER BY id DESC LIMIT 60",
        (flight_id,),
    )
    for item in snapshots:
        raw_text = item.get("raw_json")
        if not raw_text or "Landing" not in str(raw_text):
            continue
        found = _parse_landing_raw(raw_text)
        if found:
            _LANDING_METRICS_CACHE[key] = {
                "id": item.get("id"), "raw": raw_text, "metrics": dict(found),
            }
            return found
    _LANDING_METRICS_CACHE.pop(key, None)
    return {}


def tracker_landing_rate(conn: sqlite3.Connection, flight_id: int) -> int | None:
    metrics = tracker_landing_metrics(conn, flight_id)
    value = metrics.get("fpm")
    return int(value) if value is not None else None


def _simbrief_pax(flight: dict):
    briefing = (flight.get("ofp_plan") or {}).get("briefing") or {}
    if not isinstance(briefing, dict):
        return None
    weights = briefing.get("weights") if isinstance(briefing.get("weights"), dict) else {}
    for source in (briefing, weights):
        for key in ("passengers", "pax_actual", "pax_count"):
            value = _float_or_none(source.get(key))
            if value is not None and value >= 0:
                return int(round(value))
    return None


def recap_stats(flight: dict, points: list[dict]) -> dict:
    """Aggregate landing FPM, winds, altitudes, speeds and delay stats for a recap."""
    track = flight.get("track") or {}
    off_ms = _parse_ms(track.get("off_utc"))
    on_ms = _parse_ms(track.get("on_utc"))
    out_ms = _parse_ms(track.get("out_utc"))
    in_ms = _parse_ms(track.get("in_utc"))
    dep_wind = _nearest_wind(points, off_ms if off_ms is not None else out_ms)
    if not dep_wind:
        dep_wind = _plan_wind(flight, "departure")
    land_wind = _nearest_wind(points, on_ms if on_ms is not None else in_ms)
    if not land_wind:
        land_wind = _plan_wind(flight, "landing")
    alts = [_float_or_none(p.get("alt_ft")) for p in points]
    alts = [a for a in alts if a is not None]
    speeds = [_float_or_none(p.get("gs_kt")) for p in points]
    speeds = [s for s in speeds if s is not None and s >= 0]
    filed_ms = _parse_ms(flight.get("filed_etd_utc"))
    sched_eta_ms = _parse_ms(flight.get("eta_utc"))
    arr_ms = in_ms if in_ms is not None else on_ms
    dep_delay = int(round((out_ms - filed_ms) / 60000.0)) if filed_ms is not None and out_ms is not None else None
    arr_delay = int(round((arr_ms - sched_eta_ms) / 60000.0)) if sched_eta_ms is not None and arr_ms is not None else None
    air_min = max(0, int(round((on_ms - off_ms) / 60000.0))) if off_ms is not None and on_ms is not None else None
    block_min = max(0, int(round((in_ms - out_ms) / 60000.0))) if out_ms is not None and in_ms is not None else None
    pax = flight.get("pax")
    if pax is None:
        pax = _simbrief_pax(flight)
    return {
        "fpm": _landing_fpm(points, on_ms if on_ms is not None else in_ms),
        "landing_g": None,
        "landing_speed_kt": None,
        "pax": pax,
        "wind_departure": dep_wind,
        "wind_landing": land_wind,
        "max_alt_ft": int(round(max(alts))) if alts else None,
        "avg_gs_kt": round(sum(speeds) / len(speeds), 1) if speeds else None,
        "max_gs_kt": round(max(speeds), 1) if speeds else None,
        "departure_delay_min": dep_delay,
        "arrival_delay_min": arr_delay,
        "air_time_min": air_min,
        "block_time_min": block_min,
        "sample_count": len(points),
    }


def recap_payload(
    conn: sqlite3.Connection, flight_id: int, now: datetime | None = None
) -> dict:
    """Completed-flight recap: flight payload + track samples + summary stats."""
    from . import flights as flights_service

    now = now or now_utc()
    flight = flights_service.flight_payload(conn, flight_id, now)
    points = track_points(conn, flight_id)
    stats = recap_stats(flight, points)
    metrics = tracker_landing_metrics(conn, flight_id)
    if metrics.get("fpm") is not None:
        stats["fpm"] = metrics["fpm"]
    if metrics.get("g") is not None:
        stats["landing_g"] = metrics["g"]
    if metrics.get("speed_kt") is not None:
        stats["landing_speed_kt"] = metrics["speed_kt"]
    return {"flight": flight, "points": points, "stats": stats}


def complete_flight(
    conn: sqlite3.Connection, flight_id: int, now: datetime | None = None
) -> dict:
    """Complete a landed flight now instead of waiting for GSX deboarding."""
    from . import flights as flights_service
    from . import opsmeta

    now = now or now_utc()
    base = flights_service._base_flight(conn, flight_id)
    if opsmeta.is_cancelled(base.get("simbrief_params_json")):
        raise ValueError("This flight was cancelled — restore it first.")
    if flights_service._flight_status(now, base) == "completed":
        return {"flight": flights_service.flight_payload(conn, flight_id, now)}
    track_status = str(base.get("track_status") or "").strip().lower()
    landed = bool(
        base.get("actual_on_utc")
        or base.get("actual_in_utc")
        or track_status in ("landed", "in_block")
    )
    if not landed:
        raise ValueError("Complete now is only available after landing has been detected.")
    at = iso(now)
    had_in = bool(base.get("actual_in_utc"))
    conn.execute(
        "UPDATE flight SET actual_in_utc = COALESCE(actual_in_utc, ?), "
        "deboarding_required = 1, deboarding_done_utc = COALESCE(deboarding_done_utc, ?), "
        "track_updated_at = ?, updated_at = ? WHERE id = ?",
        (at, at, at, at, flight_id),
    )
    conn.execute(
        "INSERT INTO flight_event (flight_id, at_utc, kind, detail) VALUES (?, ?, ?, ?)",
        (flight_id, at, "completed", "Flight completed manually after landing"),
    )
    if not had_in:
        aircraft = chain.aircraft_record(conn, base["aircraft_id"])
        chain.coordinate_chain(conn, aircraft, now)
    # --- Accrue flight hours and landings for maintenance tracking ---
    block_min = int(base.get("block_min") or 0)
    if block_min <= 0 and base.get("actual_out_utc") and base.get("actual_in_utc"):
        try:
            block_min = int(round(
                (parse_iso(base["actual_in_utc"]) - parse_iso(base["actual_out_utc"]))
                .total_seconds() / 60.0))
        except (TypeError, ValueError):
            block_min = 0
    if block_min > 0:
        from . import maintenance as maintenance_service
        maintenance_service.accrue_flight(conn, base["aircraft_id"], block_min, landings=1, now=now)
    return {"flight": flights_service.flight_payload(conn, flight_id, now)}

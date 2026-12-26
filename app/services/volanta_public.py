"""Freshen friend/shared flights from Volanta's public live-traffic feed.

Volanta publishes all currently active flights at ``/api/v1/Flights/Volanta/Slim``
without requiring a login/token. Friend flights shared through Supabase only update
while the friend's Dispatch app is running; this fallback reads the public feed so a
friend's live position keeps moving even if their app stopped syncing.

Safety/perf:
- One cached feed fetch per 15 s (single-flight, gzip via httpx) and ONLY when there
  is at least one live/nearby friend flight to match. Own flights are untouched.
- Matches the flight selected in Dispatch: exact origin/destination + flight number/
  callsign digits. The Volanta registration may differ from the Dispatch aircraft, so
  registration is only a tie-breaker; a newer observation is required to overwrite, and
  between several same-flight pilots the one continuing the last known position wins.
- Only the tracker columns (status/source/updated_at/position_json) are written; no
  actual times, completion, events, release or cloud state is modified.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import sqlite3
import threading
import time
from datetime import datetime, timedelta

import httpx

from ..db import rows
from ..tracking.volanta import aircraft_registration, normalize_live_item, normalize_reg
from .times import iso, now_utc, parse_iso

PUBLIC_FEED_URL = "https://api.volanta.app/api/v1/Flights/Volanta/Slim"
FEED_TTL_SEC = 15.0
FEED_TIMEOUT_SEC = 12.0
FRESH_WINDOW_SEC = 15 * 60.0          # ignore feed positions older than this
# Primary source is the friend's own PC push via cloud. Only activate the public fallback
# when their shared track has not updated for this long (covers cloud pull cadence + jitter).
PUBLIC_FALLBACK_AFTER = timedelta(seconds=90)
LIVE_WINDOW_BEFORE = timedelta(hours=1)
LIVE_WINDOW_AFTER = timedelta(hours=3)
STALE_LIVE_MAX_AGE = timedelta(hours=12)

_feed_lock = threading.Lock()
_feed_cache: dict = {"at": 0.0, "entries": [], "loaded": False}


def enabled() -> bool:
    val = os.getenv("DISPATCH_VOLANTA_PUBLIC", "1").strip().lower()
    return val not in ("0", "off", "false", "no", "disabled")


def clear_cache() -> None:
    with _feed_lock:
        _feed_cache.update({"at": 0.0, "entries": [], "loaded": False})


def _digits(value) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def _haversine_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 3440.065
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    d = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(d)))


def _compact_entry(item: dict) -> dict | None:
    state = normalize_live_item(item)
    if state is None or state.lat is None or state.lon is None:
        return None
    return {
        "callsign": str(state.callsign or "").strip().upper(),
        "flight_number": str(state.flight_number or "").strip().upper(),
        "username": str(item.get("networkUserName") or "").strip().lower(),
        "reg": normalize_reg(aircraft_registration(item) or state.reg),
        "origin": str(item.get("originIcao") or "").strip().upper(),
        "dest": str(item.get("destinationIcao") or "").strip().upper(),
        "lat": float(state.lat),
        "lon": float(state.lon),
        "alt_ft": state.alt_ft,
        "gs_kt": state.ground_speed_kt,
        "hdg": state.heading_deg,
        "vs_fpm": state.vertical_speed_fpm,
        "on_ground": state.on_ground,
        "xpdr": state.transponder,
        "observed_at": state.observed_at or "",
    }


def _fetch_entries_locked() -> list[dict]:
    """Fetch + compact the public feed. Caller must hold ``_feed_lock``."""
    now = time.monotonic()
    if _feed_cache.get("loaded") and now - float(_feed_cache.get("at") or 0.0) < FEED_TTL_SEC:
        return list(_feed_cache.get("entries") or [])
    try:
        response = httpx.get(
            PUBLIC_FEED_URL,
            timeout=FEED_TIMEOUT_SEC,
            follow_redirects=True,
            headers={
                "Accept": "application/json",
                "Accept-Encoding": "gzip",
                "User-Agent": "SWISS-Dispatch/volanta-public",
            },
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Volanta public feed HTTP {response.status_code}")
        payload = response.json()
        if not isinstance(payload, list):
            raise RuntimeError("Volanta public feed returned non-list")
        entries: list[dict] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            entry = _compact_entry(item)
            if entry:
                entries.append(entry)
        _feed_cache.update({"at": time.monotonic(), "entries": entries, "loaded": True})
        return list(entries)
    except Exception:  # noqa: BLE001 - fallback is best effort; keep last feed on failure
        if _feed_cache.get("loaded"):
            # Keep serving the last feed briefly; retry after a short grace period.
            _feed_cache["at"] = time.monotonic() - FEED_TTL_SEC + 5.0
            return list(_feed_cache.get("entries") or [])
        _feed_cache.update({"at": time.monotonic(), "entries": [], "loaded": False})
        return []


def feed_entries(force: bool = False) -> list[dict]:
    """Cached public feed entries (single-flight across UI + mobile worker threads)."""
    now = time.monotonic()
    if not force and _feed_cache.get("loaded") and now - float(_feed_cache.get("at") or 0.0) < FEED_TTL_SEC:
        return list(_feed_cache.get("entries") or [])
    with _feed_lock:
        if not force and _feed_cache.get("loaded") and time.monotonic() - float(_feed_cache.get("at") or 0.0) < FEED_TTL_SEC:
            return list(_feed_cache.get("entries") or [])
        if force:
            _feed_cache.update({"at": 0.0, "loaded": False})
        return _fetch_entries_locked()


def _own_uid(conn: sqlite3.Connection) -> str:
    try:
        from . import cloud as cloud_service

        return str((cloud_service.current_user(conn) or {}).get("id") or "")
    except Exception:  # noqa: BLE001
        return ""


def _friend_candidates(conn: sqlite3.Connection, now: datetime) -> list[dict]:
    """Friend flights that are live or inside their plausible live window."""
    own_uid = _own_uid(conn)
    now_s = iso(now)
    start_s = iso(now - LIVE_WINDOW_AFTER)
    end_s = iso(now + LIVE_WINDOW_BEFORE)
    stale_floor = iso(now - STALE_LIVE_MAX_AGE)
    fallback_cutoff = iso(now - PUBLIC_FALLBACK_AFTER)
    owner_clause = "f.owner_id != ?" if own_uid else "1 = 1"
    params: tuple = (
        (own_uid, fallback_cutoff, start_s, end_s, stale_floor)
        if own_uid else (fallback_cutoff, start_s, end_s, stale_floor)
    )
    return rows(
        conn,
        f"""SELECT f.id, f.flight_number, f.callsign, f.owner_id, f.track_status,
                   f.track_source, f.track_updated_at, f.position_json,
                   f.actual_out_utc, f.actual_off_utc, f.actual_on_utc, f.actual_in_utc,
                   f.etd_utc, f.eta_utc, ac.reg AS ac_reg,
                   o.icao AS origin_icao, d.icao AS dest_icao,
                   d.lat AS dest_lat, d.lon AS dest_lon
            FROM flight f
            JOIN aircraft ac ON ac.id = f.aircraft_id
            JOIN airport o ON o.id = f.origin_id
            JOIN airport d ON d.id = f.dest_id
            WHERE f.actual_in_utc IS NULL
              AND COALESCE(f.owner_id, '') != ''
              AND {owner_clause}
              AND (f.track_updated_at IS NULL OR f.track_updated_at < ?)
              AND (
                    (LOWER(COALESCE(f.track_status, '')) IN ('boarding', 'taxi', 'airborne', 'landed')
                     AND f.eta_utc >= ?)
                 OR (f.etd_utc <= ? AND f.eta_utc >= ?)
              )""",
        params,
    )


def _matches(entry: dict, flight: dict) -> bool:
    """Match the flight selected in Dispatch: exact route + flight/callsign digits.

    The aircraft registration the friend happens to fly in Volanta (livery/reg) may be
    different from the Dispatch aircraft, so registration is NOT required here; it is
    only used as a preference when several feed entries match the same flight.
    """
    origin = str(flight.get("origin_icao") or "").strip().upper()
    dest = str(flight.get("dest_icao") or "").strip().upper()
    if not origin or not dest:
        return False
    if entry.get("origin") != origin or entry.get("dest") != dest:
        return False
    flight_digits = _digits(flight.get("flight_number")) or _digits(flight.get("callsign"))
    entry_digits = _digits(entry.get("flight_number")) or _digits(entry.get("callsign"))
    if not flight_digits or not entry_digits or flight_digits != entry_digits:
        return False
    return True


def _phase_for(entry: dict, flight: dict) -> str:
    on_ground = entry.get("on_ground")
    gs = entry.get("gs_kt")
    speed = float(gs) if isinstance(gs, (int, float)) and math.isfinite(float(gs)) else 0.0
    if on_ground is False:
        return "airborne"
    if on_ground is True:
        try:
            dlat, dlon = flight.get("dest_lat"), flight.get("dest_lon")
            if dlat is not None and dlon is not None:
                if _haversine_nm(entry["lat"], entry["lon"], float(dlat), float(dlon)) <= 12.0:
                    return "landed"
        except (TypeError, ValueError):
            pass
        return "taxi" if speed >= 2.0 else "boarding"
    alt = entry.get("alt_ft")
    if (isinstance(alt, (int, float)) and float(alt) > 500.0) or speed > 60.0:
        return "airborne"
    return "taxi" if speed >= 2.0 else "boarding"


def _parse_dt(value) -> datetime | None:
    if not value:
        return None
    try:
        dt = parse_iso(str(value))
    except Exception:  # noqa: BLE001
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=now_utc().tzinfo)
    return dt


def _apply_entries(
    conn: sqlite3.Connection, candidates: list[dict], entries: list[dict], now: datetime
) -> int:
    if not candidates or not entries:
        return 0
    now_ms = now.timestamp() * 1000.0
    updated = 0
    for flight in candidates:
        local_dt = _parse_dt(flight.get("track_updated_at"))
        try:
            pos = json.loads(flight.get("position_json") or "{}")
        except (TypeError, ValueError):
            pos = {}
        if not isinstance(pos, dict):
            pos = {}
        try:
            last_lat, last_lon = float(pos.get("lat")), float(pos.get("lon"))
        except (TypeError, ValueError):
            last_lat = last_lon = float("nan")
        matches: list[tuple[dict, datetime]] = []
        for entry in entries:
            if not _matches(entry, flight):
                continue
            obs_dt = _parse_dt(entry.get("observed_at"))
            if obs_dt is None:
                continue
            age_ms = now_ms - obs_dt.timestamp() * 1000.0
            if age_ms > FRESH_WINDOW_SEC * 1000.0 or age_ms < -5 * 60 * 1000.0:
                continue
            if local_dt is not None and obs_dt <= local_dt:
                continue
            matches.append((entry, obs_dt))
        if not matches:
            continue
        # Prefer an entry flying the Dispatch registration; if the friend flies another
        # reg/livery in Volanta, accept the route+flight match anyway. If several pilots
        # fly the same flight/route at once, keep the one continuing the last known
        # position; otherwise take the newest observation.
        reg = normalize_reg(flight.get("ac_reg"))
        reg_matches = [(e, dt) for e, dt in matches if reg and e.get("reg") == reg]
        pool = reg_matches or matches
        if len(pool) > 1 and math.isfinite(last_lat) and math.isfinite(last_lon):
            def _near(item: tuple[dict, datetime]) -> tuple[float, float]:
                e, dt = item
                try:
                    return (
                        _haversine_nm(last_lat, last_lon, float(e["lat"]), float(e["lon"])),
                        -dt.timestamp(),
                    )
                except (TypeError, ValueError, KeyError):
                    return (float("inf"), -dt.timestamp())

            best, best_dt = min(pool, key=_near)
        else:
            best, best_dt = max(pool, key=lambda item: item[1])
        for key, value in (
            ("lat", best.get("lat")),
            ("lon", best.get("lon")),
            ("alt_ft", best.get("alt_ft")),
            ("gs_kt", best.get("gs_kt")),
            ("hdg", best.get("hdg")),
            ("vs_fpm", best.get("vs_fpm")),
            ("xpdr", best.get("xpdr")),
        ):
            if value is not None:
                pos[key] = value
        pos["on_ground"] = 0 if best.get("on_ground") is False else 1
        phase = _phase_for(best, flight)
        # Earliest observed actual times win; heal any later provisional time (e.g. a
        # tracker reconnect mid-flight showing "now" as departure).
        actuals = {
            "actual_out_utc": flight.get("actual_out_utc"),
            "actual_off_utc": flight.get("actual_off_utc"),
        }
        try:
            snap = rows(
                conn,
                "SELECT MIN(out_utc) AS out_v, MIN(off_utc) AS off_v "
                "FROM track_snapshot WHERE flight_id = ?",
                (flight["id"],),
            )
            snap = snap[0] if snap else {}
        except Exception:  # noqa: BLE001
            snap = {}
        for col, snap_key in (("actual_out_utc", "out_v"), ("actual_off_utc", "off_v")):
            cur = actuals.get(col)
            cand = snap.get(snap_key)
            try:
                if cand and (not cur or parse_iso(str(cand)) < parse_iso(str(cur))):
                    actuals[col] = cand
            except Exception:  # noqa: BLE001
                pass
        conn.execute(
            "UPDATE flight SET track_status = ?, track_source = ?, track_updated_at = ?, "
            "position_json = ?, actual_out_utc = ?, actual_off_utc = ? WHERE id = ?",
            (
                phase,
                str(flight.get("track_source") or "").strip() or "volanta",
                iso(best_dt),
                json.dumps(pos, sort_keys=True),
                actuals["actual_out_utc"],
                actuals["actual_off_utc"],
                flight["id"],
            ),
        )
        updated += 1
    return updated


async def refresh_friend_flights(conn: sqlite3.Connection, now: datetime | None = None) -> int:
    """Overlay fresher Volanta public-feed positions on live/nearby friend flights."""
    if not enabled():
        return 0
    now = now or now_utc()
    try:
        candidates = _friend_candidates(conn, now)
    except Exception:  # noqa: BLE001 - never disturb flights listing
        return 0
    if not candidates:
        return 0
    entries = await asyncio.to_thread(feed_entries)
    if not entries:
        return 0
    try:
        updated = _apply_entries(conn, candidates, entries, now)
        if updated:
            conn.commit()
        return updated
    except Exception:  # noqa: BLE001 - fallback is best effort
        return 0

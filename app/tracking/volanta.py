from __future__ import annotations

import math
import re
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx

from .. import config
from ..db import row, rows
from ..services import settings as runtime_settings
from ..services.times import iso, parse_iso
from .base import Tracker, TrackerError, TrackState, callsign_matches

# Volanta integration (public API behind https://fly.volanta.app):
#
#   GET {base}/api/v1/Profiles/{username}          -> profile (includes user id)
#   GET {base}/api/v1/Flights/user/{user_id}       -> your last 5 flights with
#       actual block/take-off/landing times:
#       actualRealTimeOffBlocksTime, actualRealTimeDepartureTime,
#       actualRealTimeArrivalTime, actualRealTimeOnBlocksTime, state
#       (naive ISO strings, UTC; falls back to offBlocksTime / onBlocksTime)
#   GET {base}/api/v1/Flights/Volanta/Slim         -> public live traffic feed
#       (all active Volanta flights). Filtered by networkUserName == your
#       Volanta username (and registration / callsign / flight number).
#       Item: callsign, flightNumber, aircraftRegistration, aircraftIcao,
#       originIcao, destinationIcao, networkUserName, position {latitude,
#       longitude, altitude [ft], groundSpeed [kt], onGround, time, ...}.
#
# Only your Volanta username is needed; no password is involved. An optional
# bearer token can be added in Settings for private/restricted profiles.
GROUND_PHASES = ("scheduled", "boarding", "taxi", "landed", "in_block")
LIVE_TRACK_STATUSES = ("boarding", "taxi", "airborne", "landed")
LIVE_LOOKBACK = timedelta(minutes=60)
LIVE_LOOKAHEAD = timedelta(minutes=120)
MATCH_TOLERANCE_SEC = 18 * 3600
CACHE_TTL_SEC = 8.0


def _safe_float(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_time(value) -> str | None:
    """Parse a Volanta timestamp (naive timestamps are UTC) to an ISO Z string."""
    if value is None or value == "":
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
    # Volanta uses DateTime.MinValue ("0001-01-01T00:00:00") for unset times.
    if parsed.year < 2000:
        return None
    return iso(parsed)


def normalize_reg(value) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def _flight_number_digits(value) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def aircraft_registration(item: dict) -> str | None:
    reg = item.get("aircraftRegistration")
    if not reg and isinstance(item.get("aircraft"), dict):
        reg = item["aircraft"].get("registration")
    reg = str(reg or "").strip()
    return reg or None


def normalize_history_item(item) -> TrackState | None:
    """Normalize one ``Flights/user/{id}`` item (``{flight: {...}}``)."""
    if not isinstance(item, dict):
        return None
    flight = item.get("flight") if isinstance(item.get("flight"), dict) else item
    if not isinstance(flight, dict) or flight.get("deletedAt"):
        return None

    # Volanta's canonical block times are offBlocksTime / onBlocksTime (they
    # match realBlockTime); the actualRealTime* fields are sometimes corrupt
    # (e.g. an "on-blocks" timestamp before off-blocks). Prefer the canonical
    # fields, then sanity-check take-off/landing times against the block.
    out = None
    for key in ("offBlocksTime", "actualRealTimeOffBlocksTime", "actualSimOffBlocksTime"):
        out = parse_time(flight.get(key))
        if out:
            break
    out_dt = parse_iso(out) if out else None

    in_candidates = [
        parse_time(flight.get(key))
        for key in ("onBlocksTime", "actualRealTimeOnBlocksTime", "actualSimOnBlocksTime")
    ]
    in_candidates = [value for value in in_candidates if value]
    valid_in = [
        value for value in in_candidates
        if out_dt is None or parse_iso(value) > out_dt
    ]
    inb = valid_in[0] if valid_in else None
    in_dt = parse_iso(inb) if inb else None

    off = None
    for key in ("actualRealTimeDepartureTime", "actualSimDepartureTime"):
        value = parse_time(flight.get(key))
        if not value:
            continue
        value_dt = parse_iso(value)
        if out_dt is not None and value_dt < out_dt:
            continue
        if in_dt is not None and value_dt > in_dt:
            continue
        off = value
        break
    off_dt = parse_iso(off) if off else None

    on = None
    for key in ("actualRealTimeArrivalTime", "actualSimArrivalTime"):
        value = parse_time(flight.get(key))
        if not value:
            continue
        value_dt = parse_iso(value)
        lower = off_dt or out_dt
        if lower is not None and value_dt < lower:
            continue
        if in_dt is not None and value_dt > in_dt:
            continue
        on = value
        break

    if not any((out, off, on, inb)):
        # Scheduled / never-flown entries have no actual times to apply.
        return None

    state_name = str(flight.get("state") or "").strip().lower()
    if flight.get("hasDiverted"):
        status = "diverted"
    elif "cancel" in state_name:
        status = "cancelled"
    elif inb or state_name in ("completed", "complete"):
        status = "in_block"
    elif on:
        status = "landed"
    elif off:
        status = "airborne"
    elif out:
        status = "taxi"
    else:
        status = "scheduled"

    lat = lon = alt_ft = None
    positions = flight.get("positions")
    if isinstance(positions, list) and positions:
        last = positions[-1] if isinstance(positions[-1], dict) else {}
        lat = _safe_float(last.get("latitude"))
        lon = _safe_float(last.get("longitude"))
        alt = _safe_float(last.get("altitude"))
        alt_ft = int(round(alt)) if alt is not None else None

    observed = parse_time(flight.get("updatedAt")) or inb or on or out
    return TrackState(
        reg=aircraft_registration(flight),
        callsign=(str(flight.get("callsign") or "").strip() or None),
        flight_number=(str(flight.get("flightNumber") or "").strip() or None),
        status=status,
        out_utc=out,
        off_utc=off,
        on_utc=on,
        in_utc=inb,
        lat=lat,
        lon=lon,
        alt_ft=alt_ft,
        on_ground=status in GROUND_PHASES,
        observed_at=observed,
        source="volanta",
        raw=flight,
    )


def normalize_live_item(
    item: dict,
    *,
    phase: str | None = None,
    observed_times: dict | None = None,
) -> TrackState | None:
    """Normalize one ``Flights/Volanta/Slim`` live-feed item."""
    if not isinstance(item, dict):
        return None
    position = item.get("position") if isinstance(item.get("position"), dict) else {}
    lat = _safe_float(position.get("latitude"))
    lon = _safe_float(position.get("longitude"))
    # Volanta publishes altitude in feet and ground speed in knots.
    alt = _safe_float(position.get("altitude"))
    alt_ft = int(round(alt)) if alt is not None else None
    ground_speed = _safe_float(position.get("groundSpeed"))
    if ground_speed is not None:
        ground_speed = max(0.0, ground_speed)
    heading_raw = None
    for key in ("headingTrue", "trueHeading", "headingMagnetic", "heading", "hdg", "track", "trueTrack"):
        heading_raw = _safe_float(position.get(key))
        if heading_raw is None:
            heading_raw = _safe_float(item.get(key))
        if heading_raw is not None:
            break
    heading_deg = round(heading_raw, 1) if heading_raw is not None else None
    vs_raw = _safe_float(position.get("verticalSpeed"))
    vertical_speed_fpm = round(vs_raw) if vs_raw is not None else None
    xpdr_raw = position.get("transponder")
    transponder = None
    if xpdr_raw not in (None, ""):
        xpdr_txt = str(xpdr_raw).strip()
        if xpdr_txt:
            transponder = xpdr_txt.zfill(4) if xpdr_txt.isdigit() and len(xpdr_txt) <= 4 else xpdr_txt
    on_ground_raw = position.get("onGround")
    on_ground = on_ground_raw if isinstance(on_ground_raw, bool) else None
    if phase is None:
        if on_ground is False:
            phase = "airborne"
        elif on_ground is True:
            speed = _safe_float(position.get("groundSpeed")) or 0.0
            phase = "taxi" if speed >= 2.0 else "boarding"
        else:
            phase = "airborne"
    if on_ground is None:
        on_ground = phase in GROUND_PHASES
    times = observed_times or {}
    observed = parse_time(position.get("time")) or parse_time(position.get("simZuluTime"))
    return TrackState(
        reg=aircraft_registration(item),
        callsign=(str(item.get("callsign") or "").strip() or None),
        flight_number=(str(item.get("flightNumber") or "").strip() or None),
        status=phase,
        out_utc=times.get("out_utc"),
        off_utc=times.get("off_utc"),
        on_utc=times.get("on_utc"),
        in_utc=times.get("in_utc"),
        lat=lat,
        lon=lon,
        alt_ft=alt_ft,
        ground_speed_kt=round(ground_speed, 1) if ground_speed is not None else None,
        heading_deg=heading_deg,
        vertical_speed_fpm=vertical_speed_fpm,
        transponder=transponder,
        on_ground=on_ground,
        observed_at=observed,
        source="volanta",
        raw=item,
    )


def _haversine_nm(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius_nm = 3440.065
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius_nm * math.asin(min(1.0, math.sqrt(a)))


def _planned_window(candidate: dict) -> tuple[datetime, datetime] | None:
    try:
        filed = parse_iso(candidate.get("filed_etd_utc") or candidate["etd_utc"])
        etd = parse_iso(candidate["etd_utc"])
        eta = parse_iso(candidate["eta_utc"])
    except Exception:  # noqa: BLE001
        return None
    start = min(filed, etd)
    return start, max(eta, start)


def _state_window(state: TrackState) -> tuple[datetime, datetime] | None:
    values: list[datetime] = []
    for raw in (state.out_utc, state.off_utc, state.on_utc, state.in_utc):
        if not raw:
            continue
        try:
            values.append(parse_iso(raw))
        except ValueError:
            continue
    if not values:
        return None
    return min(values), max(values)


def _window_gap_seconds(
    candidate: dict, window: tuple[datetime, datetime]
) -> float:
    planned = _planned_window(candidate)
    if planned is None:
        return float("inf")
    start, end = planned
    w0, w1 = window
    if w1 < start:
        return (start - w1).total_seconds()
    if w0 > end:
        return (w0 - end).total_seconds()
    return 0.0


def select_states_for_aircraft(
    candidates: list[dict], states: list[TrackState], now: datetime
) -> list[TrackState]:
    """Keep at most the best Volanta state per planned Dispatch flight.

    Volanta's logbook can contain several flights with the same callsign or
    flight number (e.g. two LX12 rotations in one day). Each planned flight
    receives only the state whose block window is closest to its planned
    window; exact completed logbook times win ties over provisional live
    observations.
    """
    if not candidates or not states:
        return []
    active_now = []
    for candidate in candidates:
        planned = _planned_window(candidate)
        if planned and (
            planned[0] - LIVE_LOOKBACK <= now <= planned[1] + LIVE_LOOKAHEAD
        ):
            active_now.append(candidate)

    best: dict[int, tuple[tuple, TrackState]] = {}
    for state in states:
        window = _state_window(state)
        reference = window if window is not None else (now, now)
        callsign = (state.callsign or "").strip().upper()
        digits = _flight_number_digits(state.flight_number)
        hits: list[tuple[float, dict]] = []
        if callsign or digits:
            for candidate in candidates:
                identity = (
                    bool(callsign)
                    and callsign_matches(candidate.get("callsign"), callsign)
                ) or (
                    bool(digits)
                    and digits in _flight_number_digits(candidate.get("flight_number"))
                )
                if not identity:
                    continue
                gap = _window_gap_seconds(candidate, reference)
                if gap <= MATCH_TOLERANCE_SEC:
                    hits.append((gap, candidate))
        elif len(active_now) == 1:
            candidate = active_now[0]
            hits.append((_window_gap_seconds(candidate, reference), candidate))
        if not hits:
            continue
        gap, candidate = min(
            hits, key=lambda hit: (hit[0], hit[1]["filed_etd_utc"], hit[1]["id"])
        )
        key = (gap, 0 if state.in_utc else 1, 0 if window is not None else 1)
        previous = best.get(candidate["id"])
        if previous is None or key < previous[0]:
            best[candidate["id"]] = (key, state)

    selected = [pair[1] for pair in best.values()]
    selected.sort(key=lambda s: s.out_utc or s.off_utc or s.in_utc or "")
    return selected


def _is_near_now(candidates: list[dict], now: datetime) -> bool:
    """True when one of this aircraft's flights could plausibly be live now."""
    for candidate in candidates:
        status = (candidate.get("track_status") or "").strip().lower()
        if status in LIVE_TRACK_STATUSES:
            return True
        try:
            filed = parse_iso(candidate["filed_etd_utc"])
            etd = parse_iso(candidate["etd_utc"])
            eta = parse_iso(candidate["eta_utc"])
        except Exception:  # noqa: BLE001
            continue
        start = min(filed, etd) - LIVE_LOOKBACK
        end = max(eta, etd) + LIVE_LOOKAHEAD
        if start <= now <= end:
            return True
    return False


class VolantaTracker(Tracker):
    """Follow YOUR sim flight using your Volanta logbook and live feed.

    Settings:
      - Volanta username (Settings -> Flight tracking -> Volanta; required)
      - optional Volanta API token for private/restricted flight history
    """

    name = "volanta"

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None
        self._cache: dict[str, tuple[float, object]] = {}
        self._obs: dict[str, dict] = {}

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=30, follow_redirects=True)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _fetch_json(
        self, base: str, path: str, token: str, *, ttl: float = CACHE_TTL_SEC
    ):
        url = f"{base}{path}"
        now = time.monotonic()
        cached = self._cache.get(url)
        if cached and now - cached[0] < ttl:
            return cached[1]
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            response = await self._http().get(url, headers=headers)
        except httpx.HTTPError as exc:
            raise TrackerError(f"Volanta request failed: {exc}") from exc
        if response.status_code >= 400:
            raise TrackerError(
                f"Volanta returned {response.status_code}: {response.text[:160]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise TrackerError("Volanta returned non-JSON") from exc
        self._cache[url] = (now, payload)
        return payload

    async def _user_id(self, base: str, username: str, token: str) -> str:
        try:
            profile = await self._fetch_json(
                base, f"/api/v1/Profiles/{quote(username, safe='')}", token, ttl=3600.0
            )
        except TrackerError as exc:
            if "returned 404" in str(exc):
                raise TrackerError(
                    f"Volanta user '{username}' was not found. Check the Volanta username in Settings."
                ) from exc
            raise
        user_id = profile.get("id") if isinstance(profile, dict) else None
        if not user_id:
            raise TrackerError(f"Volanta did not return a user id for '{username}'.")
        return str(user_id)

    def _airport_distance(
        self, conn: sqlite3.Connection, lat: float | None, lon: float | None, icao: str
    ) -> float | None:
        if lat is None or lon is None or not icao:
            return None
        airport = row(
            conn,
            "SELECT lat, lon FROM airport WHERE UPPER(icao) = ?",
            (str(icao).strip().upper(),),
        )
        if not airport or airport.get("lat") is None or airport.get("lon") is None:
            return None
        return _haversine_nm(lat, lon, float(airport["lat"]), float(airport["lon"]))

    def _classify_phase(
        self,
        conn: sqlite3.Connection,
        item: dict,
        prev_status: str | None,
    ) -> str:
        position = item.get("position") if isinstance(item.get("position"), dict) else {}
        on_ground = position.get("onGround")
        if on_ground is False:
            return "airborne"

        lat = _safe_float(position.get("latitude"))
        lon = _safe_float(position.get("longitude"))
        origin = str(item.get("originIcao") or "").strip().upper()
        dest = str(item.get("destinationIcao") or "").strip().upper()
        d_dest = self._airport_distance(conn, lat, lon, dest)
        d_origin = self._airport_distance(conn, lat, lon, origin)

        if on_ground is True or (on_ground is None and d_dest is not None and d_dest <= 12.0):
            if item.get("diversionAirportIcao"):
                return "landed"
            if d_dest is not None and d_dest <= 12.0 and (
                d_origin is None or d_dest < d_origin
            ):
                return "landed"
            if d_dest is not None and prev_status in ("airborne", "landed"):
                # A brief on-ground flag far from the destination is noise.
                return "landed" if d_dest <= 25.0 else "airborne"
            if d_dest is None and prev_status in ("airborne", "landed"):
                return "landed"
            speed = _safe_float(position.get("groundSpeed")) or 0.0
            return "taxi" if speed >= 2.0 else "boarding"

        speed = _safe_float(position.get("groundSpeed")) or 0.0
        altitude = _safe_float(position.get("altitude")) or 0.0
        if altitude > 500.0 or speed > 60.0:
            return "airborne"
        return "taxi" if speed >= 2.0 else "boarding"

    def _live_belongs_to_aircraft(
        self, item: dict, aircraft: dict, candidates: list[dict]
    ) -> bool:
        if normalize_reg(aircraft_registration(item)) == normalize_reg(aircraft.get("reg")):
            return True
        callsign = str(item.get("callsign") or "").strip().upper()
        digits = _flight_number_digits(item.get("flightNumber")) or _flight_number_digits(
            callsign
        )
        for candidate in candidates:
            if callsign and callsign_matches(candidate.get("callsign"), callsign):
                return True
            cand_digits = _flight_number_digits(
                candidate.get("flight_number")
            ) or _flight_number_digits(candidate.get("callsign"))
            if digits and cand_digits and digits == cand_digits:
                return True
        return False

    def _live_state(
        self, conn: sqlite3.Connection, item: dict, now: datetime
    ) -> TrackState:
        key = str(item.get("id") or item.get("callsign") or "volanta-live")
        if len(self._obs) > 200:
            self._obs.clear()
        obs = self._obs.setdefault(key, {})
        phase = self._classify_phase(conn, item, obs.get("status"))
        position = item.get("position") if isinstance(item.get("position"), dict) else {}
        observed = parse_time(position.get("time")) or parse_time(
            position.get("simZuluTime")
        ) or iso(now)

        # Provisional actuals from first observation; exact Volanta logbook
        # times replace them as soon as the flight is saved.
        if phase == "taxi":
            if not obs.get("out_utc") and not obs.get("seen_airborne"):
                obs["out_utc"] = observed
        elif phase == "airborne":
            obs["seen_airborne"] = True
            obs.setdefault("out_utc", observed)
            obs.setdefault("off_utc", observed)
        elif phase == "landed":
            obs["seen_airborne"] = True
            obs.setdefault("on_utc", observed)
        elif phase == "in_block":
            obs.setdefault("in_utc", observed)
        obs["status"] = phase
        times = {name: obs.get(name) for name in ("out_utc", "off_utc", "on_utc", "in_utc")}
        return normalize_live_item(item, phase=phase, observed_times=times)

    async def detect_live(
        self, conn: sqlite3.Connection, now: datetime
    ) -> dict | None:
        """The pilot's current sim flight from Volanta's live feed (not filed yet)."""
        username = runtime_settings.volanta_username(conn)
        if not username:
            return None
        token = runtime_settings.volanta_api_token(conn)
        base = runtime_settings.volanta_api_url(conn)
        try:
            feed = await self._fetch_json(base, "/api/v1/Flights/Volanta/Slim", token)
        except TrackerError:
            return None
        if not isinstance(feed, list):
            return None
        wanted = username.strip().lower()
        best = None
        best_key = None
        for item in feed:
            if not isinstance(item, dict):
                continue
            if str(item.get("networkUserName") or "").strip().lower() != wanted:
                continue
            origin = str(item.get("originIcao") or "").strip().upper()
            dest = str(item.get("destinationIcao") or "").strip().upper()
            if not (origin and dest):
                continue
            reg = str(aircraft_registration(item) or "").strip().upper()
            cs = str(item.get("callsign") or "").strip().upper()
            fn = str(item.get("flightNumber") or "").strip().upper()
            if not (fn or cs or reg):
                continue
            position = item.get("position") if isinstance(item.get("position"), dict) else {}
            on_ground = position.get("onGround")
            observed = str(position.get("time") or item.get("updatedAt") or "")
            key = (0 if on_ground is False else 1, observed)
            if best_key is not None and key <= best_key:
                continue
            best_key = key
            best = {
                "source": "volanta",
                "reg": reg,
                "callsign": cs,
                "flight_number": fn or cs or reg,
                "origin": origin,
                "dest": dest,
                "status": "airborne" if on_ground is False else "scheduled",
                "airborne": on_ground is False,
                "observed_at": observed or iso(now),
            }
        return best

    async def get_states(
        self, conn: sqlite3.Connection, aircraft: dict, now: datetime
    ) -> list[TrackState]:
        username = runtime_settings.volanta_username(conn)
        if not username:
            raise TrackerError(
                "Volanta username is not set. Open Settings, choose Volanta and enter "
                "your Volanta username so only YOUR sim flight is tracked."
            )
        token = runtime_settings.volanta_api_token(conn)
        base = runtime_settings.volanta_api_url(conn)

        user_id = await self._user_id(base, username, token)
        try:
            history = await self._fetch_json(
                base, f"/api/v1/Flights/user/{quote(user_id, safe='')}", token
            )
        except TrackerError as exc:
            if "returned 404" in str(exc):
                raise TrackerError(
                    f"Volanta flight history for '{username}' is not public. Add a "
                    "Volanta API token in Settings or make your flight history public."
                ) from exc
            raise

        candidates = rows(
            conn, "SELECT * FROM flight WHERE aircraft_id = ?", (aircraft["id"],)
        )
        states: list[TrackState] = []
        if _is_near_now(candidates, now):
            feed = await self._fetch_json(base, "/api/v1/Flights/Volanta/Slim", token)
            if isinstance(feed, list):
                wanted = username.strip().lower()
                for item in feed:
                    if not isinstance(item, dict):
                        continue
                    owner = str(item.get("networkUserName") or "").strip().lower()
                    if owner != wanted:
                        continue
                    if not self._live_belongs_to_aircraft(item, aircraft, candidates):
                        continue
                    state = self._live_state(conn, item, now)
                    if state is not None:
                        states.append(state)

        history_states: list[TrackState] = []
        if isinstance(history, list):
            for item in history:
                state = normalize_history_item(item)
                if state is not None:
                    history_states.append(state)
        # Oldest first so a newer completed flight wins over an older one.
        history_states.sort(key=lambda s: s.out_utc or s.off_utc or s.in_utc or "")
        states.extend(history_states)
        return select_states_for_aircraft(candidates, states, now)

from __future__ import annotations

import sqlite3
import time
from datetime import UTC, datetime

import httpx

from ..services import settings as runtime_settings
from ..services.times import iso
from .base import Tracker, TrackerError, TrackState, callsign_matches

# ELEVATEX public live feed (the data behind map.elevatex.app).
#   GET https://api.elevatex.app/live/elvtx-traffic.json  -> JSON array of active flights
# Also available per flight: /api/flight/{id}/details/public and /api/flight/{id}/positions.
#
# Observed item shape (2026-12):
#   aircraftRegistration, callsign, flightNumber, aircraftIcao, simulator,
#   userId, user {userId, username}, sessionId, completed, cancelled,
#   divertedAt, diversion,
#   origin / destination {icao, iata, name, timezone, ...},
#   aobt / atot / aldt / aibt   actual off-blocks, take-off, landing, in-blocks (ISO)
#   eobt / ctot / eldt / eibt   estimated off-blocks, take-off, landing, in-blocks
#   offBlocks / onBlocks        manual/other-mode timestamps (often null)
#   updatedAt, createdAt,
#   position {latitude, longitude, altitude, altitudeCalibrated [metres],
#             groundSpeed [m/s], heading, verticalSpeed [m/s], createdAt [epoch s]}
#
# The ElevateX user ID/username identifies YOUR account, so other pilots flying the same
# registration are ignored. Your sim registration may differ from the Dispatch aircraft
# (livery): the state is then narrowed to the flight selected in Dispatch by callsign
# (trailing-suffix tolerant, e.g. EDW215P == EDW215) or flight-number digits.
GROUND_STATUSES = ("scheduled", "taxi", "landed", "in_block")
M_TO_FT = 3.28084
MPS_TO_KT = 1.943844
MPS_TO_FPM = 196.8504


def _round(value, digits: int = 1) -> float | None:
    if value is None:
        return None
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


def _parse_time(value) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:  # milliseconds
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


def _items(payload) -> list[dict]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("data", "flights", "results", "items"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        if payload.get("id") or payload.get("callsign"):
            return [payload]
    return []


def _matches_user(item: dict, wanted: str) -> bool:
    wanted_norm = wanted.strip().lower()
    if not wanted_norm:
        return True
    user = item.get("user") if isinstance(item.get("user"), dict) else {}
    candidates = (
        item.get("userId"),
        user.get("userId"),
        user.get("username"),
        item.get("username"),
    )
    return any(
        str(value).strip().lower() == wanted_norm
        for value in candidates
        if value not in (None, "")
    )


def _derive_status(item: dict, out, off, on, inb) -> str:
    if item.get("cancelled"):
        return "cancelled"
    if item.get("divertedAt") or item.get("diversion"):
        return "diverted"
    if inb or item.get("completed"):
        return "in_block"
    if on:
        return "landed"
    if off:
        return "airborne"
    if out:
        return "taxi"
    return "scheduled"


def normalize_payload(
    payload,
    aircraft: dict | None = None,
    user_id: str | None = None,
    *,
    allow_reg_mismatch: bool = False,
) -> list[TrackState]:
    """Turn ElevateX feed JSON (or one flight object) into TrackStates."""
    states: list[TrackState] = []
    for item in _items(payload):
        aircraft_obj = item.get("aircraft") if isinstance(item.get("aircraft"), dict) else {}
        reg = item.get("aircraftRegistration") or aircraft_obj.get("registration")
        # When the ElevateX account is configured it uniquely identifies this pilot, so we
        # do NOT require the sim registration to match the Dispatch airframe (a different
        # livery/registration in MSFS still reports the same pilot's live flight). The
        # tracker adapter then keeps a mismatched-reg state only when its callsign/flight
        # number matches a filed flight on the requested aircraft.
        if aircraft and not (user_id and allow_reg_mismatch):
            if not reg or str(reg).strip().upper() != aircraft["reg"].strip().upper():
                continue
        if user_id and not _matches_user(item, user_id):
            continue

        out = _parse_time(item.get("aobt") or item.get("offBlocks"))
        off = _parse_time(item.get("atot"))
        on = _parse_time(item.get("aldt"))
        inb = _parse_time(item.get("aibt") or item.get("onBlocks"))
        eobt = _parse_time(item.get("eobt") or item.get("ctot"))
        # Stale arrival timestamps (aldt/aibt) can be left on the feed entry from a
        # previous leg while the aircraft is still boarding. Without any departure
        # evidence (aobt/offBlocks or atot), an "arrival" that is before the scheduled
        # off-blocks time cannot belong to this flight -> treat it as scheduled.
        if not out and not off and eobt and (on or inb):
            try:
                eobt_dt = datetime.fromisoformat(eobt.replace("Z", "+00:00"))
                arrivals = [datetime.fromisoformat(t.replace("Z", "+00:00")) for t in (on, inb) if t]
                if arrivals and max(arrivals) <= eobt_dt:
                    on = None
                    inb = None
            except ValueError:
                pass
        # Same idea once off-blocks exist: a landing/in-block timestamp at or before
        # the actual departure cannot belong to this flight (leftover previous leg).
        if (out or off) and (on or inb):
            try:
                departures = [datetime.fromisoformat(t.replace("Z", "+00:00")) for t in (out, off) if t]
                earliest_dep = min(departures) if departures else None
                if earliest_dep is not None:
                    if on and datetime.fromisoformat(on.replace("Z", "+00:00")) <= earliest_dep:
                        on = None
                    if inb and datetime.fromisoformat(inb.replace("Z", "+00:00")) <= earliest_dep:
                        inb = None
            except ValueError:
                pass
        status = _derive_status(item, out, off, on, inb)

        position = item.get("position") if isinstance(item.get("position"), dict) else {}
        lat = lon = alt_ft = None
        if position.get("latitude") is not None and position.get("longitude") is not None:
            try:
                lat = float(position["latitude"])
                lon = float(position["longitude"])
            except (TypeError, ValueError):
                lat = lon = None
        if position.get("altitude") is not None:
            try:
                # The feed reports altitude in metres.
                alt_ft = int(round(float(position["altitude"]) * M_TO_FT))
            except (TypeError, ValueError):
                alt_ft = None
        # Live flight indications (all optional; units converted from the feed's SI values).
        gs_raw = _round(position.get("groundSpeed"))
        vs_raw = _round(position.get("verticalSpeed"))
        wind_raw = _round(position.get("windSpeed"))
        ground_speed_kt = round(gs_raw * MPS_TO_KT) if gs_raw is not None else None
        vertical_speed_fpm = round(vs_raw * MPS_TO_FPM) if vs_raw is not None else None
        wind_speed_kt = round(wind_raw * MPS_TO_KT) if wind_raw is not None else None
        heading_deg = _round(position.get("heading"))
        wind_dir_deg = _round(position.get("windDirection"))
        temperature_c = _round(position.get("temperature"))
        xpdr = position.get("xpdr")
        transponder = str(int(xpdr)).zfill(4) if isinstance(xpdr, (int, float)) and xpdr else (
            str(xpdr).strip() if xpdr not in (None, "") else None
        )

        delay_min = None
        if out and eobt:
            try:
                delta = datetime.fromisoformat(out.replace("Z", "+00:00")) - datetime.fromisoformat(
                    eobt.replace("Z", "+00:00")
                )
                delay_min = max(0, int(round(delta.total_seconds() / 60)))
            except ValueError:
                delay_min = None

        observed = _parse_time(item.get("updatedAt")) or _parse_time(position.get("createdAt"))
        states.append(
            TrackState(
                reg=str(reg).strip() if reg else None,
                callsign=(str(item.get("callsign") or "").strip() or None),
                flight_number=(str(item.get("flightNumber") or "").strip() or None),
                status=status,
                out_utc=out,
                off_utc=off,
                on_utc=on,
                in_utc=inb,
                lat=lat,
                lon=lon,
                alt_ft=alt_ft,
                ground_speed_kt=ground_speed_kt,
                heading_deg=heading_deg,
                vertical_speed_fpm=vertical_speed_fpm,
                wind_dir_deg=wind_dir_deg,
                wind_speed_kt=wind_speed_kt,
                temperature_c=temperature_c,
                transponder=transponder,
                est_on_utc=_parse_time(item.get("eldt")),
                est_in_utc=_parse_time(item.get("eibt")),
                on_ground=status in GROUND_STATUSES,
                delay_min=delay_min,
                observed_at=observed,
                source="elevatex",
                raw=item,
            )
        )
    return states


class ElevateXTracker(Tracker):
    """Tracks YOUR sim flight from the ElevateX public live traffic feed.

    Settings:
      - ElevateX user ID or username (Settings -> ElevateX; required, so other
        pilots flying the same registration are ignored)
      - feed URL and optional bearer token (Settings / env), defaulting to the
        public feed at https://api.elevatex.app/live/elvtx-traffic.json
    """

    name = "elevatex"

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None
        self._parse_backoff_until = 0.0
        self._parse_backoff_msg = ""

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=20, follow_redirects=True)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def detect_live(
        self, conn: sqlite3.Connection, now: datetime
    ) -> dict | None:
        """The pilot's current sim flight from the live feed, even if not filed yet.

        Used by the filing form to offer "Live flight detected - autofill?". The ElevateX
        user ID identifies the pilot; nothing is applied to any flight here.
        """
        user_id = runtime_settings.elevatex_user_id(conn)
        if not user_id:
            return None
        headers = {"Accept": "application/json"}
        api_key = runtime_settings.elevatex_api_key(conn)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        try:
            response = await self._http().get(
                runtime_settings.elevatex_url(conn), headers=headers
            )
        except httpx.HTTPError:
            return None
        if response.status_code >= 400:
            return None
        try:
            payload = response.json()
        except ValueError:
            return None
        best = None
        best_key = None
        for item in _items(payload):
            if not _matches_user(item, user_id):
                continue
            if item.get("completed") or item.get("cancelled"):
                continue
            origin = item.get("origin") if isinstance(item.get("origin"), dict) else {}
            dest = item.get("destination") if isinstance(item.get("destination"), dict) else {}
            o_icao = str(origin.get("icao") or "").strip().upper()
            d_icao = str(dest.get("icao") or "").strip().upper()
            aircraft_obj = item.get("aircraft") if isinstance(item.get("aircraft"), dict) else {}
            reg = str(
                item.get("aircraftRegistration") or aircraft_obj.get("registration") or ""
            ).strip().upper()
            cs = str(item.get("callsign") or "").strip().upper()
            fn = str(item.get("flightNumber") or "").strip().upper()
            if not (o_icao and d_icao and (fn or cs or reg)):
                continue
            out = _parse_time(item.get("aobt") or item.get("offBlocks"))
            off = _parse_time(item.get("atot"))
            on = _parse_time(item.get("aldt"))
            inb = _parse_time(item.get("aibt") or item.get("onBlocks"))
            status = _derive_status(item, out, off, on, inb)
            updated = _parse_time(item.get("updatedAt")) or ""
            key = (0 if (off or out) else 1, updated)
            if best_key is not None and key <= best_key:
                continue
            best_key = key
            best = {
                "source": "elevatex",
                "reg": reg,
                "callsign": cs,
                "flight_number": fn or cs or reg,
                "origin": o_icao,
                "dest": d_icao,
                "status": status,
                "airborne": bool(off) or status == "airborne",
                "observed_at": updated or iso(now),
            }
        return best

    async def get_states(
        self, conn: sqlite3.Connection, aircraft: dict, now: datetime
    ) -> list[TrackState]:
        user_id = runtime_settings.elevatex_user_id(conn)
        if not user_id:
            raise TrackerError(
                "ElevateX user ID is not set. Open Settings and enter your ElevateX "
                "user ID (or username) so only YOUR sim flight is tracked."
            )

        headers = {"Accept": "application/json"}
        api_key = runtime_settings.elevatex_api_key(conn)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if time.monotonic() < self._parse_backoff_until:
            raise TrackerError(self._parse_backoff_msg or "ElevateX returned non-JSON")
        try:
            response = await self._http().get(
                runtime_settings.elevatex_url(conn), headers=headers
            )
        except httpx.HTTPError as exc:
            raise TrackerError(f"ElevateX request failed: {exc}") from exc

        if response.status_code >= 400:
            raise TrackerError(
                f"ElevateX returned {response.status_code}: {response.text[:160]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            # The public feed occasionally emits truncated/non-JSON data; back off briefly
            # instead of retrying the same bad response every second.
            self._parse_backoff_msg = "ElevateX returned non-JSON"
            self._parse_backoff_until = time.monotonic() + 15.0
            raise TrackerError(self._parse_backoff_msg) from exc
        self._parse_backoff_until = 0.0
        self._parse_backoff_msg = ""

        # With an ElevateX user ID configured, keep the pilot's states and narrow them to
        # this aircraft: exact registration match, OR (when the sim registration differs)
        # a callsign / exact flight number matching one of this aircraft's filed flights.
        states = normalize_payload(
            payload, aircraft, user_id, allow_reg_mismatch=bool(user_id)
        )
        if user_id and states:
            flights = [
                dict(r)
                for r in conn.execute(
                    "SELECT flight_number, callsign FROM flight WHERE aircraft_id = ?",
                    (aircraft["id"],),
                ).fetchall()
            ]

            def _digits(value) -> str:
                return "".join(ch for ch in str(value or "") if ch.isdigit())

            def _belongs(state: TrackState) -> bool:
                ac_reg = str(aircraft.get("reg") or "").strip().upper()
                if not state.reg or str(state.reg).strip().upper() == ac_reg:
                    return True
                cs = str(state.callsign or "").strip().upper()
                digits = _digits(state.flight_number) or _digits(cs)
                for f in flights:
                    if cs and callsign_matches(cs, f.get("callsign")):
                        return True
                    f_digits = _digits(f.get("flight_number")) or _digits(f.get("callsign"))
                    if digits and f_digits and digits == f_digits:
                        return True
                return False

            states = [state for state in states if _belongs(state)]
        if not states and user_id:
            items = _items(payload)
            if items and not any(_matches_user(item, user_id) for item in items):
                raise TrackerError(
                    f"ElevateX user ID not found: '{user_id}' is not in the live feed. "
                    "Check your ElevateX user ID or username in Settings."
                )
        for state in states:
            if not state.observed_at:
                state.observed_at = iso(now)
        return states

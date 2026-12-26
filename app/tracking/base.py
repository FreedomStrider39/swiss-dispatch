from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime


class TrackerError(RuntimeError):
    """The live tracker failed or is not configured."""


def _alnum(value) -> str:
    return "".join(ch for ch in str(value or "").upper() if ch.isalnum())


_CALLSIGN_RE = re.compile(r"^([A-Z]*)(\d+)([A-Z]*)$")


def callsign_matches(a, b) -> bool:
    """True when two callsigns identify the same flight.

    Tolerates a trailing letter suffix on one side (e.g. EDW215P vs EDW215, SWR1022P vs
    SWR1022, common in ElevateX/Volanta live feeds) and separators: the airline prefix
    and digit group must both be equal; only trailing suffix letters may differ.
    """
    na, nb = _alnum(a), _alnum(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    pa = _CALLSIGN_RE.match(na)
    pb = _CALLSIGN_RE.match(nb)
    if not pa or not pb:
        return False
    return pa.group(1) == pb.group(1) and pa.group(2) == pb.group(2)


@dataclass
class TrackState:
    """Normalized state of YOUR sim flight, from any tracker."""

    reg: str | None = None
    callsign: str | None = None
    flight_number: str | None = None
    status: str | None = None  # scheduled | boarding | taxi | airborne | landed | in_block
    out_utc: str | None = None
    off_utc: str | None = None
    on_utc: str | None = None
    in_utc: str | None = None
    lat: float | None = None
    lon: float | None = None
    alt_ft: int | None = None
    ground_speed_kt: float | None = None
    heading_deg: float | None = None
    vertical_speed_fpm: float | None = None
    wind_dir_deg: float | None = None
    wind_speed_kt: float | None = None
    temperature_c: float | None = None
    transponder: str | None = None
    # Tracker's own ETA estimates (ElevateX eldt/eibt), when the feed provides them.
    est_on_utc: str | None = None
    est_in_utc: str | None = None
    on_ground: bool | None = None
    delay_min: int | None = None
    observed_at: str | None = None
    source: str = "base"
    raw: dict = field(default_factory=dict)


class Tracker:
    name = "base"

    async def get_states(
        self, conn: sqlite3.Connection, aircraft: dict, now: datetime
    ) -> list[TrackState]:
        raise NotImplementedError

    async def aclose(self) -> None:
        return None


_instances: dict[str, Tracker] = {}
SUPPORTED_TRACKERS = ("elevatex", "volanta")


def get_tracker(name: str = "elevatex") -> Tracker:
    """Return the selected tracker adapter (``elevatex`` or ``volanta``)."""
    key = (name or "elevatex").strip().lower()
    if key not in SUPPORTED_TRACKERS:
        key = "elevatex"
    if key not in _instances:
        if key == "volanta":
            from .volanta import VolantaTracker

            _instances[key] = VolantaTracker()
        else:
            from .elevatex import ElevateXTracker

            _instances[key] = ElevateXTracker()
    return _instances[key]


def reset_trackers() -> None:
    """Drop cached tracker instances (settings changed / tests)."""
    _instances.clear()

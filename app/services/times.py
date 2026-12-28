from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc

DEFAULT_MILESTONES = [
    {"code": "OFP", "label": "OFP review & release", "offset_min": -60},
    {"code": "BOARD", "label": "Boarding", "offset_min": -35},
    {"code": "CLOSE", "label": "Doors closed", "offset_min": -10},
    {"code": "PUSH", "label": "Pushback", "offset_min": 0},
]

# ``gsx_offset_min`` is kept in settings for backwards compatibility with existing installs,
# but Boarding is now a single milestone (no duplicate "GSX boarding" row).
MILESTONE_SETTING_KEYS = {
    "OFP": "ofp_offset_min",
    "BOARD": "boarding_offset_min",
    "CLOSE": "close_offset_min",
    "PUSH": "push_offset_min",
}


def now_utc() -> datetime:
    """Corrected UTC now (follows network time when the PC clock is wrong)."""
    try:
        from . import clock

        return clock.now()
    except Exception:  # noqa: BLE001 - fall back to the raw system clock
        return datetime.now(UTC)


def parse_iso(value) -> datetime:
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def minutes_between(start, end) -> int:
    return int(round((parse_iso(end) - parse_iso(start)).total_seconds() / 60))


def local_to_utc(day: date, hhmm: str, tz: str) -> datetime:
    hour, minute = (int(part) for part in hhmm.split(":"))
    local = datetime(day.year, day.month, day.day, hour, minute, tzinfo=ZoneInfo(tz))
    return local.astimezone(UTC)


def today_in(tz: str, now: datetime | None = None) -> date:
    return (now or now_utc()).astimezone(ZoneInfo(tz)).date()


def hhmm_local(value, tz: str) -> str:
    return parse_iso(value).astimezone(ZoneInfo(tz)).strftime("%H:%M")


def iso_local(value, tz: str) -> str:
    return parse_iso(value).astimezone(ZoneInfo(tz)).isoformat(timespec="minutes")


def default_milestones() -> list[dict]:
    return [dict(item) for item in DEFAULT_MILESTONES]


def milestones_from_settings(settings: dict) -> list[dict]:
    out = []
    for item in DEFAULT_MILESTONES:
        key = MILESTONE_SETTING_KEYS[item["code"]]
        try:
            offset = int(settings.get(key, item["offset_min"]))
        except (TypeError, ValueError):
            offset = item["offset_min"]
        out.append({**item, "offset_min": offset})
    return out


def milestone_rows(etd_utc, milestones: list[dict], now: datetime | None = None) -> list[dict]:
    now = now or now_utc()
    etd = parse_iso(etd_utc)
    rows = []
    next_seen = False
    for item in sorted(milestones, key=lambda m: int(m["offset_min"])):
        at = etd + timedelta(minutes=int(item["offset_min"]))
        if at <= now:
            state = "done"
        elif not next_seen:
            state = "next"
            next_seen = True
        else:
            state = "pending"
        rows.append(
            {
                "code": item["code"],
                "label": item["label"],
                "offset_min": int(item["offset_min"]),
                "at_utc": iso(at),
                "state": state,
            }
        )
    return rows


def countdown(
    etd_utc,
    eta_utc,
    milestones: list[dict],
    now: datetime | None = None,
) -> dict:
    now = now or now_utc()
    etd = parse_iso(etd_utc)
    eta = parse_iso(eta_utc)
    items = milestone_rows(etd, milestones, now)
    nxt = next((m for m in items if m["state"] == "next"), None)
    if now < etd:
        phase = "pre_departure"
    elif now < eta:
        phase = "airborne"
    else:
        phase = "arrived"
    return {
        "now_utc": iso(now),
        "etd_utc": iso(etd),
        "eta_utc": iso(eta),
        "seconds_to_etd": int((etd - now).total_seconds()),
        "seconds_to_eta": int((eta - now).total_seconds()),
        "next": nxt,
        "phase": phase,
        "milestones": items,
    }

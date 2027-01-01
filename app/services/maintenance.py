"""Periodic aircraft maintenance planning for the SWISS fleet.

Tracks flight hours, landings and the due state of the four recurring checks
(weekly, A, C, D) per airframe.  Implements the dispatch rules:

* Warn when a check has 10 % or less of its interval remaining.
* Block filing a flight if a check would run out before landing.
* Release with a warning when little time is left to reach the maintenance base
  after landing.
* After the last leg home, booking a check takes the aircraft out of public
  service until the check is done and the aircraft is flown home.
* Finishing a check resets the smaller ones (D→C/A/weekly, C→A/weekly, A→weekly).

Check intervals and narrow/wide timeouts are defined per aircraft type family.
Weekly and A checks are performed at the home bases (Zurich LSZH / Geneva LSGG);
C and D checks at the type's maintenance base.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from ..db import row, rows
from .times import iso, now_utc, parse_iso

CHECK_TYPES = ("weekly", "a", "c", "d")

# Smaller checks reset when a larger one is completed.
SMALLER_CHECKS: dict[str, tuple[str, ...]] = {
    "d": ("c", "a", "weekly"),
    "c": ("a", "weekly"),
    "a": ("weekly",),
    "weekly": (),
}

# 10 % remaining triggers a warning on every check.
WARN_PCT = 0.10

# ---------------------------------------------------------------------------
# Check intervals by aircraft type family (ICAO type code → interval data)
# ---------------------------------------------------------------------------
# A check: flight-hours interval (by type).
A_CHECK_FH: dict[str, float] = {
    # A220 family
    "BCS1": 850, "BCS2": 850, "BCS3": 850,
    # A320 / A321 family
    "A318": 750, "A319": 750, "A320": 750, "A321": 750,
    "A20N": 750, "A21N": 750,
    # A330 family
    "A332": 800, "A333": 800, "A338": 800, "A339": 800,
    # A340 family
    "A342": 800, "A343": 800, "A345": 800, "A346": 800,
    # A350 family
    "A359": 1200, "A35K": 1200,
    # 777 family
    "B772": 1000, "B77L": 1000, "B773": 1000, "B77W": 1000,
    # Q400
    "DH8D": 600,
    # RJ100 family (Helvetic)
    "E190": 500, "E195": 500, "E290": 500, "E295": 500,
}

# C check: flight-hours interval (None = calendar-based).
C_CHECK_FH: dict[str, float | None] = {
    "BCS1": 8500, "BCS2": 8500, "BCS3": 8500,   # A220 → 8,500 FH
    "DH8D": 6000,                                 # Q400 → 6,000 FH
}

# C check: calendar interval in months (None = flight-hours based).
C_CHECK_MONTHS: dict[str, int | None] = {
    "A318": 36, "A319": 36, "A320": 36, "A321": 36,
    "A20N": 36, "A21N": 36,
    "A332": 36, "A333": 36, "A338": 36, "A339": 36,
    "A342": 24, "A343": 24, "A345": 24, "A346": 24,
    "A359": 36, "A35K": 36,
    "B772": 36, "B77L": 36, "B773": 36, "B77W": 36,
    "E190": 24, "E195": 24, "E290": 24, "E295": 24,
}

# D check: ~8 years.
D_CHECK_DAYS = 8 * 365  # 2,920 days

# Weekly: every 8 days.
WEEKLY_DAYS = 8

# Narrow / wide remaining-time thresholds.
# Narrow = block threshold (flight not released if less would remain).
# Wide   = warning threshold (release with warning if less would remain).
# For FH-based checks these are flight hours; for day-based checks they are
# timedelta values.
NARROW: dict[str, timedelta | float] = {
    "weekly": timedelta(hours=3),
    "a": 8.0,        # flight hours
    "c": timedelta(days=10),
    "d": timedelta(weeks=4),
}
WIDE: dict[str, timedelta | float] = {
    "weekly": timedelta(hours=4),
    "a": 12.0,       # flight hours
    "c": timedelta(days=21),
    "d": timedelta(weeks=6),
}

# Maintenance base (ICAO) for C and D checks, by aircraft type family.
# Weekly and A checks are done at the home bases (LSZH / LSGG) and are not
# listed here.  Helvetic (OAW) aircraft go to Zurich.
C_D_BASE_ICAO: dict[str, str] = {
    "BCS1": "EHBK", "BCS2": "EHBK", "BCS3": "EHBK",     # A220 → Maastricht
    "A318": "LMML", "A319": "LMML", "A320": "LMML", "A321": "LMML",
    "A20N": "LMML", "A21N": "LMML",                      # A320/A321 → Malta
    "A332": "VHHH", "A333": "VHHH", "A338": "VHHH", "A339": "VHHH",
    "A342": "VHHH", "A343": "VHHH", "A345": "VHHH", "A346": "VHHH",
    "A359": "VHHH", "A35K": "VHHH",                      # A330/A340/A350/777 → Hong Kong
    "B772": "VHHH", "B77L": "VHHH", "B773": "VHHH", "B77W": "VHHH",
    "DH8D": "LZIB",                                       # Q400 → Bratislava
    "E190": "EGSH", "E195": "EGSH", "E290": "EGSH", "E295": "EGSH",  # RJ100 → Norwich
}
HELVETIC_BASE_ICAO = "LSZH"

# Short-haul types that may use Geneva (LSGG) for weekly/A line checks.
# Zurich (LSZH) does all aircraft; Geneva only handles these types.
GENEVA_TYPES: set[str] = {
    "A318", "A319", "A320", "A321", "A20N", "A21N",   # A320 family
    "BCS1", "BCS2", "BCS3",                             # A220 short-haul
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def check_interval(check_type: str, type_icao: str | None) -> dict[str, Any]:
    """Return the interval definition for a check type on a given aircraft type.

    Keys: ``hours`` (float or None), ``days`` (int or None),
    ``months`` (int or None).  Exactly one is meaningful per check type.
    """
    t = (type_icao or "").upper()
    if check_type == "weekly":
        return {"hours": None, "days": WEEKLY_DAYS, "months": None}
    if check_type == "a":
        return {"hours": A_CHECK_FH.get(t), "days": None, "months": None}
    if check_type == "c":
        fh = C_CHECK_FH.get(t)
        months = C_CHECK_MONTHS.get(t)
        if fh is not None:
            return {"hours": fh, "days": None, "months": None}
        if months is not None:
            # Calendar months → days (average month length) for due-date maths.
            return {"hours": None, "days": int(round(months * 30.4375)), "months": months}
        return {"hours": None, "days": None, "months": None}
    if check_type == "d":
        return {"hours": None, "days": D_CHECK_DAYS, "months": None}
    return {"hours": None, "days": None, "months": None}


def _parse_dt(value: Any) -> Any:
    if value is None or value == "":
        return None
    try:
        return parse_iso(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Check initialisation for a new aircraft
# ---------------------------------------------------------------------------


def init_checks_for_aircraft(conn, aircraft_id: int, type_icao: str | None,
                             now: Any = None) -> None:
    """Insert a due-state row for each of the four checks on a new aircraft."""
    now = now or now_utc()
    for check_type in CHECK_TYPES:
        interval = check_interval(check_type, type_icao)
        due_utc = None
        due_fh = None
        if interval["days"] is not None:
            due_utc = iso(now + timedelta(days=interval["days"]))
        if interval["hours"] is not None:
            due_fh = interval["hours"]
        conn.execute(
            """INSERT OR IGNORE INTO aircraft_check
               (aircraft_id, check_type, interval_hours, interval_days,
                last_done_fh, last_done_landings, due_utc, due_fh, updated_at)
               VALUES (?, ?, ?, ?, 0, 0, ?, ?, ?)""",
            (aircraft_id, check_type,
             interval["hours"], interval["days"],
             due_utc, due_fh, iso(now)),
        )


def ensure_checks(conn, aircraft_id: int, type_icao: str | None,
                  now: Any = None) -> None:
    """Make sure every check type has a row for this aircraft (backfill for old fleets)."""
    existing = {
        r["check_type"]
        for r in rows(conn, "SELECT check_type FROM aircraft_check WHERE aircraft_id = ?",
                      (aircraft_id,))
    }
    missing = [t for t in CHECK_TYPES if t not in existing]
    if missing:
        now = now or now_utc()
        for check_type in missing:
            interval = check_interval(check_type, type_icao)
            due_utc = iso(now + timedelta(days=interval["days"])) if interval["days"] is not None else None
            due_fh = interval["hours"]
            conn.execute(
                """INSERT OR IGNORE INTO aircraft_check
                   (aircraft_id, check_type, interval_hours, interval_days,
                    last_done_fh, last_done_landings, due_utc, due_fh, updated_at)
                   VALUES (?, ?, ?, ?, 0, 0, ?, ?, ?)""",
                (aircraft_id, check_type, interval["hours"], interval["days"],
                 due_utc, due_fh, iso(now)),
            )
        conn.commit()


def _fetch_check(conn, aircraft_id: int, check_type: str) -> dict | None:
    return row(
        conn,
        """SELECT ac.*, a.type_icao
           FROM aircraft_check ac
           JOIN aircraft a ON a.id = ac.aircraft_id
           WHERE ac.aircraft_id = ? AND ac.check_type = ?
           ORDER BY ac.id DESC LIMIT 1""",
        (aircraft_id, check_type),
    )


def all_checks(conn, aircraft_id: int, airline_icao: str | None = None,
               now: Any = None) -> list[dict]:
    ac = row(conn, "SELECT flight_hours, landings, type_icao FROM aircraft WHERE id = ?",
             (aircraft_id,))
    if not ac:
        return []
    total_fh = float(ac["flight_hours"] or 0)
    total_landings = int(ac["landings"] or 0)
    type_icao = ac["type_icao"]
    ensure_checks(conn, aircraft_id, type_icao)
    checks = rows(
        conn,
        """SELECT * FROM aircraft_check WHERE aircraft_id = ? ORDER BY
           CASE check_type WHEN 'weekly' THEN 0 WHEN 'a' THEN 1
                           WHEN 'c' THEN 2 WHEN 'd' THEN 3 ELSE 4 END""",
        (aircraft_id,),
    )
    now = now or now_utc()
    out = [_check_status(dict(c), type_icao, total_fh, total_landings, now)
           for c in checks]
    usage = None
    for c in out:
        c["locations"] = check_locations(c["check_type"], type_icao, airline_icao)
        c["location_modes"] = check_location_modes(c["check_type"], type_icao, airline_icao)
        c["est_due_utc"] = None
        if c.get("due_utc") is None and c.get("remaining_fh") is not None:
            # Flight-hour checks have no calendar due date: project one from recent
            # utilisation so checks/deliveries can be ordered chronologically.
            if usage is None:
                usage = fh_per_day(conn, aircraft_id, now)
            if usage > 0:
                days = max(0.0, float(c["remaining_fh"]) / usage)
                c["est_due_utc"] = iso(now + timedelta(days=days))
    return out


# ---------------------------------------------------------------------------
# Check status computation
# ---------------------------------------------------------------------------


def _check_status(c: dict, type_icao: str | None, total_fh: float,
                  total_landings: int, now: Any) -> dict:
    check_type = c["check_type"]
    interval = check_interval(check_type, type_icao)
    last_done = _parse_dt(c.get("last_done_utc"))
    last_fh = float(c.get("last_done_fh") or 0)
    last_landings = int(c.get("last_done_landings") or 0)

    fh_since = total_fh - last_fh
    landings_since = total_landings - last_landings

    remaining_td: Any = None
    remaining_fh: float | None = None
    pct_remaining: float | None = None

    due_utc = _parse_dt(c.get("due_utc"))
    due_fh_raw = c.get("due_fh")
    due_fh = (
        float(due_fh_raw)
        if due_fh_raw is not None and interval["hours"] is not None
        else None
    )

    if due_utc is not None:
        remaining_td = due_utc - now
        if interval["days"] and interval["days"] > 0:
            pct_days = max(0.0, min(1.0,
                remaining_td.total_seconds() / (interval["days"] * 86400.0)))
            pct_remaining = pct_days if pct_remaining is None else min(pct_remaining, pct_days)

    if due_fh is not None:
        remaining_fh = due_fh - total_fh
        if interval["hours"] and interval["hours"] > 0:
            pct_fh = max(0.0, min(1.0, remaining_fh / interval["hours"]))
            pct_remaining = pct_fh if pct_remaining is None else min(pct_remaining, pct_fh)

    expired = False
    critical = False
    warning = False
    if remaining_td is not None and remaining_td.total_seconds() <= 0:
        expired = True
    if remaining_fh is not None and remaining_fh <= 0:
        expired = True

    if not expired:
        narrow = NARROW.get(check_type)
        wide = WIDE.get(check_type)
        if remaining_td is not None and isinstance(narrow, timedelta):
            if remaining_td <= narrow:
                critical = True
            elif remaining_td <= wide:
                warning = True
        if remaining_fh is not None and isinstance(narrow, (int, float)):
            if remaining_fh <= narrow:
                critical = True
            elif remaining_fh <= wide:
                warning = True
        if pct_remaining is not None and pct_remaining <= WARN_PCT:
            warning = True

    status = "expired" if expired else ("critical" if critical else
                                         ("warning" if warning else "ok"))

    return {
        "check_type": check_type,
        "status": status,
        "expired": expired,
        "critical": critical,
        "warning": warning,
        "pct_remaining": round(pct_remaining * 100, 1) if pct_remaining is not None else None,
        "remaining_seconds": round(remaining_td.total_seconds(), 1)
        if remaining_td is not None else None,
        "remaining_fh": round(remaining_fh, 1) if remaining_fh is not None else None,
        "fh_since": round(fh_since, 1),
        "landings_since": landings_since,
        "last_done_utc": c.get("last_done_utc"),
        "due_utc": c.get("due_utc"),
        "due_fh": due_fh,
        "interval_hours": interval["hours"],
        "interval_days": interval["days"],
        "interval_months": interval["months"],
    }


# ---------------------------------------------------------------------------
# Flight impact: would filing this flight breach any check?
# ---------------------------------------------------------------------------


def flight_would_expire_check(conn, aircraft_id: int, block_min: int,
                              now: Any = None) -> dict[str, Any]:
    """Assess whether a flight of ``block_min`` minutes would breach any check.

    Returns ``{"blocked": bool, "warning": bool, "checks": [...]}``.
    A flight is blocked if any check would expire (reach 0 or below) before
    landing, or would drop into the narrow (block) threshold.
    """
    now = now or now_utc()
    checks = all_checks(conn, aircraft_id, now=now)
    blocked = False
    warning = False
    block_hours = block_min / 60.0
    block_td = timedelta(minutes=block_min)

    for c in checks:
        remaining_fh = c.get("remaining_fh")
        remaining_sec = c.get("remaining_seconds")
        block_sec = block_min * 60.0

        new_remaining_fh = (remaining_fh - block_hours) if remaining_fh is not None else None
        new_remaining_sec = (remaining_sec - block_sec) if remaining_sec is not None else None

        will_expire = False
        will_critical = False
        will_warning = c.get("warning", False)

        if new_remaining_fh is not None and new_remaining_fh <= 0:
            will_expire = True
        if new_remaining_sec is not None and new_remaining_sec <= 0:
            will_expire = True

        if not will_expire:
            narrow = NARROW.get(c["check_type"])
            wide = WIDE.get(c["check_type"])
            if new_remaining_sec is not None and isinstance(narrow, timedelta):
                if new_remaining_sec <= narrow.total_seconds():
                    will_critical = True
                elif new_remaining_sec <= wide.total_seconds():
                    will_warning = True
            if new_remaining_fh is not None and isinstance(narrow, (int, float)):
                if new_remaining_fh <= narrow:
                    will_critical = True
                elif new_remaining_fh <= wide:
                    will_warning = True

        if will_expire or will_critical:
            blocked = True
        if will_warning:
            warning = True

        c["post_flight"] = {
            "expire": will_expire,
            "critical": will_critical,
            "warning": will_warning,
            "remaining_fh_after": round(new_remaining_fh, 1)
            if new_remaining_fh is not None else None,
            "remaining_seconds_after": round(new_remaining_sec, 1)
            if new_remaining_sec is not None else None,
        }

    return {"blocked": blocked, "warning": warning, "checks": checks}


# ---------------------------------------------------------------------------
# Completing a check
# ---------------------------------------------------------------------------


def complete_check(conn, aircraft_id: int, check_type: str,
                   now: Any = None) -> dict[str, Any]:
    """Record that ``check_type`` has been completed for ``aircraft_id``.

    Resets the check's due point to now + interval, and resets the smaller
    checks (per ``SMALLER_CHECKS``).
    """
    if check_type not in CHECK_TYPES:
        raise ValueError(f"Unknown check type: {check_type}")
    now = now or now_utc()
    arow = row(conn, "SELECT type_icao, flight_hours, landings FROM aircraft WHERE id = ?",
               (aircraft_id,))
    if not arow:
        raise ValueError(f"Unknown aircraft id {aircraft_id}")
    type_icao = arow["type_icao"]
    total_fh = float(arow["flight_hours"] or 0)
    total_landings = int(arow["landings"] or 0)

    interval = check_interval(check_type, type_icao)
    due_utc = None
    due_fh = None
    if interval["days"] is not None:
        due_utc = iso(now + timedelta(days=interval["days"]))
    if interval["hours"] is not None:
        due_fh = total_fh + interval["hours"]

    conn.execute(
        """INSERT INTO aircraft_check
           (aircraft_id, check_type, interval_hours, interval_days,
            last_done_utc, last_done_fh, last_done_landings,
            due_utc, due_fh, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(aircraft_id, check_type) DO UPDATE SET
            interval_hours = excluded.interval_hours,
            interval_days = excluded.interval_days,
            last_done_utc = excluded.last_done_utc,
            last_done_fh = excluded.last_done_fh,
            last_done_landings = excluded.last_done_landings,
            due_utc = excluded.due_utc,
            due_fh = excluded.due_fh,
            updated_at = excluded.updated_at""",
        (aircraft_id, check_type,
         interval["hours"], interval["days"],
         iso(now), total_fh, total_landings,
         due_utc, due_fh, iso(now)),
    )

    # Reset smaller checks.
    for smaller in SMALLER_CHECKS.get(check_type, ()):
        _reset_check(conn, aircraft_id, smaller, total_fh, total_landings, now)

    conn.commit()
    return {"ok": True, "check_type": check_type, "completed_at": iso(now)}


def _reset_check(conn, aircraft_id: int, check_type: str, total_fh: float,
                 total_landings: int, now: Any) -> None:
    """Reset a smaller check to its full interval from now.

    The baseline (last done) is set to the current airframe totals so the
    "since last check" figures start again from zero.
    """
    arow = row(conn, "SELECT type_icao FROM aircraft WHERE id = ?", (aircraft_id,))
    interval = check_interval(check_type, arow["type_icao"] if arow else None)
    due_utc = iso(now + timedelta(days=interval["days"])) if interval["days"] is not None else None
    due_fh = (total_fh + interval["hours"]) if interval["hours"] is not None else None
    conn.execute(
        """INSERT INTO aircraft_check
           (aircraft_id, check_type, interval_hours, interval_days,
            last_done_utc, last_done_fh, last_done_landings,
            due_utc, due_fh, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(aircraft_id, check_type) DO UPDATE SET
            interval_hours = excluded.interval_hours,
            interval_days = excluded.interval_days,
            last_done_utc = excluded.last_done_utc,
            last_done_fh = excluded.last_done_fh,
            last_done_landings = excluded.last_done_landings,
            due_utc = excluded.due_utc,
            due_fh = excluded.due_fh,
            updated_at = excluded.updated_at""",
        (aircraft_id, check_type,
         interval["hours"], interval["days"],
         iso(now), total_fh, total_landings,
         due_utc, due_fh, iso(now)),
    )


# ---------------------------------------------------------------------------
# Flight hours / landings accrual
# ---------------------------------------------------------------------------


def accrue_flight(conn, aircraft_id: int, block_min: int, landings: int = 1,
                  now: Any = None) -> None:
    """Add flight hours and landings to an aircraft after a completed flight."""
    now = now or now_utc()
    block_hours = block_min / 60.0
    conn.execute(
        """UPDATE aircraft
           SET flight_hours = flight_hours + ?,
               landings = landings + ?
           WHERE id = ?""",
        (block_hours, landings, aircraft_id),
    )
    conn.commit()


def flight_block_minutes(rec: dict) -> int:
    """Block minutes of a flight: actual out→in when both are known, else filed block."""
    try:
        if rec.get("actual_out_utc") and rec.get("actual_in_utc"):
            mins = int(round(
                (parse_iso(rec["actual_in_utc"]) - parse_iso(rec["actual_out_utc"]))
                .total_seconds() / 60.0
            ))
            if mins > 0:
                return mins
    except (TypeError, ValueError):
        pass
    try:
        return max(0, int(rec.get("block_min") or 0))
    except (TypeError, ValueError):
        return 0


def accrue_completed_flight(conn, flight_id: int, now: Any = None) -> bool:
    """Credit a completed flight to its airframe's maintenance totals exactly once.

    Several code paths mark a flight completed ("Complete now", GSX deboarding,
    tracker actuals, cloud sync).  The ``flight.maintenance_accrued`` flag makes
    this idempotent so hours and landings are never counted twice.
    Returns True when the aircraft was credited.
    """
    from . import flights as flights_service
    from . import opsmeta

    now = now or now_utc()
    rec = row(conn, "SELECT * FROM flight WHERE id = ?", (flight_id,))
    if not rec or int(rec.get("maintenance_accrued") or 0):
        return False
    if opsmeta.is_cancelled(rec.get("simbrief_params_json")):
        return False
    try:
        status = flights_service._flight_status(now, rec)
    except (TypeError, ValueError, KeyError):
        return False
    if status != "completed":
        return False
    block_min = flight_block_minutes(rec)
    conn.execute("UPDATE flight SET maintenance_accrued = 1 WHERE id = ?", (flight_id,))
    if block_min > 0:
        conn.execute(
            """UPDATE aircraft
               SET flight_hours = flight_hours + ?,
                   landings = landings + 1
               WHERE id = ?""",
            (block_min / 60.0, rec["aircraft_id"]),
        )
    conn.commit()
    return True


def sync_completed_flight_accruals(conn, aircraft_id: int | None = None,
                                   now: Any = None) -> int:
    """Credit every completed flight not yet accrued (backfill + missed paths)."""
    now = now or now_utc()
    sql = "SELECT id FROM flight WHERE COALESCE(maintenance_accrued, 0) = 0"
    params: tuple = ()
    if aircraft_id is not None:
        sql += " AND aircraft_id = ?"
        params = (aircraft_id,)
    credited = 0
    for r in rows(conn, sql, params):
        try:
            if accrue_completed_flight(conn, r["id"], now):
                credited += 1
        except (TypeError, ValueError, KeyError):
            continue
    return credited


# ---------------------------------------------------------------------------
# Maintenance base lookup
# ---------------------------------------------------------------------------


def maintenance_base_icao(type_icao: str | None, airline_icao: str | None = None) -> str | None:
    """Return the ICAO code of the C/D maintenance base for a type.

    Helvetic (OAW) aircraft go to Zurich.
    """
    t = (type_icao or "").upper()
    if airline_icao and airline_icao.upper() == "OAW":
        return HELVETIC_BASE_ICAO
    return C_D_BASE_ICAO.get(t)


def check_locations(check_type: str, type_icao: str | None,
                    airline_icao: str | None = None) -> list[str]:
    """Where a given check can be carried out.

    Weekly and A line checks: Zurich (LSZH) for every aircraft; Geneva (LSGG)
    additionally for the A320 family and A220 short-haul types.
    C and D checks: the type's C/D base (Helvetic → Zurich).
    """
    t = (type_icao or "").upper()
    if check_type in ("weekly", "a"):
        locations = ["LSZH"]
        if t in GENEVA_TYPES:
            locations.append("LSGG")
        return locations
    base = maintenance_base_icao(type_icao, airline_icao)
    return [base] if base else []


def check_location_modes(check_type: str, type_icao: str | None,
                         airline_icao: str | None = None) -> list[dict]:
    """How each allowed station is reached for this check.

    ``normal`` — the airline serves the station, so a normal scheduled flight
    can be flown and the aircraft is stopped for maintenance on arrival.
    ``ferry`` — the station is not on the airline's network; the aircraft has
    to be positioned there on an empty ferry flight.
    """
    from .network import is_served
    out: list[dict] = []
    for icao in check_locations(check_type, type_icao, airline_icao):
        served = is_served(icao, airline_icao)
        out.append({"icao": icao, "mode": "normal" if served else "ferry", "served": served})
    return out


# ---------------------------------------------------------------------------
# Swap planner — deliveries timed for the day another aircraft comes out
# ---------------------------------------------------------------------------

# Aircraft may be sent in early (up to this many days before the due date) to
# make a swap with the aircraft coming out that day.
EARLY_SWAP_MAX_DAYS = 60

# Time out of service for the heavy checks, in days: (narrow-body, wide-body).
CHECK_DURATION_DAYS: dict[str, tuple[int, int]] = {
    "c": (10, 21),   # C check: 10 days narrow / 21 days wide
    "d": (28, 42),   # D check: 4 weeks narrow / 6 weeks wide
}

BASE_NAMES: dict[str, str] = {
    "LSZH": "Zurich", "LSGG": "Geneva", "EHBK": "Maastricht", "LMML": "Malta",
    "VHHH": "Hong Kong", "LZIB": "Bratislava", "EGSH": "Norwich",
}


def check_duration_days(check_type: str, category: str | None) -> int | None:
    """Days out of service for a C/D check, by airframe width (narrow / wide)."""
    pair = CHECK_DURATION_DAYS.get(check_type)
    if not pair:
        return None
    wide = (category or "").lower() == "heavy"
    return pair[1] if wide else pair[0]


def fh_per_day(conn, aircraft_id: int, now: datetime | None = None,
               window_days: int = 90) -> float:
    """Recent flight-hour utilisation of one airframe (FH per day, last ``window_days``)."""
    now = now or now_utc()
    since = iso(now - timedelta(days=window_days))
    recs = rows(
        conn,
        """SELECT block_min, actual_out_utc, actual_in_utc
           FROM flight
           WHERE aircraft_id = ? AND actual_in_utc IS NOT NULL AND actual_in_utc >= ?""",
        (aircraft_id, since),
    )
    hours = 0.0
    for r in recs:
        try:
            if r.get("actual_out_utc") and r.get("actual_in_utc"):
                hours += max(0.0, (parse_iso(r["actual_in_utc"]) - parse_iso(r["actual_out_utc"]))
                             .total_seconds() / 3600.0)
            else:
                hours += float(r.get("block_min") or 0) / 60.0
        except (TypeError, ValueError):
            continue
    return hours / window_days if hours > 0 else 0.0


def estimated_due_date(conn, aircraft_id: int, check: dict,
                       now: datetime | None = None) -> tuple[date | None, str | None]:
    """Due date of a check: calendar due date, or FH-based projected from utilisation.

    Returns ``(date, basis)`` where basis is ``"calendar"``, ``"utilisation"`` or None.
    """
    now = now or now_utc()
    if check.get("due_utc"):
        dt = _parse_dt(check.get("due_utc"))
        if dt is not None:
            return dt.date(), "calendar"
    if check.get("due_fh") is not None and check.get("remaining_fh") is not None:
        usage = fh_per_day(conn, aircraft_id, now)
        if usage > 0:
            days = max(0.0, float(check["remaining_fh"]) / usage)
            return (now + timedelta(days=days)).date(), "utilisation"
    return None, None


def assignments_for_plan(conn) -> dict[tuple[str, str], dict]:
    """Pilot assignments for maintenance deliveries: (reg, check_type) -> assignment."""
    out: dict[tuple[str, str], dict] = {}
    try:
        recs = rows(
            conn,
            "SELECT aircraft_reg, check_type, user_id, user_name, assigned_at "
            "FROM maintenance_assignment",
        )
    except Exception:  # noqa: BLE001 - table may not exist on a very old DB
        return out
    for r in recs:
        out[(str(r["aircraft_reg"]).upper(), r["check_type"])] = {
            "user_id": r.get("user_id") or "",
            "user_name": r.get("user_name") or "",
            "assigned_at": r.get("assigned_at"),
        }
    return out


def set_assignment(conn, reg: str, check_type: str, user_id: str | None = None,
                   user_name: str | None = None, now: Any = None) -> dict:
    """Assign (or clear) the pilot for an aircraft's next maintenance delivery.

    Keyed by aircraft registration + check type.  An empty ``user_name`` clears
    the assignment.
    """
    if check_type not in CHECK_TYPES:
        raise ValueError(f"Unknown check type: {check_type}")
    clean_reg = str(reg or "").strip().upper()
    ac = row(conn, "SELECT id FROM aircraft WHERE UPPER(reg) = ?", (clean_reg,))
    if not ac:
        raise LookupError(f"Unknown registration: {clean_reg}")
    now = now or now_utc()
    name = " ".join(str(user_name or "").split())[:80]
    if not name:
        conn.execute(
            "DELETE FROM maintenance_assignment WHERE aircraft_reg = ? AND check_type = ?",
            (clean_reg, check_type),
        )
        conn.commit()
        return {"reg": clean_reg, "check_type": check_type, "user_id": "",
                "user_name": "", "assigned_at": None}
    uid = str(user_id or "").strip()[:64]
    conn.execute(
        """INSERT INTO maintenance_assignment
           (aircraft_reg, check_type, user_id, user_name, assigned_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(aircraft_reg, check_type) DO UPDATE SET
             user_id = excluded.user_id,
             user_name = excluded.user_name,
             assigned_at = excluded.assigned_at""",
        (clean_reg, check_type, uid, name, iso(now)),
    )
    conn.commit()
    return {"reg": clean_reg, "check_type": check_type, "user_id": uid,
            "user_name": name, "assigned_at": iso(now)}


def aircraft_is_active(conn, aircraft_id: int, now: datetime | None = None) -> bool:
    """Active (not idle) = at least one live, upcoming or completed flight on file."""
    from . import flights as flights_service
    from . import opsmeta
    now = now or now_utc()
    for rec in rows(conn, "SELECT * FROM flight WHERE aircraft_id = ?", (aircraft_id,)):
        if opsmeta.is_cancelled(rec.get("simbrief_params_json")):
            continue
        try:
            if flights_service._flight_status(now, rec) in ("upcoming", "live", "completed"):
                return True
        except (TypeError, ValueError, KeyError):
            continue
    return False


def activate_schedule(conn, aircraft_id: int, now: datetime | None = None) -> None:
    """Fresh maintenance baseline for a previously idle aircraft entering service.

    Idle aircraft don't count down their checks.  When one is filed for its first
    flight, the schedule starts from that moment instead of being overdue from
    when the airframe was parked.
    """
    now = now or now_utc()
    arow = row(conn, "SELECT type_icao, flight_hours, landings FROM aircraft WHERE id = ?",
               (aircraft_id,))
    if not arow:
        return
    type_icao = arow["type_icao"]
    total_fh = float(arow["flight_hours"] or 0)
    total_landings = int(arow["landings"] or 0)
    for check_type in CHECK_TYPES:
        interval = check_interval(check_type, type_icao)
        due_utc = iso(now + timedelta(days=interval["days"])) if interval["days"] is not None else None
        due_fh = (total_fh + interval["hours"]) if interval["hours"] is not None else None
        conn.execute(
            """INSERT INTO aircraft_check
               (aircraft_id, check_type, interval_hours, interval_days,
                last_done_utc, last_done_fh, last_done_landings,
                due_utc, due_fh, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(aircraft_id, check_type) DO UPDATE SET
                interval_hours = excluded.interval_hours,
                interval_days = excluded.interval_days,
                last_done_utc = excluded.last_done_utc,
                last_done_fh = excluded.last_done_fh,
                last_done_landings = excluded.last_done_landings,
                due_utc = excluded.due_utc,
                due_fh = excluded.due_fh,
                updated_at = excluded.updated_at""",
            (aircraft_id, check_type, interval["hours"], interval["days"],
             iso(now), total_fh, total_landings, due_utc, due_fh, iso(now)),
        )
    conn.commit()


def _active_aircraft_ids(conn, now: datetime) -> set[int]:
    """Aircraft that are not idle: at least one live, upcoming or completed flight."""
    from . import flights as flights_service
    from . import opsmeta
    active: set[int] = set()
    for rec in rows(conn, "SELECT * FROM flight"):
        if opsmeta.is_cancelled(rec.get("simbrief_params_json")):
            continue
        try:
            status = flights_service._flight_status(now, rec)
        except (TypeError, ValueError, KeyError):
            continue
        if status in ("upcoming", "live", "completed"):
            active.add(rec["aircraft_id"])
    return active


def plan_swaps(conn, now: datetime | None = None) -> dict:
    """Plan maintenance deliveries, pairing each with the day another aircraft comes out.

    Works backwards from the C/D due dates, **per maintenance base**:

    * an aircraft is never sent late (go-in on or before its due date);
    * it may go up to ``EARLY_SWAP_MAX_DAYS`` early to make a swap;
    * if the dates are too far apart, there is no swap and the crew deadhead
      home.

    Output: groups per base, each with a list of chains (maintenance periods).  Each
    row has the due date, go-in/out dates, hangar duration, early days and
    the swap links (``brings_home`` / ``flies_home_with``).
    """
    now = now or now_utc()
    today = now.date()
    # Make sure completed flights have been credited before planning.
    sync_completed_flight_accruals(conn, now=now)
    aircraft = rows(
        conn,
        """SELECT ac.id, ac.reg, ac.type_icao, ac.category, al.icao AS airline_icao
           FROM aircraft ac JOIN airline al ON al.id = ac.airline_id
           WHERE ac.active = 1 ORDER BY ac.reg""",
    )
    planned: list[dict] = []
    skipped: list[dict] = []
    active_ids = _active_aircraft_ids(conn, now)
    for a in aircraft:
        if a["id"] not in active_ids:
            skipped.append({"reg": a["reg"], "reason": "Idle aircraft"})
            continue
        checks = all_checks(conn, a["id"], a.get("airline_icao"))
        candidates: list[dict] = []
        for c in checks:
            if c["check_type"] not in ("c", "d"):
                continue
            due_date, basis = estimated_due_date(conn, a["id"], c, now)
            if due_date is None:
                continue
            duration = check_duration_days(c["check_type"], a.get("category"))
            locs = c.get("locations") or []
            base = locs[0] if locs else None
            if not base or not duration:
                continue
            candidates.append({
                "reg": a["reg"], "type_icao": a["type_icao"], "category": a.get("category"),
                "check_type": c["check_type"], "check_name": f"{c['check_type'].upper()} check",
                "status": c["status"], "due_date": due_date, "due_basis": basis,
                "duration_days": duration, "base": base,
            })
        if not candidates:
            skipped.append({"reg": a["reg"], "reason": "No C/D check with an estimable due date"})
            continue
        candidates.sort(key=lambda x: (x["due_date"], x["check_type"]))
        planned.append(candidates[0])

    by_base: dict[str, list[dict]] = {}
    for item in planned:
        by_base.setdefault(item["base"], []).append(item)

    out_groups: list[dict] = []
    assigned = assignments_for_plan(conn)
    for base, members in sorted(by_base.items()):
        members.sort(key=lambda x: (x["due_date"], x["reg"]))
        # Walk backwards from the latest due date.
        chains: list[list[dict]] = []
        current: list[dict] = []
        nxt: dict | None = None
        for m in reversed(members):
            if nxt is None:
                m["go_in"] = m["due_date"]
                m["early_days"] = 0
            else:
                candidate = nxt["go_in"] - timedelta(days=m["duration_days"])
                early = (m["due_date"] - candidate).days
                if candidate <= m["due_date"] and early <= EARLY_SWAP_MAX_DAYS:
                    m["go_in"] = candidate
                    m["early_days"] = max(0, early)
                else:
                    # Too far apart: close the current chain, start a new one on the due date.
                    m["go_in"] = m["due_date"]
                    m["early_days"] = 0
                    chains.append(current)
                    current = []
            m["out"] = m["go_in"] + timedelta(days=m["duration_days"])
            current.append(m)
            nxt = m
        if current:
            chains.append(current)

        normalised: list[list[dict]] = [list(reversed(ch)) for ch in chains if ch]
        normalised.sort(key=lambda ch: (ch[0]["go_in"], ch[0]["reg"]))
        out_chains: list[list[dict]] = []
        for ch in normalised:
            out_rows: list[dict] = []
            for i, m in enumerate(ch):
                prev_m = ch[i - 1] if i > 0 else None
                next_m = ch[i + 1] if i + 1 < len(ch) else None
                assignment = assigned.get((str(m["reg"]).upper(), m["check_type"])) or {}
                out_rows.append({
                    "reg": m["reg"],
                    "type_icao": m["type_icao"],
                    "category": m["category"],
                    "check_type": m["check_type"],
                    "check_name": m["check_name"],
                    "status": m["status"],
                    "due_date": m["due_date"].isoformat(),
                    "due_basis": m["due_basis"],
                    "go_in_date": m["go_in"].isoformat(),
                    "out_date": m["out"].isoformat(),
                    "duration_days": m["duration_days"],
                    "early_days": m["early_days"],
                    "overdue": bool(m["due_date"] < today),
                    # Pilot assigned to fly this aircraft in for its check.
                    "assigned_to": assignment.get("user_name") or None,
                    "assigned_user_id": assignment.get("user_id") or None,
                    # The aircraft coming OUT on this aircraft's go-in date: the crew
                    # fly it home after delivering this one (None → crew deadhead).
                    "brings_home": prev_m["reg"] if prev_m else None,
                    # The aircraft delivered on this aircraft's out date: the crew
                    # bring this one home (None → nothing goes in that day).
                    "flies_home_with": next_m["reg"] if next_m else None,
                })
            out_chains.append(out_rows)
        out_groups.append({
            "base": base,
            "base_name": BASE_NAMES.get(base, base),
            "aircraft_count": len(members),
            "chains": out_chains,
        })

    return {
        "as_of": iso(now),
        "early_limit_days": EARLY_SWAP_MAX_DAYS,
        "groups": out_groups,
        "skipped": skipped,
    }

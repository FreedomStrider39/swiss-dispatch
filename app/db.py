from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from . import config

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

# Tables from the old co-flight / timetable design. They are dropped when an
# older dispatch.db is opened so the manual-filing schema is clean.
_LEGACY_CHILD_FIRST = (
    "track_snapshot",
    "plan_event",
    "planned_milestone",
    "ofp",
    "delay_event",
    "planned_flight",
    "leg_times",
    "leg",
    "reg_day_cache",
    "schedule_template",
    "maint_window",
)
_LEGACY_SETTING_KEYS = ("source", "aerodatabox_api_key", "aerodatabox_provider", "auto_chain")

# SimBrief-style plan fields added after the manual-filing pivot; existing
# dispatch.db files get them through ALTER TABLE on startup.
_FLIGHT_EXTRA_COLUMNS = (
    ("route", "TEXT"),
    ("alternate_icao", "TEXT"),
    ("flight_level", "TEXT"),
    ("cost_index", "TEXT"),
    ("pax", "INTEGER"),
    ("simbrief_params_json", "TEXT"),
    ("cloud_id", "TEXT"),
    ("owner_id", "TEXT"),
    ("owner_name", "TEXT"),
    ("released_at_utc", "TEXT"),
    ("released_by", "TEXT"),
    ("release_signature", "TEXT"),
    ("dep_gate", "TEXT"),
    ("arr_gate", "TEXT"),
    ("gate_source", "TEXT"),
    ("gate_ref", "TEXT"),
    ("deboarding_required", "INTEGER NOT NULL DEFAULT 0"),
    ("deboarding_done_utc", "TEXT"),
    ("maintenance_accrued", "INTEGER NOT NULL DEFAULT 0"),
)

_AIRPORT_EXTRA_COLUMNS = (
    ("elevation_ft", "INTEGER"),
    ("airport_type", "TEXT"),
    ("scheduled_service", "INTEGER NOT NULL DEFAULT 0"),
)

_AIRCRAFT_EXTRA_COLUMNS = (
    ("category", "TEXT NOT NULL DEFAULT 'medium'"),
    ("flight_hours", "REAL NOT NULL DEFAULT 0"),
    ("landings", "INTEGER NOT NULL DEFAULT 0"),
    ("maint_location", "TEXT"),
    ("location_override", "TEXT"),
)

_TRACK_EXTRA_COLUMNS = (
    ("speed_kt", "REAL"),
    ("vs_fpm", "REAL"),
    ("heading_deg", "REAL"),
    ("wind_dir_deg", "REAL"),
    ("wind_speed_kt", "REAL"),
    ("oat_c", "REAL"),
)


def _ensure_columns(conn: sqlite3.Connection) -> None:
    columns = {record[1] for record in conn.execute("PRAGMA table_info(flight)")}
    for name, ddl in _FLIGHT_EXTRA_COLUMNS:
        if name not in columns:
            conn.execute(f"ALTER TABLE flight ADD COLUMN {name} {ddl}")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_flight_cloud_id "
        "ON flight (cloud_id) WHERE cloud_id IS NOT NULL"
    )
    airport_columns = {record[1] for record in conn.execute("PRAGMA table_info(airport)")}
    for name, ddl in _AIRPORT_EXTRA_COLUMNS:
        if name not in airport_columns:
            conn.execute(f"ALTER TABLE airport ADD COLUMN {name} {ddl}")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_airport_scheduled "
        "ON airport (scheduled_service, airport_type)"
    )
    aircraft_columns = {record[1] for record in conn.execute("PRAGMA table_info(aircraft)")}
    for name, ddl in _AIRCRAFT_EXTRA_COLUMNS:
        if name not in aircraft_columns:
            conn.execute(f"ALTER TABLE aircraft ADD COLUMN {name} {ddl}")
    track_columns = {record[1] for record in conn.execute("PRAGMA table_info(track_snapshot)")}
    for name, ddl in _TRACK_EXTRA_COLUMNS:
        if name not in track_columns:
            conn.execute(f"ALTER TABLE track_snapshot ADD COLUMN {name} {ddl}")


def connect() -> sqlite3.Connection:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    except sqlite3.OperationalError:
        pass
    return conn


@contextmanager
def session() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _migrate_from_coflight(conn: sqlite3.Connection) -> None:
    """Drop tables from the old real-world timetable design if present."""
    snapshot_cols = {
        record[1] for record in conn.execute("PRAGMA table_info(track_snapshot)")
    }
    legacy_snapshot = bool(snapshot_cols) and "flight_id" not in snapshot_cols
    for table in _LEGACY_CHILD_FIRST:
        if table == "track_snapshot" and snapshot_cols and not legacy_snapshot:
            continue
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    if legacy_snapshot:
        # Recreate track_snapshot with the new schema.
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    placeholders = ",".join("?" for _ in _LEGACY_SETTING_KEYS)
    conn.execute(
        f"DELETE FROM settings WHERE key IN ({placeholders})", _LEGACY_SETTING_KEYS
    )


def init_db() -> None:
    with session() as conn:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        _migrate_from_coflight(conn)
        _ensure_columns(conn)
        from .seed import seed

        seed(conn)
        # Keep SQLite's query planner statistics current after schema/data changes.
        try:
            conn.execute("PRAGMA optimize")
        except sqlite3.OperationalError:
            pass


def rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params)]


def row(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> dict | None:
    found = conn.execute(sql, params).fetchone()
    return dict(found) if found else None


def setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    found = row(conn, "SELECT value FROM settings WHERE key = ?", (key,))
    return found["value"] if found else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )

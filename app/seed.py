from __future__ import annotations

import gzip
import json
import sqlite3
from functools import lru_cache
from pathlib import Path

from .swiss_fleet import AIRLINES

DATA_PATH = Path(__file__).with_name("data") / "airports.json.gz"
AIRPORT_DATA_KEY = "airport_data_version"
AIRFRAMES_PATH = Path(__file__).with_name("data") / "airframes.json.gz"
AIRFRAME_DATA_KEY = "airframe_data_version"
FLEET_SEEDED_KEY = "fleet_seed_version"
FLEET_SEED_VERSION = "4"

SETTINGS = {
    "ofp_offset_min": "-60",
    "gsx_offset_min": "-35",
    "boarding_offset_min": "-35",
    "close_offset_min": "-10",
    "push_offset_min": "0",
}


@lru_cache(maxsize=1)
def load_airport_data() -> dict:
    with gzip.open(DATA_PATH, "rt", encoding="utf-8") as handle:
        return json.load(handle)


@lru_cache(maxsize=1)
def load_airframe_data() -> dict:
    with gzip.open(AIRFRAMES_PATH, "rt", encoding="utf-8") as handle:
        return json.load(handle)


_AIRFRAME_COLUMNS = (
    "reg",
    "icao24",
    "manufacturer",
    "model",
    "type_icao",
    "msn",
    "line_number",
    "operator",
    "operator_icao",
    "owner",
    "registered",
    "built",
    "first_flight",
    "engines",
    "aircraft_type",
    "country",
    "photo_url",
    "photo_thumb_url",
    "photo_credit",
    "photo_page_url",
)


def _seed_airframes(conn: sqlite3.Connection, data: dict) -> None:
    airframes = data.get("airframes") or []
    source = str(data.get("source") or "OpenSky Network")
    placeholders = ", ".join("?" for _ in _AIRFRAME_COLUMNS) + ", ?"
    updates = ",\n".join(
        f"{col} = COALESCE(NULLIF(excluded.{col}, ''), airframe_db.{col})"
        for col in _AIRFRAME_COLUMNS
        if col != "reg"
    )
    conn.executemany(
        f"""INSERT INTO airframe_db ({", ".join(_AIRFRAME_COLUMNS)}, source)
            VALUES ({placeholders})
            ON CONFLICT(reg) DO UPDATE SET
              {updates},
              source = CASE
                WHEN airframe_db.source IS NULL OR airframe_db.source = ''
                     OR airframe_db.source = excluded.source
                THEN excluded.source ELSE airframe_db.source END""",
        [
            tuple(str(item.get(col) or "") for col in _AIRFRAME_COLUMNS)
            + (str(item.get("source") or source),)
            for item in airframes
        ],
    )


def _seed_airports(conn: sqlite3.Connection, data: dict) -> None:
    airport_rows = data.get("airports") or []
    conn.executemany(
        """INSERT INTO airport
           (icao, iata, name, city, country, lat, lon, tz, elevation_ft,
            airport_type, scheduled_service, max_taxi_out, max_taxi_in)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 20, 10)
           ON CONFLICT(icao) DO UPDATE SET
             iata = excluded.iata,
             name = excluded.name,
             city = excluded.city,
             country = excluded.country,
             lat = excluded.lat,
             lon = excluded.lon,
             tz = excluded.tz,
             elevation_ft = excluded.elevation_ft,
             airport_type = excluded.airport_type,
             scheduled_service = excluded.scheduled_service""",
        [
            (
                row[0],
                row[1] or None,
                row[2],
                row[3] or None,
                row[4] or None,
                row[5],
                row[6],
                row[7],
                row[8],
                row[9],
                int(row[10] or 0),
            )
            for row in airport_rows
        ],
    )

    airport_ids = {
        record[0]: record[1] for record in conn.execute("SELECT icao, id FROM airport")
    }
    conn.execute("DELETE FROM runway")
    runway_rows = []
    for icao, runways in (data.get("runways") or {}).items():
        airport_id = airport_ids.get(icao)
        if airport_id is None:
            continue
        for runway in runways:
            le, he, length, width, surface, lighted, le_heading, he_heading = runway
            runway_rows.append(
                (
                    airport_id,
                    le or None,
                    he or None,
                    length,
                    width,
                    surface,
                    int(lighted or 0),
                    0,
                    le_heading,
                    he_heading,
                )
            )
    conn.executemany(
        """INSERT OR IGNORE INTO runway
           (airport_id, le_ident, he_ident, length_ft, width_ft, surface,
            lighted, closed, le_heading_deg, he_heading_deg)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        runway_rows,
    )


def seed(conn: sqlite3.Connection) -> None:
    data = load_airport_data()
    airport_rows = data.get("airports") or []
    stored_version = conn.execute(
        "SELECT value FROM settings WHERE key = ?", (AIRPORT_DATA_KEY,)
    ).fetchone()
    airport_count = conn.execute("SELECT COUNT(*) FROM airport").fetchone()[0]
    runway_count = conn.execute("SELECT COUNT(*) FROM runway").fetchone()[0]
    needs_airports = (
        not stored_version
        or stored_version[0] != str(data.get("version") or "")
        or airport_count < len(airport_rows)
        or (bool(data.get("runways")) and runway_count == 0)
    )
    if needs_airports:
        _seed_airports(conn, data)
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (AIRPORT_DATA_KEY, str(data.get("version") or "")),
        )

    airframe_data = load_airframe_data()
    airframe_rows = airframe_data.get("airframes") or []
    stored_airframe_version = conn.execute(
        "SELECT value FROM settings WHERE key = ?", (AIRFRAME_DATA_KEY,)
    ).fetchone()
    airframe_count = conn.execute("SELECT COUNT(*) FROM airframe_db").fetchone()[0]
    needs_airframes = (
        not stored_airframe_version
        or stored_airframe_version[0] != str(airframe_data.get("version") or "")
        or airframe_count < len(airframe_rows)
    )
    if needs_airframes and airframe_rows:
        _seed_airframes(conn, airframe_data)
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (AIRFRAME_DATA_KEY, str(airframe_data.get("version") or "")),
        )

    airline_ids: dict[str, int] = {}
    for airline in AIRLINES:
        conn.execute(
            """INSERT INTO airline (icao, iata, name, callsign, home_base, turn_min, cost_index, load_factor)
               VALUES (?, ?, ?, ?, ?, 45, '25', 0.85)
               ON CONFLICT(icao) DO UPDATE SET
                 iata = excluded.iata,
                 name = excluded.name,
                 callsign = excluded.callsign,
                 home_base = excluded.home_base,
                 turn_min = excluded.turn_min""",
            (
                airline["icao"], airline["iata"], airline["name"],
                airline["callsign"], airline["home_base"],
            ),
        )
        airline_ids[airline["icao"]] = conn.execute(
            "SELECT id FROM airline WHERE icao = ?", (airline["icao"],)
        ).fetchone()[0]

    # Seed the combined SWISS / Edelweiss / Helvetic / Chair fleet once per fleet-data
    # version. After that the fleet belongs to the pilots: edits (gap, category,
    # notes) and removals must survive restarts. Existing rows are never
    # overwritten here.
    fleet_seeded = conn.execute(
        "SELECT value FROM settings WHERE key = ?", (FLEET_SEEDED_KEY,)
    ).fetchone()
    if not fleet_seeded or fleet_seeded[0] != FLEET_SEED_VERSION:
        for airline in AIRLINES:
            airline_id = airline_ids[airline["icao"]]
            for reg, type_icao, type_name, min_turn, category in airline["fleet"]:
                hex_row = conn.execute(
                    "SELECT icao24 FROM airframe_db WHERE reg = ?", (reg,)
                ).fetchone()
                icao24 = (hex_row[0] if hex_row and hex_row[0] else None)
                conn.execute(
                    """INSERT INTO aircraft
                       (airline_id, reg, icao24, type_icao, type_name, min_turn, category)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(reg) DO UPDATE SET
                         airline_id = COALESCE(aircraft.airline_id, excluded.airline_id),
                         icao24 = COALESCE(NULLIF(aircraft.icao24, ''), excluded.icao24)""",
                    (airline_id, reg, icao24, type_icao, type_name, min_turn, category),
                )
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (FLEET_SEEDED_KEY, FLEET_SEED_VERSION),
        )

    for key, value in SETTINGS.items():
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO NOTHING",
            (key, value),
        )

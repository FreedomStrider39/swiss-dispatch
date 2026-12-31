-- Dispatch schema. Times are UTC ISO-8601 strings unless noted.

PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS airline (
    id          INTEGER PRIMARY KEY,
    icao        TEXT NOT NULL UNIQUE,
    iata        TEXT,
    name        TEXT NOT NULL,
    callsign    TEXT,
    home_base   TEXT,
    turn_min    INTEGER NOT NULL DEFAULT 35,
    cost_index  TEXT NOT NULL DEFAULT '25',
    load_factor REAL NOT NULL DEFAULT 0.85
);

CREATE TABLE IF NOT EXISTS airport (
    id           INTEGER PRIMARY KEY,
    icao         TEXT NOT NULL UNIQUE,
    iata         TEXT,
    name         TEXT,
    city         TEXT,
    country      TEXT,
    lat          REAL,
    lon          REAL,
    tz           TEXT NOT NULL DEFAULT 'UTC',
    elevation_ft INTEGER,
    airport_type TEXT,
    scheduled_service INTEGER NOT NULL DEFAULT 0,
    max_taxi_out INTEGER NOT NULL DEFAULT 20,
    max_taxi_in  INTEGER NOT NULL DEFAULT 10,
    curfew_start TEXT,
    curfew_end   TEXT
);

CREATE TABLE IF NOT EXISTS runway (
    id              INTEGER PRIMARY KEY,
    airport_id      INTEGER NOT NULL REFERENCES airport(id) ON DELETE CASCADE,
    le_ident        TEXT,
    he_ident        TEXT,
    length_ft       INTEGER,
    width_ft        INTEGER,
    surface         TEXT,
    lighted         INTEGER NOT NULL DEFAULT 0,
    closed          INTEGER NOT NULL DEFAULT 0,
    le_heading_deg  REAL,
    he_heading_deg  REAL,
    UNIQUE (airport_id, le_ident, he_ident)
);

CREATE TABLE IF NOT EXISTS aircraft (
    id           INTEGER PRIMARY KEY,
    airline_id   INTEGER REFERENCES airline(id),
    reg          TEXT NOT NULL UNIQUE,
    icao24       TEXT,
    type_icao    TEXT NOT NULL,
    type_name    TEXT,
    livery       TEXT,
    min_turn     INTEGER,
    category     TEXT NOT NULL DEFAULT 'medium',
    active       INTEGER NOT NULL DEFAULT 1,
    notes        TEXT,
    -- Lifetime airframe tracking for periodic maintenance planning.
    flight_hours REAL NOT NULL DEFAULT 0,
    landings     INTEGER NOT NULL DEFAULT 0,
    -- Hangar number / parking stand where the aircraft stays during maintenance.
    maint_location TEXT,
    -- Manual current-location override (ICAO); cleared when the next flight is filed.
    location_override TEXT
);

-- Manually uploaded airframe photo (resized crop as a JPEG data URL). Kept in its
-- own table so cloud fleet sync / re-registration never wipes it; when present it
-- overrides the Planespotters photo from airframe_db.
CREATE TABLE IF NOT EXISTS aircraft_photo (
    reg          TEXT PRIMARY KEY,
    photo        TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

-- Periodic maintenance checks per aircraft (weekly / A / C / D).
-- One row per check type; due_utc/due_fh are the next due point.
CREATE TABLE IF NOT EXISTS aircraft_check (
    id                 INTEGER PRIMARY KEY,
    aircraft_id        INTEGER NOT NULL REFERENCES aircraft(id) ON DELETE CASCADE,
    check_type         TEXT NOT NULL,          -- weekly | a | c | d
    interval_hours     REAL,                    -- flight-hours interval (A, C-by-hours)
    interval_days      INTEGER,                 -- calendar-days interval (weekly, C-by-months, D)
    last_done_utc      TEXT,                    -- when the check was last completed
    last_done_fh       REAL NOT NULL DEFAULT 0, -- flight hours at last completion
    last_done_landings INTEGER NOT NULL DEFAULT 0,
    due_utc            TEXT,                    -- next due (calendar, NULL for pure-FH checks)
    due_fh             REAL,                    -- next due (flight hours, NULL for pure-day checks)
    updated_at         TEXT NOT NULL,
    UNIQUE(aircraft_id, check_type)
);

-- Reference airframe database (bundled Swiss registry + SWISS fleet snapshot,
-- enriched on demand from ADSBDB / Planespotters). Fleet registrations in
-- ``aircraft`` join to this by registration for their profile cards.
CREATE TABLE IF NOT EXISTS airframe_db (
    reg             TEXT PRIMARY KEY,
    icao24          TEXT,
    manufacturer    TEXT,
    model           TEXT,
    type_icao       TEXT,
    msn             TEXT,
    line_number     TEXT,
    operator        TEXT,
    operator_icao   TEXT,
    owner           TEXT,
    registered      TEXT,
    built           TEXT,
    first_flight    TEXT,
    engines         TEXT,
    aircraft_type   TEXT,
    country         TEXT,
    photo_url       TEXT,
    photo_thumb_url TEXT,
    photo_credit    TEXT,
    photo_page_url  TEXT,
    source          TEXT,
    enriched_at     TEXT
);

-- A flight the pilot filed manually. The app coordinates its turnaround against
-- the previous flight of the same aircraft.
--
--   filed_etd_utc  the pilot's target off-blocks (never rewritten)
--   etd_utc        coordinated off-blocks: max(filed, prev in-block + min turn)
--   eta_utc        coordinated in-block estimate: etd + block_min
--   actual_*       your own sim flight's OOOI as reported by the tracker
CREATE TABLE IF NOT EXISTS flight (
    id                INTEGER PRIMARY KEY,
    cloud_id          TEXT,
    owner_id          TEXT,
    owner_name        TEXT,
    aircraft_id       INTEGER NOT NULL REFERENCES aircraft(id) ON DELETE CASCADE,
    flight_number     TEXT NOT NULL,
    callsign          TEXT,
    origin_id         INTEGER NOT NULL REFERENCES airport(id),
    dest_id           INTEGER NOT NULL REFERENCES airport(id),
    block_min         INTEGER NOT NULL,
    filed_etd_utc     TEXT NOT NULL,
    etd_utc           TEXT NOT NULL,
    eta_utc           TEXT NOT NULL,
    notes             TEXT,
    route             TEXT,
    alternate_icao    TEXT,
    flight_level      TEXT,
    cost_index        TEXT,
    pax               INTEGER,
    simbrief_params_json TEXT,
    recalc_note       TEXT,
    released_at_utc   TEXT,
    released_by       TEXT,
    release_signature TEXT,
    dep_gate          TEXT,
    arr_gate          TEXT,
    gate_source       TEXT,
    gate_ref          TEXT,
    actual_out_utc    TEXT,
    actual_off_utc    TEXT,
    actual_on_utc     TEXT,
    actual_in_utc     TEXT,
    track_status      TEXT,
    track_source      TEXT,
    track_updated_at  TEXT,
    position_json     TEXT,
    -- Set to 1 once this completed flight has been credited to the airframe's
    -- maintenance totals (flight_hours / landings) so it is never counted twice.
    maintenance_accrued INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

-- Audit trail for filed flights and turnaround coordination.
CREATE TABLE IF NOT EXISTS flight_event (
    id        INTEGER PRIMARY KEY,
    flight_id INTEGER NOT NULL REFERENCES flight(id) ON DELETE CASCADE,
    at_utc    TEXT NOT NULL,
    kind      TEXT NOT NULL,
    detail    TEXT
);

-- Tracker snapshots (ElevateX / mock), one row per poll that changed something.
CREATE TABLE IF NOT EXISTS track_snapshot (
    id          INTEGER PRIMARY KEY,
    aircraft_id INTEGER REFERENCES aircraft(id) ON DELETE CASCADE,
    flight_id   INTEGER REFERENCES flight(id) ON DELETE CASCADE,
    source      TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    status      TEXT,
    out_utc     TEXT,
    off_utc     TEXT,
    on_utc      TEXT,
    in_utc      TEXT,
    lat         REAL,
    lon         REAL,
    alt_ft      INTEGER,
    on_ground   INTEGER,
    delay_min   INTEGER,
    speed_kt    REAL,
    vs_fpm      REAL,
    heading_deg REAL,
    wind_dir_deg REAL,
    wind_speed_kt REAL,
    oat_c       REAL,
    raw_json    TEXT
);

-- Pilot assigned to fly an aircraft in for its maintenance check (swap plan).
CREATE TABLE IF NOT EXISTS maintenance_assignment (
    id           INTEGER PRIMARY KEY,
    aircraft_reg TEXT NOT NULL,
    check_type   TEXT NOT NULL,
    user_id      TEXT,
    user_name    TEXT NOT NULL,
    assigned_at  TEXT NOT NULL,
    UNIQUE (aircraft_reg, check_type)
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_flight_aircraft_filed ON flight (aircraft_id, filed_etd_utc);
CREATE INDEX IF NOT EXISTS idx_flight_etd ON flight (etd_utc);
CREATE INDEX IF NOT EXISTS idx_flight_event_flight ON flight_event (flight_id);
CREATE INDEX IF NOT EXISTS idx_flight_event_flight_id ON flight_event (flight_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_track_flight ON track_snapshot (flight_id, observed_at);
CREATE INDEX IF NOT EXISTS idx_track_flight_id ON track_snapshot (flight_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_runway_airport ON runway (airport_id);
CREATE INDEX IF NOT EXISTS idx_airport_iata ON airport (iata);
CREATE INDEX IF NOT EXISTS idx_airframe_db_icao24 ON airframe_db (icao24);
CREATE INDEX IF NOT EXISTS idx_airframe_db_type ON airframe_db (type_icao);
CREATE INDEX IF NOT EXISTS idx_airframe_db_msn ON airframe_db (msn);
CREATE INDEX IF NOT EXISTS idx_airframe_db_operator ON airframe_db (operator_icao);

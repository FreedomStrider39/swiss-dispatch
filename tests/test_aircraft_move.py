from pathlib import Path

from fastapi.testclient import TestClient

from app.db import row, session
from app.main import app

REG = "HB-JZR"
AT = "2027-06-15T03:00:00Z"


def _cleanup():
    with session() as conn:
        conn.execute("DELETE FROM flight WHERE aircraft_id IN (SELECT id FROM aircraft WHERE reg = ?)", (REG,))
        conn.execute("DELETE FROM aircraft WHERE reg = ?", (REG,))
        conn.execute("DELETE FROM airframe_db WHERE reg = ?", (REG,))
        conn.commit()


def _fleet_aircraft(client: TestClient) -> dict:
    meta = client.get("/api/meta").json()
    return {
        ac["reg"]: {**ac, "airline_icao": al["icao"]}
        for al in meta["airlines"] for ac in al["aircraft"]
    }


def test_aircraft_profile_can_move_location_and_filing_clears_override():
    with TestClient(app) as client:
        _cleanup()
        try:
            created = client.post("/api/aircraft", json={
                "reg": REG, "airline_icao": "EDW", "type_icao": "A320", "type_name": "Airbus A320-214",
                "skip_lookup": True,
            })
            assert created.status_code == 201, created.text
            assert _fleet_aircraft(client)[REG]["location_override"] is None

            # Move aircraft to Zurich (or any valid airport).
            moved = client.patch(f"/api/aircraft/{REG}", json={"location_override": "lszh"})
            assert moved.status_code == 200, moved.text
            assert moved.json()["aircraft"]["location_override"] == "LSZH"
            assert _fleet_aircraft(client)[REG]["location_override"] == "LSZH"

            # Invalid ICAO codes are rejected and keep the current override.
            for bad in ("ZZZZ", "LHR", "LSZHX"):
                r = client.patch(f"/api/aircraft/{REG}", json={"location_override": bad})
                assert r.status_code == 400, (bad, r.text)
            assert _fleet_aircraft(client)[REG]["location_override"] == "LSZH"

            # Other settings can be saved together with the move / without losing it.
            r = client.patch(f"/api/aircraft/{REG}", json={"min_turn": 50, "notes": "Parked at ZRH"})
            assert r.status_code == 200 and _fleet_aircraft(client)[REG]["location_override"] == "LSZH"

            # Use flights (auto) clears the manual override.
            cleared = client.patch(f"/api/aircraft/{REG}", json={"location_override": ""})
            assert cleared.status_code == 200 and cleared.json()["aircraft"]["location_override"] is None
            assert _fleet_aircraft(client)[REG]["location_override"] is None

            # Set it again, then filing the aircraft's next flight clears it automatically.
            assert client.patch(f"/api/aircraft/{REG}", json={"location_override": "LSZH"}).status_code == 200
            filed = client.post(f"/api/flights?at={AT}", json={
                "aircraft": REG, "flight_number": "WK100", "origin": "LSZH", "dest": "EDDB",
                "date": "2027-06-15", "etd_local": "06:30", "block_min": 70,
            })
            assert filed.status_code == 200, filed.text
            assert _fleet_aircraft(client)[REG]["location_override"] is None
            with session() as conn:
                assert row(conn, "SELECT location_override FROM aircraft WHERE reg = ?", (REG,))["location_override"] is None
        finally:
            _cleanup()


def test_aircraft_move_ui_controls_and_js_logic():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    assert "function aircraftLocationOverride(reg)" in js
    loc = js.split("function aircraftCurrentLocation(reg, excludeId = null) {", 1)[1].split("function applyAircraftOrigin", 1)[0]
    assert "const override = excludeId == null ? aircraftLocationOverride(reg) : '';" in loc
    assert "if (override) return override;" in loc
    summary = js.split("function locationSummary(flights, reg = '') {", 1)[1].split("const sorted = ownFirstSorted(flights);", 1)[0]
    assert "aircraftLocationOverride(reg)" in summary and "Moved manually - aircraft placed at" in summary
    fleet = js.split("function renderFleet() {", 1)[1].split("function fmtRemaining", 1)[0]
    assert "const overrideLoc = aircraftLocationOverride(ac.reg);" in fleet
    assert "locationSummary(regFlights, ac.reg)" in fleet
    assert "let ap = overrideLoc ? (airportByIcao(overrideLoc) || airportByCode(overrideLoc)) : null;" in fleet
    prof = js.split("function renderAirframeProfile(ac) {", 1)[1].split("function switchAirframeTab", 1)[0]
    assert 'id="airframe-move-search"' in prof and 'id="airframe-move-results"' in prof and 'data-airframe-move-clear' in prof
    assert "Current location" in prof and "Use flights (auto)" in prof
    assert "async function moveAirframeToAirport(reg, icao)" in js and "async function searchAirframeMoveAirports(reg, query)" in js
    assert "body: JSON.stringify({ location_override: target })" in js
    assert "const moveOpt = ev.target.closest('[data-move-airport]');" in js
    assert "ev.target.closest('[data-airframe-move-clear]')" in js
    assert "searchAirframeMoveAirports(state.profileReg, ev.target.value)" in js
    for rule in (".airframe-move-box", ".airframe-move-row", ".airframe-move-results", ".airframe-move-option"):
        assert rule in css, rule
    # No new window/popup flow; the option lives in the airframe profile Fleet settings form.
    assert "Fleet settings" in prof

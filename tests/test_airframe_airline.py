from pathlib import Path

from fastapi.testclient import TestClient

from app.db import session
from app.main import app


def _fleet_by_reg(client: TestClient) -> dict:
    meta = client.get("/api/meta").json()
    return {
        ac["reg"]: {**ac, "airline_icao": al["icao"], "airline_iata": al["iata"], "airline_name": al["name"]}
        for al in meta["airlines"]
        for ac in al["aircraft"]
    }


def test_airframe_can_move_between_airlines_and_settings_survive():
    with TestClient(app) as client:
        before = _fleet_by_reg(client)
        # HB-JHA is an A330-300 seeded under SWISS; move it to the Edelweiss fleet.
        assert before["HB-JHA"]["airline_icao"] == "SWR"
        try:
            res = client.patch(
                "/api/aircraft/HB-JHA",
                json={
                    "airline_icao": "edw",
                    "min_turn": 80,
                    "notes": "Edelweiss A330",
                },
            )
            assert res.status_code == 200, res.text
            aircraft = res.json()["aircraft"]
            assert aircraft["airline_icao"] == "EDW"
            assert aircraft["airline_name"] == "Edelweiss Air"
            assert aircraft["min_turn"] == 80 and aircraft["notes"] == "Edelweiss A330"
            assert aircraft["category"] == "heavy"

            after = _fleet_by_reg(client)
            assert after["HB-JHA"]["airline_icao"] == "EDW"
            assert after["HB-JHA"]["airline_iata"] == "WK"
            # The aircraft left SWISS and now shows in the Edelweiss fleet list only.
            meta = client.get("/api/meta").json()
            swiss_regs = {a["reg"] for a in next(al for al in meta["airlines"] if al["icao"] == "SWR")["aircraft"]}
            edw_regs = {a["reg"] for a in next(al for al in meta["airlines"] if al["icao"] == "EDW")["aircraft"]}
            assert "HB-JHA" not in swiss_regs and "HB-JHA" in edw_regs
        finally:
            restored = client.patch(
                "/api/aircraft/HB-JHA",
                json={"airline_icao": "SWR", "min_turn": 75, "notes": ""},
            )
            assert restored.status_code == 200, restored.text
        restored = _fleet_by_reg(client)["HB-JHA"]
        assert restored["airline_icao"] == "SWR" and restored["min_turn"] == 75


def test_airframe_airline_move_rejects_unknown_airline_and_keeps_old_assignment():
    with TestClient(app) as client:
        before = _fleet_by_reg(client)["HB-JHA"]
        for bad in ("NOPE", ""):
            res = client.patch("/api/aircraft/HB-JHA", json={"airline_icao": bad})
            assert res.status_code == 400, (bad, res.text)
        res = client.patch("/api/aircraft/HB-JHA", json={"airline_icao": "EDW", "min_turn": 5})
        assert res.status_code == 400
        after = _fleet_by_reg(client)["HB-JHA"]
        assert after["airline_icao"] == before["airline_icao"] == "SWR"


def test_register_airframe_can_pick_its_airline():
    reg = "HB-JZQ"
    with TestClient(app) as client:
        try:
            res = client.post(
                "/api/aircraft",
                json={
                    "reg": reg,
                    "airline_icao": "EDW",
                    "type_icao": "A320",
                    "type_name": "Airbus A320-214",
                    "skip_lookup": True,
                },
            )
            assert res.status_code == 201, res.text
            created = res.json()["aircraft"]
            assert created["airline_icao"] == "EDW" and created["airline_name"] == "Edelweiss Air"
            assert _fleet_by_reg(client)[reg]["airline_icao"] == "EDW"
            bad = client.post(
                "/api/aircraft",
                json={"reg": "HB-JZR", "airline_icao": "NOPE", "type_icao": "A320", "skip_lookup": True},
            )
            assert bad.status_code == 400
        finally:
            with session() as conn:
                conn.execute("DELETE FROM aircraft WHERE reg IN (?, ?)", (reg, "HB-JZR"))
                conn.execute("DELETE FROM airframe_db WHERE reg IN (?, ?)", (reg, "HB-JZR"))


def test_airframe_profile_has_airline_selector_and_sends_it():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert "function airframeAirlineOptions(selected)" in js
    assert "function airframeAirlineField(selected)" in js
    assert 'aria-label="Operating airline"' in js
    assert "${airframeAirlineField(ac.airline_icao)}" in js
    assert "if (airlineIcao) payload.airline_icao = airlineIcao;" in js
    # The register forms also let you choose the airline up front.
    assert js.count("${airframeAirlineOptions('SWR')}") == 2
    assert js.count("airline_icao: String(fd.get('airline_icao') || 'SWR').toUpperCase(),") == 2
    assert "Moves this airframe to the selected airline's fleet." in js
    assert ".airframe-field-hint" in css

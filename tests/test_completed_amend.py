from pathlib import Path

from fastapi.testclient import TestClient

from app.db import row, session
from app.main import app

AT = "2027-06-15T03:00:00Z"
AFTER = "2027-06-15T09:00:00Z"


def _completed_flight(client: TestClient) -> int:
    res = client.post(f"/api/flights?at={AT}", json={
        "aircraft": "HB-IJL", "flight_number": "LX1022", "origin": "LSZH", "dest": "EDDB",
        "date": "2027-06-15", "etd_local": "06:30", "block_min": 70,
    })
    assert res.status_code == 200, res.text
    fid = res.json()["flight"]["id"]
    with session() as conn:
        conn.execute(
            """UPDATE flight SET actual_out_utc = ?, actual_off_utc = ?, actual_on_utc = ?, actual_in_utc = ?,
               track_status = 'in_block', track_source = 'elevatex', track_updated_at = ?,
               deboarding_required = 0, deboarding_done_utc = ?,
               dep_gate = 'A48', arr_gate = 'B12', gate_source = 'manual',
               released_at_utc = ?, released_by = 'Test Pilot'
               WHERE id = ?""",
            ("2027-06-15T04:30:00Z", "2027-06-15T04:42:00Z", "2027-06-15T05:40:00Z", "2027-06-15T05:47:00Z",
             "2027-06-15T05:47:00Z", "2027-06-15T05:47:00Z", "2027-06-15T03:30:00Z", fid),
        )
        conn.commit()
    return fid


def test_completed_flight_can_change_number_callsign_gates_notes_and_keeps_actuals():
    with TestClient(app) as client:
        fid = _completed_flight(client)
        listed = {f["id"]: f for f in client.get(f"/api/flights?at={AFTER}").json()["flights"]}
        assert listed[fid]["status"] == "completed"

        res = client.patch(f"/api/flights/{fid}?at={AFTER}", json={
            "flight_number": "LX1023", "callsign": "SWR1023", "dep_gate": "A50", "arr_gate": "B14",
            "notes": "Corrected flight number after landing",
        })
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["release_voided"] is False
        flight = body["flight"]
        assert flight["status"] == "completed"
        assert flight["flight_number"] == "LX1023" and flight["callsign"] == "SWR1023"
        assert flight["gates"]["departure"] == "A50" and flight["gates"]["arrival"] == "B14"
        assert flight["notes"] == "Corrected flight number after landing"
        # Release signature and all actual/tracker data survived the completed-flight amendment.
        assert flight["released"] is True and flight["released_by"] == "Test Pilot"
        with session() as conn:
            db = row(conn, "SELECT * FROM flight WHERE id = ?", (fid,))
        assert db["actual_out_utc"] == "2027-06-15T04:30:00Z"
        assert db["actual_off_utc"] == "2027-06-15T04:42:00Z"
        assert db["actual_on_utc"] == "2027-06-15T05:40:00Z"
        assert db["actual_in_utc"] == "2027-06-15T05:47:00Z"
        assert db["track_status"] == "in_block" and db["track_source"] == "elevatex"
        assert db["origin_id"] is not None and db["dest_id"] is not None
        # Routed through the shared save so the corrected identity reaches other clients.
        listed = {f["id"]: f for f in client.get(f"/api/flights?at={AFTER}").json()["flights"]}
        assert listed[fid]["flight_number"] == "LX1023" and listed[fid]["callsign"] == "SWR1023"


def test_completed_flight_blocks_route_time_aircraft_and_invalid_values():
    with TestClient(app) as client:
        fid = _completed_flight(client)
        before = {f["id"]: f for f in client.get(f"/api/flights?at={AFTER}").json()["flights"]}[fid]
        for bad in ({"dest": "EDDH"}, {"date": "2027-06-14"}, {"aircraft": "HB-IJK"},
                    {"block_min": 90}, {"etd_local": "07:00"}):
            r = client.patch(f"/api/flights/{fid}?at={AFTER}", json=bad)
            assert r.status_code == 400, (bad, r.text)
            assert "Completed flights can only change" in r.text
        # Invalid callsign rejected even on the allowed identity edit.
        r = client.patch(f"/api/flights/{fid}?at={AFTER}", json={"callsign": "bad!"})
        assert r.status_code == 400, r.text
        after = {f["id"]: f for f in client.get(f"/api/flights?at={AFTER}").json()["flights"]}[fid]
        assert after["flight_number"] == before["flight_number"] == "LX1022"
        assert after["callsign"] == before["callsign"]
        assert after["actual_on_utc"] == before["actual_on_utc"] if "actual_on_utc" in before else True


def test_completed_flight_amend_ui():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert 'id="completed-edit-modal"' in html and 'id="completed-edit-form"' in html
    for field in ('name="flight_number"', 'name="callsign"', 'name="dep_gate"', 'name="arr_gate"', 'name="notes"'):
        assert field in html
    assert js.count('data-edit-completed="${f.id}"') >= 3  # Flights watch header, My schedule row, recap header
    assert "function openCompletedEdit(flightId)" in js and "function saveCompletedEdit(ev)" in js
    assert "function closeCompletedEdit()" in js
    assert "body: JSON.stringify(payload)" in js and "flight_number: flightNumber," in js and "callsign: callsign || null," in js
    assert "ev.target?.id === 'completed-edit-form'" in js and "openCompletedEdit(editDone.dataset.editCompleted);" in js
    assert "Completed flights can only change flight number, callsign, notes, gates and delay details." in Path("app/services/flights.py").read_text(encoding="utf-8")
    assert ".completed-edit-form" in css

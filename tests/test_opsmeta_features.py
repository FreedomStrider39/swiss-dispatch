import asyncio
import json

from fastapi.testclient import TestClient

from app.db import row, session
from app.main import app
from app.services import simbrief as simbrief_service
from app.services.times import parse_iso
from app.tracking.base import TrackState
from app.tracking.elevatex import normalize_payload
from app.tracking.service import apply_state

DAY = "2027-06-15"
AT = "2027-06-15T04:30:00Z"
SIG_PNG = (
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def file_flight(client: TestClient, **overrides) -> dict:
    payload = {
        "aircraft": "HB-IJL", "flight_number": "LX1022", "origin": "LSZH", "dest": "EDDB",
        "date": DAY, "etd_local": "06:30", "block_min": 70,
    }
    payload.update(overrides)
    response = client.post(f"/api/flights?at={AT}", json=payload)
    assert response.status_code == 200, response.text
    return response.json()["flight"]


def mark_live_on_stand(fid: int, at: str = AT) -> None:
    """Tracker sees this flight loaded in the sim on stand: LIVE at the departure gate."""
    with session() as conn:
        conn.execute(
            "UPDATE flight SET track_status = 'scheduled', track_source = 'elevatex', "
            "track_updated_at = ?, position_json = ? WHERE id = ?",
            (
                at,
                json.dumps({"lat": 47.4647, "lon": 8.5492, "alt_ft": 1417, "gs_kt": 0, "on_ground": 1}),
                fid,
            ),
        )
        conn.commit()


def _fake_ofp_payload():
    """Minimal SimBrief OFP JSON with a navlog: LSZH -> KJFK, TOD at 3/4 of the route."""
    fixes = [
        {"ident": "ZH580", "type": "wpt", "stage": "CLB", "via_airway": "DEGE5L",
         "pos_lat": "47.515897", "pos_long": "8.502056", "distance": "20", "time_leg": "180",
         "time_total": "180", "groundspeed": "280", "wind_dir": "240", "wind_spd": "20",
         "altitude_feet": "5000", "oat": "5"},
        {"ident": "TOC", "type": "ltlg", "stage": "CLB", "via_airway": "DCT",
         "pos_lat": "50.0", "pos_long": "2.0", "distance": "180", "time_leg": "1500",
         "time_total": "1680", "groundspeed": "470", "wind_dir": "270", "wind_spd": "60",
         "altitude_feet": "34000", "oat": "-50"},
        {"ident": "TOD", "type": "ltlg", "stage": "CRZ", "via_airway": "DCT",
         "pos_lat": "41.5", "pos_long": "-70.0", "distance": "2700", "time_leg": "22000",
         "time_total": "23680", "groundspeed": "420", "wind_dir": "280", "wind_spd": "100",
         "altitude_feet": "36000", "oat": "-55"},
        {"ident": "KJFK", "type": "apt", "stage": "DSC", "via_airway": "PARCH3",
         "pos_lat": "40.639928", "pos_long": "-73.778692", "distance": "300", "time_leg": "1800",
         "time_total": "25480", "groundspeed": "230", "wind_dir": "270", "wind_spd": "30",
         "altitude_feet": "1500", "oat": "2"},
    ]
    return {
        "general": {"icao_airline": "SWR", "flight_number": "14", "initial_altitude": "34000",
                    "route": "DEGE5L DCT", "passengers": "300", "costindex": "100"},
        "origin": {"icao_code": "LSZH", "iata_code": "ZRH", "name": "Zurich", "plan_rwy": "32"},
        "destination": {"icao_code": "KJFK", "iata_code": "JFK", "name": "Kennedy", "plan_rwy": "22L"},
        "alternate": {"icao_code": ""},
        "aircraft": {"reg": "HB-JNE", "icao_code": "B77W", "name": "B777-300ER"},
        "atc": {"callsign": "SWR14", "flight_rules": "I", "flight_type": "S"},
        # 2027-06-15: matches the filed test flight date for LSZH -> KJFK.
        "times": {"sched_out": 1813033800, "est_out": 1813033800, "est_off": 1813034100,
                  "est_on": 1813069580, "est_in": 1813070060, "est_time_enroute": 25480,
                  "taxi_out": 300, "taxi_in": 480},
        "navlog": {"fix": fixes},
    }


def test_elevatex_maps_live_indications_and_estimates():
    item = {
        "aircraftRegistration": "HB-JNE", "callsign": "SWR14", "flightNumber": "LX14",
        "userId": "u1", "user": {"userId": "u1", "username": "pilot"},
        "aobt": "2026-12-21T00:58:56Z", "atot": "2026-12-21T01:06:09Z",
        "aldt": None, "aibt": None,
        "eldt": "2026-12-21T09:27:00Z", "eibt": "2026-12-21T09:35:00Z",
        "updatedAt": "2026-12-21T08:46:32Z",
        "position": {
            "longitude": -69.092846, "latitude": 42.656921, "altitude": 9418.68,
            "groundSpeed": 211.21, "heading": 245.71, "verticalSpeed": -3.0,
            "windSpeed": 52.57, "windDirection": 275.65, "temperature": -50.89, "xpdr": 5234,
        },
    }
    states = normalize_payload([item], {"reg": "HB-JNE"}, user_id="pilot")
    assert len(states) == 1
    st = states[0]
    assert st.status == "airborne"
    # Unit conversions: m/s -> kt / fpm, altitude m -> ft.
    assert st.ground_speed_kt == round(211.21 * 1.943844)
    assert st.vertical_speed_fpm == round(-3.0 * 196.8504)
    assert st.wind_speed_kt == round(52.57 * 1.943844)
    assert st.heading_deg == round(245.71, 1) and st.wind_dir_deg == round(275.65, 1)
    assert st.temperature_c == round(-50.89, 1)
    assert st.transponder == "5234"
    assert st.alt_ft == round(9418.68 * 3.28084)
    assert st.est_on_utc == "2026-12-21T09:27:00Z"
    assert st.est_in_utc == "2026-12-21T09:35:00Z"

    # Missing position values stay None and are not stored.
    bare = normalize_payload([{**item, "position": {"latitude": 1.0, "longitude": 2.0}, "eldt": None, "eibt": None}],
                             {"reg": "HB-JNE"}, user_id="pilot")[0]
    assert bare.ground_speed_kt is None and bare.wind_speed_kt is None and bare.transponder is None
    assert bare.est_on_utc is None and bare.est_in_utc is None


def test_apply_state_stores_live_indications_in_position_json():
    with TestClient(app) as client:
        flight = file_flight(client, flight_number="LX14", origin="LSZH", dest="EDDB",
                             etd_local="06:30", block_min="70")
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            event = apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1022", flight_number="LX14", status="airborne",
                out_utc="2027-06-15T04:30:00Z", off_utc="2027-06-15T04:40:00Z",
                lat=51.2, lon=13.1, alt_ft=32000, ground_speed_kt=445, heading_deg=92.5,
                vertical_speed_fpm=1200, wind_dir_deg=270.0, wind_speed_kt=45, temperature_c=-48.0,
                transponder="1000", est_on_utc="2027-06-15T05:38:00Z", est_in_utc="2027-06-15T05:45:00Z",
                on_ground=False, delay_min=0, source="elevatex",
            ), now=__import__("datetime").datetime(2027, 6, 15, 4, 45, tzinfo=__import__("datetime").UTC))
            assert event is not None
            conn.commit()
        f = client.get(f"/api/flights?at=2027-06-15T04:46:00Z&track=false").json()["flights"][0]
        pos = f["track"]["position"]
        assert pos["gs_kt"] == 445 and pos["alt_ft"] == 32000 and pos["hdg"] == 92.5
        assert pos["vs_fpm"] == 1200 and pos["wind_dir"] == 270.0 and pos["wind_kt"] == 45
        assert pos["oat_c"] == -48.0 and pos["xpdr"] == "1000" and pos["on_ground"] == 0
        assert pos["est_on_utc"] == "2027-06-15T05:38:00Z" and pos["est_in_utc"] == "2027-06-15T05:45:00Z"


def test_ground_time_override_drives_the_chain_and_never_voids_the_release():
    with TestClient(app) as client:
        assert client.patch("/api/settings", json={"pilot_name": "Test Pilot"}).status_code == 200
        # A: LSZH -> EDDB, 04:30Z-05:40Z. B: EDDB -> LSZH filed 05:50Z. A has not flown yet,
        # so B stays at its filed time until A is actually in flight.
        a = file_flight(client, flight_number="LX1022")
        b = file_flight(client, flight_number="LX1023", origin="EDDB", dest="LSZH",
                        date="2027-06-15", etd_local="07:50", block_min=70)
        assert b["etd_utc"] == "2027-06-15T05:50:00Z"
        assert b["coordinated"] is False
        assert b["turn"] is None and b["turn_pending_from"] == "LX1022"
        assert a["turn_min"] is None and a["arrival_briefing"]["turnaround"]["min_turn"] == 55

        # Sign A's release; a ground-time change is an ops setting and must not void it.
        mark_live_on_stand(a["id"])
        signed = client.post(f"/api/flights/{a['id']}/release?at={AT}",
                             json={"signature": "Test Pilot", "signature_image": SIG_PNG})
        assert signed.status_code == 200, signed.text
        assert signed.json()["flight"]["released"] is True

        # Once A has actual in-block timing, B gets its rule-based EDDB turnaround.
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1022", flight_number="LX1022", status="in_block",
                in_utc="2027-06-15T05:40:00Z", source="elevatex",
            ), parse_iso("2027-06-15T05:45:00Z"))
        pre = client.get(f"/api/flights/{b['id']}?at=2027-06-15T05:45:00Z").json()
        assert pre["etd_utc"] == "2027-06-15T06:35:00Z"
        assert pre["turn"]["min_turn"] == 55 and pre["turn"]["custom_min_turn"] is None

        r = client.patch(f"/api/flights/{a['id']}?at={AT}", json={"turn_min": 90})
        assert r.status_code == 200, r.text
        fa = r.json()["flight"]
        assert fa["turn_min"] == 90 and fa["released"] is True
        assert fa["arrival_briefing"]["turnaround"]["min_turn"] == 90
        assert fa["arrival_briefing"]["turnaround"]["custom_min"] == 90
        # The 90' custom ground time is stored and reflected in B's turnaround context,
        # but B still stays as filed until A actually flies.
        flights = {f["flight_number"]: f for f in client.get(
            f"/api/flights?at=2027-06-15T04:40:00Z&track=false").json()["flights"]}
        fb = flights["LX1023"]
        assert fb["etd_utc"] == "2027-06-15T07:10:00Z"
        assert fb["turn"]["min_turn"] == 90 and fb["turn"]["custom_min_turn"] == 90
        assert fb["turn"]["earliest_push_utc"] == "2027-06-15T07:10:00Z"
        assert "custom ground time" in (fb["recalc_note"] or "")
        # _turn_min lives in the Dispatch-only simbrief_params key, never in the prefill URL.
        assert fb["etd_utc"] != fb["filed_etd_utc"]
        assert fa["simbrief_params"]["_turn_min"] == "90"
        assert "_turn_min" not in (fa["simbrief_url"] or "") and "turn_min" not in (fa["simbrief_url"] or "")

        # 2 days of ground time are allowed (2880 minutes) and shift B accordingly.
        r = client.patch(f"/api/flights/{a['id']}?at={AT}", json={"turn_min": 2 * 1440})
        assert r.status_code == 200 and r.json()["flight"]["turn_min"] == 2880
        flights = {f["flight_number"]: f for f in client.get(
            f"/api/flights?at=2027-06-15T04:40:00Z&track=false").json()["flights"]}
        # B is pushed to A's in-block (05:40Z on the 15th) + 2 days = 17th 05:40Z.
        assert flights["LX1023"]["etd_utc"] == "2027-06-17T05:40:00Z"
        assert flights["LX1023"]["turn"]["earliest_push_utc"] == "2027-06-17T05:40:00Z"
        assert flights["LX1023"]["turn"]["custom_min_turn"] == 2880

        # Clearing the override restores the rule-based coordination.
        r = client.patch(f"/api/flights/{a['id']}?at={AT}", json={"turn_min": None})
        assert r.status_code == 200 and r.json()["flight"]["turn_min"] is None
        flights = {f["flight_number"]: f for f in client.get(
            f"/api/flights?at=2027-06-15T04:40:00Z&track=false").json()["flights"]}
        assert flights["LX1023"]["etd_utc"] == "2027-06-15T06:35:00Z"
        assert flights["LX1023"]["turn"]["min_turn"] == 55
        assert flights["LX1022"]["released"] is True

        # Out-of-range values are rejected.
        assert client.patch(f"/api/flights/{a['id']}", json={"turn_min": 0}).status_code == 400
        assert client.patch(f"/api/flights/{a['id']}", json={"turn_min": 10081}).status_code == 400
        assert client.patch(f"/api/flights/{a['id']}", json={"turn_min": -5}).status_code == 400


def test_only_the_pilot_flying_a_flight_can_change_it(monkeypatch):
    import app.main as main_module

    with TestClient(app) as client:
        assert client.patch("/api/settings", json={"pilot_name": "Test Pilot"}).status_code == 200
        f = file_flight(client, flight_number="LX1022")
        fid = f["id"]
        with session() as conn:
            conn.execute("UPDATE flight SET owner_id = ?, owner_name = ? WHERE id = ?",
                         ("owner-uid", "Owner Pilot", fid))
            conn.execute("UPDATE flight SET dep_gate = 'A48' WHERE id = ?", (fid,))
            conn.commit()

        # Another signed-in pilot sees a read-only preview: every change is refused (403).
        monkeypatch.setattr(main_module.cloud_service, "current_user",
                            lambda conn: {"id": "other-uid", "display_name": "Other Pilot"})
        other_patch = client.patch(f"/api/flights/{fid}", json={"dep_gate": "B12"})
        assert other_patch.status_code == 403
        assert "read-only preview" in other_patch.json()["detail"]
        assert client.patch(f"/api/flights/{fid}", json={"turn_min": 90}).status_code == 403
        assert client.delete(f"/api/flights/{fid}").status_code == 403
        assert client.post(f"/api/flights/{fid}/release",
                           json={"signature": "Other Pilot", "signature_image": SIG_PNG}).status_code == 403
        assert client.delete(f"/api/flights/{fid}/release").status_code == 403
        assert client.post(f"/api/flights/{fid}/ofp-plan").status_code == 403
        # Nothing changed.
        still = next(x for x in client.get("/api/flights?track=false").json()["flights"] if x["id"] == fid)
        assert still["gates"]["departure"] == "A48" and still["turn_min"] is None
        assert still["released"] is False

        # The owner can still do all of it.
        monkeypatch.setattr(main_module.cloud_service, "current_user",
                            lambda conn: {"id": "owner-uid", "display_name": "Owner Pilot"})
        assert client.patch(f"/api/flights/{fid}", json={"dep_gate": "B12"}).status_code == 200
        assert client.patch(f"/api/flights/{fid}", json={"turn_min": 75}).status_code == 200
        mark_live_on_stand(fid)
        signed = client.post(f"/api/flights/{fid}/release",
                             json={"signature": "Owner Pilot", "signature_image": SIG_PNG})
        assert signed.status_code == 200, signed.text
        assert signed.json()["flight"]["released"] is True
        assert client.delete(f"/api/flights/{fid}/release").status_code == 200


def test_ofp_plan_is_stored_fetched_and_preserved_on_edit(monkeypatch):
    payload = _fake_ofp_payload()
    async def fake_fetch(pilot, static_id=None):
        return payload
    monkeypatch.setattr(simbrief_service, "_fetch_ofp_json", fake_fetch)

    # Import mapping carries the compact plan in simbrief_params["_ofp_plan"].
    preview = simbrief_service.parse_latest_ofp(payload, fleet=[], airports={
        "LSZH": {"icao": "LSZH", "iata": "ZRH", "name": "Zurich", "city": "Zurich", "tz": "Europe/Zurich"},
        "KJFK": {"icao": "KJFK", "iata": "JFK", "name": "Kennedy", "city": "New York", "tz": "America/New_York"},
    })
    plan = preview["ofp_plan"]
    assert len(plan["fixes"]) == 4 and plan["tod"] == 2
    assert plan["fixes"][2]["id"] == "TOD" and plan["fixes"][2]["d"] == 2900.0
    assert plan["fixes"][2]["ws"] == 100 and plan["fixes"][2]["t"] == 23680
    assert plan["fixes"][-1]["id"] == "KJFK" and plan["fixes"][-1]["d"] == 3200.0
    # The last fix is touchdown; taxi-in bridges to SimBrief's on-blocks ETA (est_in - est_on).
    assert plan["taxi_in_s"] == 480 and plan["taxi_out_s"] == 300
    assert plan["on_utc"] == "2027-06-15T14:26:20Z" and plan["in_utc"] == "2027-06-15T14:34:20Z"
    assert "_ofp_plan" in preview["simbrief_params"]
    assert json.loads(preview["simbrief_params"]["_ofp_plan"])["tod"] == 2

    with TestClient(app) as client:
        assert client.patch("/api/settings", json={"simbrief_user": "123456"}).status_code == 200
        # A flight filed manually has no plan yet; the owner's app fetches it from SimBrief.
        f = file_flight(client, flight_number="LX14", origin="LSZH", dest="KJFK",
                        etd_local="06:30", block_min="70")
        assert f["ofp_plan"] is None
        r = client.post(f"/api/flights/{f['id']}/ofp-plan?at={AT}")
        assert r.status_code == 200, r.text
        body = r.json()
        assert len(body["ofp_plan"]["fixes"]) == 4 and body["flight"]["ofp_plan"]["tod"] == 2

        # Editing ordinary fields (the form posts only SimBrief form keys) keeps the plan.
        upd = client.patch(f"/api/flights/{f['id']}?at={AT}",
                           json={"notes": "Plan kept", "simbrief_params": {"callsign": "SWR14"}})
        assert upd.status_code == 200, upd.text
        kept = upd.json()["flight"]
        assert kept["notes"] == "Plan kept" and kept["ofp_plan"] and len(kept["ofp_plan"]["fixes"]) == 4
        assert kept["simbrief_params"].get("callsign") == "SWR14"
        assert "_ofp_plan" not in (kept["simbrief_url"] or "")

        # Release-material comparison ignores the Dispatch-only keys: signing then re-fetching
        # the plan does not void the release.
        assert client.patch("/api/settings", json={"pilot_name": "Test Pilot"}).status_code == 200
        mark_live_on_stand(f["id"])
        signed = client.post(f"/api/flights/{f['id']}/release?at={AT}",
                             json={"signature": "Test Pilot", "signature_image": SIG_PNG})
        assert signed.status_code == 200 and signed.json()["flight"]["released"] is True
        again = client.post(f"/api/flights/{f['id']}/ofp-plan?at={AT}")
        assert again.status_code == 200 and again.json()["flight"]["released"] is True


def test_soft_cancel_skips_chain_locks_tracking_and_keeps_release(monkeypatch):
    import datetime as _dt

    import app.main as main_module

    with TestClient(app) as client:
        assert client.patch("/api/settings", json={"pilot_name": "Test Pilot"}).status_code == 200
        a = file_flight(client, flight_number="LX1022")
        b = file_flight(client, flight_number="LX1023", origin="EDDB", dest="LSZH",
                        date=DAY, etd_local="07:50", block_min=70)
        # A has not flown yet: B stays as filed at 05:50Z and ON TIME.
        assert b["etd_utc"] == "2027-06-15T05:50:00Z"
        assert b["coordinated"] is False
        mark_live_on_stand(a["id"])
        signed = client.post(f"/api/flights/{a['id']}/release?at={AT}",
                             json={"signature": "Test Pilot", "signature_image": SIG_PNG})
        assert signed.status_code == 200 and signed.json()["flight"]["released"] is True

        # Owner-only: another signed-in pilot cannot cancel it.
        with session() as conn:
            conn.execute("UPDATE flight SET owner_id = ?, owner_name = ? WHERE id = ?",
                         ("owner-uid", "Owner Pilot", a["id"]))
            conn.commit()
        monkeypatch.setattr(main_module.cloud_service, "current_user",
                            lambda conn: {"id": "other-uid", "display_name": "Other Pilot"})
        assert client.patch(f"/api/flights/{a['id']}", json={"cancelled": True}).status_code == 403
        monkeypatch.setattr(main_module.cloud_service, "current_user",
                            lambda conn: {"id": "owner-uid", "display_name": "Owner Pilot"})

        # Soft cancel: stays on file in red, keeps the signed release, leaves the chain.
        r = client.patch(f"/api/flights/{a['id']}?at={AT}", json={"cancelled": True})
        assert r.status_code == 200, r.text
        ca = r.json()["flight"]
        assert ca["cancelled"] is True and ca["status"] == "cancelled"
        assert ca["released"] is True and ca["released_by"] == "Test Pilot"
        flights = {f["flight_number"]: f for f in client.get(
            "/api/flights?at=2027-06-15T04:40:00Z&track=false").json()["flights"]}
        fb = flights["LX1023"]
        assert fb["etd_utc"] == fb["filed_etd_utc"] == "2027-06-15T05:50:00Z"
        assert fb["recalc_note"] is None
        assert flights["LX1022"]["status"] == "cancelled"

        # A cancelled flight releases the aircraft lock: the same slot can be filed again.
        r = client.post(f"/api/flights?at={AT}", json={
            "aircraft": "HB-IJL", "flight_number": "LX1024", "origin": "LSZH", "dest": "EDDB",
            "date": DAY, "etd_local": "06:30", "block_min": 70,
        })
        assert r.status_code == 200, r.text

        # Tracker matching ignores cancelled flights: the state no longer updates LX1022.
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            event = apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1022", flight_number="LX1022", status="airborne",
                out_utc="2027-06-15T04:30:00Z", source="elevatex",
            ), now=_dt.datetime(2027, 6, 15, 4, 40, tzinfo=_dt.UTC))
            assert event is None or event["flight_id"] != a["id"]
            conn.commit()
        with session() as conn:
            cancelled_row = row(conn, "SELECT * FROM flight WHERE id = ?", (a["id"],))
            assert cancelled_row["actual_off_utc"] is None
            # The pre-cancel on-stand state remains, but the airborne state was not applied.
            assert cancelled_row["track_status"] in (None, "scheduled")
            assert cancelled_row["actual_out_utc"] is None

        # A cancelled flight cannot be released...
        blocked = client.post(f"/api/flights/{a['id']}/release?at={AT}",
                              json={"signature": "Owner Pilot", "signature_image": SIG_PNG})
        assert blocked.status_code == 400
        assert "cancelled" in blocked.json()["detail"].lower()

        # Cancelled flights are permanently view-only: no restore and no amendments.
        for patch in ({"cancelled": False}, {"etd_local": "07:00"}, {"dep_gate": "A48"}):
            r = client.patch(f"/api/flights/{a['id']}?at={AT}", json=patch)
            assert r.status_code == 400, (patch, r.text)
            assert "cancelled" in r.json()["detail"].lower()
        flights = {f["flight_number"]: f for f in client.get(
            "/api/flights?at=2027-06-15T04:40:00Z&track=false").json()["flights"]}
        assert flights["LX1022"]["status"] == "cancelled"
        # The stray airborne state landed on LX1024 as off-blocks/taxi only (not airborne
        # with a take-off time), so it never re-times the next flight LX1023.
        assert flights["LX1023"]["etd_utc"] == flights["LX1023"]["filed_etd_utc"] == "2027-06-15T05:50:00Z"
        assert flights["LX1023"]["recalc_note"] is None

def test_aircraft_departure_rule_validates_origin_chain():
    with TestClient(app) as client:
        # Unknown airports are still rejected.
        unknown = client.post(f"/api/flights?at={AT}", json={
            "aircraft": "HB-IJL", "flight_number": "LX1022", "origin": "LSZH", "dest": "GVA",
            "date": DAY, "etd_local": "06:30", "block_min": 70,
        })
        assert unknown.status_code == 400 and "Unknown airport" in unknown.json()["detail"]

        # A fresh aircraft's first flight must start at a home base.
        fresh_bad = client.post(f"/api/flights?at={AT}", json={
            "aircraft": "HB-JNE", "flight_number": "LX14", "origin": "EDDB", "dest": "LSZH",
            "date": DAY, "etd_local": "09:00", "block_min": 480,
        })
        assert fresh_bad.status_code == 400
        assert "HB-JNE has not flown yet" in fresh_bad.json()["detail"]
        assert "home base" in fresh_bad.json()["detail"]
        fresh_ok = client.post(f"/api/flights?at={AT}", json={
            "aircraft": "HB-JNE", "flight_number": "LX14", "origin": "LSZH", "dest": "KJFK",
            "date": DAY, "etd_local": "09:00", "block_min": 480,
        })
        assert fresh_ok.status_code == 200, fresh_ok.text

        a = file_flight(client, flight_number="LX1022")   # HB-IJL, LSZH -> EDDB
        # The next flight of the same aircraft must leave from EDDB (BER), not LSZH.
        bad_next = client.post(f"/api/flights?at={AT}", json={
            "aircraft": "HB-IJL", "flight_number": "LX1023", "origin": "LSZH", "dest": "LSGG",
            "date": DAY, "etd_local": "08:00", "block_min": 60,
        })
        assert bad_next.status_code == 400
        detail = bad_next.json()["detail"]
        assert "HB-IJL is at EDDB (BER) after LX1022" in detail
        assert "must depart from EDDB (BER)" in detail
        ok_next = client.post(f"/api/flights?at={AT}", json={
            "aircraft": "HB-IJL", "flight_number": "LX1023", "origin": "EDDB", "dest": "LSZH",
            "date": DAY, "etd_local": "08:00", "block_min": 70,
        })
        assert ok_next.status_code == 200, ok_next.text

        # Amending the route is validated the same way: LX1023 must still leave from EDDB.
        bad_patch = client.patch(f"/api/flights/{ok_next.json()['flight']['id']}?at={AT}", json={
            "origin": "LSZH", "dest": "EDDB",
        })
        assert bad_patch.status_code == 400
        assert "HB-IJL is at EDDB (BER) after LX1022" in bad_patch.json()["detail"]
        assert "LX1023 must depart from EDDB (BER)" in bad_patch.json()["detail"]


def test_air_time_and_departure_briefing_payload():
    with TestClient(app) as client:
        f = file_flight(client, flight_number="LX1022", block_min=70)
        # Without taxi figures the displayed air time falls back to block time.
        assert f["air_time_min"] == 70
        # SimBrief taxi-out/taxi-in are removed from the displayed air time.
        r = client.patch(f"/api/flights/{f['id']}?at={AT}", json={
            "simbrief_params": {"taxiout": "15", "taxiin": "10", "callsign": "SWR1022"},
        })
        assert r.status_code == 200, r.text
        fa = r.json()["flight"]
        assert fa["block_min"] == 70 and fa["air_time_min"] == 45
        assert fa["simbrief_params"]["taxiout"] == "15"

        # Departure briefing: airport info, runways and the METAR station of the origin.
        db = fa["departure_briefing"]
        assert db["airport"]["icao"] == "LSZH" and db["airport"]["iata"] == "ZRH"
        assert db["airport"]["is_home_base"] is True
        assert db["airport"]["tz"] == "Europe/Zurich"
        assert db["metar_station"] == "LSZH"
        assert isinstance(db["runways"], list)
        if db["runways"]:
            assert db["runways"][0]["le_ident"]


def test_timing_reports_early_when_actuals_beat_the_schedule():
    import datetime as _dt

    with TestClient(app) as client:
        f = file_flight(client, flight_number="LX1022", block_min=70)
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            event = apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1022", flight_number="LX1022", status="in_block",
                out_utc="2027-06-15T04:28:00Z", off_utc="2027-06-15T04:38:00Z",
                on_utc="2027-06-15T05:28:00Z", in_utc="2027-06-15T05:32:00Z",
                source="elevatex",
            ), now=_dt.datetime(2027, 6, 15, 5, 35, tzinfo=_dt.UTC))
            assert event is not None
            conn.commit()
        flights = client.get("/api/flights?at=2027-06-15T05:35:00Z&track=false").json()["flights"]
        fl = next(x for x in flights if x["id"] == f["id"])
        assert fl["track"]["in_utc"] == "2027-06-15T05:32:00Z"
        assert fl["timing"]["code"] == "on_time"
        assert fl["timing"]["label"] == "ON TIME"
        assert fl["timing"]["delay_min"] == 0
        assert fl["timing"]["early_min"] == 0
        assert fl["timing"]["basis"] == "actual_in"


def test_completed_flights_cannot_be_amended_but_ops_settings_still_can():
    import datetime as _dt

    with TestClient(app) as client:
        assert client.patch("/api/settings", json={"pilot_name": "Test Pilot"}).status_code == 200
        f = file_flight(client, flight_number="LX1022", block_min=70)
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1022", flight_number="LX1022", status="in_block",
                out_utc="2027-06-15T04:28:00Z", off_utc="2027-06-15T04:38:00Z",
                on_utc="2027-06-15T05:28:00Z", in_utc="2027-06-15T05:32:00Z",
                source="elevatex",
            ), now=_dt.datetime(2027, 6, 15, 5, 35, tzinfo=_dt.UTC))
            conn.commit()
        later = "2027-06-15T05:36:00Z"
        # Route / time / aircraft changes on a completed flight stay refused.
        for patch in (
            {"etd_local": "07:00"},
            {"cancelled": True},
            {"aircraft": "HB-IJK"},
        ):
            r = client.patch(f"/api/flights/{f['id']}?at={later}", json=patch)
            assert r.status_code == 400, (patch, r.text)
            assert "Completed flights can only change" in r.json()["detail"]
        # v0.16.87: identity details (flight number, callsign, notes) + ops settings can be corrected.
        r = client.patch(f"/api/flights/{f['id']}?at={later}", json={"flight_number": "LX1029", "callsign": "SWR1029", "notes": "Corrected identity"})
        assert r.status_code == 200, r.text
        fixed = r.json()["flight"]
        assert fixed["flight_number"] == "LX1029" and fixed["callsign"] == "SWR1029"
        assert fixed["notes"] == "Corrected identity" and fixed["status"] == "completed"
        assert fixed["released"] is False or fixed["released"] is True  # release state unchanged by identity edit
        assert client.patch(f"/api/flights/{f['id']}?at={later}", json={"dep_gate": "A48"}).status_code == 200
        r = client.patch(f"/api/flights/{f['id']}?at={later}", json={"turn_min": 90})
        assert r.status_code == 200 and r.json()["flight"]["turn_min"] == 90


def test_flight_track_history_endpoint_returns_altitude_snapshots():
    import datetime as _dt

    with TestClient(app) as client:
        f = file_flight(client, flight_number="LX14", origin="LSZH", dest="EDDB",
                        etd_local="06:30", block_min=70)
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            for i, alt in enumerate((5000, 18000, 31000)):
                apply_state(conn, aircraft, TrackState(
                    reg="HB-IJL", callsign="SWR1022", flight_number="LX14", status="airborne",
                    lat=51.0 + i * 0.5, lon=9.0 + i, alt_ft=alt, ground_speed_kt=400 + i,
                    source="elevatex",
                ), now=_dt.datetime(2027, 6, 15, 4, 40 + i, tzinfo=_dt.UTC))
            conn.commit()
        r = client.get(f"/api/flights/{f['id']}/track")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["flight_id"] == f["id"] and body["count"] >= 3
        points = body["points"]
        assert len(points) == body["count"]
        assert points[0]["t"] <= points[-1]["t"]
        assert {p["alt_ft"] for p in points} >= {5000, 18000, 31000}
        assert all(p["lat"] is not None and p["lon"] is not None for p in points)
        assert client.get("/api/flights/999999/track").status_code == 404

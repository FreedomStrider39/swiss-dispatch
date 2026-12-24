import json

from fastapi.testclient import TestClient

from app.db import session
from app.main import app

DAY = "2027-06-15"
AT = "2027-06-15T03:00:00Z"


def _file_flight(client: TestClient) -> dict:
    response = client.post(
        f"/api/flights?at={AT}",
        json={
            "aircraft": "HB-IJL",
            "flight_number": "LX1022",
            "origin": "LSZH",
            "dest": "EDDB",
            "date": DAY,
            "etd_local": "06:30",
            "block_min": 70,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["flight"]


def test_complete_now_requires_landing_then_completes():
    with TestClient(app) as client:
        flight = _file_flight(client)
        early = client.post(f"/api/flights/{flight['id']}/complete?at=2027-06-15T04:30:00Z")
        assert early.status_code == 400
        assert "after landing" in early.json()["detail"]

        with session() as conn:
            conn.execute(
                "UPDATE flight SET actual_out_utc = ?, actual_off_utc = ?, actual_on_utc = ?, "
                "track_status = 'landed', deboarding_required = 1, deboarding_done_utc = NULL "
                "WHERE id = ?",
                (
                    "2027-06-15T04:30:00Z",
                    "2027-06-15T04:45:00Z",
                    "2027-06-15T06:00:00Z",
                    flight["id"],
                ),
            )
        listed = client.get("/api/flights?at=2027-06-15T06:05:00Z&track=false").json()["flights"]
        assert listed[0]["status"] == "live"

        done = client.post(f"/api/flights/{flight['id']}/complete?at=2027-06-15T06:10:00Z")
        assert done.status_code == 200, done.text
        payload = done.json()["flight"]
        assert payload["status"] == "completed"
        assert payload["track"]["in_utc"] == "2027-06-15T06:10:00Z"
        assert payload["deboarding_done_utc"] == "2027-06-15T06:10:00Z"


def test_recap_returns_fpm_winds_and_track_series():
    with TestClient(app) as client:
        flight = _file_flight(client)
        fid = flight["id"]
        with session() as conn:
            conn.execute(
                "UPDATE flight SET actual_out_utc = ?, actual_off_utc = ?, actual_on_utc = ?, "
                "actual_in_utc = ?, track_status = 'in_block', deboarding_required = 1, "
                "deboarding_done_utc = ? WHERE id = ?",
                (
                    "2027-06-15T04:30:00Z",
                    "2027-06-15T04:45:00Z",
                    "2027-06-15T06:00:00Z",
                    "2027-06-15T06:08:00Z",
                    "2027-06-15T06:20:00Z",
                    fid,
                ),
            )
            # Legacy row (no speed columns) + normal row near landing.
            conn.execute(
                """INSERT INTO track_snapshot
                   (flight_id, source, observed_at, status, lat, lon, alt_ft, raw_json)
                   VALUES (?, 'elevatex', ?, 'airborne', 52.0, 13.0, ?, ?)""",
                (
                    fid,
                    "2027-06-15T04:45:00Z",
                    30000,
                    json.dumps({
                        "position": {
                            "groundSpeed": 200.0,
                            "verticalSpeed": 0.0,
                            "windSpeed": 10.0,
                            "windDirection": 270.0,
                            "heading": 90.0,
                            "temperature": -30.0,
                        }
                    }),
                ),
            )
            conn.execute(
                """INSERT INTO track_snapshot
                   (flight_id, source, observed_at, status, lat, lon, alt_ft,
                    speed_kt, vs_fpm, heading_deg, wind_dir_deg, wind_speed_kt, oat_c)
                   VALUES (?, 'elevatex', ?, 'airborne', 52.4, 13.4, 2000,
                           140.0, -700.0, 250.0, 240.0, 12.0, 4.0)""",
                (fid, "2027-06-15T05:59:30Z"),
            )
        recap = client.get(f"/api/flights/{fid}/recap?at=2027-06-15T06:30:00Z")
        assert recap.status_code == 200, recap.text
        body = recap.json()
        assert body["flight"]["status"] == "completed"
        assert len(body["points"]) == 2
        first = body["points"][0]
        assert round(first["gs_kt"]) == 389
        assert round(first["wind_kt"]) == 19
        assert round(first["wind_dir"]) == 270
        stats = body["stats"]
        assert stats["fpm"] == -700
        assert stats["wind_departure"]["dir"] == 270
        assert stats["wind_landing"]["dir"] == 240
        assert stats["max_alt_ft"] == 30000
        assert stats["air_time_min"] == 75
        assert stats["block_time_min"] == 98
        assert stats["departure_delay_min"] == 0
        assert stats["arrival_delay_min"] == 28

        track = client.get(f"/api/flights/{fid}/track").json()
        assert track["count"] == 2
        assert track["points"][1]["vs_fpm"] == -700


def test_boarding_track_status_marks_flight_live_before_etd():
    with TestClient(app) as client:
        flight = _file_flight(client)
        with session() as conn:
            conn.execute("UPDATE flight SET track_status = 'boarding' WHERE id = ?", (flight["id"],))
        listed = client.get("/api/flights?at=2027-06-15T04:00:00Z&track=false").json()["flights"]
        assert listed[0]["status"] == "live"
        single = client.get(f"/api/flights/{flight['id']}?at=2027-06-15T04:00:00Z").json()
        assert single["status"] == "live"


def test_mobile_flight_falls_back_to_ofp_briefing_for_level_and_alternate():
    from app.services import mobile

    with TestClient(app) as client:
        payload = _file_flight(client)
    flight = payload
    plan = {
        "src": "simbrief",
        "fixes": [{"ident": "LSZH"}, {"ident": "EDDB"}],
        "briefing": {
            "cruise_alt_ft": 35000,
            "alternate": {"icao": "EDDH", "iata": "HAM", "name": "HAMBURG"},
            "route": "DEGES1S DEGES Z2 EDDB",
        },
    }
    flight.update({
        "flight_level": None,
        "alternate": None,
        "route": None,
        "ofp_plan": plan,
        "track": {"status": "scheduled"},
    })
    snap = mobile.mobile_flight(flight, 1_800_000_000_000.0)
    assert snap["flight_level"] == "FL350"
    assert snap["alternate"] == "EDDH"
    assert snap["route"] == "DEGES1S DEGES Z2 EDDB"


def test_stale_in_block_flight_without_deboarding_completion_auto_completes():
    from datetime import datetime, timezone

    from app.services import flights as flights_service

    record = {
        "etd_utc": "2027-06-15T04:30:00Z",
        "eta_utc": "2027-06-15T06:00:00Z",
        "actual_in_utc": "2027-06-15T06:08:00Z",
        "deboarding_required": 1,
        "deboarding_done_utc": None,
    }
    recent = datetime(2027, 6, 15, 6, 20, tzinfo=timezone.utc)
    stale = datetime(2027, 6, 15, 7, 0, tzinfo=timezone.utc)
    assert flights_service._flight_status(recent, record) == "live"
    assert flights_service._auto_complete_due(recent, record) is False
    # Past the deboarding grace window the flight stays live and the desktop asks
    # "Flight completed?" instead of auto-completing silently.
    assert flights_service._flight_status(stale, record) == "live"
    assert flights_service._auto_complete_due(stale, record) is True


def test_recap_uses_simbrief_pax_and_tracker_landing_event_fpm():
    with TestClient(app) as client:
        flight = _file_flight(client)
        fid = flight["id"]
        plan = {
            "src": "simbrief",
            "fixes": [{"ident": "LSZH"}, {"ident": "EDDB"}],
            "briefing": {
                "passengers": 140,
                "pax_actual": 140,
                "weights": {"pax_count": 140},
            },
        }
        with session() as conn:
            conn.execute(
                "UPDATE flight SET simbrief_params_json = ?, actual_out_utc = ?, "
                "actual_off_utc = ?, actual_on_utc = ?, actual_in_utc = ?, "
                "track_status = 'in_block', deboarding_required = 0, deboarding_done_utc = NULL "
                "WHERE id = ?",
                (
                    json.dumps({"_ofp_plan": json.dumps(plan)}),
                    "2027-06-15T04:30:00Z", "2027-06-15T04:45:00Z",
                    "2027-06-15T06:00:00Z", "2027-06-15T06:08:00Z", fid,
                ),
            )
            conn.execute(
                "INSERT INTO track_snapshot (flight_id, source, observed_at, status, raw_json) "
                "VALUES (?, 'elevatex', ?, 'landed', ?)",
                (
                    fid, "2027-06-15T06:00:00Z",
                    json.dumps({"events": [{
                        "eventType": "Landing",
                        "args": json.dumps({"verticalSpeed": -98, "gforce": 1.0317, "groundSpeed": 58.048}),
                        "DateTime": "2027-06-15T06:00:00Z",
                    }]}),
                ),
            )
        body = client.get(f"/api/flights/{fid}/recap?at=2027-06-15T06:30:00Z").json()
        assert body["stats"]["pax"] == 140
        # ElevateX client conversion: round(-abs(verticalSpeed / 0.3048)) = -322
        assert body["stats"]["fpm"] == -322
        assert abs(body["stats"]["landing_g"] - 1.03) < 0.005
        assert abs(body["stats"]["landing_speed_kt"] - 112.8) < 0.5

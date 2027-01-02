import asyncio
import json
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi.testclient import TestClient

from app.db import row, session
from app.main import app
from app.services import chain as chain_service
from app.services import simbrief as simbrief_service
from app.services.flights import _timing as flight_timing, _turnaround_plan
from app.services.times import iso, parse_iso
from app.tracking.base import TrackState
from app.tracking.service import apply_state
from app.tracking.volanta import VolantaTracker, normalize_history_item

DAY = "2027-06-15"
AT = "2027-06-15T03:00:00Z"  # 05:00 local in Zurich, before the first push
# A tiny valid PNG (1x1) standing in for the drawn / pasted signature image.
SIG_PNG = (
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def file_flight(client: TestClient, **overrides) -> dict:
    payload = {
        "aircraft": "HB-IJL",
        "flight_number": "LX1022",
        "origin": "LSZH",
        "dest": "EDDB",
        "date": DAY,
        "etd_local": "06:30",
        "block_min": 70,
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


def test_hardware_acceleration_is_permanently_on_and_not_a_setting():
    with TestClient(app) as client:
        settings = client.get("/api/settings").json()
        assert "hardware_acceleration" not in settings["values"]
        # A stray/old request cannot persist or expose a GPU-off override.
        res = client.patch("/api/settings", json={"hardware_acceleration": False})
        assert res.status_code == 200, res.text
        assert "hardware_acceleration" not in res.json()["values"]


def test_meta_and_file_first_flight():
    with TestClient(app) as client:
        meta = client.get("/api/meta").json()
        assert meta["tracker"] == "elevatex"
        assert meta["trackers"] == ["elevatex", "volanta"]
        assert meta["simbrief_configured"] is False
        assert meta["elevatex_configured"] is False
        assert meta["volanta_configured"] is False
        assert meta["airline"]["icao"] == "SWR"
        assert meta["airline"]["iata"] == "LX"
        assert meta["airline"]["name"] == "SWISS International Air Lines"
        assert len(meta["airlines"]) == 4
        assert [a["icao"] for a in meta["airlines"]] == ["SWR", "EDW", "OAW", "CSW"]
        regs = [a["reg"] for a in meta["airline"]["aircraft"]]
        assert "HB-IJL" in regs
        assert meta["home"]["icao"] == "LSZH"
        assert meta["home"]["tz"] == "Europe/Zurich"
        assert meta["airports_count"] > 25000
        assert "airports" not in meta
        lszh = client.get("/api/airports/LSZH").json()
        assert lszh["airport"]["tz"] == "Europe/Zurich"
        rwy_idents = {r["le_ident"] for r in lszh["runways"]} | {
            r["he_ident"] for r in lszh["runways"]
        }
        assert {"10", "28", "14", "32", "16", "34"} <= rwy_idents
        eddb = client.get("/api/airports/EDDB").json()
        assert eddb["airport"]["tz"] == "Europe/Berlin"
        # No timetable-source settings survived the pivot to manual filing.
        assert "source" not in meta and "sources" not in meta
        assert client.get("/api/health").json()["tracker"] == "elevatex"
        assert client.get("/health").status_code == 200
        assert client.get("/health").json()["ok"] is True

        flight = file_flight(client)
        assert flight["flight_number"] == "LX1022"
        assert flight["callsign"] == "SWR1022"
        assert flight["aircraft"]["reg"] == "HB-IJL"
        assert flight["aircraft"]["type_icao"] == "A320"
        assert flight["origin"]["icao"] == "LSZH" and flight["origin"]["iata"] == "ZRH"
        assert flight["dest"]["icao"] == "EDDB" and flight["dest"]["iata"] == "BER"
        # Airport coordinates travel with the payload so the progression bar can follow
        # the tracked aircraft position along the route.
        assert 47.0 < flight["origin"]["lat"] < 48.0 and 8.0 < flight["origin"]["lon"] < 9.0
        assert flight["dest"]["lat"] and flight["dest"]["lon"]
        # 06:30 CEST in Zurich = 04:30Z; 70' block -> 05:40Z.
        assert flight["filed_etd_utc"] == "2027-06-15T04:30:00Z"
        assert flight["etd_utc"] == "2027-06-15T04:30:00Z"
        assert flight["eta_utc"] == "2027-06-15T05:40:00Z"
        assert flight["etd_local"] == "06:30" and flight["eta_local"] == "07:40"
        assert flight["block_min"] == 70
        assert flight["coordinated"] is False
        assert flight["turn"] is None
        assert flight["status"] == "upcoming"
        assert flight["countdown"]["next"]["code"] == "OFP"
        assert [m["code"] for m in flight["milestones"]] == [
            "OFP", "BOARD", "CLOSE", "PUSH",
        ]
        assert "dispatch.simbrief.com/options/custom" in flight["simbrief_url"]
        assert "reg=HB-IJL" in flight["simbrief_url"]
        assert "orig=LSZH" in flight["simbrief_url"]
        assert "dest=EDDB" in flight["simbrief_url"]
        assert flight["ofp_url"] is None  # no SimBrief user id configured

        listing = client.get(f"/api/flights?at={AT}&track=false").json()
        assert [f["id"] for f in listing["flights"]] == [flight["id"]]


def test_airport_search_and_runways_full_database():
    with TestClient(app) as client:
        # ICAO, IATA, name and city searches hit the worldwide database.
        assert client.get("/api/airports?q=KJFK").json()["airports"][0]["icao"] == "KJFK"
        zrh = client.get("/api/airports?q=ZRH").json()["airports"]
        assert zrh[0]["icao"] == "LSZH"
        heathrow = client.get("/api/airports?q=Heathrow").json()["airports"]
        assert any(a["icao"] == "EGLL" for a in heathrow)
        tokyo = client.get("/api/airports?q=Tokyo&limit=10").json()["airports"]
        assert any(a["icao"] in ("RJTT", "RJAA", "RJTO") for a in tokyo)
        # Single-airport endpoint accepts ICAO or IATA and returns open runways.
        assert client.get("/api/airports/ZZZZ").status_code == 404
        lszh = client.get("/api/airports/ZRH").json()
        assert lszh["airport"]["icao"] == "LSZH"
        egll = client.get("/api/airports/EGLL").json()["runways"]
        idents = {r["le_ident"] for r in egll} | {r["he_ident"] for r in egll}
        assert {"09L", "27R", "09R", "27L"} <= idents
        assert all(r["closed"] == 0 for r in egll)
        # Empty query returns a featured scheduled-service list.
        featured = client.get("/api/airports").json()["airports"]
        assert featured and all(a["scheduled_service"] == 1 for a in featured)
        # Wildcard characters in the query are treated literally.
        assert client.get("/api/airports?q=%25").status_code == 200

        # Alternate validation uses the full database.
        base = {
            "aircraft": "HB-IJL",
            "flight_number": "LX1022",
            "origin": "LSZH",
            "dest": "KJFK",
            "date": DAY,
            "etd_local": "06:30",
            "block_min": 540,
        }
        bad = client.post(f"/api/flights?at={AT}", json={**base, "alternate": "ZZZZ"})
        assert bad.status_code == 400
        assert "alternate" in bad.json()["detail"].lower()
        good = client.post(f"/api/flights?at={AT}", json={**base, "alternate": "KEWR"})
        assert good.status_code == 200, good.text
        flight = good.json()["flight"]
        assert flight["dest"]["icao"] == "KJFK"
        assert flight["dest"]["tz"] == "America/New_York"
        assert flight["alternate"] == "KEWR"
        client.delete(f"/api/flights/{flight['id']}?at={AT}")


def test_flight_only_shows_live_when_tracker_or_actuals_detect_it():
    with TestClient(app) as client:
        f = file_flight(client)  # 04:30Z-05:40Z, no tracker activity
        mid = client.get(
            "/api/flights?at=2027-06-15T05:00:00Z&track=false"
        ).json()["flights"]
        fl = next(x for x in mid if x["id"] == f["id"])
        # Filed time has started but nothing is flying/detected: still not LIVE (upcoming),
        # and the passed departure time shows the growing delay (30 min -> DELAYED).
        assert fl["status"] == "upcoming"
        assert fl["timing"]["code"] == "delayed" and fl["timing"]["basis"] == "overdue"
        assert fl["timing"]["delay_min"] == 30
        # Same for another pilot's future flight (cloud-synced view).
        with session() as conn:
            conn.execute("UPDATE flight SET owner_id = ?, owner_name = ? WHERE id = ?",
                         ("friend-uid", "Friend Pilot", f["id"]))
            conn.commit()
        friend_view = client.get(
            "/api/flights?at=2027-06-15T05:00:00Z&track=false"
        ).json()["flights"]
        assert next(x for x in friend_view if x["id"] == f["id"])["status"] == "upcoming"


def test_future_turnaround_only_coordinates_after_previous_flight_has_actuals():
    with TestClient(app) as client:
        a = file_flight(client)  # push 04:30Z, in-block 05:40Z, A320 (medium)
        assert a["timing"]["code"] == "on_time" and a["timing"]["label"] == "ON TIME"
        # B is filed early (06:05Z) vs the 55' EDDB turnaround after A (earliest 06:35Z).
        # A has not flown yet, so B stays exactly as filed and ON TIME / scheduled.
        res = client.post(
            f"/api/flights?at={AT}",
            json={
                "aircraft": "HB-IJL",
                "flight_number": "LX1023",
                "origin": "EDDB",
                "dest": "LSZH",
                "date": DAY,
                "etd_local": "08:05",
                "block_min": 70,
            },
        ).json()
        b = res["flight"]
        assert b["filed_etd_utc"] == "2027-06-15T06:05:00Z"
        assert b["etd_utc"] == "2027-06-15T06:05:00Z"
        assert b["eta_utc"] == "2027-06-15T07:15:00Z"
        assert b["coordinated"] is False and b["recalc_note"] is None
        assert res["shifts"] == []
        assert b["turn"] is None
        assert b["turn_pending_from"] == "LX1022"
        assert b["turn_pending_from"]
        assert b["timing"]["code"] == "on_time"
        assert b["timing"]["label"] == "ON TIME"
        assert b["timing"]["delay_min"] == 0

        # C is also filed ahead of B's landing+turnaround (B arrives 07:15Z, earliest C 08:00Z).
        c = file_flight(
            client, flight_number="LX1024", origin="LSZH", dest="EDDM",
            etd_local="09:45", block_min=60,  # filed 07:45Z
        )
        assert c["filed_etd_utc"] == "2027-06-15T07:45:00Z"
        assert c["etd_utc"] == "2027-06-15T07:45:00Z"
        assert c["coordinated"] is False and c["timing"]["code"] == "on_time"

        # A different aircraft never inherits HB-IJL's turnarounds.
        d = file_flight(
            client, aircraft="HB-IJN", flight_number="1100",
            origin="LSZH", dest="LSGG", etd_local="06:00", block_min=40,
        )
        assert d["flight_number"] == "LX1100"
        assert d["callsign"] == "SWR1100"
        assert d["etd_utc"] == "2027-06-15T04:00:00Z"
        assert d["turn"] is None and d["coordinated"] is False

        # Editing A earlier before it flies keeps everything as filed.
        patched = client.patch(
            f"/api/flights/{a['id']}?at={AT}", json={"etd_local": "06:00"}
        ).json()
        assert patched["flight"]["filed_etd_utc"] == "2027-06-15T04:00:00Z"
        assert patched["flight"]["eta_utc"] == "2027-06-15T05:10:00Z"
        flights = {
            f["id"]: f
            for f in client.get(f"/api/flights?at={AT}&track=false").json()["flights"]
        }
        assert flights[b["id"]]["etd_utc"] == "2027-06-15T06:05:00Z"
        assert flights[b["id"]]["timing"]["code"] == "on_time"
        assert flights[c["id"]]["etd_utc"] == "2027-06-15T07:45:00Z"
        assert flights[c["id"]]["timing"]["code"] == "on_time"

        # Once A actually flies and blocks in late (05:45Z), B is coordinated from the real
        # in-block (+35' -> 06:40Z, delayed). C stays as filed until B itself is in flight.
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            event = apply_state(
                conn, aircraft,
                TrackState(
                    reg="HB-IJL", callsign="SWR1022", flight_number="LX1022",
                    status="in_block",
                    out_utc="2027-06-15T04:30:00Z", off_utc="2027-06-15T04:40:00Z",
                    in_utc="2027-06-15T05:45:00Z", source="elevatex",
                ),
                parse_iso("2027-06-15T05:50:00Z"),
            )
        assert event and event.get("recalc")
        flights = {
            f["id"]: f
            for f in client.get(
                "/api/flights?at=2027-06-15T05:50:00Z&track=false"
            ).json()["flights"]
        }
        assert flights[b["id"]]["etd_utc"] == "2027-06-15T06:40:00Z"
        assert flights[b["id"]]["coordinated"] is True
        assert flights[b["id"]]["timing"]["code"] == "delayed"
        assert flights[b["id"]]["timing"]["delay_min"] == 35
        assert flights[b["id"]]["timing"]["basis"] == "turnaround"
        assert flights[c["id"]]["etd_utc"] == "2027-06-15T07:45:00Z"
        assert flights[c["id"]]["timing"]["code"] == "on_time"

        # Notes-only patch keeps schedule and coordination intact.
        noted = client.patch(
            f"/api/flights/{b['id']}?at={AT}",
            json={"notes": "Expect LSZH hold"},
        ).json()["flight"]
        assert noted["notes"] == "Expect LSZH hold"
        assert noted["filed_etd_utc"] == "2027-06-15T06:05:00Z"

def test_tracker_actuals_recalculate_downstream():
    with TestClient(app) as client:
        a = file_flight(client)  # LX1022 push 04:30Z, block 70
        b = file_flight(
            client, flight_number="LX1023", origin="EDDB", dest="LSZH",
            etd_local="08:05", block_min=70,
        )
        # A has not flown yet, so B stays at its filed 06:05Z push (ON TIME / scheduled).
        assert b["etd_utc"] == "2027-06-15T06:05:00Z"
        assert b["eta_utc"] == "2027-06-15T07:15:00Z"
        assert b["coordinated"] is False
        assert b["timing"]["code"] == "on_time"

        # Deterministic ElevateX-style actuals: A blocks in at 06:45Z.
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            event = apply_state(
                conn,
                aircraft,
                TrackState(
                    reg="HB-IJL",
                    callsign="SWR1022",
                    flight_number="LX1022",
                    status="in_block",
                    out_utc="2027-06-15T05:50:00Z",
                    off_utc="2027-06-15T06:00:00Z",
                    on_utc="2027-06-15T06:40:00Z",
                    in_utc="2027-06-15T06:45:00Z",
                    source="elevatex",
                ),
                parse_iso("2027-06-15T06:50:00Z"),
            )
        assert event and event.get("recalc")
        # 06:45Z + 55' = 07:40Z -> B shifts +95' from its 06:05Z filed push.
        recalc = next(s for s in event["recalc"] if s["flight_id"] == b["id"])
        assert recalc["new_etd_utc"] == "2027-06-15T07:40:00Z"
        assert recalc["shift_min"] == 95

        out = client.get(f"/api/flights?reg=HB-IJL&at=2027-06-15T06:50:00Z&track=false").json()
        by_id = {f["id"]: f for f in out["flights"]}
        a_now, b_now = by_id[a["id"]], by_id[b["id"]]
        assert a_now["status"] == "completed"
        assert a_now["track"]["source"] == "elevatex"
        assert a_now["track"]["in_utc"] == "2027-06-15T06:45:00Z"
        assert a_now["track"]["status"] == "in_block"
        # Actual in-block 06:45Z vs scheduled arrival 05:40Z -> 65 min late.
        assert a_now["timing"]["code"] == "late"
        assert a_now["timing"]["delay_min"] == 65
        assert a_now["timing"]["basis"] == "actual_in"
        assert b_now["timing"]["code"] == "late"
        assert b_now["timing"]["delay_min"] == 95
        assert b_now["etd_utc"] == "2027-06-15T07:40:00Z"
        assert b_now["eta_utc"] == "2027-06-15T08:50:00Z"
        assert b_now["filed_etd_utc"] == "2027-06-15T06:05:00Z"
        assert "LX1022" in b_now["recalc_note"]
        assert "2027-06-15T07:40:00Z" in b_now["recalc_note"]
        assert b_now["turn"]["basis"] == "actual_in"
        assert b_now["turn"]["in_utc"] == "2027-06-15T06:45:00Z"
        assert b_now["turn"]["earliest_push_utc"] == "2027-06-15T07:40:00Z"
        assert b_now["turn"]["min_turn"] == 55
        assert b_now["turn"]["slack_min"] == 0
        assert b_now["turn"]["coordinated"] is True

        # Countdown endpoint reflects the recalculated ETD: 50 min to push.
        cd = client.get(f"/api/flights/{b['id']}/countdown?at=2027-06-15T06:50:00Z").json()
        assert cd["seconds_to_etd"] == 50 * 60
        # OFP (-60) is done; Boarding (-35) comes next at 07:05Z.
        assert cd["next"]["code"] == "BOARD"


def test_tracker_clears_actuals_when_flight_returns_to_scheduled():
    with TestClient(app) as client:
        a = file_flight(client)
        b = file_flight(
            client, flight_number="LX1023", origin="EDDB", dest="LSZH",
            etd_local="08:05", block_min=70,
        )
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            event = apply_state(
                conn,
                aircraft,
                TrackState(
                    reg="HB-IJL",
                    callsign="SWR1022",
                    flight_number="LX1022",
                    status="in_block",
                    out_utc="2027-06-15T05:20:00Z",
                    off_utc="2027-06-15T05:30:00Z",
                    on_utc="2027-06-15T06:35:00Z",
                    in_utc="2027-06-15T06:40:00Z",
                    source="elevatex",
                ),
                parse_iso("2027-06-15T06:45:00Z"),
            )
        assert event and event.get("recalc")
        day = client.get(
            "/api/flights?reg=HB-IJL&at=2027-06-15T06:45:00Z&track=false"
        ).json()
        by_id = {f["id"]: f for f in day["flights"]}
        a_now, b_now = by_id[a["id"]], by_id[b["id"]]
        assert a_now["track"]["source"] == "elevatex"
        assert a_now["track"]["status"] == "in_block"
        assert a_now["track"]["in_utc"] == "2027-06-15T06:40:00Z"
        # A in-block 06:40Z + 55' at EDDB = 07:35Z; filed 06:05Z -> +90'.
        assert b_now["etd_utc"] == "2027-06-15T07:35:00Z"
        assert b_now["turn"]["basis"] == "actual_in"
        assert b_now["turn"]["from_flight"] == "LX1022"
        assert b_now["turn"]["min_turn"] == 55

        # Tracker reconnect reports pre-departure again: once departed the flight stays
        # departed — actuals and live status are never cleared/downgraded by the tracker.
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            cleared = apply_state(
                conn,
                aircraft,
                TrackState(
                    reg="HB-IJL",
                    callsign="SWR1022",
                    flight_number="LX1022",
                    status="scheduled",
                    source="elevatex",
                ),
                parse_iso(AT),
            )
        assert cleared is None
        earlier = client.get(f"/api/flights?reg=HB-IJL&at={AT}&track=false").json()
        by_id = {f["id"]: f for f in earlier["flights"]}
        a_early, b_early = by_id[a["id"]], by_id[b["id"]]
        # Actual departure/take-off and in-block remain; flight is not downgraded.
        assert a_early["track"]["out_utc"] == "2027-06-15T05:20:00Z"
        assert a_early["track"]["off_utc"] == "2027-06-15T05:30:00Z"
        assert a_early["track"]["in_utc"] == "2027-06-15T06:40:00Z"
        assert a_early["status"] == "live"
        assert b_early["etd_utc"] == "2027-06-15T07:35:00Z"


def _volanta_history_record(day: str, **overrides) -> dict:
    flight = {
        "id": f"volanta-{day}",
        "callsign": "SWR1022",
        "flightNumber": "LX1022",
        "originIcao": "LSZH",
        "destinationIcao": "EDDB",
        "aircraftRegistration": "HB-IJL",
        "state": "Completed",
        "offBlocksTime": f"{day}T04:28:00.000000",
        "onBlocksTime": f"{day}T05:44:00.000000",
        "actualRealTimeOffBlocksTime": f"{day}T04:28:00.000000",
        "actualRealTimeDepartureTime": f"{day}T04:41:00.000000",
        "actualRealTimeArrivalTime": f"{day}T05:37:00.000000",
        "actualRealTimeOnBlocksTime": f"{day}T05:44:00.000000",
        "updatedAt": f"{day}T05:46:00.000000",
        "deletedAt": None,
        "hasDiverted": False,
        "positions": [],
    }
    flight.update(overrides)
    return {"flight": flight, "summarisedPositions": []}


def test_volanta_history_applies_completed_flight_and_ignores_old_entries():
    with TestClient(app) as client:
        a = file_flight(client)  # LX1022 push 04:30Z, block 70
        b = file_flight(
            client, flight_number="LX1023", origin="EDDB", dest="LSZH",
            etd_local="08:05", block_min=70,
        )
        # A has not flown yet: B stays at its filed 06:05Z push.
        assert b["etd_utc"] == "2027-06-15T06:05:00Z"
        assert b["coordinated"] is False

        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            # Yesterday's Volanta flight with the same flight number must NOT be
            # applied to today's planned LX1022.
            old_state = normalize_history_item(_volanta_history_record("2026-12-19"))
            old_event = apply_state(
                conn, aircraft, old_state, parse_iso("2027-06-15T03:00:00Z")
            )
        assert old_event is None

        # Today's completed Volanta flight: exact logbook actuals are applied
        # and cascade to LX1023 (in-block 05:44Z + 55' = 06:39Z).
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            new_state = normalize_history_item(_volanta_history_record("2027-06-15"))
            event = apply_state(
                conn, aircraft, new_state, parse_iso("2027-06-15T05:48:00Z")
            )
        assert event and event.get("recalc")
        recalc = next(s for s in event["recalc"] if s["flight_id"] == b["id"])
        assert recalc["new_etd_utc"] == "2027-06-15T06:39:00Z"
        assert recalc["shift_min"] == 34

        out = client.get(
            "/api/flights?reg=HB-IJL&at=2027-06-15T05:48:00Z&track=false"
        ).json()
        by_id = {f["id"]: f for f in out["flights"]}
        a_now, b_now = by_id[a["id"]], by_id[b["id"]]
        assert a_now["status"] == "completed"
        assert a_now["track"]["source"] == "volanta"
        assert a_now["track"]["status"] == "in_block"
        assert a_now["track"]["out_utc"] == "2027-06-15T04:28:00Z"
        assert a_now["track"]["off_utc"] == "2027-06-15T04:41:00Z"
        assert a_now["track"]["on_utc"] == "2027-06-15T05:37:00Z"
        assert a_now["track"]["in_utc"] == "2027-06-15T05:44:00Z"
        # Arrival 05:44Z vs scheduled 05:40Z -> 4 min late, on time.
        assert a_now["timing"]["basis"] == "actual_in"
        assert a_now["timing"]["delay_min"] == 4
        assert a_now["timing"]["code"] == "on_time"
        assert b_now["etd_utc"] == "2027-06-15T06:39:00Z"
        assert b_now["eta_utc"] == "2027-06-15T07:49:00Z"
        assert b_now["turn"]["basis"] == "actual_in"
        assert b_now["turn"]["from_flight"] == "LX1022"
        assert b_now["turn"]["in_utc"] == "2027-06-15T05:44:00Z"
        assert b_now["turn"]["min_turn"] == 55
        assert b_now["turn"]["slack_min"] == 0


def test_volanta_tracker_fetches_profile_history_and_live_feed():
    with TestClient(app) as client:
        client.patch(
            "/api/settings",
            json={"tracker": "volanta", "volanta_username": "Pilot_One"},
        )
        flight = file_flight(client)  # HB-IJL LSZH->EDDB 04:30Z-05:40Z
        today_history = _volanta_history_record("2027-06-15")
        later_history = _volanta_history_record(
            "2027-06-15",
            id="volanta-later-flight",
            offBlocksTime="2027-06-15T09:30:00.000000",
            onBlocksTime="2027-06-15T10:20:00.000000",
            actualRealTimeOffBlocksTime="2027-06-15T09:30:00.000000",
            actualRealTimeDepartureTime="2027-06-15T09:40:00.000000",
            actualRealTimeArrivalTime="2027-06-15T10:15:00.000000",
            actualRealTimeOnBlocksTime="2027-06-15T10:20:00.000000",
            updatedAt="2027-06-15T10:22:00.000000",
        )
        payloads = {
            "history": [_volanta_history_record("2026-12-19")],
            "live": [],
        }

        def live_item(**overrides):
            item = {
                "id": "01a2932f-live-1",
                "callsign": "SWR1022",
                "flightNumber": "LX1022",
                "originIcao": "LSZH",
                "destinationIcao": "EDDB",
                "network": "Volanta",
                "networkUserName": "Pilot_One",
                "aircraftIcao": "A320",
                "aircraftRegistration": "HB-IJL",
                "position": {
                    "latitude": 47.6,
                    "longitude": 10.2,
                    "altitude": 15000,
                    "groundSpeed": 280,
                    "onGround": False,
                    "time": "2027-06-15T04:50:10Z",
                    "simZuluTime": "2027-06-15T04:50:05Z",
                },
            }
            item.update(overrides)
            return item

        calls: list[str] = []
        payloads["live"] = [live_item()]

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.path)
            if request.url.path == "/api/v1/Profiles/Pilot_One":
                return httpx.Response(200, json={"id": "user-uuid-1", "userName": "Pilot_One"})
            if request.url.path == "/api/v1/Flights/user/user-uuid-1":
                return httpx.Response(200, json=payloads["history"])
            if request.url.path == "/api/v1/Flights/Volanta/Slim":
                # Another pilot flying the same registration must be ignored.
                other = live_item(
                    id="other-live", networkUserName="Someone_Else", callsign="SWR9999",
                    flightNumber="LX9999",
                )
                return httpx.Response(200, json=[other, *payloads["live"]])
            return httpx.Response(404)

        async def run_once(now_iso: str, twice: bool = False):
            tracker = VolantaTracker()
            tracker._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            try:
                with session() as conn:
                    aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
                    first = await tracker.get_states(conn, aircraft, parse_iso(now_iso))
                    second = (
                        await tracker.get_states(conn, aircraft, parse_iso(now_iso))
                        if twice
                        else None
                    )
            finally:
                await tracker.aclose()
            return first, second

        try:
            states, cached_states = asyncio.run(run_once("2027-06-15T04:50:00Z", twice=True))
            # Profile + logbook + live feed fetched once; second call uses the cache.
            assert calls == [
                "/api/v1/Profiles/Pilot_One",
                "/api/v1/Flights/user/user-uuid-1",
                "/api/v1/Flights/Volanta/Slim",
            ]
            assert cached_states == states
            # Only the live flight is relevant to today's planned flight; the
            # old logbook flight (same callsign, different day) is dropped.
            assert len(states) == 1
            live = states[0]
            assert live.status == "airborne" and live.source == "volanta"
            assert live.callsign == "SWR1022" and live.flight_number == "LX1022"
            assert live.reg == "HB-IJL"
            assert live.alt_ft == 15000 and live.on_ground is False
            # First airborne observation gives provisional off-block/take-off times.
            assert live.out_utc == "2027-06-15T04:50:10Z"
            assert live.off_utc == "2027-06-15T04:50:10Z"
            assert live.observed_at == "2027-06-15T04:50:10Z"

            # After landing: on-ground near the destination is classified as landed
            # and gets a provisional landing time from first observation.
            calls.clear()
            with session() as conn:
                eddb = row(conn, "SELECT lat, lon FROM airport WHERE icao = 'EDDB'")
            payloads["live"] = [
                live_item(
                    id="01a2932f-live-2",
                    position={
                        "latitude": eddb["lat"],
                        "longitude": eddb["lon"],
                        "altitude": 180,
                        "groundSpeed": 8,
                        "onGround": True,
                        "time": "2027-06-15T05:42:00Z",
                    },
                )
            ]
            landed_states, _ = asyncio.run(run_once("2027-06-15T05:43:00Z"))
            assert len(landed_states) == 1
            landed = landed_states[0]
            assert landed.status == "landed" and landed.on_ground is True
            assert landed.on_utc == "2027-06-15T05:42:00Z"

            # Completed flight: the logbook supplies exact times. When the
            # logbook has several flights with the same callsign, only the one
            # whose block window is closest to the planned flight is applied.
            payloads["live"] = []
            payloads["history"] = [
                _volanta_history_record("2026-12-19"),
                later_history,
                today_history,
            ]
            completed_states, _ = asyncio.run(run_once("2027-06-15T05:50:00Z"))
            assert len(completed_states) == 1
            completed = completed_states[0]
            assert completed.status == "in_block"
            assert completed.out_utc == "2027-06-15T04:28:00Z"
            assert completed.in_utc == "2027-06-15T05:44:00Z"
            assert completed.off_utc == "2027-06-15T04:41:00Z"
            assert completed.on_utc == "2027-06-15T05:37:00Z"
        finally:
            client.delete(f"/api/flights/{flight['id']}")


def test_delay_cascades_through_a_multi_leg_chain():
    with TestClient(app) as client:
        a = file_flight(client)  # LX1022 LSZH->EDDB 04:30Z, lands 05:40Z
        b = file_flight(
            client, flight_number="LX1023", origin="EDDB", dest="LSZH",
            etd_local="08:05", block_min=70,  # filed 06:05Z
        )
        c = file_flight(
            client, flight_number="LX1024", origin="LSZH", dest="EDDM",
            etd_local="09:50", block_min=60,  # filed 07:50Z, after B's 07:45Z ETA
        )
        # A has not flown yet: B and C stay as filed and ON TIME / scheduled.
        assert b["etd_utc"] == "2027-06-15T06:05:00Z"
        assert c["etd_utc"] == "2027-06-15T07:50:00Z"
        assert b["timing"]["code"] == "on_time" and b["timing"]["delay_min"] == 0
        assert c["timing"]["code"] == "on_time" and c["timing"]["delay_min"] == 0

        def report_a_in_block(in_utc):
            with session() as conn:
                aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
                return apply_state(
                    conn,
                    aircraft,
                    TrackState(
                        reg="HB-IJL",
                        callsign="SWR1022",
                        flight_number="LX1022",
                        status="in_block",
                        in_utc=in_utc,
                        source="elevatex",
                    ),
                    parse_iso(in_utc),
                )

        # A lands 5 min late (05:45Z): B slips to 06:40Z (+35' delayed) because A is
        # now in flight/has actuals. C stays as filed until B itself is in flight.
        event = report_a_in_block("2027-06-15T05:45:00Z")
        assert event and event.get("recalc")
        changes = {s["flight_number"]: s for s in event["recalc"]}
        assert changes["LX1023"]["new_etd_utc"] == "2027-06-15T06:40:00Z"
        assert changes["LX1023"]["shift_min"] == 35
        assert "LX1024" not in changes

        out = {
            f["flight_number"]: f
            for f in client.get(
                "/api/flights?reg=HB-IJL&at=2027-06-15T05:50:00Z&track=false"
            ).json()["flights"]
        }
        assert out["LX1022"]["timing"]["code"] == "on_time"  # actual +5'
        assert out["LX1023"]["timing"]["code"] == "delayed"
        assert out["LX1023"]["timing"]["delay_min"] == 35
        assert out["LX1023"]["timing"]["basis"] == "turnaround"
        assert "LX1022" in out["LX1023"]["recalc_note"]
        assert out["LX1024"]["timing"]["code"] == "on_time"
        assert out["LX1024"]["timing"]["delay_min"] == 0

        # A slips further to 06:30Z (+50'): B cascades again; C still waits for B.
        event2 = report_a_in_block("2027-06-15T06:30:00Z")
        changes2 = {s["flight_number"]: s for s in event2["recalc"]}
        assert changes2["LX1023"]["new_etd_utc"] == "2027-06-15T07:25:00Z"
        assert changes2["LX1023"]["shift_min"] == 80
        assert "LX1024" not in changes2
        out2 = {
            f["flight_number"]: f
            for f in client.get(
                "/api/flights?reg=HB-IJL&at=2027-06-15T06:35:00Z&track=false"
            ).json()["flights"]
        }
        assert out2["LX1022"]["timing"]["code"] == "late"
        assert out2["LX1022"]["timing"]["delay_min"] == 50
        assert out2["LX1023"]["timing"]["code"] == "late"
        assert out2["LX1024"]["timing"]["code"] == "on_time"
        assert out2["LX1024"]["timing"]["delay_min"] == 0


def test_aircraft_lock_prevents_overlapping_planned_flights():
    with TestClient(app) as client:
        first = file_flight(client)  # HB-IJL 04:30Z–05:40Z
        assert first["filed_etd_utc"] == "2027-06-15T04:30:00Z"
        assert first["eta_utc"] == "2027-06-15T05:40:00Z"

        # Any overlapping block on the same aircraft is rejected with a clear lock error.
        # (The aircraft is at EDDB after LX1022, so the next flight departs EDDB.)
        for etd in ("06:45", "07:00", "07:30"):
            blocked = client.post(f"/api/flights?at={AT}", json={
                "aircraft": "HB-IJL", "flight_number": "LX1025", "origin": "EDDB",
                "dest": "LSZH", "date": DAY, "etd_local": etd, "block_min": 70,
            })
            assert blocked.status_code == 409, blocked.text
            detail = blocked.json()["detail"]
            assert "HB-IJL is locked by LX1022" in detail
            assert "cannot be double-booked" in detail

        # Starting exactly at the previous ETA is not an overlap; it is allowed
        # and coordinated for the EDDB outstation turnaround (55').
        boundary = file_flight(
            client, flight_number="LX1023", origin="EDDB", dest="LSZH",
            etd_local="07:40", block_min=70,  # 05:40Z = first ETA
        )
        assert boundary["filed_etd_utc"] == "2027-06-15T05:40:00Z"
        assert boundary["etd_utc"] == "2027-06-15T05:40:00Z"
        assert boundary["coordinated"] is False

        # A different aircraft can be planned at the same time.
        other = file_flight(
            client, aircraft="HB-IJN", flight_number="LX1100",
            etd_local="06:30", block_min=70,
        )
        assert other["etd_utc"] == "2027-06-15T04:30:00Z"

        # Amending an existing flight onto a locked aircraft/time is rejected. HB-IJL is back at
        # LSZH after LX1023 (filed 05:40Z), so an LSZH departure at 08:10 local (06:10Z) is
        # route-valid but overlaps LX1023's block -> lock error.
        move = client.patch(
            f"/api/flights/{other['id']}?at={AT}",
            json={"aircraft": "HB-IJL", "etd_local": "08:10"},
        )
        assert move.status_code == 409, move.text
        assert "HB-IJL is locked" in move.json()["detail"]
        earlier = client.patch(
            f"/api/flights/{boundary['id']}?at={AT}", json={"etd_local": "07:10"}
        )
        assert earlier.status_code == 409
        assert "HB-IJL is locked by LX1022" in earlier.json()["detail"]

        # Notes-only edits don't re-run the lock check.
        noted = client.patch(
            f"/api/flights/{boundary['id']}?at={AT}", json={"notes": "Gate B"}
        )
        assert noted.status_code == 200
        assert noted.json()["flight"]["notes"] == "Gate B"

        # Once the blocking flights are cancelled the time is available again.
        client.delete(f"/api/flights/{boundary['id']}?at={AT}")
        client.delete(f"/api/flights/{first['id']}?at={AT}")
        freed = file_flight(
            client, flight_number="LX1026", etd_local="06:45", block_min=70,
        )
        assert freed["filed_etd_utc"] == "2027-06-15T04:45:00Z"


def test_flight_release_signoff_void_on_amendment_and_completion():
    with TestClient(app) as client:
        flight = file_flight(client)  # LX1022, push 04:30Z
        fid = flight["id"]
        assert flight["released"] is False
        assert flight["released_at_utc"] is None and flight["released_by"] is None

        # Sign first (drawn / pasted signature image), then type your name as PIC.
        assert client.patch("/api/settings", json={"pilot_name": "Etienne Pilot"}).status_code == 200
        for bad_signature in ("", "   "):
            missing = client.post(
                f"/api/flights/{fid}/release?at={AT}",
                json={"signature": bad_signature, "signature_image": SIG_PNG},
            )
            assert missing.status_code == 400
            assert "cannot be signed without" in missing.json()["detail"]
        assert (
            client.post(
                f"/api/flights/{fid}/release?at={AT}", json={"signature": "A", "signature_image": SIG_PNG}
            ).status_code
            == 400
        )
        assert (
            client.post(
                f"/api/flights/{fid}/release?at={AT}",
                json={"signature": "x" * 81, "signature_image": SIG_PNG},
            ).status_code
            == 400
        )
        wrong_pic = client.post(
            f"/api/flights/{fid}/release?at={AT}",
            json={"signature": "Someone Else", "signature_image": SIG_PNG},
        )
        assert wrong_pic.status_code == 400
        assert (
            "Please enter your name exactly as it appears on your pilot profile (PIC: Etienne Pilot)"
            in wrong_pic.json()["detail"]
        )

        # The drawn / pasted signature image is mandatory too — a name alone cannot sign.
        no_image = client.post(
            f"/api/flights/{fid}/release?at={AT}", json={"signature": "Etienne Pilot"}
        )
        assert no_image.status_code == 400
        assert "Please draw or paste your signature first" in no_image.json()["detail"]
        for bad_image in ("not-an-image", "data:image/png;base64,AAAA", "data:text/plain;base64,aGVsbG8="):
            rejected = client.post(
                f"/api/flights/{fid}/release?at={AT}",
                json={"signature": "Etienne Pilot", "signature_image": bad_image},
            )
            assert rejected.status_code == 400

        # Release signing requires the aircraft to be detected LIVE on stand in the sim.
        blocked = client.post(
            f"/api/flights/{fid}/release?at={AT}",
            json={"signature": "Etienne Pilot", "signature_image": SIG_PNG},
        )
        assert blocked.status_code == 400
        assert "once the flight is LIVE" in blocked.json()["detail"]
        mark_live_on_stand(fid)

        # PIC signs the release (signature image stored; whitespace-normalized name, UTC time + event).
        signed_at = "2027-06-15T03:35:00Z"
        r = client.post(
            f"/api/flights/{fid}/release?at={signed_at}",
            json={"signature": "  Etienne   Pilot  ", "signature_image": SIG_PNG},
        )
        assert r.status_code == 200, r.text
        released = r.json()["flight"]
        assert released["released"] is True
        assert released["released_by"] == "Etienne Pilot"
        assert released["released_at_utc"] == signed_at
        assert released["release_signature"] == SIG_PNG
        assert released["events"][0]["kind"] == "released"
        assert "Etienne Pilot" in released["events"][0]["detail"]

        # Remarks-only edits do not void the release (or its signature).
        noted = client.patch(
            f"/api/flights/{fid}?at={AT}", json={"notes": "Gate A42"}
        ).json()
        assert noted["release_voided"] is False
        assert noted["flight"]["released"] is True
        assert noted["flight"]["released_by"] == "Etienne Pilot"
        assert noted["flight"]["release_signature"] == SIG_PNG

        # Amending an operational detail voids the release and its signature, and logs it.
        amended = client.patch(
            f"/api/flights/{fid}?at={AT}", json={"etd_local": "07:00"}
        ).json()
        assert amended["release_voided"] is True
        assert amended["flight"]["released"] is False
        assert amended["flight"]["released_at_utc"] is None
        assert amended["flight"]["released_by"] is None
        assert amended["flight"]["release_signature"] is None
        event_kinds = [e["kind"] for e in amended["flight"]["events"]]
        assert "release_void" in event_kinds

        # Re-sign with different casing/spacing: accepted, recorded as the canonical pilot name.
        resigned = client.post(
            f"/api/flights/{fid}/release?at={signed_at}",
            json={"signature": "  etienne   PILOT ", "signature_image": SIG_PNG},
        )
        assert resigned.status_code == 200, resigned.text
        assert resigned.json()["flight"]["released_by"] == "Etienne Pilot"
        assert resigned.json()["flight"]["release_signature"] == SIG_PNG
        voided = client.delete(f"/api/flights/{fid}/release?at={AT}").json()
        assert voided["flight"]["released"] is False
        assert voided["flight"]["release_signature"] is None
        assert voided["flight"]["events"][0]["kind"] == "release_void"
        assert "voided by pilot" in voided["flight"]["events"][0]["detail"]
        # Idempotent void.
        assert client.delete(f"/api/flights/{fid}/release?at={AT}").status_code == 200

        # Once the flight is completed, a release can no longer be signed.
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            event = apply_state(
                conn,
                aircraft,
                TrackState(
                    reg="HB-IJL", callsign="SWR1022", flight_number="LX1022",
                    status="in_block", out_utc="2027-06-15T05:00:00Z",
                    in_utc="2027-06-15T06:00:00Z", source="volanta",
                ),
                parse_iso("2027-06-15T06:05:00Z"),
            )
        assert event is not None
        late = client.post(
            "/api/flights/%d/release?at=2027-06-15T06:10:00Z" % fid,
            json={"signature": "Etienne Pilot", "signature_image": SIG_PNG},
        )
        assert late.status_code == 400
        assert "already completed" in late.json()["detail"]
        assert (
            client.post(
                "/api/flights/999999/release", json={"signature": "X Y", "signature_image": SIG_PNG}
            ).status_code
            == 404
        )


def test_flight_release_can_be_signed_late_while_airborne():
    """Late release: a live flight already in the air can still be signed before completion."""
    with TestClient(app) as client:
        flight = file_flight(client, etd_local="06:30")
        fid = flight["id"]
        assert client.patch("/api/settings", json={"pilot_name": "Etienne Pilot"}).status_code == 200
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            event = apply_state(
                conn,
                aircraft,
                TrackState(
                    reg="HB-IJL", callsign="SWR1022", flight_number="LX1022",
                    status="airborne", out_utc="2027-06-15T04:45:00Z",
                    off_utc="2027-06-15T04:55:00Z",
                    lat=49.2, lon=10.5, alt_ft=32000, ground_speed_kt=440,
                    heading_deg=45, on_ground=False, source="elevatex",
                ),
                parse_iso("2027-06-15T05:20:00Z"),
            )
            assert event is not None
            conn.commit()
            live = row(conn, "SELECT actual_out_utc, actual_off_utc, actual_on_utc, actual_in_utc, track_status FROM flight WHERE id = ?", (fid,))
            assert live["actual_off_utc"] == "2027-06-15T04:55:00Z" and live["track_status"] == "airborne"

        signed_at = "2027-06-15T05:25:00Z"
        r = client.post(
            f"/api/flights/{fid}/release?at={signed_at}",
            json={"signature": "Etienne Pilot", "signature_image": SIG_PNG},
        )
        assert r.status_code == 200, r.text
        released = r.json()["flight"]
        assert released["status"] == "live"
        assert released["released"] is True and released["released_by"] == "Etienne Pilot"
        assert released["released_at_utc"] == signed_at and released["release_signature"] == SIG_PNG
        assert released["events"][0]["kind"] == "released"


def test_full_swiss_group_fleet_and_geneva_second_home_base():
    from app.swiss_fleet import ALL_FLEET, SWISS_FLEET

    with TestClient(app) as client:
        meta = client.get("/api/meta").json()
        assert set(meta["home_bases"]) == {"LSZH", "LSGG"}
        assert [a["icao"] for a in meta["airlines"]] == ["SWR", "EDW", "OAW", "CSW"]
        counts = {a["icao"]: len(a["aircraft"]) for a in meta["airlines"]}
        assert counts == {"SWR": 87, "EDW": 25, "OAW": 22, "CSW": 5}
        assert meta["airline"]["icao"] == "SWR"
        swiss = {a["reg"]: a for a in meta["airline"]["aircraft"]}
        assert len(swiss) == len(SWISS_FLEET) == 87
        fleet = {a["reg"]: a for air in meta["airlines"] for a in air["aircraft"]}
        assert len(fleet) == len(ALL_FLEET) == 139
        # Chair Airlines (CSW / CS, callsign EIGER) is the fourth Swiss carrier.
        chair_airline = next(a for a in meta["airlines"] if a["icao"] == "CSW")
        assert chair_airline["iata"] == "CS" and chair_airline["callsign"] == "EIGER"
        assert chair_airline["name"] == "Chair Airlines" and chair_airline["home_base"] == "LSZH"
        chair_regs = {a["reg"] for a in chair_airline["aircraft"]}
        assert chair_regs == {"HB-JOJ", "HB-JOK", "HB-JOP", "HB-JOS", "HB-JOO"}
        assert fleet["HB-JOJ"]["type_icao"] == "A319" and fleet["HB-JOJ"]["category"] == "medium"
        assert fleet["HB-JOP"]["type_icao"] == "A320" and chair_airline["iata"] == "CS"
        assert fleet["HB-JOO"]["type_name"] == "Airbus A320-214"
        for reg in ("HB-IFA", "HB-IFD", "HB-JDM", "HB-JPH", "HB-JNA", "HB-IJL",
                    "HB-IHA", "HB-JDB", "HB-AZA", "HB-JVM", "HB-AZM"):
            assert reg in fleet
        assert "HB-IJB" not in fleet
        assert swiss["HB-IFA"]["type_icao"] == "A359"
        assert swiss["HB-IFA"]["category"] == "heavy" and swiss["HB-IFA"]["min_turn"] == 75
        assert swiss["HB-JDM"]["type_icao"] == "A20N" and swiss["HB-JDM"]["category"] == "medium"
        assert swiss["HB-JPH"]["type_icao"] == "A21N"
        assert swiss["HB-IFA"]["photo_url"]  # bundled SWISS fleet photo
        assert swiss["HB-JDA"]["icao24"] == "4b1812"
        # Edelweiss and Helvetic aircraft with their profiles and bundled photos.
        assert fleet["HB-IHA"]["type_icao"] == "A359" and fleet["HB-IHA"]["operator"] == "Edelweiss Air"
        assert fleet["HB-IHA"]["photo_url"] and fleet["HB-IHA"]["min_turn"] == 75
        assert fleet["HB-JLQ"]["operator"] == "Edelweiss Air"
        assert fleet["HB-JDB"]["type_icao"] == "A20N" and fleet["HB-JDB"]["operator_icao"] == "EDW"
        assert fleet["HB-AZA"]["type_icao"] == "E290" and fleet["HB-AZA"]["category"] == "light"
        assert fleet["HB-AZA"]["min_turn"] == 35 and fleet["HB-AZA"]["operator_icao"] == "OAW"
        assert fleet["HB-JVM"]["type_icao"] == "E190" and fleet["HB-JVM"]["photo_url"]
        assert fleet["HB-AZM"]["type_icao"] == "E295"

        # LSZH -> LSGG then LSGG -> LSZH on HB-IJL (medium, base gap 45').
        # Geneva is a SWISS home base, so no outstation buffer applies there.
        leg1 = file_flight(
            client, aircraft="HB-IJL", flight_number="LX2800",
            origin="LSZH", dest="LSGG", etd_local="06:30", block_min=45,
        )
        leg2 = file_flight(
            client, aircraft="HB-IJL", flight_number="LX2801",
            origin="LSGG", dest="LSZH", etd_local="07:30", block_min=45,
        )
        assert leg1["etd_utc"] == "2027-06-15T04:30:00Z"
        assert leg1["eta_utc"] == "2027-06-15T05:15:00Z"
        # 07:30 Geneva = 05:30Z; previous flight has not flown, so leg2 stays at 05:30Z.
        assert leg2["filed_etd_utc"] == "2027-06-15T05:30:00Z"
        assert leg2["etd_utc"] == "2027-06-15T05:30:00Z"
        assert leg2["coordinated"] is False
        assert leg2["turn"] is None
        assert leg2["turn_pending_from"] == "LX2800"
        assert leg2["arrival_briefing"]["airport"]["icao"] == "LSZH"
        assert leg2["arrival_briefing"]["airport"]["is_home_base"] is True
        # Pure outstation buffer checks still apply at LSGG as base.
        assert chain_service.outstation_extra(
            {"icao": "LSGG", "airport_type": "large_airport", "scheduled_service": 1},
            "heavy",
            "LSZH",
        ) == 0
        assert chain_service.outstation_extra(
            {"icao": "EDDB", "airport_type": "large_airport", "scheduled_service": 1},
            "heavy",
            "LSZH",
        ) == 15


def test_aircraft_categories_outstation_buffers_and_arrival_briefing():
    # Pure outstation-buffer rules.
    assert chain_service.outstation_extra(
        {"icao": "LSZH", "airport_type": "large_airport", "scheduled_service": 1},
        "heavy",
        "LSZH",
    ) == 0
    assert chain_service.outstation_extra(
        {"icao": "EDDB", "airport_type": "large_airport", "scheduled_service": 1},
        "heavy",
        "LSZH",
    ) == 15
    assert chain_service.outstation_extra(
        {"icao": "EDDB", "airport_type": "small_airport", "scheduled_service": 0},
        "medium",
        "LSZH",
    ) == 15

    with TestClient(app) as client:
        meta = client.get("/api/meta").json()
        fleet = {a["reg"]: a for a in meta["airline"]["aircraft"]}
        assert fleet["HB-JBA"]["category"] == "light" and fleet["HB-JBA"]["min_turn"] == 35
        assert fleet["HB-IJL"]["category"] == "medium" and fleet["HB-IJL"]["min_turn"] == 45
        assert fleet["HB-JHA"]["category"] == "heavy" and fleet["HB-JHA"]["min_turn"] == 75
        assert fleet["HB-JNA"]["category"] == "heavy" and fleet["HB-JNA"]["min_turn"] == 90

        try:
            # Light A220 LSZH -> EDDB. Arrival briefing at the EDDB outstation:
            # 35' light base + 10' outstation = 45'.
            light = file_flight(
                client, aircraft="HB-JBA", flight_number="LX2100",
                etd_local="06:30", block_min=70,
            )
            assert light["aircraft"]["category"] == "light"
            brief = light["arrival_briefing"]
            assert brief["airport"]["icao"] == "EDDB"
            assert brief["airport"]["is_home_base"] is False
            assert brief["turnaround"]["role"] == "outstation"
            assert brief["turnaround"]["base_turn_min"] == 35
            assert brief["turnaround"]["outstation_extra_min"] == 10
            assert brief["turnaround"]["min_turn"] == 45
            assert brief["turnaround"]["category"] == "light"
            assert any(r["le_ident"] == "06L" or r["he_ident"] == "24L" for r in brief["runways"])
            plan = brief["turnaround_plan"]
            assert plan["airport_tier"] == "major"  # EDDB is a large scheduled airport
            assert plan["power"]["mode"] == "off" and plan["power"]["badge"] == "APU OFF"
            assert plan["power"]["start_apu_before_min"] == 15  # narrowbody
            assert plan["fuel"]["method"] == "hydrant"
            assert plan["baggage"]["method"] == "bulk"
            # No onward leg was filed when LX2100 was created: plan for a typical 90' sector.
            assert plan["basis"]["estimated"] is True
            assert plan["basis"]["block_min"] == 90
            assert plan["catering"]["required"] is True
            assert plan["catering"]["level"] == "standard"
            assert plan["cleaning"]["level"] == "standard"
            assert plan["lavatory"]["required"] is True
            assert plan["potable_water"]["required"] is False  # 90' < 120'
            assert "Passenger deboarding & boarding" in brief["tasks"]
            assert "Aircraft walkaround & dispatch" in brief["tasks"]
            assert any(t.startswith("Refuelling — hydrant dispenser") for t in brief["tasks"])
            assert any("EDDB is an outstation" in note and "not one of the SWISS home bases" in note for note in brief["notes"])
            assert any("Planning minimums" in note for note in brief["notes"])
            assert any("Catering high-loader truck" in e["name"] for e in plan["equipment"])

            # Next flight on the same A220 departs EDDB -> LSZH. The gap at EDDB
            # is 45' (light + outstation), and the briefing at LSZH is home base.
            back = file_flight(
                client, aircraft="HB-JBA", flight_number="LX2101",
                origin="EDDB", dest="LSZH", etd_local="08:05", block_min=70,
            )
            assert back["filed_etd_utc"] == "2027-06-15T06:05:00Z"
            # A has not flown yet, so the return leg stays at its filed 06:05Z push.
            assert back["etd_utc"] == "2027-06-15T06:05:00Z"
            assert back["coordinated"] is False
            assert back["turn"] is None
            assert back["turn_pending_from"] == "LX2100"
            # Re-read LX2100: its EDDB turnaround now plans for the real next leg LX2101 (70').
            light_now = client.get(f"/api/flights/{light['id']}?at={AT}").json()
            plan_now = light_now["arrival_briefing"]["turnaround_plan"]
            assert plan_now["basis"]["estimated"] is False
            assert plan_now["basis"]["next_flight_number"] == "LX2101"
            assert plan_now["basis"]["block_min"] == 70
            assert plan_now["basis"]["sector"] == "1h10"
            assert plan_now["basis"]["to_iata"] == "ZRH"
            assert plan_now["basis"]["departure_local"] == "08:05"  # filed EDDB LT
            assert plan_now["catering"]["required"] is True
            assert plan_now["cleaning"]["level"] == "quick"  # 70' < 90'
            assert plan_now["lavatory"]["required"] is True  # 70' >= 60'
            home_brief = back["arrival_briefing"]
            assert home_brief["airport"]["icao"] == "LSZH"
            assert home_brief["airport"]["is_home_base"] is True
            assert home_brief["turnaround"]["role"] == "home_base"
            assert home_brief["turnaround"]["outstation_extra_min"] == 0
            assert home_brief["turnaround"]["min_turn"] == 35
            home_plan = home_brief["turnaround_plan"]
            assert home_plan["airport_tier"] == "home_base"
            assert home_plan["power"]["mode"] == "off"
            assert any("FEGP" in e["name"] for e in home_plan["equipment"])
            assert any("Home base LSZH" in note for note in home_brief["notes"])

            # Heavy B777: 90' base + 15' outstation = 105' at EDDB.
            heavy = file_flight(
                client, aircraft="HB-JNA", flight_number="LX8",
                etd_local="10:00", block_min=540,
            )
            assert heavy["aircraft"]["category"] == "heavy"
            assert heavy["aircraft"]["category_label"] == "Heavy / long-haul aircraft"
            hb = heavy["arrival_briefing"]
            assert hb["turnaround"]["base_turn_min"] == 90
            assert hb["turnaround"]["outstation_extra_min"] == 15
            assert hb["turnaround"]["min_turn"] == 105
            hplan = hb["turnaround_plan"]
            assert hplan["baggage"]["method"] == "ULD"
            assert hplan["power"]["start_apu_before_min"] == 30  # widebody
            assert hplan["catering"]["required"] is True and hplan["catering"]["level"] == "enhanced"
            assert hplan["potable_water"]["level"] == "full"
            assert any("Cargo high-loaders" in e["name"] for e in hplan["equipment"])
            assert "Cargo & baggage unloading / loading" in hb["tasks"]
            assert "Engineering & walkaround check" in hb["tasks"]
            assert "Crew change & dispatch" in hb["tasks"]
        finally:
            for f in client.get(f"/api/flights?at={AT}&track=false").json()["flights"]:
                client.delete(f"/api/flights/{f['id']}?at={AT}")


def test_turnaround_plan_service_rules_apu_and_equipment():
    def turn(cat="medium", home=False, base=45, extra=10):
        return {
            "category": cat, "category_label": cat.title(), "is_home_base": home,
            "role": "home_base" if home else "outstation",
            "base_turn_min": base, "outstation_extra_min": extra,
            "min_turn": base + extra, "limited_handling": False,
        }

    def airport(icao, tz, atype, scheduled, iata):
        return {
            "icao": icao, "iata": iata, "tz": tz, "airport_type": atype,
            "scheduled_service": scheduled, "name": icao, "city": "", "country": "",
            "elevation_ft": 100, "lat": 0, "lon": 0,
        }

    def nxt(block, etd_utc, dest="ZRH", number="LX900"):
        return {"flight_number": number, "dest_icao": "LSZH", "dest_iata": dest,
                "block_min": block, "etd_utc": etd_utc}

    lsZH = airport("LSZH", "Europe/Zurich", "large_airport", 1, "ZRH")
    lepa = airport("LEPA", "Europe/Madrid", "large_airport", 1, "PMI")
    regional = airport("EDNY", "Europe/Berlin", "medium_airport", 1, "FDH")
    limited = airport("LSZR", "Europe/Zurich", "small_airport", 0, "ACH")

    # Home base + A220 + very short 45' sector: APU off, FEGP/PCA, jet bridge,
    # no catering truck (<50'), quick tidy, lavatory/water checks only, hydrant fuel.
    p = _turnaround_plan(lsZH, turn("light", True, 35, 0), nxt(45, "2027-06-15T07:00:00Z"))
    assert p["airport_tier"] == "home_base" and p["power"]["mode"] == "off"
    assert p["power"]["badge"] == "APU OFF" and p["power"]["start_apu_before_min"] == 10
    assert p["power"]["rule_name"] == "Zurich"
    assert "AIP Switzerland LSZH" in p["power"]["rule_source"]
    assert "50 min" in p["power"]["detail"] and "70 min" in p["power"]["detail"]
    assert p["catering"]["required"] is False and p["catering"]["level"] == "none"
    assert "not required" in p["catering"]["name"].lower()
    assert p["cleaning"]["level"] == "quick"
    assert p["lavatory"]["required"] is False and p["lavatory"]["level"] == "check"
    assert p["potable_water"]["level"] == "check" and p["potable_water"]["required"] is False
    assert p["fuel"]["method"] == "hydrant"
    assert p["baggage"]["method"] == "bulk"
    assert p["basis"]["time_of_day"] == "breakfast"
    names = [e["name"] for e in p["equipment"]]
    assert any("FEGP" in n for n in names) and any("PCA" in n for n in names)
    assert any("Jet bridge" in n for n in names)
    assert any("Belt loader" in n for n in names)
    assert any("Hydrant dispenser" in n for n in names)
    assert any("Pushback tug" in n for n in names)
    assert not any("Catering high-loader" in n for n in names)
    assert not any("De-icing" in n for n in names)  # June
    assert p["groups"][0]["label"] == "Standard services"
    assert p["groups"][1]["label"] == "Additional services (as required)"
    assert p["groups"][0]["items"][0]["name"] == "Passenger deboarding & boarding"
    # Each service line names the equipment that performs it (equipment is listed once).
    std = p["groups"][0]["items"]
    assert all("equipment" in item for item in std + p["groups"][1]["items"])
    power_item = next(i for i in std if i["name"] == "Ground power & air")
    assert "FEGP" in power_item["equipment"] and "PCA" in power_item["equipment"]
    push_item = next(i for i in std if i["name"] == "Pushback")
    assert push_item["equipment"] == "Pushback tug + towbar"
    fuel_item = next(i for i in std if i["name"].startswith("Refuelling"))
    assert fuel_item["equipment"] == "Hydrant dispenser"
    catering_item = next(i for i in p["groups"][1]["items"] if i["name"].startswith("Catering"))
    assert catering_item["equipment"] is None  # not required on a 45' sector -> no catering truck

    # Major outstation (Palma), A320: APU off, fixed GPU/PCA, hydrant fuel.
    # 70' sector -> standard catering, quick tidy, full lavatory, water check.
    p = _turnaround_plan(lepa, turn("medium", False, 45, 10), nxt(70, "2027-06-15T07:30:00Z"))
    assert p["airport_tier"] == "major" and p["power"]["mode"] == "off"
    assert p["catering"]["required"] is True and p["catering"]["level"] == "standard"
    assert p["cleaning"]["level"] == "quick"
    assert p["lavatory"]["required"] is True and p["lavatory"]["level"] == "service"
    assert p["potable_water"]["required"] is False
    assert p["fuel"]["method"] == "hydrant"
    assert any("Catering high-loader" in e["name"] for e in p["equipment"])
    assert p["basis"]["time_of_day"] == "breakfast"

    # 2h sector at lunch time -> standard clean, potable water top-up.
    p = _turnaround_plan(lepa, turn("medium", False, 45, 10), nxt(120, "2027-06-15T12:00:00Z"))
    assert p["cleaning"]["level"] == "standard"
    assert p["potable_water"]["required"] is True and p["potable_water"]["level"] == "top_up"
    assert p["catering"]["level"] == "standard"
    assert p["basis"]["time_of_day"] == "lunch"

    # 3h20 sector -> enhanced hot-meal catering, still standard clean (<6h medium).
    p = _turnaround_plan(lepa, turn("medium", False, 45, 10), nxt(200, "2027-06-15T18:30:00Z"))
    assert p["catering"]["required"] is True and p["catering"]["level"] == "enhanced"
    assert p["cleaning"]["level"] == "standard"
    assert p["potable_water"]["level"] == "top_up"
    assert p["basis"]["time_of_day"] == "dinner"

    # 6h+ long-haul sector -> full catering, deep clean, full potable water.
    p = _turnaround_plan(lepa, turn("medium", False, 45, 10), nxt(400, "2027-06-15T08:00:00Z"))
    assert p["catering"]["level"] == "full"
    assert p["cleaning"]["level"] == "deep"
    assert p["potable_water"]["level"] == "full" and p["potable_water"]["required"] is True

    # Widebody (heavy) at Zurich: ULD cargo, crew change; ZRH normal APU start is
    # still 10' before off-block (engine start), with the 70' fallback in the rule.
    p = _turnaround_plan(lsZH, turn("heavy", True, 90, 0), nxt(300, "2027-06-15T08:00:00Z"))
    assert p["baggage"]["method"] == "ULD"
    assert p["power"]["rule_name"] == "Zurich"
    assert p["power"]["start_apu_before_min"] == 10
    assert p["cleaning"]["level"] == "deep"  # heavy + 180'+
    assert p["potable_water"]["level"] == "full"
    assert p["catering"]["level"] == "enhanced"
    assert any("Cargo high-loaders" in e["name"] for e in p["equipment"])
    std_names = [i["name"] for i in p["groups"][0]["items"]]
    assert "Crew change & dispatch" in std_names
    assert "Engineering & walkaround check" in std_names

    # Regional airport: mobile GPU + PCA preferred (APU off if connected), fuel truck, stairs.
    p = _turnaround_plan(regional, turn("medium", False, 45, 10), nxt(70, "2027-06-15T08:00:00Z"))
    assert p["airport_tier"] == "regional"
    assert p["power"]["mode"] == "off_if_available" and p["power"]["badge"] == "GPU + PCA"
    assert "Mobile GPU" in p["power"]["source"]
    assert p["fuel"]["method"] == "truck"
    assert "Passenger stairs" in p["access"]["label"]
    names = [e["name"] for e in p["equipment"]]
    assert any("Mobile GPU" in n for n in names) and any("Fuel truck" in n for n in names)

    # Limited handling (small/unscheduled): APU stays ON, mobile fuel truck, stairs/airstairs.
    p = _turnaround_plan(limited, turn("light", False, 35, 15), nxt(70, "2027-06-15T08:00:00Z"))
    assert p["airport_tier"] == "limited"
    assert p["power"]["mode"] == "on" and p["power"]["badge"] == "APU ON"
    assert p["power"]["start_apu_before_min"] is None
    assert p["fuel"]["method"] == "truck"
    assert "airstairs" in p["access"]["label"]
    assert any(e["name"] == "APU (running)" for e in p["equipment"])

    # Winter standby: de-icing rig appears for Nov-Mar departures only.
    winter = _turnaround_plan(lsZH, turn("light", True, 35, 0), nxt(70, "2027-01-15T07:00:00Z"))
    assert winter["deicing"]["standby"] is True
    assert any(e["name"] == "De-icing rig" for e in winter["equipment"])
    summer = _turnaround_plan(lsZH, turn("light", True, 35, 0), nxt(70, "2027-07-15T07:00:00Z"))
    assert summer["deicing"]["standby"] is False
    assert not any(e["name"] == "De-icing rig" for e in summer["equipment"])

    # No onward leg filed: plan for a typical 1h30 sector departing after the minimum turn.
    p = _turnaround_plan(lsZH, turn("light", True, 35, 0), None, "2027-06-15T06:00:00Z")
    assert p["basis"]["estimated"] is True and p["basis"]["block_min"] == 90
    assert "typical 1h30" in p["basis"]["label"]
    assert p["catering"]["required"] is True and p["catering"]["level"] == "standard"


def test_apu_airport_rules_and_regional_dynamic_policy():
    from app.services.flights import APU_AIRPORT_RULES

    def turn(cat="medium", home=False, base=45, extra=10):
        return {
            "category": cat, "category_label": cat.title(), "is_home_base": home,
            "role": "home_base" if home else "outstation",
            "base_turn_min": base, "outstation_extra_min": extra,
            "min_turn": base + extra, "limited_handling": False,
        }

    def airport(icao, tz, atype="large_airport", scheduled=1, iata="XXX"):
        return {"icao": icao, "iata": iata, "tz": tz, "airport_type": atype,
                "scheduled_service": scheduled, "name": icao, "city": "", "country": "",
                "elevation_ft": 100, "lat": 0, "lon": 0}

    leg = {"flight_number": "LX900", "dest_icao": "LSZH", "dest_iata": "ZRH",
           "block_min": 70, "etd_utc": "2027-06-15T08:00:00Z"}
    # Curated APU rule table: each airport resolves to its researched policy.
    expected_starts = {
        "LSZH": ("Zurich", 10, 10, "AIP Switzerland LSZH AD 2.21"),
        "LSGG": ("Geneva", 5, 5, "LSGG AD 2.21"),
        "EGLL": ("London Heathrow", 15, 30, "Heathrow OSI 078"),
        "EHAM": ("Amsterdam Schiphol", 5, 10, "Schiphol"),
        "LEPA": ("Palma de Mallorca", 6, 10, "AIP España AD 2 LEPA 20.2.1"),
        "EDDF": ("Frankfurt", 5, 5, "Fraport Airport User Regulations"),
        "EDDH": ("Hamburg", 8, 8, "Hamburg"),
        "EDDL": ("Düsseldorf", 30, 30, "Düsseldorf"),
        "LFPG": ("Paris Charles de Gaulle", 10, 10, "decree of 28 Jul 2023"),
        "LFPO": ("Paris Orly", 10, 10, "decree of 28 Jul 2023"),
        "LFPB": ("Paris Le Bourget", 10, 10, "Le Bourget"),
        "LFML": ("Marseille Provence", 10, 10, "Marseille"),
        "EKCH": ("Copenhagen", 5, 5, "Copenhagen"),
        "ESSA": ("Stockholm Arlanda", 5, 5, "Swedavia"),
        "LEMD": ("Madrid Barajas", 5, 5, "AIP España AD 2 LEMD"),
        "LEBL": ("Barcelona El Prat", 5, 5, "Barcelona El Prat"),
        "EGGD": ("Bristol", 10, 10, "Bristol Airport OSI ENV-005"),
    }
    assert set(expected_starts) <= set(APU_AIRPORT_RULES)
    for icao, (name, narrow_start, wide_start, source_fragment) in expected_starts.items():
        tz = "Europe/Zurich" if icao in ("LSZH", "LSGG") else "Europe/London"
        ap = airport(icao, tz, iata="TST")
        narrow = _turnaround_plan(ap, turn("medium"), leg)
        wide = _turnaround_plan(ap, turn("heavy", base=90, extra=15), leg)
        assert narrow["power"]["rule_name"] == name, icao
        assert source_fragment in narrow["power"]["rule_source"], icao
        assert narrow["power"]["mode"] == "off" and narrow["power"]["badge"] == "APU OFF", icao
        assert narrow["power"]["start_apu_before_min"] == narrow_start, icao
        assert wide["power"]["start_apu_before_min"] == wide_start, icao
        assert narrow["power"]["source"], icao
        assert any(e["name"] for e in narrow["equipment"]), icao
        assert any("APU rule at " + icao in n for n in narrow["notes"]), icao
    # Specific researched details appear in the plan.
    lszh = _turnaround_plan(airport("LSZH", "Europe/Zurich"), turn("medium", True), leg)
    assert "20 min after on-block" in lszh["power"]["detail"]
    assert "engine start" in lszh["power"]["detail"]
    lepa = _turnaround_plan(airport("LEPA", "Europe/Madrid"), turn("medium"), leg)
    assert "Contact stands" in lepa["power"]["detail"] and "Remote stands" in lepa["power"]["detail"]
    assert "50 min before departure" in lepa["power"]["detail"]
    eddf = _turnaround_plan(airport("EDDF", "Europe/Berlin"), turn("medium"), leg)
    assert "5 min before boarding" in eddf["power"]["detail"]
    assert "end of deboarding" in eddf["power"]["detail"]
    lfp = _turnaround_plan(airport("LFPG", "Europe/Paris"), turn("heavy", base=90, extra=15), leg)
    assert "60 min for 140 t" in lfp["power"]["detail"]
    bristol = _turnaround_plan(airport("EGGD", "Europe/London", "medium_airport"), turn("medium", False, 45, 10), leg)
    assert bristol["power"]["fixed_power"] is False
    assert any("Mobile GPU" in e["name"] for e in bristol["equipment"])

    # Non-curated airports: tier defaults, with regional APU ON for short turns
    # and widebodies, and GPU/PCA-preferred for longer narrowbody turns.
    regional = airport("EDNY", "Europe/Berlin", "medium_airport", 1, "FDH")
    light_short = _turnaround_plan(regional, turn("light", False, 35, 10), leg)  # 45' turn
    assert light_short["power"]["mode"] == "on" and light_short["power"]["badge"] == "APU ON"
    assert "Short turnaround (45 min)" in light_short["power"]["detail"]
    assert any(e["name"] == "APU (running)" for e in light_short["equipment"])
    medium_long = _turnaround_plan(regional, turn("medium", False, 45, 10), leg)  # 55' turn
    assert medium_long["power"]["mode"] == "off_if_available"
    assert medium_long["power"]["badge"] == "GPU + PCA"
    assert any("Mobile GPU" in e["name"] for e in medium_long["equipment"])
    heavy_regional = _turnaround_plan(regional, turn("heavy", False, 75, 15), leg)  # 90' turn
    assert heavy_regional["power"]["mode"] == "on"
    assert "Widebody at a regional outstation (90 min turnaround)" in heavy_regional["power"]["detail"]
    # Widebody with a short regional turn gets both reasons.
    heavy_short = _turnaround_plan(
        airport("EDNY", "Europe/Berlin", "medium_airport", 1, "FDH"),
        turn("heavy", False, 45, 15), leg,  # 60' turn == short-turn threshold for heavy
    )
    assert heavy_short["power"]["mode"] == "on"
    assert "short turnaround also makes" in heavy_short["power"]["detail"]

    # Uncurated major airport: fixed GPU/PCA assumption, APU off, 15/30 min restart.
    major = airport("EDDB", "Europe/Berlin", "large_airport", 1, "BER")
    m_narrow = _turnaround_plan(major, turn("medium"), leg)
    m_wide = _turnaround_plan(major, turn("heavy", base=90, extra=15), leg)
    assert m_narrow["power"]["mode"] == "off" and m_narrow["power"]["start_apu_before_min"] == 15
    assert m_wide["power"]["start_apu_before_min"] == 30
    assert "not in the curated APU rule table" in m_narrow["power"]["detail"]

    # Limited handling: always APU on.
    limited = airport("LSZR", "Europe/Zurich", "small_airport", 0, "ACH")
    lim = _turnaround_plan(limited, turn("light", False, 35, 15), leg)
    assert lim["power"]["mode"] == "on" and lim["power"]["badge"] == "APU ON"


def test_filing_validation_and_block_estimate():
    with TestClient(app) as client:
        # Numeric flight number gets the SWISS prefix; block time is estimated.
        flight = file_flight(
            client, flight_number="1023", origin="LSZH", dest="LSGG", block_min=None,
        )
        assert flight["flight_number"] == "LX1023"
        assert flight["callsign"] == "SWR1023"
        assert 30 <= flight["block_min"] <= 45
        assert flight["eta_utc"] == iso(
            parse_iso(flight["etd_utc"]) + timedelta(minutes=flight["block_min"])
        )

        # Lowercase/spaced flight numbers and airport codes are normalised.
        spaced = file_flight(
            client, flight_number=" lx 1024 ", origin="lszh", dest="eddm",
            aircraft="hb-ijn", block_min=60,
        )
        assert spaced["flight_number"] == "LX1024"
        assert spaced["aircraft"]["reg"] == "HB-IJN"
        assert spaced["origin"]["icao"] == "LSZH" and spaced["dest"]["icao"] == "EDDM"

        bad_cases = [
            ({"aircraft": "HB-XXX"}, 404),
            ({"origin": "ZZZZ"}, 400),
            ({"origin": "LSZH", "dest": "LSZH"}, 400),
            ({"date": "15-06-2027"}, 400),
            ({"etd_local": "25:00"}, 400),
            ({"etd_local": "6.30"}, 400),
            ({"flight_number": "!!"}, 400),
            ({"flight_number": ""}, 400),
            ({"block_min": 5}, 400),
            ({"block_min": 900}, 400),
        ]
        for overrides, status in bad_cases:
            payload = {
                "aircraft": "HB-IJL",
                "flight_number": "LX2000",
                "origin": "LSZH",
                "dest": "EDDB",
                "date": DAY,
                "etd_local": "12:00",
                "block_min": 70,
            }
            payload.update(overrides)
            response = client.post(f"/api/flights?at={AT}", json=payload)
            assert response.status_code == status, (overrides, response.text)

        # Unknown ids are 404s.
        assert client.get(f"/api/flights/999999?at={AT}").status_code == 404
        assert client.patch(f"/api/flights/999999?at={AT}", json={"notes": "x"}).status_code == 404
        assert client.delete(f"/api/flights/999999?at={AT}").status_code == 404
        assert client.get(f"/api/flights/999999/countdown?at={AT}").status_code == 404
        assert client.get(f"/api/flights?at={AT}&reg=HB-XXX").status_code == 404

        # Editing a flight to an invalid route is rejected and leaves it untouched.
        bad_edit = client.patch(
            f"/api/flights/{flight['id']}?at={AT}", json={"dest": "LSZH"}
        )
        assert bad_edit.status_code == 400
        unchanged = client.get(f"/api/flights/{flight['id']}?at={AT}").json()
        assert unchanged["dest"]["icao"] == "LSGG"


def test_settings_ids_keys_masking_and_simbrief_wiring():
    with TestClient(app) as client:
        initial = client.get("/api/settings").json()
        assert "values" in initial and "effective" in initial
        assert initial["configured"]["simbrief_user"] is False
        assert initial["configured"]["elevatex_user_id"] is False
        assert initial["values"]["ofp_offset_min"] == "-60"

        response = client.patch(
            "/api/settings",
            json={
                "simbrief_user": " 123456 ",
                "elevatex_user_id": "pilot_one",
                "elevatex_api_key": "another-secret",
                "tracker": "elevatex",
            },
        )
        assert response.status_code == 200
        assert "another-secret" not in response.text
        data = response.json()
        assert data["values"]["simbrief_user"] == "123456"
        assert data["values"]["elevatex_user_id"] == "pilot_one"
        assert "elevatex_api_key" not in data["values"]
        assert "tracker" not in data["values"] and "tracker" not in data["effective"]
        assert data["configured"]["simbrief_user"] is True
        assert data["configured"]["elevatex_user_id"] is True
        assert data["configured"]["elevatex_api_key"] is True
        assert data["stored_secrets"]["elevatex_api_key"] is True

        meta = client.get("/api/meta").json()
        assert meta["simbrief_configured"] is True
        assert meta["elevatex_configured"] is True
        assert "another-secret" not in json.dumps(meta)
        assert "elevatex_api_key" not in meta["settings"]

        # The SimBrief user id from Settings is used for the OFP fetch link.
        flight = file_flight(client)
        try:
            ofp = urlparse(flight["ofp_url"])
            query = parse_qs(ofp.query)
            assert query["userid"] == ["123456"]
            assert query["static_id"] == [f"DISPATCH_{flight['id']}"]
            sb = client.get(f"/api/flights/{flight['id']}/simbrief").json()
            assert sb["ofp_url"] == flight["ofp_url"]
            assert sb["url"] == flight["simbrief_url"]

            # Clearing a secret removes the Settings override and masks it again.
            cleared = client.patch("/api/settings", json={"elevatex_api_key": ""}).json()
            assert cleared["configured"]["elevatex_api_key"] is False
            assert cleared["stored_secrets"]["elevatex_api_key"] is False

            # Clearing the SimBrief user id drops the OFP link.
            client.patch("/api/settings", json={"simbrief_user": ""})
            refreshed = client.get(f"/api/flights/{flight['id']}?at={AT}").json()
            assert refreshed["ofp_url"] is None

            # Milestone offsets feed the countdown.
            changed = client.patch("/api/settings", json={"ofp_offset_min": -90}).json()
            assert changed["values"]["ofp_offset_min"] == "-90"
            refreshed = client.get(f"/api/flights/{flight['id']}?at={AT}").json()
            ofp_ms = next(m for m in refreshed["milestones"] if m["code"] == "OFP")
            assert ofp_ms["offset_min"] == -90
            assert refreshed["countdown"]["milestones"][0]["code"] == "OFP"

            # Validation is done at the API boundary.
            assert client.patch("/api/settings", json={"simbrief_user": "12ab"}).status_code == 400
            assert client.patch("/api/settings", json={"tracker": "bogus"}).status_code == 422
            assert client.patch("/api/settings", json={"tracker": "mock"}).status_code == 422
            assert client.patch("/api/settings", json={"tracker": "none"}).status_code == 422
            assert (
                client.patch("/api/settings", json={"elevatex_url": "ftp://nope"}).status_code
                == 400
            )
            assert (
                client.patch("/api/settings", json={"ofp_offset_min": 999}).status_code
                == 400
            )
        finally:
            client.delete(f"/api/flights/{flight['id']}")


def test_tracker_default_and_validation():
    with TestClient(app) as client:
        flight = file_flight(client)
        try:
            meta = client.get("/api/meta").json()
            assert meta["tracker"] == "elevatex"
            assert meta["trackers"] == ["elevatex", "volanta"]
            assert meta["elevatex_configured"] is False
            assert meta["volanta_configured"] is False
            # Mock/off tracker values are not accepted.
            assert client.patch("/api/settings", json={"tracker": "mock"}).status_code == 422
            assert client.patch("/api/settings", json={"tracker": "none"}).status_code == 422

            # Without an ElevateX user ID, flight listing still works and surfaces
            # an actionable error instead of crashing or silently faking tracking.
            out = client.get(f"/api/flights?reg=HB-IJL&at={AT}").json()
            assert out["tracker"]["name"] == "elevatex"
            assert "ElevateX user ID is not set" in out["tracker"]["error"]
            assert any(f["id"] == flight["id"] for f in out["flights"])
        finally:
            client.delete(f"/api/flights/{flight['id']}")


def test_volanta_tracker_settings_and_selection():
    with TestClient(app) as client:
        # Switch the active tracker to Volanta.
        switched = client.patch("/api/settings", json={"tracker": "volanta"})
        assert switched.status_code == 200
        assert switched.json()["tracker"] == "volanta"
        meta = client.get("/api/meta").json()
        assert meta["tracker"] == "volanta"
        assert meta["volanta_configured"] is False
        assert client.get("/api/health").json()["tracker"] == "volanta"

        flight = file_flight(client)
        try:
            # No Volanta username yet: listing works and returns an actionable error.
            out = client.get(f"/api/flights?reg=HB-IJL&at={AT}").json()
            assert out["tracker"]["name"] == "volanta"
            assert "Volanta username is not set" in out["tracker"]["error"]

            saved = client.patch(
                "/api/settings",
                json={
                    "volanta_username": " @Pilot_One ",
                    "volanta_api_token": "volanta-secret-token",
                },
            )
            assert saved.status_code == 200
            assert "volanta-secret-token" not in saved.text
            data = saved.json()
            assert data["values"]["volanta_username"] == "Pilot_One"
            assert "volanta_api_token" not in data["values"]
            assert data["configured"]["volanta_username"] is True
            assert data["configured"]["volanta_api_token"] is True
            assert data["stored_secrets"]["volanta_api_token"] is True
            assert data["effective"]["volanta_username"] == "Pilot_One"

            refreshed = client.get("/api/meta").json()
            assert refreshed["volanta_configured"] is True
            assert "volanta-secret-token" not in json.dumps(refreshed)

            # Username validation + clearing the optional token override.
            assert (
                client.patch("/api/settings", json={"volanta_username": "bad name!"}).status_code
                == 400
            )
            cleared = client.patch("/api/settings", json={"volanta_api_token": ""}).json()
            assert cleared["configured"]["volanta_api_token"] is False
            assert cleared["stored_secrets"]["volanta_api_token"] is False

            # Switching back to ElevateX works.
            back = client.patch("/api/settings", json={"tracker": "elevatex"})
            assert back.status_code == 200
            assert client.get("/api/meta").json()["tracker"] == "elevatex"
        finally:
            client.delete(f"/api/flights/{flight['id']}")



def test_simbrief_prefill_enforces_identity_and_airframe_fields():
    with TestClient(app) as client:
        client.patch("/api/settings", json={"simbrief_user": "123456", "pilot_name": "Etienne"})
        flight = file_flight(
            client,
            simbrief_params={
                "dxname": "Someone Else",
                "pid": "999999",
                "cpt": "Not Me",
                "selcal": "ABCD",
            },
        )
        try:
            q = parse_qs(urlparse(flight["simbrief_url"]).query)
            assert q["dxname"] == ["SWISS Intl."]
            assert q["pid"] == ["123456"]
            assert q["cpt"] == ["Etienne"]
            assert q["fin"] == [flight["aircraft"]["reg"].split("-")[-1]]
            assert q["hexcode"] == [str(flight["aircraft"]["icao24"]).upper()]
            assert q["callsign"] == [flight["callsign"]]
            assert q["selcal"] == ["ABCD"]
            # PAX was not specified on the flight, so it stays AUTO on SimBrief.
            assert "pax" not in q
            assert "cargo" not in q and "addedfuel" not in q
            # The stored params keep the user fields; the URL always carries Dispatch identity.
            assert flight["simbrief_params"]["dxname"] == "Someone Else"
        finally:
            client.delete(f"/api/flights/{flight['id']}")


def test_import_simbrief_into_scheduled_flight(monkeypatch):
    calls = []

    payload = _simbrief_payload()
    payload["navlog"] = {
        "fix": [
            {"ident": "LSZH", "pos_lat": "47.4647", "pos_long": "8.5492", "stage": "ORI"},
            {"ident": "DEGES", "pos_lat": "47.68", "pos_long": "9.02", "via_airway": "DEGES1S", "stage": "CLB"},
            {"ident": "EDDB", "pos_lat": "52.36", "pos_long": "13.5", "stage": "DES"},
        ]
    }

    async def fake_fetch(pilot, static_id=None):
        calls.append((pilot, static_id))
        if static_id:
            raise simbrief_service.SimBriefError("OFP not found", 404)
        return payload

    monkeypatch.setattr(simbrief_service, "_fetch_ofp_json", fake_fetch)
    with TestClient(app) as client:
        client.patch("/api/settings", json={"simbrief_user": "123456"})
        flight = file_flight(client)
        assert not flight["route"]
        assert flight["simbrief_params"].get("callsign") == "SWR1022"
        assert flight["simbrief_params"].get("equipment") == "SDFGHRWY"
        res = client.post(f"/api/flights/{flight['id']}/import-simbrief?at={AT}")
        assert res.status_code == 200, res.text
        updated = res.json()["flight"]
        # Importing the OFP updates the route only; everything else stays as filed.
        assert updated["route"] == "DEGES1S DEGES Z2 GVA"
        assert updated["alternate"] is None
        assert updated["flight_level"] is None
        assert updated["cost_index"] is None
        assert updated["pax"] is None
        assert updated["block_min"] == flight["block_min"]
        assert updated["etd_utc"] == flight["etd_utc"]
        # The filed callsign/equipment stay; the internal navlog snapshot travels along
        # for the route map / forecast.
        assert updated["simbrief_params"]["callsign"] == "SWR1022"
        assert updated["simbrief_params"]["equipment"] == "SDFGHRWY"
        assert "_ofp_plan" in updated["simbrief_params"]
        assert updated["ofp_plan"]["fixes"][1]["id"] == "DEGES"
        assert calls[0] == ("123456", f"DISPATCH_{flight['id']}")
        assert calls[1] == ("123456", None)

        # A SimBrief OFP for a different route is rejected instead of corrupting the flight.
        client.delete(f"/api/flights/{flight['id']}")
        other = file_flight(client, dest="LSGG", flight_number="LX2802")
        async def wrong_route(pilot, static_id=None):
            return _simbrief_payload()
        monkeypatch.setattr(simbrief_service, "_fetch_ofp_json", wrong_route)
        bad = client.post(f"/api/flights/{other['id']}/import-simbrief?at={AT}")
        assert bad.status_code == 400
        assert "does not match" in bad.json()["detail"] or "no OFP" in bad.json()["detail"]
        client.delete(f"/api/flights/{other['id']}")

def _simbrief_payload():
    return {
        "fetch": {"userid": "123456", "status": "Success"},
        "params": {"userid": "123456", "time_generated": "1813024200"},
        "general": {
            "icao_airline": "SWR",
            "flight_number": "1022",
            "route": "DEGES1S DEGES Z2 GVA",
            "initial_altitude": "35000",
            "costindex": "25",
            "passengers": "148",
        },
        "origin": {"icao_code": "LSZH", "iata_code": "ZRH", "name": "ZURICH", "plan_rwy": "28"},
        "destination": {"icao_code": "EDDB", "iata_code": "BER", "name": "BERLIN", "plan_rwy": "25R"},
        "alternate": {"icao_code": "LSGG", "iata_code": "GVA", "name": "GENEVA"},
        "aircraft": {
            "icao_code": "A320",
            "reg": "HB-IJL",
            "name": "Airbus A320-214",
            "fin": "205",
            "selcal": "ABCD",
        },
        "atc": {"callsign": "SWR1022", "flight_rules": "I", "flight_type": "S"},
        "times": {
            "sched_out": "1813033800",
            "est_out": "1813033800",
            "sched_in": "1813038000",
            "est_in": "1813038000",
            "est_block": "4200",
            "sched_block": "4200",
            "taxi_out": "1200",
            "taxi_in": "480",
            "orig_timezone": "2",
            "dest_timezone": "2",
        },
    }


def test_simbrief_import_endpoint_files_plan_fields(monkeypatch):
    calls = []

    async def fake_fetch(pilot):
        calls.append(pilot)
        return _simbrief_payload()

    monkeypatch.setattr(simbrief_service, "fetch_latest_ofp", fake_fetch)

    with TestClient(app) as client:
        # Without a Pilot ID the endpoint explains what is missing.
        missing = client.get("/api/simbrief/latest")
        assert missing.status_code == 400
        assert "SimBrief Pilot ID" in missing.json()["detail"]

        # The Settings Pilot ID is used when no query parameter is given.
        client.patch("/api/settings", json={"simbrief_user": "123456"})
        preview_res = client.get("/api/simbrief/latest")
        assert preview_res.status_code == 200, preview_res.text
        preview = preview_res.json()
        assert calls == ["123456"]
        assert preview["flight_number"] == "LX1022"
        assert preview["origin"]["icao"] == "LSZH"
        assert preview["dest"]["icao"] == "EDDB"
        assert preview["aircraft"]["in_fleet"] is True
        assert preview["can_file"] is True
        assert preview["filing"]["date"] == DAY
        assert preview["filing"]["etd_local"] == "06:30"
        assert preview["simbrief_params"]["callsign"] == "SWR1022"
        assert preview["simbrief_params"]["origrwy"] == "28"

        # File the imported plan as-is (filed ETD = origin-local SimBrief ETD).
        payload = {
            "aircraft": "HB-IJL",
            **preview["filing"],
        }
        created = client.post(f"/api/flights?at={AT}", json=payload)
        assert created.status_code == 200, created.text
        flight = created.json()["flight"]
        try:
            assert flight["filed_etd_utc"] == "2027-06-15T04:30:00Z"
            assert flight["block_min"] == 70
            assert flight["route"] == "DEGES1S DEGES Z2 GVA"
            assert flight["alternate"] == "LSGG"
            assert flight["flight_level"] == "FL350"
            assert flight["cost_index"] == "25"
            assert flight["pax"] == 148
            assert flight["simbrief_params"]["callsign"] == "SWR1022"
            assert flight["simbrief_params"]["fin"] == flight["aircraft"]["reg"].split("-")[-1]
            assert flight["simbrief_params"]["destrwy"] == "25R"
            # Prefill to SimBrief now carries the plan + SimBrief form fields.
            sb_query = parse_qs(urlparse(flight["simbrief_url"]).query)
            assert sb_query["altn"] == ["LSGG"]
            assert sb_query["fl"] == ["FL350"]
            assert sb_query["route"] == ["DEGES1S DEGES Z2 GVA"]
            assert sb_query["pax"] == ["148"]
            assert sb_query["callsign"] == ["SWR1022"]
            assert sb_query["fin"] == [flight["aircraft"]["reg"].split("-")[-1]]
            assert "selcal" not in sb_query
            assert sb_query["origrwy"] == ["28"]
            assert sb_query["destrwy"] == ["25R"]
            assert sb_query["deph"] == ["4"] and sb_query["depm"] == ["30"]
            assert sb_query["date"] == ["15JUN27"]
            assert sb_query["steh"] == ["1"] and sb_query["stem"] == ["10"]
            assert "stehour" not in sb_query and "stemin" not in sb_query
            assert sb_query["pid"] == ["123456"]

            # Plan fields can be amended and validated.
            patched = client.patch(
                f"/api/flights/{flight['id']}?at={AT}",
                json={
                    "flight_level": "37000",
                    "cost_index": "auto",
                    "pax": 150,
                    "simbrief_params": {"callsign": "SWR1029", "fin": "999"},
                },
            ).json()["flight"]
            assert patched["flight_level"] == "FL370"
            assert patched["cost_index"] == "AUTO"
            assert patched["pax"] == 150
            assert patched["simbrief_params"]["callsign"] == "SWR1029"
            assert patched["simbrief_params"]["fin"] == "999"
            assert patched["simbrief_params"]["pounds"] == "0"
            for bad in (
                {"alternate": "TOOLONGALT"},
                {"pax": 1000},
                {"pax": -1},
                {"route": "X" * 601},
                {"simbrief_params": "not-an-object"},
                {"simbrief_params": {"cpt": "X" * 200}},
            ):
                res = client.patch(f"/api/flights/{flight['id']}?at={AT}", json=bad)
                assert res.status_code in (400, 422), (bad, res.text)
        finally:
            client.delete(f"/api/flights/{flight['id']}")


def test_ofp_plan_rejects_mismatched_simbrief_and_keeps_previous(monkeypatch):
    good = _simbrief_payload()
    good["navlog"] = {
        "fix": [
            {"ident": "LSZH", "pos_lat": "47.4647", "pos_long": "8.5492", "stage": "ORI"},
            {"ident": "DEGES", "pos_lat": "47.68", "pos_long": "9.02", "stage": "CLB"},
            {"ident": "EDDB", "pos_lat": "52.36", "pos_long": "13.5", "stage": "DES"},
        ]
    }
    async def fake_fetch(pilot, static_id=None):
        return good

    monkeypatch.setattr(simbrief_service, "_fetch_ofp_json", fake_fetch)
    with TestClient(app) as client:
        client.patch("/api/settings", json={"simbrief_user": "123456"})
        flight = file_flight(client)
        try:
            first = client.post(f"/api/flights/{flight['id']}/ofp-plan?at={AT}")
            assert first.status_code == 200, first.text
            previous = first.json()["ofp_plan"]
            previous_route = first.json()["flight"]["route"]
            assert previous["fixes"][1]["id"] == "DEGES"

            # Latest SimBrief plan is now another SWISS Group carrier with the same
            # digits/route/date (EDW1022): it must not replace LX1022's OFP.
            wrong = _simbrief_payload()
            wrong["general"]["icao_airline"] = "EDW"
            wrong["general"]["flight_number"] = "1022"
            wrong["general"]["route"] = "WRONG1 DCT WRONG2"
            wrong["atc"]["callsign"] = "EDW1022"
            wrong["navlog"] = {
                "fix": [
                    {"ident": "LSZH", "pos_lat": "47.4647", "pos_long": "8.5492", "stage": "ORI"},
                    {"ident": "WRONG", "pos_lat": "50.0", "pos_long": "10.0", "stage": "CRZ"},
                    {"ident": "EDDB", "pos_lat": "52.36", "pos_long": "13.5", "stage": "DES"},
                ]
            }

            async def wrong_fetch(pilot, static_id=None):
                return wrong

            monkeypatch.setattr(simbrief_service, "_fetch_ofp_json", wrong_fetch)
            kept = client.post(f"/api/flights/{flight['id']}/ofp-plan?at={AT}")
            assert kept.status_code == 200, kept.text
            body = kept.json()
            assert body["preserved"] is True
            assert body["ofp_plan"] == previous
            assert body["flight"]["ofp_plan"] == previous
            assert body["flight"]["route"] == previous_route

            # Explicit import of the mismatched plan is rejected and leaves everything as-is.
            bad_import = client.post(f"/api/flights/{flight['id']}/import-simbrief?at={AT}")
            assert bad_import.status_code == 400, bad_import.text
            assert "no OFP matching" in bad_import.json()["detail"]
            after = next(
                x for x in client.get("/api/flights?track=false").json()["flights"]
                if x["id"] == flight["id"]
            )
            assert after["route"] == previous_route
            assert after["ofp_plan"] == previous

            # Same flight number/route but the next day's SimBrief OFP also must not load.
            next_day = _simbrief_payload()
            next_day["navlog"] = wrong["navlog"]
            next_day["times"]["sched_out"] = "1813120200"
            next_day["times"]["est_out"] = "1813120200"

            async def next_day_fetch(pilot, static_id=None):
                return next_day

            monkeypatch.setattr(simbrief_service, "_fetch_ofp_json", next_day_fetch)
            stale = client.post(f"/api/flights/{flight['id']}/ofp-plan?at={AT}")
            assert stale.status_code == 200 and stale.json()["preserved"] is True
            assert stale.json()["ofp_plan"] == previous
        finally:
            client.delete(f"/api/flights/{flight['id']}")


def test_release_blocked_when_manual_flight_briefing_mismatches(monkeypatch):
    payload = _simbrief_payload()
    payload["navlog"] = {
        "fix": [
            {"ident": "LSZH", "pos_lat": "47.4647", "pos_long": "8.5492", "stage": "ORI"},
            {"ident": "DEGES", "pos_lat": "47.68", "pos_long": "9.02", "stage": "CLB"},
            {"ident": "EDDB", "pos_lat": "52.36", "pos_long": "13.5", "stage": "DES"},
        ]
    }
    payload["files"] = {
        "directory": "https://www.simbrief.com/ofp/flightplans/",
        "pdf": {"link": "LSZHEDDB_PDF_1.pdf"},
    }

    async def matching_fetch(pilot, static_id=None):
        return payload

    with TestClient(app) as client:
        client.patch("/api/settings", json={"simbrief_user": "123456", "pilot_name": "Test Pilot"})
        flight = file_flight(client)
        mark_live_on_stand(flight["id"])
        release_body = {"signature": "Test Pilot", "signature_image": SIG_PNG}

        # Manual filing (no OFP filed directly): another carrier's same-number plan,
        # same route/date is a mismatched briefing -> NO RELEASE.
        wrong = _simbrief_payload()
        wrong["general"]["icao_airline"] = "EDW"
        wrong["general"]["flight_number"] = "1022"
        wrong["atc"]["callsign"] = "EDW1022"
        wrong["files"] = payload["files"]

        async def wrong_fetch(pilot, static_id=None):
            return wrong

        monkeypatch.setattr(simbrief_service, "_fetch_ofp_json", wrong_fetch)
        blocked = client.post(f"/api/flights/{flight['id']}/release?at={AT}", json=release_body)
        assert blocked.status_code == 400, blocked.text
        assert "Flight release blocked" in blocked.json()["detail"]
        still = client.get(f"/api/flights/{flight['id']}?at={AT}&track=false").json()
        assert still["released"] is False and still["released_at_utc"] is None

        # Another departure date for the same flight number/route is also a mismatch.
        next_day = _simbrief_payload()
        next_day["times"]["sched_out"] = "1813120200"
        next_day["times"]["est_out"] = "1813120200"
        next_day["files"] = payload["files"]

        async def next_day_fetch(pilot, static_id=None):
            return next_day

        monkeypatch.setattr(simbrief_service, "_fetch_ofp_json", next_day_fetch)
        blocked_day = client.post(f"/api/flights/{flight['id']}/release?at={AT}", json=release_body)
        assert blocked_day.status_code == 400, blocked_day.text
        assert "Flight release blocked" in blocked_day.json()["detail"]

        # A briefing that matches the exact flight allows the release.
        monkeypatch.setattr(simbrief_service, "_fetch_ofp_json", matching_fetch)
        ok = client.post(f"/api/flights/{flight['id']}/release?at={AT}", json=release_body)
        assert ok.status_code == 200, ok.text
        assert ok.json()["flight"]["released"] is True

        # With an OFP filed directly on the flight, the stored exact-matched plan is
        # this flight's own OFP; a later unrelated SimBrief latest briefing cannot
        # block that release.
        direct = file_flight(client, flight_number="LX1022", aircraft="HB-IJN")
        mark_live_on_stand(direct["id"])
        fetched = client.post(f"/api/flights/{direct['id']}/ofp-plan?at={AT}")
        assert fetched.status_code == 200, fetched.text
        assert fetched.json()["ofp_plan"]["fixes"][1]["id"] == "DEGES"
        monkeypatch.setattr(simbrief_service, "_fetch_ofp_json", wrong_fetch)
        direct_ok = client.post(f"/api/flights/{direct['id']}/release?at={AT}", json=release_body)
        assert direct_ok.status_code == 200, direct_ok.text
        assert direct_ok.json()["flight"]["released"] is True


def test_list_flights_cache_returns_identical_response_and_invalidates_on_write():
    with TestClient(app) as client:
        flight = file_flight(client)
        # Same explicit clock -> cached identical payload.
        first = client.get(f"/api/flights?at={AT}&track=false").json()["flights"]
        second = client.get(f"/api/flights?at={AT}&track=false").json()["flights"]
        assert second == first
        assert len(first) == 1 and first[0]["id"] == flight["id"]
        # Any write invalidates the cache even within the same clock second.
        patched = client.patch(
            f"/api/flights/{flight['id']}?at={AT}", json={"notes": "cache bust"}
        )
        assert patched.status_code == 200, patched.text
        third = client.get(f"/api/flights?at={AT}&track=false").json()["flights"]
        assert third[0]["notes"] == "cache bust"
        # A new tracked flight also appears immediately.
        other = file_flight(client, aircraft="HB-IJN", flight_number="LX1100")
        fourth = client.get(f"/api/flights?at={AT}&track=false").json()["flights"]
        assert {f["id"] for f in fourth} == {flight["id"], other["id"]}


def test_live_friend_pull_interval_detection():
    from app.services import cloud as cloud_service

    with TestClient(app) as client:
        flight = file_flight(client)
        with session() as conn:
            assert cloud_service.has_live_friend_flight(conn) is False
            conn.execute(
                "UPDATE flight SET owner_id = ?, track_status = 'airborne', "
                "actual_out_utc = ? WHERE id = ?",
                ("friend-uid", "2027-06-15T04:30:00Z", flight["id"]),
            )
            conn.commit()
            assert cloud_service.has_live_friend_flight(conn) is True
            # Once the friend's flight has actual in-block, it no longer needs fast pulls.
            conn.execute(
                "UPDATE flight SET actual_in_utc = ? WHERE id = ?",
                ("2027-06-15T05:40:00Z", flight["id"]),
            )
            conn.commit()
            assert cloud_service.has_live_friend_flight(conn) is False


def test_cloud_pull_updates_friend_tracker_fields_even_when_updated_at_is_unchanged():
    """Tracker position updates do not bump the friend's flight.updated_at.

    The unchanged-row skip optimization must compare the tracker columns too, otherwise a
    friend's live flight stays frozen at its first shared position (WK214A stuck at 14:00Z).
    """
    from app.services import cloud as cloud_service

    with TestClient(app) as client:
        flight = file_flight(client)
        now_iso = "2026-12-26T12:36:38Z"
        old_pos = '{"lat": 43.86, "lon": 0.81, "alt_ft": 41000, "gs_kt": 452.1, "on_ground": 0}'
        with session() as conn:
            conn.execute(
                "UPDATE flight SET cloud_id = ?, updated_at = ?, track_source = ?, "
                "track_status = ?, track_updated_at = ?, position_json = ?, "
                "actual_out_utc = ?, actual_off_utc = ? WHERE id = ?",
                ("cloud-wk214a", now_iso, "volanta", "airborne",
                 "2026-12-26T14:00:21Z", old_pos, None, "2026-12-26T13:05:02Z", flight["id"]),
            )
            conn.commit()
        remote = {
            "id": "cloud-wk214a",
            "aircraft_reg": flight["aircraft"]["reg"],
            "owner_id": "friend-uid",
            "owner_name": "Gregory Martinelli",
            "flight_number": "WK214A",
            "callsign": "EDW215",
            "origin_icao": "LSZH",
            "dest_icao": "GCTS",
            "block_min": 255,
            "filed_etd_utc": "2026-12-26T12:50:00Z",
            "etd_utc": "2026-12-26T12:50:00Z",
            "eta_utc": "2026-12-26T17:05:00Z",
            "actual_out_utc": "2026-12-26T12:52:16Z",
            "actual_off_utc": "2026-12-26T13:05:02Z",
            "track_source": "volanta",
            "track_status": "airborne",
            "track_updated_at": "2026-12-26T15:20:00Z",
            "position_json": '{"lat": 38.5, "lon": -5.2, "alt_ft": 41000, "gs_kt": 450, "on_ground": 0}',
            "updated_at": now_iso,
            "created_at": "2026-12-26T12:30:00Z",
        }
        with session() as conn:
            cloud_service._apply_remote_flights(conn, [remote])
            conn.commit()
            got = row(conn, "SELECT * FROM flight WHERE id = ?", (flight["id"],))
        assert got["track_updated_at"] == "2026-12-26T15:20:00Z"
        assert got["actual_off_utc"] == "2026-12-26T13:05:02Z"
        assert json.loads(got["position_json"])["lat"] == 38.5


def test_volanta_public_feed_freshens_friend_flight_only_when_strictly_matched(monkeypatch):
    """Friend flights update from Volanta's public live feed without their app syncing."""
    from app.services import volanta_public

    class _Resp:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    feed = [
        {   # exact friend flight match: HB-IJL + LSZH->EDDB + LX1022 digits
            "callsign": "SWR1022", "flightNumber": "LX1022",
            "networkUserName": "friend_volanta", "aircraftRegistration": "HB-IJL",
            "originIcao": "LSZH", "destinationIcao": "EDDB",
            "position": {
                "latitude": 51.2, "longitude": 13.1, "altitude": 32000,
                "groundSpeed": 445, "onGround": False, "time": "2027-06-15T04:45:00Z",
                "headingTrue": 92, "verticalSpeed": 0,
            },
        },
        {   # same flight number/route but a DIFFERENT aircraft must not match HB-IJL
            "callsign": "SWR1022", "flightNumber": "LX1022",
            "networkUserName": "someone_else", "aircraftRegistration": "HB-IJN",
            "originIcao": "LSZH", "destinationIcao": "EDDB",
            "position": {
                "latitude": 10.0, "longitude": 10.0, "altitude": 30000,
                "groundSpeed": 400, "onGround": False, "time": "2027-06-15T04:45:00Z",
            },
        },
    ]
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return _Resp(feed)

    monkeypatch.setenv("DISPATCH_VOLANTA_PUBLIC", "1")
    monkeypatch.setattr(volanta_public.httpx, "get", fake_get)
    volanta_public.clear_cache()
    try:
        with TestClient(app) as client:
            flight = file_flight(client)
            with session() as conn:
                conn.execute(
                    "UPDATE flight SET owner_id = ?, owner_name = ?, track_source = ?, "
                    "track_status = ?, track_updated_at = ?, position_json = ? WHERE id = ?",
                    ("friend-uid", "Friend Pilot", "volanta", "airborne",
                     "2027-06-15T04:30:00Z",
                     json.dumps({"lat": 47.5, "lon": 8.6, "alt_ft": 20000, "gs_kt": 400, "on_ground": 0}),
                     flight["id"]),
                )
                conn.commit()
            with session() as conn:
                updated = asyncio.run(
                    volanta_public.refresh_friend_flights(conn, parse_iso("2027-06-15T04:45:00Z"))
                )
                got = row(conn, "SELECT * FROM flight WHERE id = ?", (flight["id"],))
            assert updated == 1
            assert got["track_updated_at"] == "2027-06-15T04:45:00Z"
            assert got["track_status"] == "airborne"
            assert got["track_source"] == "volanta"
            pos = json.loads(got["position_json"])
            assert abs(pos["lat"] - 51.2) < 1e-6 and abs(pos["lon"] - 13.1) < 1e-6
            assert pos["alt_ft"] == 32000 and pos["gs_kt"] == 445
            assert pos["on_ground"] == 0
            # Actual times / completion / owner are untouched by the public feed fallback.
            assert got["actual_on_utc"] is None and got["actual_in_utc"] is None
            assert got["owner_id"] == "friend-uid" and got["owner_name"] == "Friend Pilot"

            # Cached within 15 s: a second refresh uses the same fetched feed (no extra HTTP).
            with session() as conn:
                again = asyncio.run(
                    volanta_public.refresh_friend_flights(conn, parse_iso("2027-06-15T04:45:05Z"))
                )
            assert again == 0  # same observation timestamp -> not newer, no redundant write
            assert len(calls) == 1

            # An older public observation never overwrites the newer local tracker time.
            old_feed = [{
                "callsign": "SWR1022", "flightNumber": "LX1022",
                "networkUserName": "friend_volanta", "aircraftRegistration": "HB-IJL",
                "originIcao": "LSZH", "destinationIcao": "EDDB",
                "position": {
                    "latitude": 40.0, "longitude": 5.0, "altitude": 30000,
                    "groundSpeed": 420, "onGround": False, "time": "2027-06-15T04:20:00Z",
                },
            }]
            monkeypatch.setattr(volanta_public.httpx, "get", lambda url, **kw: _Resp(old_feed))
            volanta_public.clear_cache()
            with session() as conn:
                stale = asyncio.run(
                    volanta_public.refresh_friend_flights(conn, parse_iso("2027-06-15T04:47:00Z"))
                )
                kept = row(conn, "SELECT * FROM flight WHERE id = ?", (flight["id"],))
            assert stale == 0
            assert kept["track_updated_at"] == "2027-06-15T04:45:00Z"
            assert json.loads(kept["position_json"])["lat"] == 51.2

            # Friend's own PC is pushing fresh cloud updates (<90 s old): public feed is
            # not fetched at all. It only activates after their shared track goes stale.
            calls.clear()
            monkeypatch.setattr(volanta_public.httpx, "get", fake_get)
            volanta_public.clear_cache()
            with session() as conn:
                conn.execute(
                    "UPDATE flight SET track_updated_at = ? WHERE id = ?",
                    ("2027-06-15T04:44:30Z", flight["id"]),
                )
                conn.commit()
                fresh = asyncio.run(
                    volanta_public.refresh_friend_flights(conn, parse_iso("2027-06-15T04:45:00Z"))
                )
            assert fresh == 0 and calls == []
    finally:
        volanta_public.clear_cache()


def test_volanta_public_feed_matches_selected_dispatch_flight_ignoring_tracker_reg(monkeypatch):
    """WK215P case: the friend flies a different reg in Volanta than the Dispatch aircraft."""
    from app.services import volanta_public

    class _Resp:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def entry(reg, user, lat, lon, t):
        return {
            "callsign": "SWR1022", "flightNumber": "LX1022", "networkUserName": user,
            "aircraftRegistration": reg, "originIcao": "LSZH", "destinationIcao": "EDDB",
            "position": {
                "latitude": lat, "longitude": lon, "altitude": 32000,
                "groundSpeed": 445, "onGround": False, "time": t,
                "headingTrue": 45, "verticalSpeed": 0,
            },
        }

    feed = [
        # Dispatch aircraft is HB-IJL, but the friend's Volanta feed uses HB-IJN; the
        # position continues from the last known Dispatch position (50.9, 12.9).
        entry("HB-IJN", "friend_volanta", 51.0, 13.0, "2027-06-15T04:45:00Z"),
        # Same flight number/route from another pilot far away (even slightly newer):
        # continuity picks the friend's aircraft, not this one.
        entry("HB-IJZ", "someone_else", 40.0, 5.0, "2027-06-15T04:45:10Z"),
    ]
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return _Resp(feed)

    monkeypatch.setenv("DISPATCH_VOLANTA_PUBLIC", "1")
    monkeypatch.setattr(volanta_public.httpx, "get", fake_get)
    volanta_public.clear_cache()
    try:
        with TestClient(app) as client:
            flight = file_flight(client)
            with session() as conn:
                conn.execute(
                    "UPDATE flight SET owner_id = ?, owner_name = ?, track_source = ?, "
                    "track_status = ?, track_updated_at = ?, position_json = ? WHERE id = ?",
                    ("friend-uid", "Friend Pilot", "volanta", "airborne",
                     "2027-06-15T04:30:00Z",
                     json.dumps({"lat": 50.9, "lon": 12.9, "alt_ft": 30000, "gs_kt": 430, "on_ground": 0}),
                     flight["id"]),
                )
                conn.commit()
            with session() as conn:
                updated = asyncio.run(
                    volanta_public.refresh_friend_flights(conn, parse_iso("2027-06-15T04:45:00Z"))
                )
                got = row(conn, "SELECT * FROM flight WHERE id = ?", (flight["id"],))
            assert updated == 1
            assert got["track_updated_at"] == "2027-06-15T04:45:00Z"
            pos = json.loads(got["position_json"])
            assert abs(pos["lat"] - 51.0) < 1e-6 and abs(pos["lon"] - 13.0) < 1e-6
            assert calls == [volanta_public.PUBLIC_FEED_URL]
            # Own flights are still never touched by the public fallback.
            calls.clear()
            volanta_public.clear_cache()
            with session() as conn:
                conn.execute(
                    "UPDATE flight SET owner_id = '', track_updated_at = ? WHERE id = ?",
                    ("2027-06-15T04:00:00Z", flight["id"]),
                )
                conn.commit()
                own = asyncio.run(
                    volanta_public.refresh_friend_flights(conn, parse_iso("2027-06-15T04:45:00Z"))
                )
            assert own == 0 and calls == []
    finally:
        volanta_public.clear_cache()


def test_elevatex_tracker_follows_dispatch_selected_flight_ignoring_sim_reg():
    """Own ElevateX flight: the pilot's user ID is the identity, so a different sim reg
    (livery) and a trailing-suffix callsign still track the Dispatch-selected flight."""
    from app.tracking import elevatex
    from app.tracking.service import apply_state

    payload = [{
        "id": "elvx-1", "userId": "user-123",
        "user": {"userId": "user-123", "username": "SierraEcho_"},
        # Sim reg HB-IJN differs from Dispatch aircraft HB-IJL; callsign has a trailing
        # letter suffix and the feed has no flightNumber at all.
        "aircraftRegistration": "HB-IJN", "callsign": "SWR1022P", "flightNumber": None,
        "origin": {"icao": "LSZH"}, "destination": {"icao": "EDDB"},
        "aobt": "2027-06-15T04:28:00Z", "atot": "2027-06-15T04:38:00Z",
        "position": {"latitude": 51.2, "longitude": 13.1, "altitude": 9753.6,
                     "groundSpeed": 230.0, "heading": 100, "verticalSpeed": 0},
        "updatedAt": "2027-06-15T04:45:00Z", "completed": False, "cancelled": False,
    }, {
        # Another pilot flying the same flight number/route way elsewhere must be ignored.
        "id": "elvx-2", "userId": "user-999",
        "user": {"userId": "user-999", "username": "someone_else"},
        "aircraftRegistration": "HB-IHA", "callsign": "SWR1022", "flightNumber": "LX1022",
        "origin": {"icao": "LSZH"}, "destination": {"icao": "EDDB"},
        "aobt": "2027-06-15T04:30:00Z", "atot": "2027-06-15T04:40:00Z",
        "position": {"latitude": 40.0, "longitude": 5.0, "altitude": 9000.0,
                     "groundSpeed": 220.0, "heading": 90, "verticalSpeed": 0},
        "updatedAt": "2027-06-15T04:45:00Z", "completed": False, "cancelled": False,
    }]

    class _Resp:
        status_code = 200
        text = ""

        def json(self):
            return payload

    class _Client:
        is_closed = False

        async def get(self, url, headers=None):
            return _Resp()

        async def aclose(self):
            return None

    with TestClient(app) as client:
        flight = file_flight(client, callsign="SWR1022")
        with session() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('elevatex_user_id', ?)",
                ("SierraEcho_",),
            )
            conn.commit()
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            tracker = elevatex.ElevateXTracker()
            tracker._client = _Client()
            states = asyncio.run(
                tracker.get_states(conn, aircraft, parse_iso("2027-06-15T04:45:00Z"))
            )
            assert len(states) == 1
            assert states[0].reg == "HB-IJN" and states[0].callsign == "SWR1022P"
            assert states[0].status == "airborne"
            event = apply_state(
                conn, aircraft, states[0], parse_iso("2027-06-15T04:45:00Z")
            )
            assert event and event["flight_id"] == flight["id"]
            conn.commit()
            got = row(conn, "SELECT * FROM flight WHERE id = ?", (flight["id"],))
    assert got["track_source"] == "elevatex" and got["track_status"] == "airborne"
    assert got["actual_out_utc"] == "2027-06-15T04:28:00Z"
    assert got["actual_off_utc"] == "2027-06-15T04:38:00Z"
    pos = json.loads(got["position_json"])
    assert abs(pos["lat"] - 51.2) < 1e-6 and abs(pos["lon"] - 13.1) < 1e-6
    assert pos["alt_ft"] == 32000


def test_elevatex_stale_arrival_while_boarding_clears_actuals_and_deboarding():
    """Boarding flight must not keep bogus landed/in-block actuals or a deboarding reminder."""
    from app.tracking.elevatex import normalize_payload

    with TestClient(app) as client:
        flight = file_flight(client, callsign="SWR1022")
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            conn.execute(
                "UPDATE flight SET actual_out_utc = ?, actual_on_utc = ?, actual_in_utc = ?, "
                "track_status = 'in_block', track_source = 'elevatex', deboarding_required = 1, "
                "deboarding_done_utc = NULL WHERE id = ?",
                ("2027-06-15T03:46:00Z", "2027-06-15T03:46:00Z", "2027-06-15T03:47:23Z", flight["id"]),
            )
            # Corrupt snapshot from the old bug: out-blocks copied from the bogus arrival.
            conn.execute(
                "INSERT INTO track_snapshot (aircraft_id, flight_id, source, observed_at, status, "
                "out_utc, on_utc, in_utc) VALUES (?, ?, 'elevatex', ?, 'in_block', ?, ?, ?)",
                (aircraft["id"], flight["id"], "2027-06-15T03:47:00Z",
                 "2027-06-15T03:46:00Z", "2027-06-15T03:46:00Z", "2027-06-15T03:47:23Z"),
            )
            conn.commit()
            states = normalize_payload([{
                "id": "elvx-boarding", "userId": 42, "user": {"userId": 42, "username": "pilot_one"},
                "aircraftRegistration": "HB-IJL", "callsign": "SWR1022", "flightNumber": "LX1022",
                "origin": {"icao": "LSZH"}, "destination": {"icao": "EDDB"},
                "eobt": "2027-06-15T04:30:00Z", "ctot": "2027-06-15T04:50:00Z",
                "aobt": "2027-06-15T04:15:17Z", "atot": None, "offBlocks": None, "onBlocks": None,
                "aldt": "2027-06-14T23:46:00Z", "aibt": "2027-06-14T23:47:23Z",
                "position": {"latitude": 47.4647, "longitude": 8.5492, "altitude": 411.0,
                             "groundSpeed": 4.0, "heading": 307.0, "verticalSpeed": 0.0, "onGround": True},
                "updatedAt": "2027-06-15T04:17:00Z", "completed": False, "cancelled": False,
            }], aircraft)
            assert len(states) == 1 and states[0].status == "taxi"
            assert states[0].out_utc == "2027-06-15T04:15:17Z"
            assert states[0].on_utc is None and states[0].in_utc is None
            event = apply_state(conn, aircraft, states[0], parse_iso("2027-06-15T04:17:00Z"))
            assert event and event["flight_id"] == flight["id"]
            conn.commit()
            got = row(conn, "SELECT * FROM flight WHERE id = ?", (flight["id"],))
    assert got["actual_out_utc"] == "2027-06-15T04:15:17Z" and got["actual_off_utc"] is None
    assert got["actual_on_utc"] is None and got["actual_in_utc"] is None
    assert got["track_status"] == "taxi"
    assert got["deboarding_required"] == 0 and got["deboarding_done_utc"] is None
    pos = json.loads(got["position_json"])
    assert pos["on_ground"] == 1 and pos["alt_ft"] == round(411.0 * 3.28084)


def test_live_flight_detection_endpoint_for_filing_autofill(monkeypatch):
    from app.tracking import elevatex
    from app.tracking import service as tracking_service

    payload = [{
        "id": "live-1", "userId": "user-123",
        "user": {"userId": "user-123", "username": "SierraEcho_"},
        "aircraftRegistration": "HB-IHC", "callsign": "EDW215P", "flightNumber": "WK215",
        "origin": {"icao": "GCTS"}, "destination": {"icao": "LSZH"},
        "aobt": "2026-12-26T19:15:13Z", "atot": "2026-12-26T19:28:07Z",
        "updatedAt": "2026-12-26T22:19:52Z", "completed": False, "cancelled": False,
    }, {
        # Another pilot flying a Dispatch-fleet registration must never be detected as mine.
        "id": "other", "userId": "user-999",
        "user": {"userId": "user-999", "username": "someone_else"},
        "aircraftRegistration": "HB-IJL", "callsign": "SWR1022", "flightNumber": "LX1022",
        "origin": {"icao": "LSZH"}, "destination": {"icao": "EDDB"},
        "updatedAt": "2026-12-26T22:19:52Z", "completed": False, "cancelled": False,
    }]

    class _Resp:
        status_code = 200
        text = ""

        def json(self):
            return payload

    class _Client:
        is_closed = False

        async def get(self, url, headers=None):
            return _Resp()

        async def aclose(self):
            return None

    tracker = elevatex.ElevateXTracker()
    tracker._client = _Client()
    monkeypatch.setattr(tracking_service, "get_tracker", lambda name="elevatex": tracker)
    with TestClient(app) as client:
        with session() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('elevatex_user_id', ?)",
                ("SierraEcho_",),
            )
            conn.commit()
        res = client.get("/api/tracker/live-detect?at=2026-12-26T22:20:00Z")
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["detected"] is True
        det = body["flight"]
        assert det["source"] == "elevatex"
        assert det["reg"] == "HB-IHC" and det["flight_number"] == "WK215"
        assert det["callsign"] == "EDW215P" and det["origin"] == "GCTS" and det["dest"] == "LSZH"
        assert det["airborne"] is True and det["status"] == "airborne"


def test_incremental_aircraft_pull_never_prunes_aircraft_or_flights():
    from app.services import cloud as cloud_service

    with TestClient(app) as client:
        flight = file_flight(client)
        with session() as conn:
            before_aircraft = row(conn, "SELECT COUNT(*) AS n FROM aircraft")["n"]
            before_flights = row(conn, "SELECT COUNT(*) AS n FROM flight")["n"]
            # Empty incremental aircraft batch must not delete anything (cascades flights).
            cloud_service._apply_remote_aircraft(conn, [], prune=False)
            conn.commit()
            assert row(conn, "SELECT COUNT(*) AS n FROM aircraft")["n"] == before_aircraft
            assert row(conn, "SELECT COUNT(*) AS n FROM flight")["n"] == before_flights == 1
            assert row(conn, "SELECT id FROM flight WHERE id = ?", (flight["id"],)) is not None


def test_reconnect_never_moves_departure_later_and_earliest_snapshot_heals_actuals():
    """WK214A regression: a tracker reconnect mid-flight set actual off-blocks to 'now'."""
    from app.services import volanta_public

    with TestClient(app) as client:
        flight = file_flight(client)
        fid = flight["id"]
        with session() as conn:
            conn.execute(
                "UPDATE flight SET actual_out_utc = ?, actual_off_utc = ? WHERE id = ?",
                ("2027-06-15T04:28:00Z", "2027-06-15T04:38:00Z", fid),
            )
            conn.execute(
                "INSERT INTO track_snapshot (aircraft_id, flight_id, source, observed_at, status, "
                "out_utc, off_utc, raw_json) VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                (1, fid, "volanta", "2027-06-15T04:28:01Z", "taxi",
                 "2027-06-15T04:28:00Z", "2027-06-15T04:38:00Z"),
            )
            conn.commit()
        # A fresh tracker observation later in the flight must not replace real departure times.
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1022", flight_number="LX1022", status="airborne",
                out_utc="2027-06-15T05:55:00Z", off_utc="2027-06-15T05:55:00Z",
                lat=51.0, lon=10.0, alt_ft=32000, ground_speed_kt=450, on_ground=False,
                source="volanta",
            ), parse_iso("2027-06-15T05:55:00Z"))
            conn.commit()
            got = row(conn, "SELECT actual_out_utc, actual_off_utc FROM flight WHERE id = ?", (fid,))
        assert got["actual_out_utc"] == "2027-06-15T04:28:00Z"
        assert got["actual_off_utc"] == "2027-06-15T04:38:00Z"

        # Simulate a corrupted later departure already stored, then public-feed overlay heals
        # it from the earliest recorded track snapshot while updating the live position.
        class _Resp:
            status_code = 200

            def json(self):
                return [{
                    "callsign": "SWR1022", "flightNumber": "LX1022",
                    "networkUserName": "friend_volanta", "aircraftRegistration": "HB-IJL",
                    "originIcao": "LSZH", "destinationIcao": "EDDB",
                    "position": {
                        "latitude": 51.5, "longitude": 12.0, "altitude": 33000,
                        "groundSpeed": 450, "onGround": False,
                        "time": "2027-06-15T05:56:00Z",
                    },
                }]

        monkeypatch_env = __import__("os").environ
        old_env = monkeypatch_env.get("DISPATCH_VOLANTA_PUBLIC")
        monkeypatch_env["DISPATCH_VOLANTA_PUBLIC"] = "1"
        orig_get = volanta_public.httpx.get
        volanta_public.httpx.get = lambda url, **kw: _Resp()
        volanta_public.clear_cache()
        try:
            with session() as conn:
                conn.execute(
                    "UPDATE flight SET owner_id = ?, track_status = 'airborne', "
                    "track_updated_at = ?, actual_out_utc = ?, actual_off_utc = ? WHERE id = ?",
                    ("friend-uid", "2027-06-15T05:54:00Z",
                     "2027-06-15T05:55:00Z", "2027-06-15T05:55:00Z", fid),
                )
                conn.commit()
                updated = asyncio.run(
                    volanta_public.refresh_friend_flights(conn, parse_iso("2027-06-15T05:56:00Z"))
                )
                healed = row(conn, "SELECT actual_out_utc, actual_off_utc, track_updated_at "
                                   "FROM flight WHERE id = ?", (fid,))
            assert updated == 1
            assert healed["actual_out_utc"] == "2027-06-15T04:28:00Z"
            assert healed["actual_off_utc"] == "2027-06-15T04:38:00Z"
            assert healed["track_updated_at"] == "2027-06-15T05:56:00Z"
        finally:
            volanta_public.httpx.get = orig_get
            if old_env is None:
                monkeypatch_env.pop("DISPATCH_VOLANTA_PUBLIC", None)
            else:
                monkeypatch_env["DISPATCH_VOLANTA_PUBLIC"] = old_env
            volanta_public.clear_cache()


def test_cloud_pull_never_moves_actual_departure_later_and_heals_from_snapshot():
    """A later provisional remote departure/take-off must not replace the real one."""
    from app.services import cloud as cloud_service

    with TestClient(app) as client:
        flight = file_flight(client)
        fid = flight["id"]
        good_out, good_off = "2027-06-15T04:28:00Z", "2027-06-15T04:38:00Z"
        bad_out, bad_off = "2027-06-15T07:55:00Z", "2027-06-15T07:55:00Z"
        now_iso = "2027-06-15T08:00:00Z"
        with session() as conn:
            conn.execute(
                "UPDATE flight SET cloud_id = ?, actual_out_utc = ?, actual_off_utc = ?, "
                "updated_at = ? WHERE id = ?",
                ("cloud-late-dep", good_out, good_off, now_iso, fid),
            )
            conn.execute(
                "INSERT INTO track_snapshot (aircraft_id, flight_id, source, observed_at, status, "
                "out_utc, off_utc, raw_json) VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                (1, fid, "volanta", good_out, "taxi", good_out, good_off),
            )
            conn.commit()
        remote = {
            "id": "cloud-late-dep",
            "aircraft_reg": flight["aircraft"]["reg"],
            "owner_id": "friend-uid",
            "owner_name": "Friend Pilot",
            "flight_number": "LX1022",
            "callsign": "SWR1022",
            "origin_icao": "LSZH",
            "dest_icao": "EDDB",
            "block_min": 70,
            "filed_etd_utc": "2027-06-15T04:30:00Z",
            "etd_utc": "2027-06-15T04:30:00Z",
            "eta_utc": "2027-06-15T05:40:00Z",
            "actual_out_utc": bad_out,
            "actual_off_utc": bad_off,
            "track_source": "volanta",
            "track_status": "airborne",
            "track_updated_at": "2027-06-15T07:55:00Z",
            "position_json": '{"lat": 51.0, "lon": 10.0, "alt_ft": 32000, "gs_kt": 450, "on_ground": 0}',
            "updated_at": now_iso,
            "created_at": "2027-06-15T04:00:00Z",
        }
        with session() as conn:
            cloud_service._apply_remote_flights(conn, [remote])
            conn.commit()
            got = row(conn, "SELECT actual_out_utc, actual_off_utc FROM flight WHERE id = ?", (fid,))
        assert got["actual_out_utc"] == good_out
        assert got["actual_off_utc"] == good_off

        # Real WK214A case: BOTH local and remote were already corrupted to the same late
        # provisional time. The earlier snapshot must still force a heal (no skip).
        with session() as conn:
            conn.execute(
                "UPDATE flight SET actual_out_utc = ?, actual_off_utc = ?, updated_at = ? WHERE id = ?",
                (bad_out, bad_off, now_iso, fid),
            )
            conn.commit()
            cloud_service._apply_remote_flights(conn, [remote])
            conn.commit()
            healed = row(conn, "SELECT actual_out_utc, actual_off_utc FROM flight WHERE id = ?", (fid,))
        assert healed["actual_out_utc"] == good_out
        assert healed["actual_off_utc"] == good_off


def test_suffixed_flight_imports_numeric_only_simbrief_ofp(monkeypatch):
    """WK214A-style: Dispatch prefill sends '214', SimBrief returns WK214; import must work."""
    payload = _simbrief_payload()
    payload["navlog"] = {
        "fix": [
            {"ident": "LSZH", "pos_lat": "47.4647", "pos_long": "8.5492", "stage": "ORI"},
            {"ident": "DEGES", "pos_lat": "47.68", "pos_long": "9.02", "stage": "CLB"},
            {"ident": "EDDB", "pos_lat": "52.36", "pos_long": "13.5", "stage": "DES"},
        ]
    }

    async def fake_fetch(pilot, static_id=None):
        return payload

    monkeypatch.setattr(simbrief_service, "_fetch_ofp_json", fake_fetch)
    with TestClient(app) as client:
        client.patch("/api/settings", json={"simbrief_user": "123456"})
        flight = file_flight(client, flight_number="LX1022A")
        assert flight["flight_number"] == "LX1022A"
        res = client.post(f"/api/flights/{flight['id']}/import-simbrief?at={AT}")
        assert res.status_code == 200, res.text
        updated = res.json()["flight"]
        assert updated["route"] == "DEGES1S DEGES Z2 GVA"
        assert updated["ofp_plan"]["fixes"][1]["id"] == "DEGES"


def test_import_simbrief_prefers_newest_ofp_over_stale_static_id(monkeypatch):
    old = _simbrief_payload()
    old["params"]["time_generated"] = "1797800000"
    old["general"]["route"] = "OLD1 DCT OLD2"
    newer = _simbrief_payload()
    newer["params"]["time_generated"] = "1797900000"
    newer["general"]["route"] = "NEW1 DCT NEW2"

    calls = []
    async def fake_fetch(pilot, static_id=None):
        calls.append(static_id)
        return old if static_id else newer
    monkeypatch.setattr(simbrief_service, "_fetch_ofp_json", fake_fetch)
    with TestClient(app) as client:
        client.patch("/api/settings", json={"simbrief_user": "123456"})
        flight = file_flight(client)
        try:
            res = client.post(f"/api/flights/{flight['id']}/import-simbrief?at={AT}")
            assert res.status_code == 200, res.text
            assert res.json()["flight"]["route"] == "NEW1 DCT NEW2"
            assert calls[0] == f"DISPATCH_{flight['id']}" and calls[1] is None
        finally:
            client.delete(f"/api/flights/{flight['id']}")


def test_simbrief_import_errors_surface_clearly(monkeypatch):
    async def unknown_user(pilot):
        raise simbrief_service.SimBriefError(
            "SimBrief: Error: Unknown UserID. Check your SimBrief Pilot ID / username.",
            400,
        )

    monkeypatch.setattr(simbrief_service, "fetch_latest_ofp", unknown_user)
    with TestClient(app) as client:
        res = client.get("/api/simbrief/latest?userid=999999999")
        assert res.status_code == 400
        assert "Unknown UserID" in res.json()["detail"]


def test_timing_codes_thresholds_and_actuals():
    base = {
        "filed_etd_utc": "2027-06-15T04:30:00Z",
        "etd_utc": "2027-06-15T04:30:00Z",
        "block_min": 70,
    }

    def timing(shift_min):
        etd = iso(parse_iso(base["filed_etd_utc"]) + timedelta(minutes=shift_min))
        return flight_timing({**base, "etd_utc": etd})

    assert timing(0)["code"] == "on_time" and timing(0)["label"] == "ON TIME"
    assert timing(14)["code"] == "on_time"
    assert timing(15)["code"] == "delayed" and timing(15)["label"] == "DELAYED"
    assert timing(44)["code"] == "delayed"
    assert timing(45)["code"] == "late" and timing(45)["label"] == "LATE"
    assert timing(90)["code"] == "late"

    # Actual arrival 30 min after scheduled arrival (05:40Z) -> delayed.
    delayed_actual = flight_timing({**base, "actual_in_utc": "2027-06-15T06:10:00Z"})
    assert delayed_actual["code"] == "delayed"
    assert delayed_actual["delay_min"] == 30
    assert delayed_actual["basis"] == "actual_in"

    # Cancelled/diverted flights are always red LATE.
    assert flight_timing({**base, "track_status": "diverted"})["code"] == "late"
    assert flight_timing({**base, "track_status": "cancelled"})["label"] == "CANCELLED"

    # An early departure is not EARLY by itself; a delayed arrival still wins.
    early_dep = flight_timing({**base, "actual_out_utc": "2027-06-15T04:20:00Z"})
    assert early_dep["code"] == "on_time" and early_dep["early_min"] == 0
    early_dep_late_arrival = flight_timing({
        **base,
        "actual_out_utc": "2027-06-15T04:20:00Z",
        "actual_in_utc": "2027-06-15T06:10:00Z",
    })
    assert early_dep_late_arrival["code"] == "delayed"
    assert early_dep_late_arrival["delay_min"] == 30
    assert early_dep_late_arrival["basis"] == "actual_in"


def test_delayed_turnaround_floor_never_overrides_actual_or_live_arrival():
    # WK759 regression: the +30' coordinated turnaround shift is already inside the
    # scheduled arrival (19:35Z). Actually landing in-block 16' EARLY vs that shifted
    # schedule is ON TIME, not "DELAYED +31" from the departure/turnaround delay.
    rec = {
        "filed_etd_utc": "2026-12-23T18:25:00Z",
        "etd_utc": "2026-12-23T18:55:00Z",
        "eta_utc": "2026-12-23T19:35:00Z",
        "block_min": 40,
    }
    on_time = flight_timing({**rec, "actual_in_utc": "2026-12-23T19:19:00Z"})
    assert on_time["code"] == "on_time" and on_time["delay_min"] == 0
    assert on_time["basis"] == "actual_in"
    # Late arrival is still measured against the coordinated (shifted) scheduled arrival.
    late = flight_timing({**rec, "actual_in_utc": "2026-12-23T19:50:00Z"})
    assert late["code"] == "delayed" and late["delay_min"] == 15
    assert late["basis"] == "actual_in"
    # Before any actual/live data the coordinated turnaround delay is still reported.
    pending = flight_timing(rec)
    assert pending["code"] == "delayed" and pending["delay_min"] == 30
    assert pending["basis"] == "turnaround"


def test_flight_detected_on_stand_is_live_and_release_only_on_stand():
    with TestClient(app) as client:
        assert client.patch("/api/settings", json={"pilot_name": "Test Pilot"}).status_code == 200
        f = file_flight(client)
        fid = f["id"]
        body = {"signature": "Test Pilot", "signature_image": SIG_PNG}
        # Not loaded in the sim yet: scheduled only, release refused.
        up = client.get(f"/api/flights/{fid}?at={AT}&track=false").json()
        assert up["status"] == "upcoming" and up["released"] is False
        early = client.post(f"/api/flights/{fid}/release?at={AT}", json=body)
        assert early.status_code == 400
        assert "once the flight is LIVE" in early.json()["detail"]
        # Tracker sees the parked aircraft in the sim (predeparture state): LIVE immediately.
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1022", flight_number="LX1022", status="scheduled",
                lat=47.4647, lon=8.5492, alt_ft=1417, ground_speed_kt=0, on_ground=True,
                source="elevatex",
            ), parse_iso("2027-06-15T03:10:00Z"))
        live = client.get(f"/api/flights/{fid}?at={AT}&track=false").json()
        assert live["status"] == "live" and live["track"]["status"] == "scheduled"
        signed = client.post(f"/api/flights/{fid}/release?at={AT}", json=body)
        assert signed.status_code == 200, signed.text
        assert signed.json()["flight"]["released"] is True
        # Late release: once pushback/taxi or take-off has started, a LIVE flight can still
        # be signed until it is completed.
        assert client.delete(f"/api/flights/{fid}/release?at={AT}").status_code == 200
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1022", flight_number="LX1022", status="taxi",
                out_utc="2027-06-15T04:35:00Z", lat=47.4647, lon=8.5492, alt_ft=1417,
                ground_speed_kt=15, on_ground=True, source="elevatex",
            ), parse_iso("2027-06-15T04:36:00Z"))
            conn.commit()
        offstand = client.post(
            f"/api/flights/{fid}/release?at=2027-06-15T04:36:00Z", json=body
        )
        assert offstand.status_code == 200, offstand.text
        assert offstand.json()["flight"]["released"] is True
        assert offstand.json()["flight"]["track"]["status"] == "taxi"
        assert client.delete(f"/api/flights/{fid}/release?at=2027-06-15T04:37:00Z").status_code == 200
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1022", flight_number="LX1022", status="airborne",
                out_utc="2027-06-15T04:35:00Z", off_utc="2027-06-15T04:45:00Z",
                lat=49.2, lon=10.5, alt_ft=32000, ground_speed_kt=440, heading_deg=45,
                on_ground=False, source="elevatex",
            ), parse_iso("2027-06-15T05:20:00Z"))
            conn.commit()
        inflight = client.post(
            f"/api/flights/{fid}/release?at=2027-06-15T05:25:00Z", json=body
        )
        assert inflight.status_code == 200, inflight.text
        assert inflight.json()["flight"]["released"] is True
        assert inflight.json()["flight"]["track"]["status"] == "airborne"


def test_tracker_on_stand_state_clears_stale_predeparture_on_other_flight_of_same_aircraft():
    # A pilot may load a flight in the sim on stand after the tracker had earlier reported the
    # next rotation of the same aircraft as loaded too. Only the flight actually in the sim
    # stays LIVE on stand; the other one must drop back to upcoming instead of staying live
    # until its ETA (which would also keep it on the live map).
    with TestClient(app) as client:
        first = file_flight(client)
        second = file_flight(
            client, flight_number="LX1023", callsign="SWR1023", origin="EDDB", dest="LSZH",
            etd_local="09:30", block_min=75,
        )
        assert second["id"] != first["id"]
        with session() as conn:
            conn.execute(
                "UPDATE flight SET track_status = 'scheduled', track_source = 'elevatex', track_updated_at = ? "
                "WHERE id = ?",
                ("2027-06-15T02:50:00Z", second["id"]),
            )
            conn.commit()
        # Rotation guard: the later rotation is not LIVE while the earlier flight of the same
        # aircraft is still open (the aircraft is not at its departure airport yet).
        early = client.get(f"/api/flights/{second['id']}?at={AT}&track=false").json()
        assert early["status"] == "upcoming"
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1022", flight_number="LX1022", status="scheduled",
                lat=47.4647, lon=8.5492, alt_ft=1417, ground_speed_kt=0, on_ground=True,
                source="elevatex",
            ), parse_iso("2027-06-15T03:10:00Z"))
            conn.commit()
        live = client.get(f"/api/flights/{first['id']}?at={AT}&track=false").json()
        assert live["status"] == "live" and live["track"]["status"] == "scheduled"
        stale = client.get(f"/api/flights/{second['id']}?at={AT}&track=false").json()
        assert stale["status"] == "upcoming"
        assert not (stale.get("track") or {}).get("status")
        with session() as conn:
            # The stale predeparture flag on the return flight is cleared from the database too.
            assert row(conn, "SELECT track_status FROM flight WHERE id = ?", (second["id"],))["track_status"] is None


def test_next_rotation_cannot_go_live_until_previous_flight_of_same_aircraft_is_done():
    # One aircraft, one active leg: the return BEG->ZRH cannot be LIVE while the outbound
    # ZRH->BEG is still open — the aircraft/pilot are not at the return's departure yet.
    with TestClient(app) as client:
        out = file_flight(client)
        back = file_flight(
            client, flight_number="LX1023", callsign="SWR1023", origin="EDDB", dest="LSZH",
            etd_local="09:30", block_min=75,
        )
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            # Tracker reports the RETURN flight loaded on stand while the outbound is open.
            ignored = apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1023", flight_number="LX1023", status="scheduled",
                lat=52.36, lon=13.5, alt_ft=100, ground_speed_kt=0, on_ground=True, source="elevatex",
            ), parse_iso(AT))
            conn.commit()
            assert ignored is None
            assert row(conn, "SELECT track_status FROM flight WHERE id = ?", (back["id"],))["track_status"] is None
        r = client.get(f"/api/flights/{back['id']}?at={AT}&track=false").json()
        assert r["status"] == "upcoming"
        # The outbound is the aircraft's current leg: the tracker drives it normally.
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1022", flight_number="LX1022", status="scheduled",
                lat=47.4647, lon=8.5492, alt_ft=1417, ground_speed_kt=0, on_ground=True, source="elevatex",
            ), parse_iso(AT))
            conn.commit()
        assert client.get(f"/api/flights/{out['id']}?at={AT}&track=false").json()["status"] == "live"
        assert client.get(f"/api/flights/{back['id']}?at={AT}&track=false").json()["status"] == "upcoming"
        # Even a stored live-looking status on the return leg is not LIVE while the outbound is open.
        with session() as conn:
            conn.execute(
                "UPDATE flight SET track_status='airborne', track_source='volanta', "
                "actual_out_utc='2027-06-15T03:05:00Z', actual_off_utc='2027-06-15T03:10:00Z' WHERE id = ?",
                (back["id"],),
            )
            conn.commit()
        assert client.get(f"/api/flights/{back['id']}?at={AT}&track=false").json()["status"] == "upcoming"
        # The return leg cannot be released while the outbound is still open either.
        release = client.post(f"/api/flights/{back['id']}/release?at={AT}", json={"signature": "Test Pilot"})
        assert release.status_code == 400
        # Completing the outbound unlocks the return leg: it is live again.
        with session() as conn:
            conn.execute(
                "UPDATE flight SET actual_on_utc='2027-06-15T03:40:00Z', actual_in_utc='2027-06-15T03:45:00Z', "
                "track_status='in_block' WHERE id = ?",
                (out["id"],),
            )
            conn.commit()
        assert client.get(f"/api/flights/{out['id']}?at=2027-06-15T04:00:00Z&track=false").json()["status"] == "completed"
        assert client.get(f"/api/flights/{back['id']}?at=2027-06-15T04:00:00Z&track=false").json()["status"] == "live"


def test_tracker_matching_guards_later_rotations_and_cancelled_predecessors():
    # Three legs on HB-IJL: A done, B open (current), C later. The tracker can only drive B;
    # a state naming C (even with a callsign suffix) is ignored, a state with no identity still
    # matches B, and cancelling B unblocks C.
    with TestClient(app) as client:
        a = file_flight(client)
        b = file_flight(
            client, flight_number="LX1023", callsign="SWR1023", origin="EDDB", dest="LSZH",
            etd_local="09:30", block_min=75,
        )
        c = file_flight(
            client, flight_number="LX1024", callsign="SWR1024", origin="LSZH", dest="EDDB",
            etd_local="12:30", block_min=70,
        )
        with session() as conn:
            conn.execute(
                "UPDATE flight SET actual_out_utc='2027-06-15T02:25:00Z', actual_off_utc='2027-06-15T02:35:00Z', "
                "actual_on_utc='2027-06-15T03:20:00Z', actual_in_utc='2027-06-15T03:25:00Z', track_status='in_block' "
                "WHERE id = ?",
                (a["id"],),
            )
            conn.commit()
        t1 = parse_iso("2027-06-15T07:50:00Z")  # A completed, B's window active, C blocked
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            # 1) Callsign with the tracker's usual trailing suffix, naming the blocked C.
            assert apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1024P", status="scheduled", lat=47.46, lon=8.55,
                on_ground=True, source="elevatex",
            ), t1) is None
            # 2) Explicit flight number of the blocked C.
            assert apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1024", flight_number="LX1024", status="scheduled",
                lat=47.46, lon=8.55, on_ground=True, source="elevatex",
            ), t1) is None
            conn.commit()
            with session() as chk:
                statuses = {
                    r["id"]: r["track_status"]
                    for r in chk.execute(
                        "SELECT id, track_status FROM flight WHERE id IN (?, ?)", (b["id"], c["id"])
                    ).fetchall()
                }
            assert statuses == {b["id"]: None, c["id"]: None}
            # 3) A state with no identity at all falls back to the single open leg in its window (B).
            ev = apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", status="scheduled", lat=47.4647, lon=8.5492, alt_ft=1417,
                ground_speed_kt=0, on_ground=True, source="elevatex",
            ), t1)
            conn.commit()
            assert ev is not None and ev.get("flight_id") == b["id"]
        t1s = "2027-06-15T07:50:00Z"
        assert client.get(f"/api/flights/{b['id']}?at={t1s}&track=false").json()["status"] == "live"
        assert client.get(f"/api/flights/{c['id']}?at={t1s}&track=false").json()["status"] == "upcoming"
        # 4) Cancelling the open leg unblocks the next rotation for the tracker.
        cancelled = client.patch(f"/api/flights/{b['id']}?at={t1s}", json={"cancelled": True})
        assert cancelled.status_code == 200, cancelled.text
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            ev2 = apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1024", flight_number="LX1024", status="scheduled",
                lat=47.46, lon=8.55, on_ground=True, source="elevatex",
            ), t1)
            conn.commit()
            assert ev2 is not None and ev2.get("flight_id") == c["id"]
        assert client.get(f"/api/flights/{c['id']}?at={t1s}&track=false").json()["status"] == "live"


def test_tracker_steady_state_does_not_leave_an_open_write_transaction(monkeypatch):
    # Regression: a steady-state tracker poll (same state, nothing changed) could leave an
    # uncommitted write transaction open, holding SQLite's write lock for the rest of the
    # caller's session (which awaits network calls) → "database is locked" elsewhere.
    import app.tracking.service as tracking_service

    class _FakeTracker:
        name = "elevatex"

        async def get_states(self, conn, aircraft, now):
            return [TrackState(
                reg="HB-IJL", callsign="SWR1022", flight_number="LX1022", status="scheduled",
                lat=47.4647, lon=8.5492, alt_ft=1417, ground_speed_kt=0, on_ground=True,
                source="elevatex",
            )]

    monkeypatch.setattr(tracking_service, "get_tracker", lambda name: _FakeTracker())
    with TestClient(app) as client:
        first_f = file_flight(client)
        second_f = file_flight(
            client, flight_number="LX1023", callsign="SWR1023", origin="EDDB", dest="LSZH",
            etd_local="09:30", block_min=75,
        )
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            one = asyncio.run(tracking_service.poll_tracker(conn, aircraft, parse_iso(AT)))
            assert one["events"] and conn.in_transaction is False
            # Steady state: the identical state again → no event and NO open write transaction.
            two = asyncio.run(tracking_service.poll_tracker(conn, aircraft, parse_iso(AT)))
            assert two["events"] == []
            assert conn.in_transaction is False
            # A stale predeparture flag on the sibling is cleared on the next poll and committed.
            conn.execute(
                "UPDATE flight SET track_status = 'scheduled', track_source = 'elevatex' WHERE id = ?",
                (second_f["id"],),
            )
            conn.commit()
            three = asyncio.run(tracking_service.poll_tracker(conn, aircraft, parse_iso(AT)))
            assert conn.in_transaction is False, "poll_tracker left an uncommitted write"
            assert row(conn, "SELECT track_status FROM flight WHERE id = ?", (second_f["id"],))["track_status"] is None
        assert client.get(f"/api/flights/{first_f['id']}?at={AT}&track=false").json()["status"] == "live"


def test_next_flight_release_allowed_after_previous_landed_even_while_deboarding():
    # Lands, at the gate, GSX deboarding still running: the outbound stays LIVE (DEBOARDING),
    # the next flight does NOT go live yet - but the pilot may already sign its release because
    # the aircraft has landed at the next flight's departure airport.
    with TestClient(app) as client:
        assert client.patch("/api/settings", json={"pilot_name": "Test Pilot"}).status_code == 200
        out = file_flight(client)
        back = file_flight(
            client, flight_number="LX1023", callsign="SWR1023", origin="EDDB", dest="LSZH",
            etd_local="09:30", block_min=75,
        )
        with session() as conn:
            conn.execute(
                "UPDATE flight SET actual_out_utc='2027-06-15T02:25:00Z', actual_off_utc='2027-06-15T02:35:00Z', "
                "actual_on_utc='2027-06-15T03:20:00Z', actual_in_utc='2027-06-15T03:28:00Z', "
                "track_status='landed', deboarding_required=1, deboarding_done_utc=NULL WHERE id = ?",
                (out["id"],),
            )
            conn.commit()
        t = "2027-06-15T03:30:00Z"
        assert client.get(f"/api/flights/{out['id']}?at={t}&track=false").json()["status"] == "live"
        assert client.get(f"/api/flights/{back['id']}?at={t}&track=false").json()["status"] == "upcoming"
        # Release of the next flight is allowed: the aircraft landed here and is on stand.
        signed = client.post(
            f"/api/flights/{back['id']}/release?at={t}",
            json={"signature": "Test Pilot", "signature_image": SIG_PNG},
        )
        assert signed.status_code == 200, signed.text
        assert signed.json()["flight"]["released"] is True
        # The tracker still cannot make the next flight live while deboarding is running.
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            ev = apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1023", flight_number="LX1023", status="scheduled",
                lat=52.36, lon=13.5, on_ground=True, source="elevatex",
            ), parse_iso(t))
            conn.commit()
            assert ev is None
        assert client.get(f"/api/flights/{back['id']}?at={t}&track=false").json()["status"] == "upcoming"
        # Deboarding completes -> outbound COMPLETED -> the next flight is now the current leg.
        with session() as conn:
            conn.execute("UPDATE flight SET deboarding_done_utc = ? WHERE id = ?", (t, out["id"]))
            conn.commit()
        assert client.get(f"/api/flights/{out['id']}?at={t}&track=false").json()["status"] == "completed"
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            ev2 = apply_state(conn, aircraft, TrackState(
                reg="HB-IJL", callsign="SWR1023", flight_number="LX1023", status="scheduled",
                lat=52.36, lon=13.5, on_ground=True, source="elevatex",
            ), parse_iso("2027-06-15T03:45:00Z"))
            conn.commit()
            assert ev2 is not None and ev2.get("flight_id") == back["id"]
        assert client.get(f"/api/flights/{back['id']}?at=2027-06-15T03:45:00Z&track=false").json()["status"] == "live"


def test_delay_reason_saved_without_voiding_release_and_used_in_phone_notifications():
    from app.services import mobile as mobile_service

    with TestClient(app) as client:
        assert client.patch("/api/settings", json={"pilot_name": "Test Pilot"}).status_code == 200
        f = file_flight(client)
        fid = f["id"]
        mark_live_on_stand(fid)
        signed = client.post(
            f"/api/flights/{fid}/release?at={AT}",
            json={"signature": "Test Pilot", "signature_image": SIG_PNG},
        )
        assert signed.status_code == 200, signed.text
        saved = client.patch(
            f"/api/flights/{fid}?at={AT}", json={"delay_reason": "  Late inbound aircraft "}
        )
        assert saved.status_code == 200, saved.text
        body = saved.json()
        assert body["release_voided"] is False
        assert body["flight"]["released"] is True
        assert body["flight"]["delay_reason"] == "Late inbound aircraft"

        # The phone snapshot carries the reason and the delay alert says "due to ...".
        now_ms = parse_iso("2027-06-15T04:50:00Z").timestamp() * 1000
        snap = mobile_service.mobile_flight(body["flight"], now_ms)
        assert snap["delay_reason"] == "Late inbound aircraft"
        delayed = {
            **snap, "status": "upcoming",
            "timing": {"code": "delayed", "label": "DELAYED", "delay_min": 20, "basis": "overdue"},
            "track": {"status": "scheduled", "position": {}},
            "gates": {"departure": "A48", "arrival": None},
        }
        _key, payload = mobile_service._event_for_flight(
            delayed, now_ms, {f"{snap['id']}:gate_seen:departure": "A48"}
        )
        assert payload["kind"] == "delay"
        assert "due to Late inbound aircraft." in payload["body"]

        # Clearing the reason removes it (still ops-only: no release void).
        cleared = client.patch(
            f"/api/flights/{fid}?at={AT}", json={"delay_reason": ""}
        ).json()
        assert cleared["release_voided"] is False
        assert cleared["flight"]["delay_reason"] is None


def test_palma_turnaround_and_thirty_minute_delay_light():
    with TestClient(app) as client:
        # Palma (LEPA) is an outstation: A220 light = 35' base + 10' = 45' turn.
        a = file_flight(
            client, aircraft="HB-JBA", flight_number="LX100",
            origin="LSZH", dest="LEPA", etd_local="10:00", block_min=100,
        )
        b = file_flight(
            client, aircraft="HB-JBA", flight_number="LX101",
            origin="LEPA", dest="LSZH", etd_local="12:25", block_min=100,
        )
        assert a["etd_utc"] == "2027-06-15T08:00:00Z"
        assert a["eta_utc"] == "2027-06-15T09:40:00Z"  # 11:40 Palma LT
        assert b["filed_etd_utc"] == "2027-06-15T10:25:00Z"  # 12:25 Palma LT
        assert b["turn"] is None
        assert b["turn_pending_from"] == "LX100"
        assert b["etd_utc"] == "2027-06-15T10:25:00Z" and b["coordinated"] is False
        assert b["timing"]["code"] == "on_time" and b["timing"]["delay_min"] == 0

        # A different aircraft (first flight from the home base) is never affected by the turn.
        other = file_flight(
            client, aircraft="HB-IJN", flight_number="LX200",
            origin="LSZH", dest="LEPA", etd_local="10:00", block_min=100,
        )

        # Actual in-block 12:10 Palma LT = 10:10Z: exactly 30 minutes late.
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-JBA'")
            event = apply_state(
                conn, aircraft,
                TrackState(
                    reg="HB-JBA", callsign="SWR100", flight_number="LX100",
                    status="in_block",
                    out_utc="2027-06-15T08:05:00Z", off_utc="2027-06-15T08:20:00Z",
                    on_utc="2027-06-15T10:02:00Z", in_utc="2027-06-15T10:10:00Z",
                    source="volanta",
                ),
                parse_iso("2027-06-15T10:15:00Z"),
            )
        assert event and event.get("recalc")
        out = {
            f["id"]: f
            for f in client.get("/api/flights?at=2027-06-15T10:15:00Z&track=false").json()["flights"]
        }
        a_now, b_now, o_now = out[a["id"]], out[b["id"]], out[other["id"]]

        # Inbound: 30 minutes late -> orange DELAYED (15-44 band), not red.
        assert a_now["timing"]["code"] == "delayed" and a_now["timing"]["label"] == "DELAYED"
        assert a_now["timing"]["delay_min"] == 30 and a_now["timing"]["basis"] == "actual_in"

        # Same aircraft next leg: 10:10Z + 45' = 10:55Z -> 12:55 Palma LT, filed 12:25 -> +30'.
        assert b_now["etd_utc"] == "2027-06-15T10:55:00Z"
        assert b_now["eta_utc"] == "2027-06-15T12:35:00Z"
        assert b_now["coordinated"] is True
        assert b_now["turn"]["min_turn"] == 45
        assert b_now["turn"]["earliest_push_utc"] == "2027-06-15T10:55:00Z"
        assert b_now["turn"]["shift_min"] == 30 and b_now["turn"]["slack_min"] == 0
        assert b_now["turn"]["basis"] == "actual_in"
        assert b_now["timing"]["code"] == "delayed" and b_now["timing"]["label"] == "DELAYED"
        assert b_now["timing"]["delay_min"] == 30 and b_now["timing"]["basis"] == "turnaround"

        # Different aircraft: still filed at 12:25 LT and unchanged. It has not been detected
        # live and its 08:00Z departure has passed at 10:15Z -> schedule timing is overdue
        # LATE; status stays upcoming and its ETD is not touched.
        assert o_now["etd_utc"] == "2027-06-15T08:00:00Z" and o_now["coordinated"] is False
        assert o_now["turn"] is None and o_now["status"] == "upcoming"
        assert o_now["timing"]["code"] == "late" and o_now["timing"]["basis"] == "overdue"


def test_palma_medium_turnaround_and_late_threshold():
    with TestClient(app) as client:
        # A320 medium at Palma: 45' base + 10' outstation = 55' turn.
        a = file_flight(
            client, aircraft="HB-IJL", flight_number="LX200",
            origin="LSZH", dest="LEPA", etd_local="10:00", block_min=100,
        )
        b = file_flight(
            client, aircraft="HB-IJL", flight_number="LX201",
            origin="LEPA", dest="LSZH", etd_local="12:25", block_min=100,
        )
        # A has not flown yet: no turnaround planned for B at all.
        assert b["turn"] is None
        assert b["turn_pending_from"] == "LX200"
        assert b["filed_etd_utc"] == "2027-06-15T10:25:00Z"
        assert b["etd_utc"] == "2027-06-15T10:25:00Z"
        assert b["coordinated"] is False
        assert b["timing"]["code"] == "on_time" and b["timing"]["delay_min"] == 0

        def report(in_utc):
            with session() as conn:
                aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
                return apply_state(
                    conn, aircraft,
                    TrackState(
                        reg="HB-IJL", callsign="SWR200", flight_number="LX200",
                        status="in_block", out_utc="2027-06-15T08:05:00Z",
                        off_utc="2027-06-15T08:20:00Z", in_utc=in_utc,
                        source="volanta",
                    ),
                    parse_iso(in_utc),
                )

        # 30' late in-block (10:10Z): 10:10 + 55 = 11:05Z -> filed 10:25 -> +40' (still orange).
        assert report("2027-06-15T10:10:00Z") is not None
        out = {
            f["id"]: f
            for f in client.get("/api/flights?at=2027-06-15T10:15:00Z&track=false").json()["flights"]
        }
        a_now, b_now = out[a["id"]], out[b["id"]]
        assert a_now["timing"]["code"] == "delayed" and a_now["timing"]["delay_min"] == 30
        assert b_now["etd_utc"] == "2027-06-15T11:05:00Z"
        assert b_now["turn"]["shift_min"] == 40 and b_now["turn"]["slack_min"] == 0
        assert b_now["timing"]["code"] == "delayed" and b_now["timing"]["delay_min"] == 40

        # 45' late in-block (10:25Z): 10:25 + 55 = 11:20Z -> +55' -> both red LATE.
        assert report("2027-06-15T10:25:00Z") is not None
        out2 = {
            f["id"]: f
            for f in client.get("/api/flights?at=2027-06-15T10:30:00Z&track=false").json()["flights"]
        }
        a2, b2 = out2[a["id"]], out2[b["id"]]
        assert a2["timing"]["code"] == "late" and a2["timing"]["delay_min"] == 45
        assert b2["etd_utc"] == "2027-06-15T11:20:00Z"
        assert b2["turn"]["shift_min"] == 55
        assert b2["timing"]["code"] == "late" and b2["timing"]["label"] == "LATE"
        assert b2["timing"]["delay_min"] == 55


def test_turnaround_delay_absorbed_by_slack():
    with TestClient(app) as client:
        a = file_flight(
            client, aircraft="HB-JBA", flight_number="LX110",
            origin="LSZH", dest="LEPA", etd_local="10:00", block_min=100,
        )
        # Filed 13:05 Palma LT = 11:05Z: 85' after scheduled arrival, 40' of slack over the 45' minimum.
        b = file_flight(
            client, aircraft="HB-JBA", flight_number="LX111",
            origin="LEPA", dest="LSGG", etd_local="13:05", block_min=100,
        )
        assert b["etd_utc"] == "2027-06-15T11:05:00Z" and b["coordinated"] is False
        assert b["turn"] is None
        assert b["turn_pending_from"] == "LX110"

        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-JBA'")
            apply_state(
                conn, aircraft,
                TrackState(
                    reg="HB-JBA", callsign="SWR110", flight_number="LX110",
                    status="in_block", in_utc="2027-06-15T10:10:00Z", source="volanta",
                ),
                parse_iso("2027-06-15T10:15:00Z"),
            )
        out = {
            f["id"]: f
            for f in client.get("/api/flights?at=2027-06-15T10:15:00Z&track=false").json()["flights"]
        }
        a_now, b_now = out[a["id"]], out[b["id"]]
        # The 30' delay is absorbed by the slack: next leg stays at its filed time and ON TIME.
        assert a_now["timing"]["code"] == "delayed" and a_now["timing"]["delay_min"] == 30
        assert b_now["etd_utc"] == "2027-06-15T11:05:00Z" and b_now["coordinated"] is False
        assert b_now["turn"]["shift_min"] == 0 and b_now["turn"]["slack_min"] == 10
        assert b_now["timing"]["code"] == "on_time" and b_now["timing"]["delay_min"] == 0


def test_projected_actuals_timing_matches_next_turnaround():
    # LX1022 LSZH->EDDB: filed 04:30Z, 70' block. Scheduled take-off 04:50Z
    # (20' taxi-out), scheduled landing 05:30Z, scheduled in-block 05:40Z.
    def clear(client):
        for f in client.get(f"/api/flights?at={AT}&track=false").json()["flights"]:
            client.delete(f"/api/flights/{f['id']}")

    def setup(client):
        a = file_flight(client)
        b = file_flight(
            client, flight_number="LX1023", origin="EDDB", dest="LSZH",
            etd_local="08:05", block_min=70,  # filed 06:05Z
        )
        return a, b

    # Landing 30' late, no in-block yet: projected in-block = 06:00 + 10' taxi-in
    # = 06:10Z -> 30' delay (not 20'), next leg 06:10 + 55' turn + 5' margin = 07:10Z -> +65' late.
    with TestClient(app) as client:
        a, b = setup(client)
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(
                conn, aircraft,
                TrackState(
                    reg="HB-IJL", callsign="SWR1022", flight_number="LX1022",
                    status="landed", on_utc="2027-06-15T06:00:00Z", source="volanta",
                ),
                parse_iso("2027-06-15T06:01:00Z"),
            )
        out = {
            f["id"]: f
            for f in client.get("/api/flights?at=2027-06-15T06:01:00Z&track=false").json()["flights"]
        }
        a_now, b_now = out[a["id"]], out[b["id"]]
        assert a_now["timing"]["basis"] == "actual_on"
        assert a_now["timing"]["delay_min"] == 30 and a_now["timing"]["code"] == "delayed"
        assert b_now["etd_utc"] == "2027-06-15T07:10:00Z"
        assert b_now["turn"]["shift_min"] == 65
        assert b_now["turn"]["propagation_margin_min"] == 5
        assert b_now["timing"]["code"] == "late" and b_now["timing"]["delay_min"] == 65

    # Take-off 30' late (05:20Z vs scheduled 04:50Z), no landing/in-block yet:
    # projected in-block = 05:20 + 50' remaining = 06:10Z -> 30' delayed
    # (not 50' late), next leg 07:05Z (+60').
    with TestClient(app) as client:
        clear(client)
        a, b = setup(client)
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(
                conn, aircraft,
                TrackState(
                    reg="HB-IJL", callsign="SWR1022", flight_number="LX1022",
                    status="airborne", off_utc="2027-06-15T05:20:00Z", source="volanta",
                ),
                parse_iso("2027-06-15T05:25:00Z"),
            )
        out = {
            f["id"]: f
            for f in client.get("/api/flights?at=2027-06-15T05:25:00Z&track=false").json()["flights"]
        }
        a_now, b_now = out[a["id"]], out[b["id"]]
        assert a_now["timing"]["basis"] == "actual_off"
        assert a_now["timing"]["delay_min"] == 30 and a_now["timing"]["code"] == "delayed"
        assert b_now["etd_utc"] == "2027-06-15T07:10:00Z"
        assert b_now["turn"]["shift_min"] == 65
        assert b_now["turn"]["propagation_margin_min"] == 5
        assert b_now["timing"]["code"] == "late" and b_now["timing"]["delay_min"] == 65

    # Off-blocks 30' late (05:00Z) but still taxiing: the next flight is NOT delayed yet.
    # Only an airborne (or landed) previous flight with a reliable ETA re-times the chain.
    with TestClient(app) as client:
        clear(client)
        a, b = setup(client)
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(
                conn, aircraft,
                TrackState(
                    reg="HB-IJL", callsign="SWR1022", flight_number="LX1022",
                    status="taxi", out_utc="2027-06-15T05:00:00Z", source="volanta",
                ),
                parse_iso("2027-06-15T05:05:00Z"),
            )
        out = {
            f["id"]: f
            for f in client.get("/api/flights?at=2027-06-15T05:05:00Z&track=false").json()["flights"]
        }
        a_now, b_now = out[a["id"]], out[b["id"]]
        assert a_now["timing"]["basis"] == "actual_out"
        assert a_now["timing"]["delay_min"] == 30 and a_now["timing"]["code"] == "delayed"
        # B stays exactly as filed, with the turnaround pending until A is airborne.
        assert b_now["etd_utc"] == b_now["filed_etd_utc"] == "2027-06-15T06:05:00Z"
        assert b_now["coordinated"] is False and b_now["turn"] is None
        assert b_now["turn_pending_from"] == "LX1022"
        assert b_now["recalc_note"] is None
        assert b_now["timing"]["code"] == "on_time" and b_now["timing"]["delay_min"] == 0


def test_live_position_updates_inflight_timing_and_next_flight_chain():
    with TestClient(app) as client:
        for f in client.get(f"/api/flights?at={AT}&track=false").json()["flights"]:
            client.delete(f"/api/flights/{f['id']}")
        a = file_flight(client)  # LX1022 LSZH->EDDB, filed 04:30Z, ETA 05:40Z
        b = file_flight(
            client, flight_number="LX1023", origin="EDDB", dest="LSZH",
            etd_local="08:05", block_min=70,  # filed 06:05Z
        )
        # Airborne at 05:25Z, 100 nm from EDDB at 240 kt -> landing in 25 min (05:50Z)
        # + 10 min taxi-in = 06:00Z in-block -> 20 min late (DELAYED, not ON TIME).
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(
                conn, aircraft,
                TrackState(
                    reg="HB-IJL", callsign="SWR1022", flight_number="LX1022",
                    status="airborne", off_utc="2027-06-15T04:50:00Z",
                    lat=50.70, lon=13.50, alt_ft=30000, ground_speed_kt=240.0,
                    on_ground=False, source="elevatex",
                ),
                parse_iso("2027-06-15T05:25:00Z"),
            )
        out = {
            f["id"]: f
            for f in client.get("/api/flights?at=2027-06-15T05:25:00Z&track=false").json()["flights"]
        }
        a_now, b_now = out[a["id"]], out[b["id"]]
        assert a_now["timing"]["basis"] == "projected_live"
        assert a_now["timing"]["code"] == "delayed"
        assert 18 <= a_now["timing"]["delay_min"] <= 22
        # Next flight: live in-block 06:00Z + 55' outstation turnaround + 5' margin = 07:00Z.
        assert b_now["turn"]["basis"] == "projected_live"
        assert b_now["turn"]["propagation_margin_min"] == 5
        assert b_now["etd_utc"] == "2027-06-15T07:00:00Z"
        assert b_now["eta_utc"] == "2027-06-15T08:10:00Z"
        assert b_now["turn"]["shift_min"] == 55
        assert b_now["timing"]["delay_min"] == 55
        assert "LX1022" in b_now["recalc_note"]


def test_initial_climb_uses_stable_takeoff_projection():
    # Early in the climb the instantaneous ground speed is still low: using
    # distance / current GS would fabricate a +200 min delay that melts away as
    # the aircraft accelerates. The timing must stay on the take-off + planned
    # air-time projection until the aircraft is established.
    with TestClient(app) as client:
        for f in client.get(f"/api/flights?at={AT}&track=false").json()["flights"]:
            client.delete(f"/api/flights/{f['id']}")
        a = file_flight(client)  # LX1022 LSZH->EDDB, filed 04:30Z, ETA 05:40Z
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(
                conn, aircraft,
                TrackState(
                    reg="HB-IJL", callsign="SWR1022", flight_number="LX1022",
                    status="airborne", off_utc="2027-06-15T04:50:00Z",
                    lat=47.50, lon=8.60, alt_ft=6000.0, vertical_speed_fpm=1800,
                    ground_speed_kt=170.0, on_ground=False, source="elevatex",
                ),
                parse_iso("2027-06-15T04:57:00Z"),
            )
        out = {
            f["id"]: f
            for f in client.get("/api/flights?at=2027-06-15T04:57:00Z&track=false").json()["flights"]
        }
        a_now = out[a["id"]]
        assert a_now["timing"]["delay_min"] == 0
        assert a_now["timing"]["code"] == "on_time"
        with session() as conn:
            rec = row(conn, "SELECT * FROM flight WHERE id = ?", (a["id"],))
            _inb, basis = chain_service.in_block(conn, rec, parse_iso("2027-06-15T04:57:00Z"))
        assert basis == "projected_off"

    # Still climbing at 14 minutes / 12,000 ft: keep the stable projection.
    with TestClient(app) as client:
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(
                conn, aircraft,
                TrackState(
                    reg="HB-IJL", callsign="SWR1022", flight_number="LX1022",
                    status="airborne", off_utc="2027-06-15T04:50:00Z",
                    lat=48.30, lon=10.20, alt_ft=12000.0, vertical_speed_fpm=1500,
                    ground_speed_kt=290.0, on_ground=False, source="elevatex",
                ),
                parse_iso("2027-06-15T05:04:00Z"),
            )
        with session() as conn:
            rec = row(conn, "SELECT * FROM flight WHERE id = ?", (a["id"],))
            _inb, basis = chain_service.in_block(conn, rec, parse_iso("2027-06-15T05:04:00Z"))
        assert basis == "projected_off"

    # Established in cruise at 35 minutes: live position + GS projection resumes.
    with TestClient(app) as client:
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(
                conn, aircraft,
                TrackState(
                    reg="HB-IJL", callsign="SWR1022", flight_number="LX1022",
                    status="airborne", off_utc="2027-06-15T04:50:00Z",
                    lat=50.70, lon=13.50, alt_ft=35000.0, vertical_speed_fpm=0,
                    ground_speed_kt=430.0, on_ground=False, source="elevatex",
                ),
                parse_iso("2027-06-15T05:25:00Z"),
            )
        with session() as conn:
            rec = row(conn, "SELECT * FROM flight WHERE id = ?", (a["id"],))
            _inb, basis = chain_service.in_block(conn, rec, parse_iso("2027-06-15T05:25:00Z"))
        assert basis == "projected_live"


def test_pilot_name_in_meta_and_settings():
    with TestClient(app) as client:
        assert client.get("/api/meta").json()["pilot_name"] == "Test Pilot"
        saved = client.patch("/api/settings", json={"pilot_name": "Etienne"}).json()
        assert saved["values"]["pilot_name"] == "Etienne"
        assert saved["effective"]["pilot_name"] == "Etienne"
        assert client.get("/api/meta").json()["pilot_name"] == "Etienne"
        # Clearing the override falls back to the env/default name.
        client.patch("/api/settings", json={"pilot_name": ""})
        assert client.get("/api/meta").json()["pilot_name"] == "Test Pilot"


def test_local_pilot_profile_identity_fields_and_validation():
    with TestClient(app) as client:
        meta = client.get("/api/meta").json()
        prof = meta["profile"]
        assert prof["signed_in"] is False
        assert prof["display_name"] == "Test Pilot" and prof["full_name"] == "Test Pilot"
        assert prof["date_of_birth"] == "" and prof["simbrief_user"] == "" and prof["photo"] == ""
        assert set(prof["home_bases"]) == {"LSZH", "LSGG"}

        photo = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AVN//2Q=="
        r = client.patch("/api/auth/profile", json={
            "full_name": "  Etienne   Muster ", "date_of_birth": "1990-05-12",
            "simbrief_user": "497098", "photo": photo,
        })
        assert r.status_code == 200, r.text
        p = r.json()["profile"]
        assert p["full_name"] == "Etienne Muster" and p["display_name"] == "Etienne Muster"
        assert p["date_of_birth"] == "1990-05-12" and p["simbrief_user"] == "497098"
        assert p["photo"] == photo
        meta = client.get("/api/meta").json()
        assert meta["pilot_name"] == "Etienne Muster"
        assert meta["profile"]["full_name"] == "Etienne Muster"
        assert meta["profile"]["date_of_birth"] == "1990-05-12"
        assert client.get("/api/settings").json()["values"]["simbrief_user"] == "497098"

        # Invalid identity fields are rejected and leave the saved profile untouched.
        assert client.patch("/api/auth/profile", json={"full_name": "  "}).status_code == 400
        assert client.patch("/api/auth/profile", json={"date_of_birth": ""}).status_code == 400
        assert client.patch("/api/auth/profile", json={"date_of_birth": "12/05/1990"}).status_code == 400
        assert client.patch("/api/auth/profile", json={"date_of_birth": "2999-01-01"}).status_code == 400
        assert client.patch("/api/auth/profile", json={"simbrief_user": "abc"}).status_code == 400
        assert client.patch("/api/auth/profile", json={"photo": "javascript:alert(1)"}).status_code == 400
        still = client.get("/api/meta").json()["profile"]
        assert still["full_name"] == "Etienne Muster" and still["date_of_birth"] == "1990-05-12"

        # Photo can be removed; a partial edit (date only) keeps the other fields.
        cleared = client.patch("/api/auth/profile", json={"photo": ""}).json()["profile"]
        assert cleared["photo"] == ""
        moved = client.patch("/api/auth/profile", json={"date_of_birth": "1991-01-02"}).json()["profile"]
        assert moved["date_of_birth"] == "1991-01-02" and moved["full_name"] == "Etienne Muster"
        assert moved["simbrief_user"] == "497098"


def test_live_flight_blocks_filing_before_its_etd():
    with TestClient(app) as client:
        a = file_flight(client)  # LX1022, HB-IJL, filed 04:30Z, block 70'
        try:
            # Simulate ElevateX reporting LX1022 airborne at 05:00Z.
            with session() as conn:
                aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
                apply_state(
                    conn,
                    aircraft,
                    TrackState(
                        reg="HB-IJL",
                        callsign="SWR1022",
                        flight_number="LX1022",
                        status="airborne",
                        out_utc="2027-06-15T04:40:00Z",
                        off_utc="2027-06-15T04:50:00Z",
                        source="elevatex",
                    ),
                    parse_iso("2027-06-15T05:00:00Z"),
                )
            live = client.get(
                f"/api/flights?reg=HB-IJL&at=2027-06-15T05:00:00Z&track=false"
            ).json()
            assert live["tracker"]["name"] == "elevatex"
            by_id = {f["id"]: f for f in live["flights"]}
            assert by_id[a["id"]]["status"] == "live"
            floor = live["filing_floor"]
            assert floor["flight_id"] == a["id"]
            assert floor["flight_number"] == "LX1022"
            assert floor["registration"] == "HB-IJL"
            assert floor["etd_utc"] == "2027-06-15T04:30:00Z"
            # Last scheduled flight on HB-IJL lands 05:40Z + 55' EDDB turnaround = 06:35Z.
            assert floor["last_flight_number"] == "LX1022"
            assert floor["turnaround_min"] == 55
            assert floor["unlock_utc"] == "2027-06-15T06:35:00Z"
            assert any(f["registration"] == "HB-IJL" for f in live["filing_floors"])

            # A new flight on the active registration before the unlock time is rejected.
            early_payload = {
                "aircraft": "HB-IJL",
                "flight_number": "LX1023",
                "origin": "EDDB",
                "dest": "LSZH",
                "date": DAY,
                "etd_local": "08:05",  # 06:05Z, before LX1022 + 55' turnaround
                "block_min": 70,
            }
            early = client.post(
                "/api/flights?at=2027-06-15T05:00:00Z", json=early_payload
            )
            assert early.status_code == 400
            detail = early.json()["detail"]
            assert "HB-IJL" in detail
            assert "any active registration" in detail.lower()
            assert "LX1022" in detail and "turnaround" in detail.lower()
            assert "0635Z" in detail

            # An unrelated inactive registration may still file an earlier flight.
            other = client.post(
                "/api/flights?at=2027-06-15T05:00:00Z",
                json={
                    "aircraft": "HB-IJN",
                    "flight_number": "LX1100",
                    "origin": "LSZH",
                    "dest": "LSGG",
                    "date": DAY,
                    "etd_local": "06:00",  # 04:00Z
                    "block_min": 40,
                },
            )
            assert other.status_code == 200, other.text

            # Filing on HB-IJL at/after its last flight + turnaround is allowed.
            later_payload = {**early_payload, "etd_local": "08:45"}  # 06:45Z
            later = client.post(
                "/api/flights?at=2027-06-15T05:00:00Z", json=later_payload
            )
            assert later.status_code == 200, later.text
            assert later.json()["flight"]["filed_etd_utc"] == "2027-06-15T06:45:00Z"

            # Even an amendment of the live flight that would move it before
            # its own ETD is rejected once the change moves the filed time.
            # (Existing legs before a newly live flight may still get non-time edits.)
        finally:
            for f in client.get("/api/flights?at=2027-06-15T05:00:00Z&track=false").json()["flights"]:
                client.delete(f"/api/flights/{f['id']}?at=2027-06-15T05:00:00Z")


def test_flight_gates_are_manual_only():
    with TestClient(app) as client:
        # Two legs on the same aircraft: ZRH -> BER, then BER -> ZRH.
        first = file_flight(client)  # LX1022, HB-IJL, push 04:30Z (06:30 local)
        second = file_flight(
            client, flight_number="LX1023", origin="EDDB", dest="LSZH",
            etd_local="09:05", block_min=70,
        )
        assert first["gates"]["departure"] is None and first["gates"]["arrival"] is None
        assert second["gates"]["departure"] is None

        # There is no gate lookup endpoint anymore: gates are only typed by hand.
        gone = client.post(f"/api/flights/{first['id']}/gates/lookup?at={AT}", json={})
        assert gone.status_code in (404, 405)

        # Gates are typed by hand (normalised to upper case) and logged as a 'gate' event.
        saved = client.patch(
            f"/api/flights/{first['id']}?at={AT}",
            json={"dep_gate": " a48 ", "arr_gate": "b12"},
        )
        assert saved.status_code == 200, saved.text
        g1 = saved.json()["flight"]["gates"]
        assert g1["departure"] == "A48" and g1["arrival"] == "B12"
        assert g1["source"] == "manual" and g1["source_label"] == "Manual"
        assert g1["departure_source"] == "manual" and g1["arrival_source"] == "manual"
        assert g1["carried_from"] is None and g1["ref"] is None
        assert saved.json()["flight"]["events"][0]["kind"] == "gate"
        assert "A48" in saved.json()["flight"]["events"][0]["detail"]

        # Gates are per flight: the return leg must NOT inherit the previous leg's arrival
        # gate (or any other gate) automatically - it stays empty until the pilot fills it.
        listed = {f["id"]: f for f in client.get(f"/api/flights?at={AT}&track=false").json()["flights"]}
        carried = listed[second["id"]]["gates"]
        assert carried["departure"] is None and carried["arrival"] is None
        assert carried["departure_source"] is None and carried["source"] is None
        assert carried["carried_from"] is None

        # Typing gates on the second leg works the same way.
        saved2 = client.patch(
            f"/api/flights/{second['id']}?at={AT}", json={"dep_gate": " c 22 ", "arr_gate": "a 34"}
        )
        assert saved2.status_code == 200, saved2.text
        g2 = saved2.json()["flight"]["gates"]
        assert g2["departure"] == "C 22" and g2["arrival"] == "A 34" and g2["source"] == "manual"
        assert saved2.json()["release_voided"] is False

        # Gates are not release material: signing first, then changing a gate keeps the signature.
        mark_live_on_stand(first["id"])
        signed = client.post(
            f"/api/flights/{first['id']}/release?at={AT}",
            json={"signature": "Test Pilot", "signature_image": SIG_PNG},
        )
        assert signed.status_code == 200, signed.text
        moved = client.patch(f"/api/flights/{first['id']}?at={AT}", json={"dep_gate": "A52"})
        assert moved.status_code == 200
        assert moved.json()["release_voided"] is False
        assert moved.json()["flight"]["released"] is True
        assert moved.json()["flight"]["gates"]["departure"] == "A52"
        assert moved.json()["flight"]["gates"]["arrival"] == "B12"  # untouched by a dep-only patch

        # The Gates form sends both fields together (and lower-case typing); that must
        # never void the signature either.
        both = client.patch(
            f"/api/flights/{first['id']}?at={AT}", json={"dep_gate": "a52", "arr_gate": "b12"}
        )
        assert both.status_code == 200, both.text
        assert both.json()["release_voided"] is False
        assert both.json()["flight"]["released"] is True
        assert both.json()["flight"]["gates"]["departure"] == "A52"
        assert both.json()["flight"]["gates"]["arrival"] == "B12"

        # Invalid gates are rejected.
        bad = client.patch(f"/api/flights/{first['id']}?at={AT}", json={"dep_gate": "$$$"})
        assert bad.status_code == 400

        # Clearing a gate just clears it.
        cleared = client.patch(f"/api/flights/{first['id']}?at={AT}", json={"arr_gate": ""}).json()["flight"]
        assert cleared["gates"]["arrival"] is None and cleared["gates"]["departure"] == "A52"
        assert cleared["gates"]["source"] == "manual"

        # Re-filing to a different route (from where the aircraft is: EDDB) clears the gates.
        rerouted = client.patch(
            f"/api/flights/{second['id']}?at={AT}",
            json={"origin": "EDDB", "dest": "LSGG", "date": DAY, "etd_local": "12:00"},
        )
        assert rerouted.status_code == 200, rerouted.text
        rg = rerouted.json()["flight"]["gates"]
        assert rg["departure"] is None and rg["arrival"] is None and rg["departure_filed"] is None


def test_manual_filing_sends_filed_time_callsign_equipment_kg_to_simbrief():
    with TestClient(app) as client:
        flight = file_flight(
            client,
            aircraft="HB-JBA",
            flight_number="LX2819",
            callsign="SWR9AB",
            origin="LSZH",
            dest="LSGG",
            alternate="EDDB",
            date=DAY,
            etd_local="14:05",
        )
        # 14:05 CEST in Zurich = 12:05Z, exactly as filed on the 24-hour clock.
        assert flight["filed_etd_utc"] == "2027-06-15T12:05:00Z"
        assert flight["etd_utc"] == "2027-06-15T12:05:00Z"
        assert flight["etd_local"] == "14:05"
        assert flight["callsign"] == "SWR9AB"
        assert flight["alternate"] == "EDDB"
        sb = flight["simbrief_params"]
        assert sb["callsign"] == "SWR9AB"
        assert sb["pounds"] == "0"
        assert sb["fin"] == "JBA"
        assert sb["hexcode"] == "4B17DE"
        assert sb["equipment"] == "SDFGHRWY"
        assert sb["transponder"] == "LB1"
        assert sb["pbn"] == "A1B1C1D1L1O1S1"
        query = parse_qs(urlparse(flight["simbrief_url"]).query)
        assert query["fltnum"] == ["2819"]
        assert query["orig"] == ["LSZH"] and query["dest"] == ["LSGG"]
        assert query["altn"] == ["EDDB"]
        assert query["date"] == ["15JUN27"]
        assert query["deph"] == ["12"] and query["depm"] == ["5"]
        block_min = int(flight["block_min"])
        assert query["steh"] == [str(block_min // 60)]
        assert query["stem"] == [str(block_min % 60)]
        assert query["units"] == ["KGS"]
        assert query["callsign"] == ["SWR9AB"]
        assert query["reg"] == ["HB-JBA"]
        assert query["fin"] == ["JBA"]
        assert query["hexcode"] == ["4B17DE"]
        assert query["equipment"] == ["SDFGHRWY"]
        assert query["transponder"] == ["LB1"]
        assert query["pbn"] == ["A1B1C1D1L1O1S1"]
        assert query["pounds"] == ["0"]


def test_cancelled_flight_reports_cancelled_status_and_timing():
    with TestClient(app) as client:
        flight = file_flight(client)
        res = client.patch(f"/api/flights/{flight['id']}?at={AT}", json={"cancelled": True})
        assert res.status_code == 200, res.text
        cancelled = res.json()["flight"]
        assert cancelled["status"] == "cancelled"
        assert cancelled["timing"]["code"] == "cancelled"
        assert cancelled["timing"]["label"] == "CANCELLED"
        listing = client.get(f"/api/flights?at={AT}&track=false").json()["flights"]
        assert listing[0]["status"] == "cancelled"
        assert listing[0]["timing"]["label"] == "CANCELLED"


def test_return_flight_automatically_uses_scheduled_turnaround_gap():
    with TestClient(app) as client:
        outbound = file_flight(
            client, aircraft="HB-JBA", flight_number="LX2100",
            origin="LSZH", dest="EDDB", etd_local="06:30", block_min=70,
        )
        assert outbound["eta_utc"] == "2027-06-15T05:40:00Z"
        # Return leg on the same aircraft, filed 08:45 Berlin = 06:45Z -> 65 min after arrival.
        # A220 at EDDB rule minimum is 35' + 10' outstation = 45'; the scheduled 65' gap wins.
        back = file_flight(
            client, aircraft="HB-JBA", flight_number="LX2101",
            origin="EDDB", dest="LSZH", etd_local="08:45", block_min=70,
        )
        assert back["filed_etd_utc"] == "2027-06-15T06:45:00Z"
        assert back["etd_utc"] == "2027-06-15T06:45:00Z"
        assert back["coordinated"] is False
        assert back["turn"] is None and back["turn_pending_from"] == "LX2100"
        updated = client.get(f"/api/flights/{outbound['id']}?at={AT}").json()
        turn = updated["arrival_briefing"]["turnaround"]
        assert turn["min_turn"] == 65
        assert turn["auto_return_turn"] is True
        assert turn["auto_return_turn_min"] == 65
        assert turn["auto_return_next_flight"] == "LX2101"
        # Once the outbound has actual in-block timing, the return leg gets its turnaround.
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-JBA'")
            apply_state(
                conn, aircraft,
                TrackState(
                    reg="HB-JBA", callsign="SWR2100", flight_number="LX2100",
                    status="in_block", in_utc="2027-06-15T05:40:00Z", source="elevatex",
                ),
                parse_iso("2027-06-15T05:45:00Z"),
            )
        back_live = client.get(
            f"/api/flights/{back['id']}?at=2027-06-15T05:45:00Z"
        ).json()
        assert back_live["turn"]["min_turn"] == 65
        assert back_live["turn"]["auto_return_turn"] is True
        assert back_live["turn"]["auto_return_turn_min"] == 65
        assert back_live["turn"]["slack_min"] == 0


def test_return_to_zurich_from_outstation_is_detected_even_without_exact_reverse():
    with TestClient(app) as client:
        # Outbound starts in Geneva and lands in Berlin; the next leg on the same
        # registration goes Berlin -> Zurich (not back to Geneva): still a return leg.
        outbound = file_flight(
            client, aircraft="HB-JBA", flight_number="LX2200",
            origin="LSGG", dest="EDDB", etd_local="06:30", block_min=90,
        )
        assert outbound["eta_utc"] == "2027-06-15T06:00:00Z"
        back = file_flight(
            client, aircraft="HB-JBA", flight_number="LX2201",
            origin="EDDB", dest="LSZH", etd_local="09:00", block_min=90,
        )
        assert back["filed_etd_utc"] == "2027-06-15T07:00:00Z"
        assert back["turn"] is None and back["turn_pending_from"] == "LX2200"
        updated = client.get(f"/api/flights/{outbound['id']}?at={AT}").json()
        turn = updated["arrival_briefing"]["turnaround"]
        assert turn["auto_return_turn"] is True
        assert turn["auto_return_turn_min"] == 60
        assert turn["auto_return_next_flight"] == "LX2201"
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-JBA'")
            apply_state(
                conn, aircraft,
                TrackState(
                    reg="HB-JBA", callsign="SWR2200", flight_number="LX2200",
                    status="in_block", in_utc="2027-06-15T06:00:00Z", source="elevatex",
                ),
                parse_iso("2027-06-15T06:05:00Z"),
            )
        back_live = client.get(
            f"/api/flights/{back['id']}?at=2027-06-15T06:05:00Z"
        ).json()
        assert back_live["turn"]["auto_return_turn"] is True
        assert back_live["turn"]["auto_return_turn_min"] == 60


def test_confirmed_fast_turnaround_override_is_authorized_and_stays_at_filed_time():
    with TestClient(app) as client:
        a = file_flight(client)  # LX1022 04:30Z-05:40Z
        res = client.post(
            f"/api/flights?at={AT}",
            json={
                "aircraft": "HB-IJL", "flight_number": "LX1023",
                "origin": "EDDB", "dest": "LSZH", "date": DAY,
                "etd_local": "08:05", "block_min": 70,  # 06:05Z, only 25' after A
                "early_turnaround": True,
            },
        ).json()
        b = res["flight"]
        assert b["early_turnaround"] is True
        assert b["filed_etd_utc"] == "2027-06-15T06:05:00Z"
        assert b["etd_utc"] == "2027-06-15T06:05:00Z"
        assert b["coordinated"] is False
        assert b["turn"] is None
        assert b["turn_pending_from"] == "LX1022"
        assert b["timing"]["code"] == "on_time"

        # Even once A is actually flying/blocked in, the confirmed fast departure is
        # authorized and is not pushed back by Dispatch.
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_state(
                conn, aircraft,
                TrackState(
                    reg="HB-IJL", callsign="SWR1022", flight_number="LX1022",
                    status="in_block", in_utc="2027-06-15T05:45:00Z", source="elevatex",
                ),
                parse_iso("2027-06-15T05:50:00Z"),
            )
        out = {
            f["id"]: f
            for f in client.get(
                "/api/flights?reg=HB-IJL&at=2027-06-15T06:00:00Z&track=false"
            ).json()["flights"]
        }
        b_now = out[b["id"]]
        assert b_now["etd_utc"] == "2027-06-15T06:05:00Z"
        assert b_now["coordinated"] is False
        assert b_now["timing"]["code"] == "on_time"
        assert b_now["turn"]["early_turnaround"] is True
        assert b_now["turn"]["early_turnaround_min"] == 20
        assert a["id"] in out


def test_turnaround_or_full_stop_choice_persists_without_voiding_release():
    with TestClient(app) as client:
        flight = file_flight(client)
        mark_live_on_stand(flight["id"])
        # Sign a release so we can verify this planning choice is ops-only.
        signed = client.post(
            f"/api/flights/{flight['id']}/release?at={AT}",
            json={"signature": "Test Pilot", "signature_image": SIG_PNG},
        )
        assert signed.status_code == 200, signed.text
        full_stop = client.patch(
            f"/api/flights/{flight['id']}?at={AT}", json={"full_stop": True}
        )
        assert full_stop.status_code == 200, full_stop.text
        body = full_stop.json()["flight"]
        assert body["full_stop"] is True
        assert body["turnaround_planned"] is False
        assert body["released"] is True
        assert full_stop.json()["release_voided"] is False
        turnaround = client.patch(
            f"/api/flights/{flight['id']}?at={AT}", json={"turnaround": True}
        )
        assert turnaround.status_code == 200, turnaround.text
        body = turnaround.json()["flight"]
        assert body["full_stop"] is False
        assert body["turnaround_planned"] is True
        assert body["released"] is True


def test_follow_flight_endpoint_and_meta():
    with TestClient(app) as client:
        f = file_flight(client, flight_number="LX555")
        saved = client.post("/api/follow", json={"flight_id": f["id"]})
        assert saved.status_code == 200
        assert saved.json()["flight_id"] == f["id"]
        assert client.get("/api/follow").json()["flight_id"] == f["id"]
        assert client.get("/api/meta").json()["follow_flight_id"] == f["id"]

        cleared = client.post("/api/follow", json={"flight_id": None})
        assert cleared.status_code == 200
        assert cleared.json()["flight_id"] is None
        assert client.get("/api/meta").json()["follow_flight_id"] is None
        assert client.post("/api/follow", json={"flight_id": 999999}).status_code == 404


def test_simulated_flight_desktop_phone_snapshot_compare():
    """End-to-end simulated landing: desktop payload and phone snapshot must agree."""
    import json as _json

    from app.services import mobile as mobile_service

    with TestClient(app) as client:
        f = file_flight(client, flight_number="LX2100", block_min=70)
        with session() as conn:
            ac = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            landing_event = {
                "eventType": "Landing",
                "args": _json.dumps({
                    "gforce": 1.0, "groundSpeed": 61.28, "verticalSpeed": -64,
                    "latitude": 52.36, "longitude": 13.5,
                }),
            }
            apply_state(conn, ac, TrackState(
                reg="HB-IJL", callsign="SWR2100", flight_number="LX2100", status="in_block",
                out_utc="2027-06-15T04:28:00Z", off_utc="2027-06-15T04:38:00Z",
                on_utc="2027-06-15T05:28:00Z", in_utc="2027-06-15T05:32:00Z",
                lat=52.36, lon=13.5, alt_ft=110, ground_speed_kt=118,
                raw={"events": _json.dumps([landing_event])}, source="elevatex",
            ), now=parse_iso("2027-06-15T05:35:00Z"))
            conn.commit()
        client.patch(f"/api/flights/{f['id']}?at=2027-06-15T05:35:00Z",
                     json={"dep_gate": "A48", "arr_gate": "B12"})
        listed = client.get("/api/flights?at=2027-06-15T05:36:00Z&track=false").json()["flights"]
        desktop = next(x for x in listed if x["id"] == f["id"])
        with session() as conn:
            snap = mobile_service.build_snapshot(
                conn, listed, None, parse_iso("2027-06-15T05:36:00Z"), []
            )
        phone = next(x for x in snap["flights"] if x["id"] == f["id"])
        assert desktop["status"] == phone["status"] == "completed"
        assert desktop["landing_fpm"] == phone["landing_fpm"] == -210
        assert desktop["landing_g"] == phone["landing_g"] == 1.0
        assert desktop["block_min"] == phone["block_min"] == 70
        assert desktop["eta_utc"] == phone["eta_utc"]
        assert desktop["gates"]["departure"] == phone["gates"]["departure"] == "A48"
        assert desktop["gates"]["arrival"] == phone["gates"]["arrival"] == "B12"
        assert phone["track"]["in_utc"] == desktop["track"]["in_utc"] == "2027-06-15T05:32:00Z"


def test_profile_id_signature_saved_cleared_and_validated():
    sig = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAFgwJ/lQn4WQAAAABJRU5ErkJggg=="
    with TestClient(app) as client:
        r = client.patch("/api/auth/profile", json={"signature": sig})
        assert r.status_code == 200, r.text
        assert r.json()["profile"]["signature"] == sig
        assert client.get("/api/meta").json()["profile"]["signature"] == sig
        assert client.patch("/api/auth/profile", json={"signature": "javascript:alert(1)"}).status_code == 400
        cleared = client.patch("/api/auth/profile", json={"signature": ""})
        assert cleared.status_code == 200
        assert cleared.json()["profile"]["signature"] == ""

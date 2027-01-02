from app.tracking.base import get_tracker, reset_trackers
from app.tracking.elevatex import normalize_payload
from app.tracking.volanta import normalize_history_item, normalize_live_item


def feed_record(**overrides):
    record = {
        "id": "elvtx-flight-1",
        "userId": 42,
        "user": {"userId": 42, "username": "pilot_one"},
        "aircraftRegistration": "D-AIXY",
        "aircraft": {"registration": "D-AIXY", "typeCode": "A359", "airline": "DLH"},
        "callsign": "DLH454",
        "flightNumber": "LH454",
        "simulator": "MSFS2024",
        "completed": False,
        "cancelled": False,
        "divertedAt": None,
        "diversion": None,
        "eobt": "2026-12-19T03:50:00Z",
        "ctot": "2026-12-19T04:01:00Z",
        "aobt": None,
        "atot": None,
        "aldt": None,
        "aibt": None,
        "offBlocks": None,
        "onBlocks": None,
        "position": None,
        "updatedAt": "2026-12-19T03:55:00Z",
    }
    record.update(overrides)
    return record


def test_normalize_payload_maps_real_feed_shape():
    payload = [
        feed_record(
            aobt="2026-12-19T05:41:40Z",
            atot="2026-12-19T05:59:56Z",
            position={
                "latitude": 50.03,
                "longitude": 8.56,
                "altitude": 1000.0,
                "altitudeCalibrated": 980.0,
                "groundSpeed": 0.0,
                "heading": 250.0,
                "createdAt": 1797650000.0,
            },
        ),
        # Same registration, different pilot -> ignored once user id is set.
        feed_record(callsign="DLH999", user={"userId": 99, "username": "other"}, userId=99),
        # Different registration -> ignored by aircraft filter.
        feed_record(aircraftRegistration="D-ABCD", aircraft={"registration": "D-ABCD"}),
    ]

    states = normalize_payload(payload, {"reg": "D-AIXY"}, user_id="pilot_one")
    assert len(states) == 1
    state = states[0]
    assert state.reg == "D-AIXY"
    assert state.callsign == "DLH454"
    assert state.flight_number == "LH454"
    assert state.status == "airborne"
    assert state.out_utc == "2026-12-19T05:41:40Z"
    assert state.off_utc == "2026-12-19T05:59:56Z"
    assert state.on_utc is None
    assert state.in_utc is None
    assert state.lat == 50.03
    assert state.lon == 8.56
    # Feed altitude is metres -> converted to feet for display.
    assert state.alt_ft == round(1000.0 * 3.28084)
    assert state.on_ground is False
    # aobt - eobt = 1h51m40s -> 112 min
    assert state.delay_min == 112
    assert state.observed_at == "2026-12-19T03:55:00Z"
    assert state.source == "elevatex"
    assert state.raw["id"] == "elvtx-flight-1"


def test_normalize_payload_ignores_stale_arrival_before_scheduled_departure():
    # ElevateX can leave yesterday's aldt/aibt on a new boarding flight. With no
    # departure evidence and an "arrival" before EOBT, it must stay scheduled.
    stale = normalize_payload(
        [feed_record(
            eobt="2026-12-19T04:30:00Z", ctot="2026-12-19T04:50:00Z",
            aobt=None, atot=None, offBlocks=None, onBlocks=None,
            aldt="2026-12-18T23:46:00Z", aibt="2026-12-18T23:47:23Z",
            position={"latitude": 40.6416, "longitude": -73.7915, "altitude": 9.0,
                      "groundSpeed": 0.0, "heading": 307.0, "verticalSpeed": 0.0, "onGround": True},
            updatedAt="2026-12-19T03:55:00Z",
        )],
        {"reg": "D-AIXY"},
    )[0]
    assert stale.status == "scheduled"
    assert stale.out_utc is None and stale.off_utc is None
    assert stale.on_utc is None and stale.in_utc is None
    assert stale.on_ground is True
    # Once off-blocks exist (taxiing), yesterday's arrival timestamps at/before AOBT
    # are still ignored; the aircraft is taxiing, not landed/in-block.
    stale_taxi = normalize_payload(
        [feed_record(
            eobt="2026-12-19T04:30:00Z", ctot="2026-12-19T04:50:00Z",
            aobt="2026-12-19T04:15:17Z", atot=None, offBlocks=None, onBlocks=None,
            aldt="2026-12-18T23:46:00Z", aibt="2026-12-18T23:47:23Z",
            position={"latitude": 40.6416, "longitude": -73.7915, "altitude": 9.0,
                      "groundSpeed": 4.0, "heading": 307.0, "verticalSpeed": 0.0},
            updatedAt="2026-12-19T04:17:00Z",
        )],
        {"reg": "D-AIXY"},
    )[0]
    assert stale_taxi.status == "taxi"
    assert stale_taxi.out_utc == "2026-12-19T04:15:17Z"
    assert stale_taxi.on_utc is None and stale_taxi.in_utc is None
    # A genuine in-block report (has departure evidence and arrival after EOBT) still works.
    real = normalize_payload(
        [feed_record(
            eobt="2026-12-19T03:50:00Z", aobt="2026-12-19T05:41:40Z", atot="2026-12-19T05:59:56Z",
            aldt="2026-12-19T15:09:00Z", aibt="2026-12-19T15:15:00Z",
        )],
        {"reg": "D-AIXY"},
    )[0]
    assert real.status == "in_block" and real.in_utc == "2026-12-19T15:15:00Z"


def test_normalize_payload_user_id_matching_is_case_insensitive():
    payload = [feed_record(user={"userId": 42, "username": "Pilot_One"})]
    assert len(normalize_payload(payload, {"reg": "D-AIXY"}, user_id="pilot_one")) == 1
    assert len(normalize_payload(payload, {"reg": "D-AIXY"}, user_id="42")) == 1
    assert normalize_payload(payload, {"reg": "D-AIXY"}, user_id="someone_else") == []


def test_normalize_payload_status_phases():
    def status_of(**overrides):
        return normalize_payload([feed_record(**overrides)], {"reg": "D-AIXY"})[0]

    scheduled = status_of()
    assert scheduled.status == "scheduled"
    assert scheduled.on_ground is True

    taxi = status_of(aobt="2026-12-19T05:41:40Z")
    assert taxi.status == "taxi"
    assert taxi.on_ground is True

    landed = status_of(
        aobt="2026-12-19T05:41:40Z",
        atot="2026-12-19T05:59:56Z",
        aldt="2026-12-19T15:09:00Z",
    )
    assert landed.status == "landed"
    assert landed.on_ground is True

    in_block = status_of(
        aobt="2026-12-19T05:41:40Z",
        atot="2026-12-19T05:59:56Z",
        aldt="2026-12-19T15:09:00Z",
        aibt="2026-12-19T15:15:00Z",
    )
    assert in_block.status == "in_block"
    assert in_block.in_utc == "2026-12-19T15:15:00Z"

    cancelled = status_of(cancelled=True)
    assert cancelled.status == "cancelled"

    diverted = status_of(divertedAt="2026-12-19T10:00:00Z", diversion="EDDF")
    assert diverted.status == "diverted"


def test_normalize_payload_accepts_single_detail_object():
    state = normalize_payload(feed_record(aobt="2026-12-19T05:41:40Z"))[0]
    assert state.status == "taxi"


def test_normalize_payload_handles_epoch_timestamps_and_missing_position():
    state = normalize_payload(
        [feed_record(aobt=1797650000)], {"reg": "D-AIXY"}
    )[0]
    assert state.out_utc.endswith("Z")
    assert state.lat is None and state.lon is None and state.alt_ft is None


def volanta_history_item(**overrides):
    flight = {
        "id": "01a29316-0000-7000-8000-000000000001",
        "callsign": "SWR1022",
        "flightNumber": "LX1022",
        "originIcao": "LSZH",
        "destinationIcao": "EDDB",
        "aircraftRegistration": "HB-JBA",
        "aircraftIcao": "BCS1",
        "aircraftTitle": "Airbus A220-100",
        "state": "Completed",
        "offBlocksTime": "2027-06-15T04:28:12.123456",
        "onBlocksTime": "2027-06-15T05:44:40.654321",
        "actualRealTimeOffBlocksTime": "2027-06-15T04:28:11.000000",
        "actualRealTimeDepartureTime": "2027-06-15T04:41:20.000000",
        "actualRealTimeArrivalTime": "2027-06-15T05:37:05.000000",
        "actualRealTimeOnBlocksTime": "2027-06-15T05:44:39.000000",
        "updatedAt": "2027-06-15T05:46:00.000000",
        "deletedAt": None,
        "hasDiverted": False,
        "positions": [],
    }
    flight.update(overrides)
    return {"flight": flight, "summarisedPositions": []}


def volanta_live_item(**overrides):
    item = {
        "id": "01a2932f-1676-7733-a6ac-9ae8ebd5351b",
        "callsign": "SWR1022",
        "flightNumber": "LX1022",
        "originIcao": "LSZH",
        "destinationIcao": "EDDB",
        "network": "Volanta",
        "networkUserId": "volanta-user-id",
        "networkUserName": "Pilot_One",
        "aircraftIcao": "BCS1",
        "aircraftRegistration": "HB-JBA",
        "position": {
            "latitude": 47.6,
            "longitude": 10.2,
            "altitude": 15000,
            "headingTrue": 254.35,
            "groundSpeed": 280,
            "verticalSpeed": 1250.4,
            "transponder": 4177,
            "onGround": False,
            "time": "2027-06-15T04:50:10.123456Z",
            "simZuluTime": "2027-06-15T04:50:05Z",
        },
    }
    item.update(overrides)
    return item


def test_volanta_history_item_maps_actual_times_and_status():
    state = normalize_history_item(volanta_history_item())
    assert state is not None
    assert state.source == "volanta"
    assert state.reg == "HB-JBA"
    assert state.callsign == "SWR1022" and state.flight_number == "LX1022"
    # Naive Volanta timestamps are UTC and normalized to whole-second Zulu.
    # Canonical block times (offBlocksTime/onBlocksTime) are preferred and
    # match Volanta's realBlockTime.
    assert state.out_utc == "2027-06-15T04:28:12Z"
    assert state.in_utc == "2027-06-15T05:44:40Z"
    assert state.off_utc == "2027-06-15T04:41:20Z"
    assert state.on_utc == "2027-06-15T05:37:05Z"
    assert state.status == "in_block"
    assert state.on_ground is True
    assert state.observed_at == "2027-06-15T05:46:00Z"
    assert state.raw["id"] == "01a29316-0000-7000-8000-000000000001"

    # Fallback to the actualRealTime fields when the canonical block times are absent.
    fallback = normalize_history_item(
        volanta_history_item(offBlocksTime=None, onBlocksTime=None)
    )
    assert fallback.out_utc == "2027-06-15T04:28:11Z"
    assert fallback.in_utc == "2027-06-15T05:44:39Z"

    # Corrupt actualRealTime "on-blocks" before off-blocks: the canonical
    # onBlocksTime wins, and an impossible landing time is dropped.
    corrupt = normalize_history_item(
        volanta_history_item(
            offBlocksTime="2027-06-15T22:08:34.000000",
            onBlocksTime="2027-06-16T02:05:27.000000",
            actualRealTimeOffBlocksTime="2027-06-15T22:08:33.000000",
            actualRealTimeOnBlocksTime="2027-06-15T21:56:03.000000",
            actualRealTimeDepartureTime="2027-06-15T22:15:50.000000",
            actualRealTimeArrivalTime="2027-06-15T21:55:30.000000",
        )
    )
    assert corrupt.out_utc == "2027-06-15T22:08:34Z"
    assert corrupt.in_utc == "2027-06-16T02:05:27Z"
    assert corrupt.off_utc == "2027-06-15T22:15:50Z"
    assert corrupt.on_utc is None
    assert corrupt.status == "in_block"

    # Volanta DateTime.MinValue values are treated as unset.
    minimum = normalize_history_item(
        volanta_history_item(
            offBlocksTime="2027-06-15T04:28:12.000000",
            onBlocksTime=None,
            actualRealTimeOnBlocksTime="0001-01-01T00:00:00",
            actualRealTimeDepartureTime="0001-01-01T00:00:00",
            actualRealTimeArrivalTime="0001-01-01T00:00:00",
        )
    )
    assert minimum.in_utc is None and minimum.off_utc is None and minimum.on_utc is None

    # Deleted or never-flown entries are ignored.
    assert normalize_history_item(volanta_history_item(deletedAt="2027-06-15T06:00:00")) is None
    assert normalize_history_item(
        volanta_history_item(
            actualRealTimeOffBlocksTime=None,
            actualRealTimeDepartureTime=None,
            actualRealTimeArrivalTime=None,
            actualRealTimeOnBlocksTime=None,
            offBlocksTime=None,
            onBlocksTime=None,
            state="Scheduled",
        )
    ) is None


def test_volanta_live_item_maps_position_status_and_provisional_times():
    item = volanta_live_item()
    airborne = normalize_live_item(item, phase="airborne",
                                   observed_times={"out_utc": "2027-06-15T04:33:00Z",
                                                   "off_utc": "2027-06-15T04:41:00Z"})
    assert airborne.source == "volanta"
    assert airborne.callsign == "SWR1022" and airborne.flight_number == "LX1022"
    assert airborne.reg == "HB-JBA"
    assert airborne.status == "airborne"
    assert airborne.on_ground is False
    assert airborne.lat == 47.6 and airborne.lon == 10.2
    # Volanta altitude is already in feet (not metres like ElevateX).
    assert airborne.alt_ft == 15000
    assert airborne.heading_deg == 254.3
    assert airborne.vertical_speed_fpm == 1250
    assert airborne.transponder == "4177"
    assert airborne.ground_speed_kt == 280
    assert airborne.out_utc == "2027-06-15T04:33:00Z"
    assert airborne.off_utc == "2027-06-15T04:41:00Z"
    assert airborne.observed_at == "2027-06-15T04:50:10Z"

    landed = normalize_live_item(
        volanta_live_item(position={"latitude": 52.36, "longitude": 13.5,
                                    "altitude": 180, "groundSpeed": 6,
                                    "onGround": True, "time": "2027-06-15T05:42:00Z"}),
        phase="landed",
        observed_times={"on_utc": "2027-06-15T05:38:00Z"},
    )
    assert landed.status == "landed" and landed.on_ground is True
    assert landed.on_utc == "2027-06-15T05:38:00Z"

    boarding = normalize_live_item(
        volanta_live_item(position={"latitude": 47.46, "longitude": 8.55,
                                    "altitude": 1416, "groundSpeed": 0,
                                    "onGround": True, "time": "2027-06-15T04:20:00Z"}),
        phase="boarding",
    )
    assert boarding.status == "boarding" and boarding.on_ground is True


def test_gsx_deboarding_is_mandatory_for_gsx_and_complete_now_bypasses():
    from fastapi.testclient import TestClient

    from app.main import app
    from app.db import row, session
    from app.services.times import parse_iso
    from app.tracking.service import apply_gsx_in_block, gsx_deboarding_signal

    active = {
        "available": True, "phase": "Deboarding",
        "services": [{"id": "Deboarding", "state": "In progress", "state_raw": 5}],
    }
    done = {
        "available": True, "phase": "Services completed",
        "services": [{"id": "Deboarding", "state": "Completed", "state_raw": 6}],
    }
    assert gsx_deboarding_signal(active) == "active"
    assert gsx_deboarding_signal(done) == "done"
    assert gsx_deboarding_signal({"available": True, "phase": "On stand", "message": "Our airplane is at the gate"}) == ""
    assert gsx_deboarding_signal({"available": True, "message": "Deboarding started"}) == "active"

    with TestClient(app) as client:
        # 1) Tracker in-block arrived before GSX flagged deboarding: with GSX showing
        # Deboarding (even 24 min later) the flight is LIVE/DEBOARDING, not completed.
        r = client.post("/api/flights?at=2027-06-17T04:30:00Z", json={
            "aircraft": "HB-IJL", "flight_number": "LX2823", "origin": "LSZH", "dest": "LSGG",
            "date": "2027-06-17", "etd_local": "06:05", "block_min": 46,
        })
        assert r.status_code == 200, r.text
        fid = r.json()["flight"]["id"]
        with session() as conn:
            conn.execute(
                "UPDATE flight SET actual_out_utc = ?, actual_off_utc = ?, actual_on_utc = ?, "
                "actual_in_utc = ?, track_status = 'in_block', deboarding_required = 0, "
                "deboarding_done_utc = NULL WHERE id = ?",
                ("2027-06-17T04:02:00Z", "2027-06-17T04:08:00Z", "2027-06-17T04:40:00Z",
                 "2027-06-17T04:25:00Z", fid),
            )
            conn.commit()
        completed = client.get(f"/api/flights/{fid}?at=2027-06-17T04:48:00Z&track=false").json()
        assert completed["status"] == "completed"  # no GSX deboarding was tracked yet
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_gsx_in_block(conn, aircraft, active, parse_iso("2027-06-17T04:49:00Z"))
            conn.commit()
        live = client.get(f"/api/flights/{fid}?at=2027-06-17T04:50:00Z&track=false").json()
        assert live["status"] == "live" and live["deboarding_required"] is True
        assert live["deboarding_done_utc"] is None
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            ev = apply_gsx_in_block(conn, aircraft, done, parse_iso("2027-06-17T04:53:00Z"))
            conn.commit()
        assert ev and ev["status"] == "completed"
        finished = client.get(f"/api/flights/{fid}?at=2027-06-17T04:54:00Z&track=false").json()
        assert finished["status"] == "completed"
        assert finished["deboarding_done_utc"] == "2027-06-17T04:53:00Z"

        # 2) An old completed non-GSX flight is NOT resurrected while GSX boards the next flight.
        r2 = client.post("/api/flights?at=2027-06-18T04:30:00Z", json={
            "aircraft": "HB-IJL", "flight_number": "LX2825", "origin": "LSGG", "dest": "LSZH",
            "date": "2027-06-18", "etd_local": "09:05", "block_min": 46,
        })
        assert r2.status_code == 200, r2.text
        fid2 = r2.json()["flight"]["id"]
        boarding = {
            "available": True, "phase": "Boarding",
            "services": [{"id": "Deboarding", "state": "Available", "state_raw": 1},
                         {"id": "Boarding", "state": "In progress", "state_raw": 5}],
            "message": "Boarding in progress",
        }
        with session() as conn:
            conn.execute(
                "UPDATE flight SET actual_out_utc = ?, actual_off_utc = ?, actual_on_utc = ?, "
                "actual_in_utc = ?, track_status = 'in_block', deboarding_required = 0, "
                "deboarding_done_utc = NULL WHERE id = ?",
                ("2027-06-18T04:02:00Z", "2027-06-18T04:08:00Z", "2027-06-18T04:40:00Z",
                 "2027-06-18T04:47:00Z", fid2),
            )
            conn.commit()
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            assert apply_gsx_in_block(conn, aircraft, boarding, parse_iso("2027-06-18T06:00:00Z")) is None
            conn.commit()
            still = row(conn, "SELECT deboarding_required FROM flight WHERE id = ?", (fid2,))
            assert not still["deboarding_required"]

        # 3) "Complete now" bypasses the mandatory GSX deboarding.
        r3 = client.post("/api/flights?at=2027-06-19T04:30:00Z", json={
            "aircraft": "HB-IJL", "flight_number": "LX2827", "origin": "LSZH", "dest": "LSGG",
            "date": "2027-06-19", "etd_local": "06:05", "block_min": 46,
        })
        assert r3.status_code == 200, r3.text
        fid3 = r3.json()["flight"]["id"]
        with session() as conn:
            conn.execute(
                "UPDATE flight SET actual_out_utc = ?, actual_off_utc = ?, actual_on_utc = ?, "
                "actual_in_utc = ?, track_status = 'in_block', deboarding_required = 0, "
                "deboarding_done_utc = NULL WHERE id = ?",
                ("2027-06-19T04:02:00Z", "2027-06-19T04:08:00Z", "2027-06-19T04:40:00Z",
                 "2027-06-19T04:47:00Z", fid3),
            )
            conn.commit()
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            apply_gsx_in_block(conn, aircraft, active, parse_iso("2027-06-19T04:48:00Z"))
            conn.commit()
        awaiting = client.get(f"/api/flights/{fid3}?at=2027-06-19T04:49:00Z&track=false").json()
        assert awaiting["status"] == "live" and awaiting["deboarding_required"] is True
        comp = client.post(f"/api/flights/{fid3}/complete?at=2027-06-19T04:51:00Z")
        assert comp.status_code == 200, comp.text
        assert comp.json()["flight"]["status"] == "completed"
        assert comp.json()["flight"]["deboarding_done_utc"] == "2027-06-19T04:51:00Z"
        # GSX still waiting cannot re-open deboarding after Complete now.
        with session() as conn:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE reg = 'HB-IJL'")
            assert apply_gsx_in_block(conn, aircraft, active, parse_iso("2027-06-19T04:52:00Z")) is None
            conn.commit()
        after = client.get(f"/api/flights/{fid3}?at=2027-06-19T04:53:00Z&track=false").json()
        assert after["status"] == "completed"


def test_get_tracker_selects_registered_adapters():
    reset_trackers()
    assert get_tracker().name == "elevatex"
    assert get_tracker("elevatex").name == "elevatex"
    assert get_tracker("volanta").name == "volanta"
    assert get_tracker("volanta") is get_tracker("volanta")
    # Unknown names fall back to the default tracker.
    assert get_tracker("bogus").name == "elevatex"
    reset_trackers()


def test_gsx_at_stand_completes_a_landed_flight_without_tracker_aibt():
    from fastapi.testclient import TestClient

    from app.main import app
    from app.db import row, session
    from app.services.times import parse_iso
    from app.tracking.service import apply_gsx_in_block, gsx_at_stand

    at = "2027-06-15T04:30:00Z"
    stand = {"available": True, "phase": "Deboarding"}
    assert gsx_at_stand(stand) is True
    assert gsx_at_stand({"available": True, "phase": "Taxiing"}) is False
    assert gsx_at_stand({"available": False, "phase": "On stand"}) is False

    with TestClient(app) as client:
        r = client.post(f"/api/flights?at={at}", json={
            "aircraft": "HB-IJL", "flight_number": "LX2819", "origin": "LSZH", "dest": "LSGG",
            "date": "2027-06-15", "etd_local": "06:05", "block_min": 46,
        })
        assert r.status_code == 200, r.text
        fid = r.json()["flight"]["id"]

        with session() as conn:
            aircraft = row(conn, "SELECT ac.* FROM aircraft ac JOIN flight f ON f.aircraft_id = ac.id WHERE f.id = ?", (fid,))
            # Before departure GSX is "On stand" at the origin gate too: nothing completes.
            assert apply_gsx_in_block(conn, aircraft, stand, parse_iso("2027-06-15T04:00:00Z")) is None
            # Landed (tracker ALDT) but no AIBT yet, GSX still taxiing: still live.
            conn.execute(
                "UPDATE flight SET actual_out_utc = ?, actual_off_utc = ?, actual_on_utc = ?, "
                "track_status = 'landed' WHERE id = ?",
                ("2027-06-15T04:02:00Z", "2027-06-15T04:08:00Z", "2027-06-15T04:40:00Z", fid),
            )
            conn.commit()
            assert apply_gsx_in_block(conn, aircraft, {"available": True, "phase": "Taxiing"},
                                      parse_iso("2027-06-15T04:42:00Z")) is None
            # GSX reports the aircraft parked / deboarding still in progress: in-block is
            # recorded, but the flight stays LIVE until Deboarding is completed.
            event = apply_gsx_in_block(conn, aircraft, stand, parse_iso("2027-06-15T04:47:00Z"))
            assert event is not None and event["flight_id"] == fid
            assert event["changed"] == ["actual_in_utc"] and event["source"] == "gsx"
            # Idempotent: a second tick does not move the in-block time.
            assert apply_gsx_in_block(conn, aircraft, stand, parse_iso("2027-06-15T04:50:00Z")) is None

            live = client.get("/api/flights?at=2027-06-15T04:51:00Z&track=false").json()["flights"][0]
            assert live["status"] == "live"
            assert live["track"]["in_utc"] == "2027-06-15T04:47:00Z"

            # Deboarding completed -> the flight completes immediately.
            done = {
                "available": True, "phase": "Services completed",
                "services": [{"id": "Deboarding", "state": "Completed", "state_raw": 6}],
            }
            done_event = apply_gsx_in_block(conn, aircraft, done, parse_iso("2027-06-15T04:52:00Z"))
            assert done_event is not None
            assert done_event["changed"] == ["deboarding_done_utc"]
            assert done_event["status"] == "completed"
            assert apply_gsx_in_block(conn, aircraft, done, parse_iso("2027-06-15T04:55:00Z")) is None

        later = "2027-06-15T05:00:00Z"
        payload = client.get(f"/api/flights/{fid}?at={later}").json()
        assert payload["deboarding_done_utc"] == "2027-06-15T04:52:00Z"
        assert payload["deboarding_required"] is True
        assert payload["track"]["deboarding_done_utc"] == "2027-06-15T04:52:00Z"
        f = client.get(f"/api/flights?at={later}&track=false").json()["flights"][0]
        assert f["status"] == "completed"
        assert f["track"]["in_utc"] == "2027-06-15T04:47:00Z"
        # Timing is based on the actual in-block (04:47Z vs 04:51Z planned -> early = ON TIME).
        assert f["timing"]["code"] == "on_time"
        assert f["timing"]["label"] == "ON TIME"
        assert f["timing"]["early_min"] == 0


def test_gsx_deboarding_completed_message_finishes_flight_even_when_service_dropped():
    from fastapi.testclient import TestClient

    from app.main import app
    from app.db import row, session
    from app.services.times import parse_iso
    from app.tracking.service import apply_gsx_in_block

    at = "2027-06-16T04:30:00Z"
    with TestClient(app) as client:
        r = client.post(f"/api/flights?at={at}", json={
            "aircraft": "HB-IJL", "flight_number": "LX2821", "origin": "LSZH", "dest": "LSGG",
            "date": "2027-06-16", "etd_local": "06:05", "block_min": 46,
        })
        assert r.status_code == 200, r.text
        fid = r.json()["flight"]["id"]
        with session() as conn:
            aircraft = row(conn, "SELECT ac.* FROM aircraft ac JOIN flight f ON f.aircraft_id = ac.id WHERE f.id = ?", (fid,))
            conn.execute(
                "UPDATE flight SET actual_out_utc = ?, actual_off_utc = ?, actual_on_utc = ?, "
                "actual_in_utc = ?, track_status = 'landed', deboarding_required = 1 WHERE id = ?",
                ("2027-06-16T04:02:00Z", "2027-06-16T04:08:00Z", "2027-06-16T04:40:00Z",
                 "2027-06-16T04:46:00Z", fid),
            )
            conn.commit()
            gsx = {
                "available": True, "phase": "Services completed",
                "detail": "Our airplane is Parked",
                "message": "Deboarding completed",
                "services": [{"id": "OperateJetways", "state": "Completed", "state_raw": 6}],
            }
            event = apply_gsx_in_block(conn, aircraft, gsx, parse_iso("2027-06-16T04:55:00Z"))
            assert event is not None
            assert event["changed"] == ["deboarding_done_utc"]
            assert event["status"] == "completed"
        done = client.get(f"/api/flights/{fid}?at=2027-06-16T05:00:00Z").json()
        assert done["status"] == "completed"
        assert done["deboarding_done_utc"] == "2027-06-16T04:55:00Z"

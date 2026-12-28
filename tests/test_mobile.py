import math
from pathlib import Path
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.main import app
from app.services import mobile


def _plan():
    return {
        "tod": 1,
        "off_utc": "2026-12-21T10:00:00Z",
        "on_utc": "2026-12-21T10:38:00Z",
        "in_utc": "2026-12-21T10:43:00Z",
        "taxi_in_s": 300,
        "fixes": [
            {"id": "LSZH", "lat": 47.46, "lon": 8.55, "d": 0, "t": 0, "gs": 400, "st": "ORIG"},
            {"id": "TOD", "lat": 47.0, "lon": 7.0, "d": 100, "t": 900, "gs": 420, "st": "TOD"},
            {"id": "LSGG", "lat": 46.24, "lon": 6.11, "d": 220, "t": 2400, "gs": 250, "st": "DES"},
        ],
    }


def _flight(**overrides):
    base = {
        "id": 7,
        "flight_number": "LX123",
        "callsign": "SWR123",
        "status": "live",
        "timing": {"code": "on_time", "label": "ON TIME", "delay_min": 0},
        "origin": {"icao": "LSZH", "iata": "ZRH", "name": "Zurich", "city": "Zurich", "tz": "Europe/Zurich", "lat": 47.46, "lon": 8.55},
        "dest": {"icao": "LSGG", "iata": "GVA", "name": "Geneva", "city": "Geneva", "tz": "Europe/Zurich", "lat": 46.24, "lon": 6.11},
        "aircraft": {"reg": "HB-JLQ", "type_icao": "A320"},
        "gates": {"departure": "A48", "arrival": None},
        "etd_utc": "2026-12-21T10:00:00Z",
        "eta_utc": "2026-12-21T10:43:00Z",
        "route": "LSZH DEGE5L TOD LSGG",
        "track": {
            "status": "airborne",
            "off_utc": "2026-12-21T10:00:00Z",
            "position": {},
        },
        "ofp_plan": _plan(),
    }
    base.update(overrides)
    return base


def _ts(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000.0


def test_mobile_pairing_info_endpoint():
    with TestClient(app) as client:
        info = client.get("/api/mobile/info").json()
        assert info["configured"] is False  # tests have no Supabase URL / service key
        assert len(info["token"]) >= 8
        assert info["token"] in info["pwa_url"]
        assert info["vapid_public_key"]
        reset = client.post("/api/mobile/pair/reset").json()
        assert reset["ok"] is True
        assert reset["token"] != info["token"]
        # Same code persists between calls.
        again = client.get("/api/mobile/info").json()
        assert again["token"] == reset["token"]


def test_mobile_forecast_tod_and_notifications():
    f = _flight()
    seen = {"7:gate_seen:departure": "A48", "7:takeoff:2026-12-21T10:00:00Z": "sent"}
    # 850 s after take-off: ~94 nm along the 100 nm TOD -> under 10 NM to TOD.
    now_before_tod = _ts("2026-12-21T10:00:00Z") + 850_000.0
    fc = mobile.flight_forecast(f, now_before_tod)
    assert fc["airborne"] is True and fc["hasPlan"] is True
    assert 5.0 < fc["distToTodNm"] < 10.0
    assert fc["todPassed"] is False
    assert fc["etaSource"] == "live"
    snap = mobile.mobile_flight(f, now_before_tod)
    assert snap["forecast"]["todMs"] is not None
    assert 0.3 < snap["progress"] < 0.5

    event = mobile._event_for_flight(snap, now_before_tod, dict(seen))
    assert event is not None
    key, payload = event
    assert payload["kind"] == "tod10" and payload["title"] == "10 NM from TOD"
    assert payload["body"].startswith("Flight LX123 from ZRH to GVA")
    assert "You will arrive at GVA at" in payload["body"]
    assert "At the TOD, tap to pause the flight." in payload["body"]
    # Already notified -> no duplicate.
    assert mobile._event_for_flight(snap, now_before_tod, {**seen, key: "sent"}) is None

    # 10 minutes later: TOD passed -> descent alert.
    now_after_tod = _ts("2026-12-21T10:00:00Z") + 920_000.0
    snap2 = mobile.mobile_flight(f, now_after_tod)
    assert snap2["forecast"]["todPassed"] is True
    event2 = mobile._event_for_flight(snap2, now_after_tod, {**seen, key: "sent"})
    assert event2 is not None
    _, payload2 = event2
    assert payload2["kind"] == "tod" and payload2["title"].startswith("TOD reached")

    # Completed flights produce no alerts.
    done = mobile.mobile_flight(_flight(status="completed"), now_after_tod)
    assert mobile._event_for_flight(done, now_after_tod, {}) is None


def test_planless_friend_flight_progress_eta_and_tod_from_live_position():
    """Friend/shared (e.g. Volanta) flights without an OFP navlog used to report 0%
    progress, 0 NM remaining and a TOD alert minutes after climb-out. The planless
    forecast must use the great-circle route and live position, and TOD must only
    trigger when the remaining distance has closed to the descent distance."""
    lat_zh, lon_zh = 47.4647, 8.5492
    lat_tfs, lon_tfs = 28.0445, -16.5725
    f = _flight(
        ofp_plan=None,
        origin={"icao": "LSZH", "iata": "ZRH", "city": "Zurich", "tz": "Europe/Zurich", "lat": lat_zh, "lon": lon_zh},
        dest={"icao": "GCTS", "iata": "TFS", "city": "Tenerife", "tz": "Atlantic/Canary", "lat": lat_tfs, "lon": lon_tfs},
        etd_utc="2026-12-26T12:50:00Z",
        eta_utc="2026-12-26T17:05:00Z",
        block_min=255,
        track={
            "status": "airborne",
            "off_utc": "2026-12-26T13:05:02Z",
            "position": {
                "lat": 43.86232259621559, "lon": 0.8159871962147806,
                "alt_ft": 41000, "gs_kt": 452.1, "vs_fpm": 7, "on_ground": 0,
            },
        },
    )
    now = _ts("2026-12-26T14:00:21Z")
    total_nm = mobile._gc_route_nm(f)
    assert 1500 < total_nm < 1800
    fc = mobile.flight_forecast(f, now)
    assert fc["hasPlan"] is False and fc["airborne"] is True
    assert 0.15 < fc["alongNm"] / fc["totalNm"] < 0.35
    assert 1000 < fc["remainingNm"] < 1500
    assert fc["etaSource"] == "live"
    assert now + 60 * 60_000 < fc["etaMs"] < _ts("2026-12-26T17:05:00Z")
    assert fc["landingMs"] == fc["etaMs"]
    # Still hours from Tenerife: TOD is far ahead, never "passed" after climb-out.
    assert fc["todPassed"] is False and fc["todSource"] == "rule"
    assert fc["todMs"] > now + 60 * 60_000
    assert fc["distToTodNm"] > 500 and fc["todInMin"] > 60

    snap = mobile.mobile_flight(f, now)
    assert 0.15 < snap["progress"] < 0.35
    assert snap["forecast"]["remainingNm"] > 1000
    assert snap["forecast"]["landingMs"] is not None
    seen = {
        "7:gate_seen:departure": "A48",
        "7:takeoff:2026-12-26T13:05:02Z": "sent",
    }
    event = mobile._event_for_flight(snap, now, dict(seen))
    assert event is None or event[1].get("kind") not in ("tod", "tod10")

    # Near destination at low altitude: the remaining distance has closed to the
    # descent distance, so TOD is genuinely reached and the alert fires.
    near = {
        **f,
        "track": {
            "status": "airborne",
            "off_utc": "2026-12-26T13:05:02Z",
            "trend": "descent",
            "position": {
                "lat": lat_tfs + 0.3, "lon": lon_tfs,
                "alt_ft": 8000, "gs_kt": 180, "vs_fpm": -700, "on_ground": 0,
            },
        },
    }
    near_now = _ts("2026-12-26T16:40:00Z")
    near_snap = mobile.mobile_flight(near, near_now)
    assert near_snap["forecast"]["todPassed"] is True
    near_ev = mobile._event_for_flight(near_snap, near_now, dict(seen))
    assert near_ev is not None and near_ev[1]["kind"] == "tod"
    assert near_ev[1]["title"].startswith("TOD reached")

    # Climbing out near the airport must not be mistaken for TOD.
    climb = {
        **f,
        "track": {
            "status": "airborne",
            "off_utc": "2026-12-26T13:05:02Z",
            "position": {
                "lat": lat_zh + 0.2, "lon": lon_zh + 0.2,
                "alt_ft": 6000, "gs_kt": 200, "vs_fpm": 1800, "on_ground": 0,
            },
        },
    }
    climb_fc = mobile.flight_forecast(climb, _ts("2026-12-26T13:09:00Z"))
    assert climb_fc["todPassed"] is False
    assert not math.isfinite(climb_fc["todMs"])


def test_stale_live_flight_only_slows_worker_cadence_not_status():
    now = datetime(2026, 12, 26, 15, 30, tzinfo=timezone.utc)
    now_ms = now.timestamp() * 1000.0

    def stamp(minutes_ago: float) -> str:
        return datetime.fromtimestamp(
            now.timestamp() - minutes_ago * 60, tz=timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")

    fresh = {
        "status": "live",
        "etd_utc": "2026-12-26T13:00:00Z",
        "track": {"status": "airborne", "updated_at": stamp(1)},
    }
    stale = {
        "status": "live",
        "etd_utc": "2026-12-26T13:00:00Z",
        "track": {"status": "airborne", "updated_at": stamp(90)},
    }
    # Fresh live flight -> 2 s active cadence; stale live flight -> idle 20 s.
    assert mobile._worker_sleep_seconds({"flights": [fresh]}, {}, now_ms) == mobile.WORKER_ACTIVE_SECONDS
    assert mobile._worker_sleep_seconds({"flights": [stale]}, {}, now_ms) == mobile.WORKER_IDLE_SECONDS
    # The stale flight is still live in the snapshot/status; only cadence changed.
    assert stale["status"] == "live"
    # Fresh landed/on-block live flight is busy (5 s); once stale it falls back to idle too.
    landed_fresh = {
        "status": "live",
        "track": {"status": "landed", "on_utc": stamp(2), "updated_at": stamp(1)},
    }
    landed_stale = {
        "status": "live",
        "track": {"status": "landed", "on_utc": stamp(90), "updated_at": stamp(90)},
    }
    assert mobile._worker_sleep_seconds({"flights": [landed_fresh]}, {}, now_ms) == mobile.WORKER_BUSY_SECONDS
    assert mobile._worker_sleep_seconds({"flights": [landed_stale]}, {}, now_ms) == mobile.WORKER_IDLE_SECONDS
    # A new tracker update immediately restores the fast cadence.
    refreshed = {**stale, "track": {"status": "airborne", "updated_at": stamp(0)}}
    assert mobile._worker_sleep_seconds({"flights": [refreshed]}, {}, now_ms) == mobile.WORKER_ACTIVE_SECONDS
    # Active GSX still keeps the fast cadence even when the tracker flight is stale.
    assert mobile._worker_sleep_seconds(
        {"flights": [stale]}, {"available": True, "phase": "Boarding"}, now_ms
    ) == mobile.WORKER_ACTIVE_SECONDS
    # Scheduled flights near ETD stay on the 5 s busy cadence (unchanged).
    near_upcoming = {
        "status": "upcoming",
        "etd_utc": "2026-12-26T15:35:00Z",
        "track": {"status": "scheduled", "updated_at": stamp(5)},
    }
    assert mobile._worker_sleep_seconds({"flights": [near_upcoming]}, {}, now_ms) == mobile.WORKER_BUSY_SECONDS
    # Staleness never marks a flight completed/cancelled.
    assert mobile._worker_sleep_seconds({"flights": [stale]}, {}, now_ms) == mobile.WORKER_IDLE_SECONDS


def test_stale_position_forecast_counts_down_to_fixed_landing_time():
    """WK214A-style friend flight: last Volanta position is old but still airborne.

    The remaining time must count down from the observation time (14:00 + 2h48 = 16:48),
    not re-add 2h48 at every tick (which froze the display at 02:48:00 and pushed ETA later).
    """
    f = _flight(
        ofp_plan=None,
        origin={"icao": "LSZH", "iata": "ZRH", "lat": 47.4647, "lon": 8.5492},
        dest={"icao": "GCTS", "iata": "TFS", "lat": 28.0445, "lon": -16.5725},
        etd_utc="2026-12-26T12:50:00Z",
        eta_utc="2026-12-26T17:05:00Z",
        block_min=255,
        track={
            "status": "airborne",
            "off_utc": "2026-12-26T13:05:02Z",
            "updated_at": "2026-12-26T14:00:21Z",
            "position": {
                "lat": 43.86232259621559, "lon": 0.8159871962147806,
                "alt_ft": 41000, "gs_kt": 452.1, "vs_fpm": 7, "on_ground": 0,
            },
        },
    )
    early_now = _ts("2026-12-26T14:00:21Z")
    late_now = _ts("2026-12-26T15:30:21Z")
    fc_early = mobile.flight_forecast(f, early_now)
    fc_late = mobile.flight_forecast(f, late_now)
    assert fc_early["etaSource"] == "live"
    assert math.isclose(fc_early["etaMs"], fc_late["etaMs"], rel_tol=0, abs_tol=1000)
    # 14:00:21 + 2h48 = 16:48:21 -> at 15:30:21 exactly 1h18 remains.
    assert abs((fc_late["etaMs"] - late_now) / 60000.0 - 78.0) < 0.5
    assert abs(fc_late["eteMin"] - 78.0) < 0.5
    # TOD is anchored to the same observation time, so it does not slide either.
    assert fc_early["todSource"] == "rule" and math.isfinite(fc_early["todMs"])
    assert math.isclose(fc_early["todMs"], fc_late["todMs"], rel_tol=0, abs_tol=1000)
    assert fc_late["todPassed"] is False
    # A fresh position still uses the current time (minimal difference from observation time).
    fresh_updated = {
        **f,
        "track": {**f["track"], "updated_at": "2026-12-26T15:30:21Z"},
    }
    fresh = mobile.flight_forecast(fresh_updated, late_now)
    assert abs((fresh["etaMs"] - late_now) / 60000.0 - 168.0) < 0.5


def test_mobile_departure_reminders_thresholds():
    seen = {"7:gate_seen:departure": "A48"}
    upcoming = _flight(
        status="upcoming",
        track={"status": "scheduled", "position": {}},
        ofp_plan=None,
    )
    now = _ts("2026-12-21T10:00:00Z")
    # 25 minutes before ETD -> the 30-minute reminder (not 60).
    snap = mobile.mobile_flight(upcoming, now - 25 * 60_000)
    event = mobile._event_for_flight(snap, now - 25 * 60_000, dict(seen))
    assert event is not None
    key, payload = event
    assert payload["kind"] == "departure" and payload["tag"].endswith(":dep30")
    assert payload["title"] == "Your flight to Geneva departs soon"
    assert "in 25 minutes" in payload["body"]
    assert "Gate A48" in payload["body"]
    assert "Tap for more information on your upcoming flight." in payload["body"]
    # Already sent -> no duplicate departure reminder (a departure-status alert such as
    # a boarding group may be next, but never the same reminder again).
    again = mobile._event_for_flight(snap, now - 25 * 60_000, {**seen, key: "sent"})
    assert again is None or again[1]["kind"] != "departure"
    # 5 minutes before ETD -> 10-minute reminder.
    snap2 = mobile.mobile_flight(upcoming, now - 5 * 60_000)
    _, payload2 = mobile._event_for_flight(snap2, now - 5 * 60_000, {**seen, key: "sent"})
    assert payload2["tag"].endswith(":dep10")
    # After ETD -> no negative-countdown departure alert.
    snap3 = mobile.mobile_flight(upcoming, now + 2 * 60_000)
    after = mobile._event_for_flight(snap3, now + 2 * 60_000, dict(seen))
    assert after is None or after[1]["kind"] != "departure"


def test_mobile_snapshot_shape_and_push_prefs_filter():
    f = _flight()
    snap = mobile.mobile_flight(f, _ts("2026-12-21T10:05:00Z"))
    assert snap["flight_number"] == "LX123"
    assert snap["origin"]["iata"] == "ZRH" and snap["dest"]["iata"] == "GVA"
    assert snap["gates"]["departure"] == "A48"
    assert snap["forecast"]["etaMs"] is not None
    # Live map geometry: origin -> OFP fixes -> destination, with coordinates on the airports.
    assert len(snap["curve"]) == 3
    assert snap["curve"][0] == [47.46, 8.55] and snap["curve"][-1] == [46.24, 6.11]
    assert snap["origin"]["lat"] == 47.46 and snap["dest"]["lon"] == 6.11
    # Notification preference filtering.
    sub_all = {"prefs": {}}
    sub_no_tod = {"prefs": {"tod": False, "tod10": False}}
    assert mobile._sub_accepts(sub_all, "tod") is True
    assert mobile._sub_accepts(sub_no_tod, "tod") is False
    assert mobile._sub_accepts(sub_no_tod, "departure") is True
    assert mobile._sub_accepts(sub_no_tod, "test") is True


def test_departure_ops_status_swiss_sequence_and_gsx_services():
    f = _flight(status="upcoming", track={"status": "scheduled", "position": {}}, ofp_plan=None)
    now = _ts("2026-12-21T10:00:00Z")
    # Before the go-to-gate window (T-60) there is no operational status yet.
    assert mobile._departure_ops_status(f, now - 70 * 60_000, None) is None
    # T-55: go to gate.
    ops = mobile._departure_ops_status(f, now - 55 * 60_000, None)
    assert ops["kind"] == "ops_gate" and ops["label"] == "GO TO GATE"
    # GSX refueling active -> REFUELING.
    gsx = {
        "available": True, "running": True, "phase": "Refueling",
        "airport": {"icao": "LSZH"},
        "services": [{"id": "Refueling", "name": "Refueling", "state": "In progress", "active": True}],
    }
    ops = mobile._departure_ops_status(f, now - 55 * 60_000, gsx)
    assert ops["kind"] == "ops_refuel" and ops["label"] == "REFUELING"
    # Catering (requested) -> ground services / CATERING.
    gsx2 = {
        **gsx, "phase": "Catering",
        "services": [{"id": "Catering", "name": "Catering", "state": "Requested", "active": False}],
    }
    ops = mobile._departure_ops_status(f, now - 50 * 60_000, gsx2)
    assert ops["kind"] == "ops_services" and ops["label"] == "CATERING"
    # GSX boarding active early starts the boarding sequence instead of being
    # mistaken for a ground service.
    gsx_board = {
        **gsx, "phase": "Boarding",
        "services": [{"id": "Boarding", "name": "Boarding", "state": "In progress", "active": True}],
    }
    ops = mobile._departure_ops_status(f, now - 50 * 60_000, gsx_board)
    assert ops["kind"] == "ops_boarding" and ops["label"] == "PRE-BOARDING"
    # SWISS boarding groups ordered by boarding time remaining (continental: pre-board + 1-5).
    labels = [
        mobile._departure_ops_status(f, now - mins * 60_000, None)["label"]
        for mins in (35, 31, 27, 23, 19, 15)
    ]
    assert labels == ["PRE-BOARDING", "GROUP 1", "GROUP 2", "GROUP 3", "GROUP 4", "GROUP 5"]
    # Last call, then gate closed.
    assert mobile._departure_ops_status(f, now - 12 * 60_000, None)["kind"] == "ops_lastcall"
    closed = mobile._departure_ops_status(f, now - 5 * 60_000, None)
    assert closed["kind"] == "ops_gateclosed" and closed["label"] == "GATE CLOSED"
    # Intercontinental flights add Group 6.
    wide = {"block_min": 480, "aircraft": {"reg": "HB-JNB", "type_icao": "A343", "category": "heavy"}}
    wide_f = {**f, **wide}
    late_group = mobile._departure_ops_status(wide_f, now - 14 * 60_000, None)
    assert late_group["group"] == "Group 6"
    # Statuses disappear after departure / off-blocks / pushback / completion.
    off = {**f, "track": {"status": "taxi", "out_utc": "2026-12-21T10:00:00Z", "position": {}}}
    assert mobile._departure_ops_status(off, now - 5 * 60_000, None) is None
    assert mobile._departure_ops_status({**f, "status": "completed"}, now - 5 * 60_000, None) is None
    assert mobile._departure_ops_status(f, now - 5 * 60_000, {**gsx, "phase": "Pushback"}) is None


def test_mobile_ops_status_notifications_and_prefs():
    f = _flight(status="upcoming", track={"status": "scheduled", "position": {}}, ofp_plan=None)
    now = _ts("2026-12-21T10:00:00Z")
    seen = {
        "7:gate_seen:departure": "A48",
        "7:dep60:2026-12-21T10:00:00Z": "sent",
        "7:dep30:2026-12-21T10:00:00Z": "sent",
        "7:dep10:2026-12-21T10:00:00Z": "sent",
    }
    snap = mobile.mobile_flight(f, now - 55 * 60_000)
    ev = mobile._event_for_flight(snap, now - 55 * 60_000, dict(seen))
    assert ev is not None
    key, payload = ev
    assert payload["kind"] == "ops_gate" and payload["title"] == "Go to gate"
    assert payload["body"] == (
        "Flight LX123 from ZRH to GVA - Your flight is departing soon! "
        "Please head over to gate A48."
    )
    # Deduped once sent.
    assert mobile._event_for_flight(snap, now - 55 * 60_000, {**seen, key: "sent"}) is None
    # Go-to-gate is held until a departure gate exists.
    no_gate = {**snap, "gates": {"departure": None, "arrival": None}}
    ev_nogate = mobile._event_for_flight(no_gate, now - 55 * 60_000, dict(seen))
    assert ev_nogate is None or ev_nogate[1]["kind"] != "ops_gate"
    # SWISS boarding groups and GSX services are not sent to the phone.
    snap_board = mobile.mobile_flight(f, now - 27 * 60_000)
    ev_board = mobile._event_for_flight(snap_board, now - 27 * 60_000, {**seen, key: "sent"})
    assert ev_board is None
    snap_refuel = mobile.mobile_flight(f, now - 50 * 60_000)
    gsx_refuel = {
        "available": True, "running": True, "phase": "Refueling",
        "airport": {"icao": "LSZH"},
        "services": [{"id": "Refueling", "name": "Refueling", "state": "In progress", "active": True}],
    }
    ev_refuel = mobile._event_for_flight(snap_refuel, now - 50 * 60_000, dict(seen), gsx=gsx_refuel)
    assert ev_refuel is None or ev_refuel[1]["kind"] not in ("ops_refuel", "ops_services")
    # Per-status notification toggles.
    assert mobile._sub_accepts({"prefs": {"ops_gate": False}}, "ops_gate") is False
    assert mobile._sub_accepts({"prefs": {"ops_gateclosed": False}}, "ops_gateclosed") is False
    assert mobile._sub_accepts({"prefs": {"ops_gate": False}}, "ops_lastcall") is True
    # Snapshot carries milestones so the phone can show the same SWISS sequence.
    f2 = _flight(
        status="upcoming", track={"status": "scheduled", "position": {}}, ofp_plan=None,
        milestones=[{"code": "OFP", "offset_min": -60}, {"code": "BOARD", "offset_min": -35},
                    {"code": "CLOSE", "offset_min": -10}],
    )
    snap2 = mobile.mobile_flight(f2, now - 27 * 60_000)
    assert [m["code"] for m in snap2["milestones"]] == ["OFP", "BOARD", "CLOSE"]


def test_mobile_parse_simple_flying_feed():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
      <channel><title>Simple Flying</title>
        <item>
          <title><![CDATA[Allegiant Air Adds 30 Routes In Early 2027]]></title>
          <link>https://simpleflying.com/allegiant-air-adds-30-routes/</link>
          <dc:creator><![CDATA[James Pearson]]></dc:creator>
          <enclosure url="https://static0.simpleflyingimages.com/wordpress/a.jpg" length="286" type="image/jpeg"/>
          <category><![CDATA[Routes]]></category>
          <description><![CDATA[<p>Between January and March 2027, the carrier plans more flights.</p>]]></description>
          <pubDate>Mon, 21 Dec 2026 21:00:20 GMT</pubDate>
        </item>
      </channel>
    </rss>"""
    items = mobile.parse_simple_flying_feed(xml)
    assert len(items) == 1
    item = items[0]
    assert item["title"] == "Allegiant Air Adds 30 Routes In Early 2027"
    assert item["link"] == "https://simpleflying.com/allegiant-air-adds-30-routes/"
    assert item["image"] == "https://static0.simpleflyingimages.com/wordpress/a.jpg"
    assert item["summary"] == "Between January and March 2027, the carrier plans more flights."
    assert item["author"] == "James Pearson"
    assert item["categories"] == ["Routes"]
    assert item["source"] == "Simple Flying"
    assert mobile.parse_simple_flying_feed("not xml") == []


def test_mobile_extra_notification_kinds():
    base_seen = {"7:gate_seen:departure": "A48"}
    now = _ts("2026-12-21T10:15:00Z")
    f = _flight()
    # Gate assigned (no seen entry yet).
    snap = mobile.mobile_flight(f, now)
    ev = mobile._event_for_flight(snap, now, {})
    assert ev is not None
    key, payload = ev
    assert payload["kind"] == "gate" and payload["title"] == "Gate assigned"
    assert payload["body"] == "Flight LX123 has been assigned gate A48 in ZRH."
    # Gate changed -> new event; same gate after seen -> no gate event.
    snap_changed = {**snap, "gates": {"departure": "B12", "arrival": None}}
    ev2 = mobile._event_for_flight(snap_changed, now, {"7:gate_seen:departure": "A48"})
    assert ev2 is not None and ev2[1]["title"] == "Gate changed"
    assert ev2[1]["body"] == (
        "The gate for flight LX123 has changed. The new gate is gate B12."
    )

    # Delay >= 15 min.
    ground_track = {"status": "scheduled", "position": {}}
    delayed = {**snap, "timing": {"code": "delayed", "label": "DELAYED", "delay_min": 25},
               "filed_etd_utc": "2026-12-21T10:00:00Z", "etd_utc": "2026-12-21T10:25:00Z",
               "eta_utc": "2026-12-21T11:08:00Z", "track": ground_track}
    ev3 = mobile._event_for_flight(delayed, now, dict(base_seen))
    assert ev3 is not None and ev3[1]["kind"] == "delay"
    assert ev3[1]["title"] == "Flight LX123 delayed"
    assert ev3[1]["body"] == (
        "Flight LX123 from ZRH to GVA will have a delay of approximately 25 minutes. "
        "The new estimated time of arrival (ETA) is 12:08 local (11:08Z). "
        "We apologize for the inconvenience. For passengers with a connection flight, "
        "please check the SWISS App for more information regarding connections."
    )
    # Controlled escalation: only a worsening of >= 30 min re-alerts, not small moves.
    sent_seen = {**base_seen, ev3[0]: "sent"}
    escalated_seen = {
        **sent_seen,
        ev3[1]["_state_key"]: ev3[1]["_state_val"],
    }
    small = {**delayed, "timing": {"code": "late", "label": "LATE", "delay_min": 40}}
    ev_small = mobile._event_for_flight(small, now, dict(escalated_seen))
    assert ev_small is None or ev_small[1]["kind"] != "delay"
    worse = {**delayed, "timing": {"code": "late", "label": "LATE", "delay_min": 60}}
    ev_worse = mobile._event_for_flight(worse, now, dict(escalated_seen))
    assert ev_worse is not None and ev_worse[1]["kind"] == "delay"
    assert ev_worse[1]["title"] == "Flight LX123 late"
    assert "approximately 60 minutes" in ev_worse[1]["body"]
    # Once the +60 alert is sent, another +30 is needed before the next follow-up.
    seen_after = {**escalated_seen, ev_worse[1]["_state_key"]: ev_worse[1]["_state_val"]}
    same = {**delayed, "timing": {"code": "late", "label": "LATE", "delay_min": 75}}
    ev_same = mobile._event_for_flight(same, now, dict(seen_after))
    assert ev_same is None or ev_same[1]["kind"] != "delay"
    later = {**delayed, "timing": {"code": "late", "label": "LATE", "delay_min": 95}}
    ev_later = mobile._event_for_flight(later, now, dict(seen_after))
    assert ev_later is not None and ev_later[1]["kind"] == "delay"
    # The moving delay value is not part of the dedupe key: a live delay that keeps
    # changing (+215 -> +100 -> +25) must not re-fire every few seconds.
    assert ev3[0] == "7:delay:2026-12-21T10:00:00Z:15"
    sent_seen = {**base_seen, ev3[0]: "sent"}
    for moved, etd in ((215, "2026-12-21T10:25:00Z"), (100, "2026-12-21T10:35:00Z"),
                       (30, "2026-12-21T10:40:00Z"), (15, "2026-12-21T10:25:00Z")):
        changed = {**delayed, "etd_utc": etd,
                   "timing": {"code": "late", "label": "LATE", "delay_min": moved}}
        ev_moved = mobile._event_for_flight(changed, now, dict(sent_seen))
        assert ev_moved is None or ev_moved[1]["kind"] != "delay"
    # Late departure (>= 45 min) uses "late".
    late = {**snap, "timing": {"code": "late", "label": "LATE", "delay_min": 50},
            "filed_etd_utc": "2026-12-21T10:00:00Z", "etd_utc": "2026-12-21T10:50:00Z",
            "eta_utc": "2026-12-21T11:33:00Z", "track": ground_track}
    ev_late = mobile._event_for_flight(late, now, dict(base_seen))
    assert ev_late is not None and ev_late[1]["kind"] == "delay"
    assert ev_late[1]["title"] == "Flight LX123 late"
    assert ev_late[1]["body"] == (
        "Flight LX123 from ZRH to GVA will be late by approximately 50 minutes. "
        "The new estimated time of arrival (ETA) is 12:33 local (11:33Z). "
        "We apologize for the inconvenience. For passengers with connections, "
        "please check the SWISS App for more information. In case of tight connections, "
        "free rebookings will be available."
    )

    # GSX boarding / pushback before off-blocks: only for the LIVE flight (detected on stand).
    pre = mobile.mobile_flight(_flight(status="live", track={"status": "scheduled", "position": {}}, ofp_plan=None), now)
    ev4 = mobile._event_for_flight(pre, now, dict(base_seen), gsx={"available": True, "phase": "Boarding", "airport": {"icao": "LSZH"}})
    assert ev4 is not None and ev4[1]["kind"] == "boarding" and ev4[1]["title"] == "Boarding started"
    assert ev4[1]["body"].startswith("Flight LX123 from ZRH to GVA")
    ev5 = mobile._event_for_flight(pre, now, dict(base_seen), gsx={"available": True, "phase": "Pushback", "airport": {"icao": "LSZH"}})
    assert ev5 is not None and ev5[1]["title"] == "Gate closed - LX123"
    assert ev5[1]["body"].startswith("Flight LX123 from ZRH to GVA")

    # Takeoff -> Flight departed.
    ev6 = mobile._event_for_flight(snap, now, dict(base_seen))
    assert ev6 is not None and ev6[1]["kind"] == "takeoff" and ev6[1]["title"] == "Flight departed"
    assert ev6[1]["body"].startswith("Flight LX123 from ZRH to GVA")

    # No approach notification (even when TOD has passed and landing is close).
    snap_app = {**snap, "forecast": {**snap["forecast"], "todPassed": True}}
    now_app = now + 10 * 60_000
    seen = {**base_seen, f"7:takeoff:{snap['track']['off_utc']}": "sent", "7:tod:2026-12-21T10:00:00Z": "sent"}
    ev7 = mobile._event_for_flight(snap_app, now_app, seen)
    assert ev7 is None

    # Landed only (no separate on-blocks notification), for a recent touchdown.
    landed_now = _ts("2026-12-21T10:50:00Z")
    landed = {**snap, "status": "completed", "track": {**snap["track"], "on_utc": "2026-12-21T10:38:00Z", "in_utc": "2026-12-21T10:43:00Z", "status": "in_block"}}
    ev8 = mobile._event_for_flight(landed, landed_now, {})
    assert ev8 is not None and ev8[1]["kind"] == "landing"
    assert ev8[1]["title"] == "Flight LX123 has landed"
    assert ev8[1]["body"] == (
        "Flight LX123 from ZRH to GVA has landed, flight will park at gate N/A."
    )
    ev9 = mobile._event_for_flight(landed, landed_now, {ev8[0]: "sent"})
    assert ev9 is None

    # Old completed flights are never replayed after an update / fresh state.
    old = {**landed, "track": {**landed["track"], "on_utc": "2026-12-20T10:38:00Z", "in_utc": "2026-12-20T10:43:00Z"}}
    assert mobile._event_for_flight(old, landed_now, {}) is None
    # A live flight that is still airborne never gets a landed alert.
    still_flying = {**snap, "status": "live", "track": {**snap["track"], "status": "landed"}, "forecast": {**snap["forecast"], "airborne": True}}
    ev_flying = mobile._event_for_flight(still_flying, landed_now, {})
    assert ev_flying is None or ev_flying[1]["kind"] != "landing"


def test_mobile_timing_marks_for_progress_bar():
    from app.db import session

    with session() as conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (mobile.TIMING_MARKS_KEY,))
    snap = {"flights": [{
        "id": 99, "status": "live", "progress": 0.2,
        "timing": {"code": "on_time"},
        "track": {"off_utc": "2026-12-21T10:00:00Z"},
    }]}
    with session() as conn:
        mobile.apply_timing_marks(conn, snap)
        conn.commit()
    marks = snap["flights"][0]["timing_marks"]
    assert marks == [{"at": 0.0, "code": "on_time"}]
    # Mid-air delay begins at 55% of the route.
    snap["flights"][0]["progress"] = 0.55
    snap["flights"][0]["timing"]["code"] = "delayed"
    with session() as conn:
        mobile.apply_timing_marks(conn, snap)
        conn.commit()
    marks = snap["flights"][0]["timing_marks"]
    assert marks[-1] == {"at": 0.55, "code": "delayed"}
    # Later becomes late at 80%.
    snap["flights"][0]["progress"] = 0.8
    snap["flights"][0]["timing"]["code"] = "late"
    with session() as conn:
        mobile.apply_timing_marks(conn, snap)
        conn.commit()
    marks = snap["flights"][0]["timing_marks"]
    assert [m["code"] for m in marks] == ["on_time", "delayed", "late"]
    assert marks[-1]["at"] == 0.8
    with session() as conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (mobile.TIMING_MARKS_KEY,))


def test_mobile_wind_aware_eta_and_tod():
    # Eastbound route with a planned 50 kt tailwind (wind from 270) and 400 kt planned GS
    # => planned TAS 350 kt. Live tracker reports the opposite wind (from 090, 50 kt headwind),
    # so every remaining leg must slow down, moving ETA and TOD later than the OFP plan.
    plan = {
        "tod": 2,
        "off_utc": "2026-12-21T10:00:00Z",
        "on_utc": "2026-12-21T10:45:00Z",
        "in_utc": "2026-12-21T10:50:00Z",
        "taxi_in_s": 300,
        "fixes": [
            {"id": "A", "lat": 47.0, "lon": 5.0, "d": 0.0, "t": 0, "gs": 400, "wd": 270, "ws": 50, "st": "ORIG"},
            {"id": "B", "lat": 47.0, "lon": 7.0, "d": 100.0, "t": 900, "gs": 400, "wd": 270, "ws": 50, "st": "CRZ"},
            {"id": "TOD", "lat": 47.0, "lon": 9.0, "d": 200.0, "t": 1800, "gs": 400, "wd": 270, "ws": 50, "st": "TOD"},
            {"id": "C", "lat": 47.0, "lon": 11.0, "d": 300.0, "t": 2700, "gs": 400, "wd": 270, "ws": 50, "st": "DES"},
        ],
    }
    now = _ts("2026-12-21T10:15:00Z")
    f = _flight(ofp_plan=plan)
    f["eta_utc"] = "2026-12-21T10:50:00Z"
    f["track"] = {
        "status": "airborne",
        "off_utc": "2026-12-21T10:00:00Z",
        "position": {
            "lat": 47.0, "lon": 7.0, "gs_kt": 300, "wind_dir": 90, "wind_kt": 50, "on_ground": 0, "alt_ft": 35000,
        },
    }
    fc = mobile.flight_forecast(f, now)
    assert fc["windAdjusted"] is True
    assert fc["windDeltaKt"] < -80  # tailwind -100 kt vs plan
    # Flight time remaining uses ElevateX's own formula: great-circle distance to the
    # destination airport / current live ground speed (+ taxi-in for on-blocks ETA).
    direct_nm = mobile._nm_between(47.0, 7.0, 46.24, 6.11)
    expected_landing = now + (direct_nm / 300.0) * 3600.0 * 1000.0
    assert abs(fc["landingMs"] - expected_landing) < 5000
    assert abs(fc["etaMs"] - (expected_landing + 300000.0)) < 5000
    # TOD still uses the wind-aware route profile: 100 nm ahead at ~300 kt => ~10:35Z.
    assert abs(fc["todMs"] - _ts("2026-12-21T10:35:00Z")) < 60000

    # Same wind as planned -> wind anomaly ~0; the live ground speed still sets the ETE.
    f2 = {**f, "track": {**f["track"], "position": {**f["track"]["position"], "gs_kt": 400, "wind_dir": 270, "wind_kt": 50}}}
    fc2 = mobile.flight_forecast(f2, now)
    assert fc2["windAdjusted"] is True
    assert abs(fc2["windDeltaKt"]) < 2
    expected2 = now + (direct_nm / 400.0) * 3600.0 * 1000.0
    assert abs(fc2["landingMs"] - expected2) < 5000
    assert abs(fc2["todMs"] - _ts("2026-12-21T10:30:00Z")) < 5000


def test_mobile_daily_ops_digest():
    local = datetime.now().astimezone().replace(hour=8, minute=30, second=0, microsecond=0)
    etd = datetime(local.year, local.month, local.day, 9, 0, tzinfo=timezone.utc).isoformat()
    flights = [{
        "id": 1, "flight_number": "LX777", "status": "upcoming", "etd_utc": etd,
        "origin": {"iata": "ZRH"}, "dest": {"iata": "GVA"}, "block_min": 60,
        "pilot": {"id": "u1"}, "timing": {"code": "on_time"}, "track": {},
    }]
    ev = mobile._digest_event(flights, "u1", local.timestamp() * 1000.0, {})
    assert ev is not None
    key, payload = ev
    assert key == f"digest:{local.date().isoformat()}:8"
    assert payload["kind"] == "digest"
    assert payload["title"] == "Today's flights - 1 scheduled"
    assert "LX777 at 09:00Z from ZRH to GVA" in payload["body"]
    assert "1h 00m block" in payload["body"]
    # Before 08:00 local -> no digest yet.
    morning = local.replace(hour=7, minute=30)
    assert mobile._digest_event(flights, "u1", morning.timestamp() * 1000.0, {}) is None
    # Already sent today -> no duplicate.
    assert mobile._digest_event(flights, "u1", local.timestamp() * 1000.0, {key: "sent"}) is None
    # Another pilot's flight is not included in my digest.
    other = [{**flights[0], "pilot": {"id": "someone-else"}}]
    assert mobile._digest_event(other, "u1", local.timestamp() * 1000.0, {}) is None


def test_mobile_idle_reminder_only_when_no_live_or_upcoming_flights():
    local = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
    now_ms = local.timestamp() * 1000.0
    upcoming = {
        "id": 1, "flight_number": "LX777", "status": "upcoming",
        "pilot": {"id": "u1"},
    }
    completed = {
        "id": 2, "flight_number": "LX778", "status": "completed",
        "pilot": {"id": "u1"},
    }
    # An upcoming own flight means no idle nudge.
    assert mobile._idle_event([upcoming], "u1", now_ms, {}) is None
    # Another pilot's upcoming flight does not block my idle nudge.
    other = {**upcoming, "pilot": {"id": "someone-else"}}
    ev = mobile._idle_event([completed, other], "u1", now_ms, {})
    assert ev is not None
    key, payload = ev
    assert key == f"idle:{local.date().isoformat()}"
    assert payload["kind"] == "idle"
    assert payload["tag"] == "idle-reminder"
    assert payload["title"] in mobile.IDLE_MESSAGES
    # Already sent today -> no duplicate.
    assert mobile._idle_event([completed], "u1", now_ms, {key: "sent"}) is None
    # Quiet hours -> no nudge.
    night = local.replace(hour=3)
    assert mobile._idle_event([completed], "u1", night.timestamp() * 1000.0, {}) is None
    # Preference toggle filtering for push subscriptions.
    assert mobile._sub_accepts({"prefs": {"idle": False}}, "idle") is False
    assert mobile._sub_accepts({"prefs": {"idle": True}}, "idle") is True


def test_mobile_gsx_stand_promotes_nearest_upcoming_flight_to_live():
    snaps = [
        {"id": 1, "status": "upcoming", "etd_utc": "2027-06-15T06:00:00Z", "pilot": {"id": "u1"}},
        {"id": 2, "status": "upcoming", "etd_utc": "2027-06-15T08:00:00Z", "pilot": {"id": "u1"}},
    ]
    mobile._promote_gsx_stand_flight(snaps, {"available": True, "phase": "Boarding"}, "u1")
    assert snaps[0]["status"] == "live" and snaps[1]["status"] == "upcoming"
    # Existing live flight: do not promote the next one.
    snaps2 = [
        {"id": 1, "status": "live", "pilot": {"id": "u1"}},
        {"id": 2, "status": "upcoming", "etd_utc": "2027-06-15T08:00:00Z", "pilot": {"id": "u1"}},
    ]
    mobile._promote_gsx_stand_flight(snaps2, {"available": True, "phase": "On stand"}, "u1")
    assert snaps2[1]["status"] == "upcoming"
    # Another pilot's flight is never promoted for my account; non-stand phase never promotes.
    other = [{"id": 3, "status": "upcoming", "etd_utc": "2027-06-15T06:00:00Z", "pilot": {"id": "other"}}]
    mobile._promote_gsx_stand_flight(other, {"available": True, "phase": "Boarding"}, "u1")
    assert other[0]["status"] == "upcoming"
    mine = [{"id": 4, "status": "upcoming", "etd_utc": "2027-06-15T06:00:00Z", "pilot": {"id": "u1"}}]
    mobile._promote_gsx_stand_flight(mine, {"available": True, "phase": "Pushback"}, "u1")
    assert mine[0]["status"] == "upcoming"


def test_gsx_boarding_only_notifies_the_active_flight_not_every_upcoming_one():
    now = _ts("2026-12-26T08:25:00Z")

    def upcoming(i, flt, etd, gate=None):
        raw = _flight(
            id=i,
            flight_number=flt,
            status="upcoming",
            etd_utc=etd,
            gates={"departure": gate, "arrival": None},
            track={"status": "scheduled", "position": {}},
            ofp_plan=None,
            pilot={"id": "u1", "name": "Pilot"},
        )
        return mobile.mobile_flight(raw, now)

    snaps = [
        upcoming(11, "LX2810", "2026-12-26T16:50:00Z"),
        upcoming(12, "LX1370", "2026-12-26T09:30:00Z"),
        upcoming(13, "LX1371", "2026-12-26T12:00:00Z"),
    ]
    gsx = {"available": True, "phase": "Boarding", "airport": {"icao": "LSZH"}, "gate": ""}
    assert mobile._gsx_target_flight_id(snaps, gsx, "u1", now) == 12
    # A GSX gate match identifies the flight even if another one is closer in time.
    snaps_gate = [
        upcoming(21, "LX2810", "2026-12-26T16:50:00Z", gate="X05"),
        upcoming(22, "LX1370", "2026-12-26T09:30:00Z", gate="A48"),
        upcoming(23, "LX1371", "2026-12-26T12:00:00Z"),
    ]
    gsx_gate = {**gsx, "gate": "X 05"}
    assert mobile._gsx_target_flight_id(snaps_gate, gsx_gate, "u1", now) == 21
    # Airport can be missing in GSX log fallback: gate match or nearest time still picks one flight.
    gsx_no_ap = {"available": True, "phase": "Boarding", "airport": None, "gate": "X 05"}
    assert mobile._gsx_target_flight_id(snaps_gate, gsx_no_ap, "u1", now) == 21
    gsx_no_ap_gate = {"available": True, "phase": "Boarding", "airport": None, "gate": ""}
    assert mobile._gsx_target_flight_id(snaps, gsx_no_ap_gate, "u1", now) == 12
    # A live own flight at the GSX airport wins over upcoming ones.
    live = upcoming(31, "LX647", "2026-12-26T08:45:00Z")
    live["status"] = "live"
    assert mobile._gsx_target_flight_id([live, *snaps], gsx, "u1", now) == 31
    # Android receives the same scope: upcoming flights (not detected in the sim) never get
    # GSX boarding notifications - only the LIVE flight does.
    from app.db import session

    opts = {"departure": [], "tod10": [], "delay": [], "aircraft": [], "digest": [], "idle": []}
    with session() as conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (mobile.NOTIFIED_KEY,))
        conn.commit()
        due, _ = mobile.due_notifications(conn, snaps, now, "u1", gsx=gsx, options=opts)
        conn.execute("DELETE FROM settings WHERE key = ?", (mobile.NOTIFIED_KEY,))
        conn.commit()
    assert [p for _, p in due if p.get("kind") == "boarding"] == []

    # With the aircraft detected live at the gate (own flight), boarding alerts only it.
    live_snap = mobile.mobile_flight(
        _flight(
            id=31, flight_number="LX647", status="live", etd_utc="2026-12-26T08:45:00Z",
            gates={"departure": "A48", "arrival": None},
            track={"status": "scheduled", "position": {}}, ofp_plan=None,
            pilot={"id": "u1", "name": "Pilot"},
        ),
        now,
    )
    gsx_live = {"available": True, "phase": "Boarding", "airport": {"icao": "LSZH"}, "gate": "A48"}
    import json
    with session() as conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (mobile.NOTIFIED_KEY,))
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            (mobile.NOTIFIED_KEY, json.dumps({"31:gate_seen:departure": "A48"})),
        )
        conn.commit()
        due_live, _ = mobile.due_notifications(
            conn, [live_snap, *snaps_gate], now, "u1", gsx=gsx_live, options=opts
        )
        conn.execute("DELETE FROM settings WHERE key = ?", (mobile.NOTIFIED_KEY,))
        conn.commit()
    boarding = [p for _, p in due_live if p.get("kind") == "boarding"]
    assert len(boarding) == 1, boarding
    assert boarding[0]["flight_id"] == 31
    assert boarding[0]["title"] == "Boarding started"
    # A GSX boarding phase at a different gate must not alert that live flight either.
    gsx_other_gate = {**gsx_live, "gate": "B12"}
    with session() as conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (mobile.NOTIFIED_KEY,))
        conn.commit()
        due_gate, _ = mobile.due_notifications(
            conn, [live_snap], now, "u1", gsx=gsx_other_gate, options=opts
        )
        conn.execute("DELETE FROM settings WHERE key = ?", (mobile.NOTIFIED_KEY,))
        conn.commit()
    assert [p for _, p in due_gate if p.get("kind") == "boarding"] == []


def test_mobile_pairing_qr_endpoint():
    with TestClient(app) as client:
        res = client.get("/api/mobile/qr")
        assert res.status_code == 200
        assert res.headers["content-type"].startswith("image/svg+xml")
        body = res.text
        assert "<svg" in body and "<path" in body
        # The token is refreshed together with /api/mobile/info (no stale QR cache).
        assert "no-store" in res.headers.get("cache-control", "")


def test_preflight_multi_reminders_adapt_wording_and_gate_fallback():
    now = _ts("2026-12-21T10:00:00Z")
    upcoming = _flight(
        id=8,
        status="upcoming",
        gates={"departure": None, "arrival": None},
        track={"status": "scheduled", "position": {}},
        ofp_plan=None,
    )
    opts = {"departure": [360, 60, 5], "tod10": [], "delay": [], "aircraft": [], "digest": []}
    seen = {"8:gate_seen:departure": None}

    # 6 hours before departure: far-ahead wording, longer wait, no gate yet.
    snap_far = mobile.mobile_flight(upcoming, now - 360 * 60_000)
    ev_far = mobile._event_for_flight(snap_far, now - 360 * 60_000, dict(seen), options=opts)
    assert ev_far is not None
    key_far, far = ev_far
    assert far["threshold"] == 360 and far["tag"].endswith(":dep360")
    assert far["title"] == "Your upcoming flight"
    assert "in 6 hours" in far["body"]
    assert "from Zurich" in far["body"] and "Geneva" in far["body"]
    assert "Please keep an eye on the information screens for the Gate number." in far["body"]
    assert "Gate N/A" not in far["body"]
    assert "Tap for more information on your upcoming flight." in far["body"]

    # 1 hour before departure: different bucket and a different variant.
    snap_hour = mobile.mobile_flight(upcoming, now - 60 * 60_000)
    ev_hour = mobile._event_for_flight(snap_hour, now - 60 * 60_000, {**seen, key_far: "sent"}, options=opts)
    assert ev_hour is not None
    key_hour, hour = ev_hour
    assert hour["threshold"] == 60 and hour["tag"].endswith(":dep60")
    assert "in 1 hour" in hour["body"]
    assert hour["body"] != far["body"] and hour["title"] != far["title"]
    assert "information screens" in hour["body"]

    # 5 minutes before departure: final-call wording and another variant.
    snap_close = mobile.mobile_flight(upcoming, now - 5 * 60_000)
    ev_close = mobile._event_for_flight(
        snap_close, now - 5 * 60_000, {**seen, key_far: "sent", key_hour: "sent"}, options=opts,
    )
    assert ev_close is not None
    _, close = ev_close
    assert close["threshold"] == 5
    assert "in 5 minutes" in close["body"]
    assert close["body"] not in (far["body"], hour["body"])
    assert "Tap for more information on your upcoming flight." in close["body"]

    # Multi-select filtering: a device only receives the lead times it picked.
    sub_multi = {"prefs": {"departure": True, "preflight_times": [360, 60]}}
    assert mobile._sub_accepts(sub_multi, "departure", {"threshold": 360}) is True
    assert mobile._sub_accepts(sub_multi, "departure", {"threshold": 60}) is True
    assert mobile._sub_accepts(sub_multi, "departure", {"threshold": 15}) is False
    assert mobile._sub_accepts({"prefs": {"departure": True, "preflight_times": []}}, "departure", {"threshold": 60}) is False
    assert mobile._sub_accepts({"prefs": {"departure": False, "preflight_times": [360]}}, "departure", {"threshold": 360}) is False

    # Wanted timing options aggregate the selected lead times of subscribed phones.
    old_subs = mobile._subs
    try:
        mobile._subs = [
            {"prefs": {"departure": True, "preflight_times": [360, 60]}},
            {"prefs": {"departure": True, "preflight_times": [360, 15]}},
        ]
        assert mobile._wanted_options()["departure"] == [15, 60, 360]
    finally:
        mobile._subs = old_subs


def test_mobile_configurable_notification_timings():
    # Departure reminder can be a single chosen lead time (e.g. 45 min).
    seen = {"7:gate_seen:departure": "A48"}
    upcoming = _flight(
        status="upcoming",
        track={"status": "scheduled", "position": {}},
        ofp_plan=None,
    )
    now = _ts("2026-12-21T10:00:00Z")
    opts = {"departure": [45], "tod10": [20], "delay": [30], "aircraft": [20], "digest": [9]}
    snap = mobile.mobile_flight(upcoming, now - 40 * 60_000)
    ev = mobile._event_for_flight(snap, now - 40 * 60_000, dict(seen), options=opts)
    assert ev is not None
    _, payload = ev
    assert payload["kind"] == "departure" and payload["threshold"] == 45
    assert payload["tag"].endswith(":dep45")
    # 25 minutes before ETD is outside the 45-minute single reminder window? It is <=45 so
    # it would still catch up, but the dedupe key is the 45-minute key.
    snap2 = mobile.mobile_flight(upcoming, now - 25 * 60_000)
    ev2 = mobile._event_for_flight(snap2, now - 25 * 60_000, dict(seen), options=opts)
    assert ev2 is not None and ev2[1]["threshold"] == 45

    # Subscription timing filters.
    sub_45 = {"prefs": {"departure": True, "departure_min": 45}}
    sub_30 = {"prefs": {"departure": True, "departure_min": 30}}
    sub_all = {"prefs": {"departure": True, "departure_min": 0}}
    assert mobile._sub_accepts(sub_45, "departure", {"threshold": 45}) is True
    assert mobile._sub_accepts(sub_45, "departure", {"threshold": 30}) is False
    assert mobile._sub_accepts(sub_30, "departure", {"threshold": 30}) is True
    assert mobile._sub_accepts(sub_all, "departure", {"threshold": 60}) is True
    # Delay threshold and digest hour filters.
    sub_delay_30 = {"prefs": {"delay_min": 30, "digest_hour": 9}}
    assert mobile._sub_accepts(sub_delay_30, "delay", {"threshold": 30}) is True
    assert mobile._sub_accepts(sub_delay_30, "delay", {"threshold": 15}) is False
    assert mobile._sub_accepts(sub_delay_30, "digest", {"hour": 9}) is True
    assert mobile._sub_accepts(sub_delay_30, "digest", {"hour": 8}) is False


def test_mobile_tod_and_approach_custom_thresholds():
    now = _ts("2026-12-21T10:00:00Z")
    f = _flight()
    seen = {
        "7:gate_seen:departure": "A48",
        "7:takeoff:2026-12-21T10:00:00Z": "sent",
    }
    # ~94 nm along route, 6 nm to TOD: with a 5 NM setting it should not fire yet.
    now_before_tod = now + 850_000.0
    snap = mobile.mobile_flight(f, now_before_tod)
    ev_none = mobile._event_for_flight(snap, now_before_tod, dict(seen), options={"tod10": [5]})
    assert ev_none is None or ev_none[1]["kind"] != "tod10"
    ev_20 = mobile._event_for_flight(snap, now_before_tod, dict(seen), options={"tod10": [20]})
    assert ev_20 is not None and ev_20[1]["kind"] == "tod10" and ev_20[1]["threshold"] == 20
    assert ev_20[1]["title"] == "20 NM from TOD"

    # Approach notifications were removed: no alert 19 minutes before landing.
    snap_app = {**snap, "forecast": {**snap["forecast"], "todPassed": True}}
    seen_app = {**seen, "7:tod:2026-12-21T10:00:00Z": "sent"}
    now_app = now + 19 * 60_000
    ev_app = mobile._event_for_flight(snap_app, now_app, seen_app)
    assert ev_app is None or ev_app[1]["kind"] != "approach"


def test_mobile_rotation_alert_only_when_previous_flight_airborne():
    now = _ts("2026-12-21T10:20:00Z")

    def pair(prev_track_status):
        prev = _flight(
            id=8, flight_number="LX2819", status="live",
            etd_utc="2026-12-21T09:40:00Z", eta_utc="2026-12-21T10:50:00Z",
            timing={"code": "delayed", "label": "DELAYED", "delay_min": 35},
            track={"status": prev_track_status, "position": {}},
            ofp_plan=None, pilot={"id": "pilot-a", "name": "Alice"},
        )
        prev["aircraft"] = {"reg": "HB-JLQ", "type_icao": "A320"}
        nxt = _flight(
            id=9, flight_number="LX2820", status="upcoming",
            etd_utc="2026-12-21T12:00:00Z", eta_utc="2026-12-21T13:00:00Z",
            timing={"code": "on_time", "label": "ON TIME", "delay_min": 0},
            track={"status": "scheduled", "position": {}}, ofp_plan=None,
            pilot={"id": "pilot-b", "name": "Bob"},
        )
        nxt["aircraft"] = {"reg": "HB-JLQ", "type_icao": "A320"}
        snap_prev = {**mobile.mobile_flight(prev, now), "status": "live"}
        snap_prev["track"]["status"] = prev_track_status
        snap_prev["timing"] = {"code": "delayed", "label": "DELAYED", "delay_min": 35}
        return snap_prev, mobile.mobile_flight(nxt, now)

    opts = {"aircraft": [15], "departure": [], "delay": [999], "digest": []}
    from app.db import session

    for status in ("scheduled", "boarding", "taxi"):
        snap_prev, snap_nxt = pair(status)
        with session() as conn:
            mobile._save_json(conn, mobile.NOTIFIED_KEY, {f"{snap_nxt['id']}:gate_seen:departure": "A48"})
            conn.commit()
            due, _ = mobile.due_notifications(
                conn, [snap_prev, snap_nxt], now, "pilot-b", options=opts
            )
            conn.execute("DELETE FROM settings WHERE key = ?", (mobile.NOTIFIED_KEY,))
            conn.commit()
        assert not [p for _, p in due if p.get("kind") == "aircraft"], status
    snap_prev, snap_nxt = pair("airborne")
    with session() as conn:
        mobile._save_json(conn, mobile.NOTIFIED_KEY, {f"{snap_nxt['id']}:gate_seen:departure": "A48"})
        conn.commit()
        due_air, _ = mobile.due_notifications(
            conn, [snap_prev, snap_nxt], now, "pilot-b", options=opts
        )
        conn.execute("DELETE FROM settings WHERE key = ?", (mobile.NOTIFIED_KEY,))
        conn.commit()
    assert [p for _, p in due_air if p.get("kind") == "aircraft"]


def test_mobile_aircraft_rotation_delay_notifies_other_pilot():
    now = _ts("2026-12-21T10:20:00Z")
    # Pilot A's live flight is running 35 minutes late on HB-JLQ.
    prev = _flight(
        id=8,
        flight_number="LX2819",
        status="live",
        etd_utc="2026-12-21T09:40:00Z",
        eta_utc="2026-12-21T10:50:00Z",
        timing={"code": "delayed", "label": "DELAYED", "delay_min": 35},
        pilot={"id": "pilot-a", "name": "Alice"},
    )
    prev["aircraft"] = {"reg": "HB-JLQ", "type_icao": "A320"}
    # Pilot B is scheduled next on the same registration and does not own the previous flight.
    nxt = _flight(
        id=9,
        flight_number="LX2820",
        status="upcoming",
        etd_utc="2026-12-21T12:00:00Z",
        eta_utc="2026-12-21T13:00:00Z",
        timing={"code": "on_time", "label": "ON TIME", "delay_min": 0},
        track={"status": "scheduled", "position": {}},
        ofp_plan=None,
        pilot={"id": "pilot-b", "name": "Bob"},
    )
    nxt["aircraft"] = {"reg": "HB-JLQ", "type_icao": "A320"}
    snaps = [mobile.mobile_flight(prev, now), mobile.mobile_flight(nxt, now)]
    opts = {"aircraft": [15], "departure": [], "delay": [999], "digest": []}
    from app.db import session

    with session() as conn:
        mobile._save_json(conn, mobile.NOTIFIED_KEY, {"9:gate_seen:departure": "A48"})
        conn.commit()
        due, notified = mobile.due_notifications(conn, snaps, now, "pilot-b", options=opts)
    aircraft_events = [p for _, p in due if p.get("kind") == "aircraft"]
    assert aircraft_events, due
    payload = aircraft_events[0]
    assert payload["title"] == "HB-JLQ running late"
    assert payload["body"] == (
        "HB-JLQ is running late and will have a delay of about 35 minutes. "
        "The next flight operating as LX2820 to GVA with ETD 12:00Z may be affected."
    )
    assert payload["flight_id"] == 9
    # Pilot A's own late flight is filtered out for pilot B; the rotation event is for B.
    assert all(p.get("flight_id") != 8 for _, p in due)
    # Below the configured threshold (60 min) -> no rotation alert.
    with session() as conn:
        due_high, _ = mobile.due_notifications(conn, snaps, now, "pilot-b", options={**opts, "aircraft": [60]})
        conn.execute("DELETE FROM settings WHERE key = ?", (mobile.NOTIFIED_KEY,))
        conn.commit()
    assert not [p for _, p in due_high if p.get("kind") == "aircraft"]


def test_mobile_progress_is_full_when_landed_even_if_deboarding_keeps_flight_live():
    from app.services.mobile import mobile_flight

    f = {
        "id": 99, "flight_number": "LX1165", "status": "live",
        "etd_utc": "2026-12-22T10:58:07Z", "eta_utc": "2026-12-22T11:44:07Z",
        "origin": {"icao": "EDDS", "iata": "STR", "tz": "Europe/Berlin"},
        "dest": {"icao": "LSZH", "iata": "ZRH", "tz": "Europe/Zurich"},
        "track": {
            "status": "landed", "off_utc": "2026-12-22T11:06:46Z",
            "on_utc": "2026-12-22T11:30:46Z", "in_utc": "2026-12-22T11:34:07Z",
            "position": {"lat": 47.454, "lon": 8.559, "on_ground": 1, "alt_ft": 1408},
        },
        "ofp_plan": {"fixes": [
            {"id": "EDDS", "lat": 48.69, "lon": 9.22, "d": 0, "t": 0},
            {"id": "LSZH", "lat": 47.46, "lon": 8.55, "d": 133, "t": 1995},
        ]},
    }
    mf = mobile_flight(f, 1797939000000.0)
    assert mf["status"] == "live"
    assert mf["progress"] == 1.0
    assert mf["forecast"]["completed"] is True
    assert mf["forecast"]["totalNm"] == 133


def test_elevatex_user_state_can_match_when_sim_registration_differs():
    from app.tracking.elevatex import normalize_payload

    payload = [{
        "userId": "uid-1",
        "user": {"userId": "uid-1", "username": "SierraEcho_"},
        "aircraftRegistration": "HB-JCS",
        "callsign": "SWR3AG",
        "flightNumber": "LX758",
        "completed": False,
        "aobt": "2027-06-15T04:30:00Z",
        "atot": "2027-06-15T04:45:00Z",
        "position": {
            "latitude": 47.37, "longitude": 7.65, "altitude": 6500.0,
            "groundSpeed": 170.0, "verticalSpeed": 0, "heading": 300.0,
        },
    }]
    states = normalize_payload(
        payload, {"reg": "HB-JCO"}, "SierraEcho_", allow_reg_mismatch=True
    )
    assert len(states) == 1
    assert states[0].reg == "HB-JCS"
    assert states[0].flight_number == "LX758"
    assert states[0].alt_ft and states[0].ground_speed_kt
    assert normalize_payload(payload, {"reg": "HB-JCO"}, "someone_else") == []


def test_mobile_forecast_uses_live_distance_speed_not_stale_eibt():
    f = _flight()
    now = _ts("2026-12-21T10:20:00Z")
    f["track"] = {
        "status": "airborne",
        "off_utc": "2026-12-21T10:00:00Z",
        "position": {
            "lat": 47.0, "lon": 6.11, "alt_ft": 30000, "gs_kt": 360,
            "est_in_utc": "2026-12-21T10:10:00Z",
            "est_on_utc": "2026-12-21T10:00:00Z",
        },
    }
    fc = mobile.flight_forecast(f, now)
    assert fc["etaSource"] == "live"
    assert fc["landingMs"] > now
    minutes_to_landing = (fc["landingMs"] - now) / 60000.0
    # Direct distance / ACTUAL live ground speed: ~7.6 min. As live speed drops in the
    # approach, this ETE automatically extends.
    assert 7.0 < minutes_to_landing < 8.5
    assert fc["etaMs"] > now


def test_aircraft_rotation_requires_a_next_flight_on_same_aircraft():
    now = _ts("2026-12-21T10:20:00Z")
    prev = _flight(
        id=18,
        flight_number="LX2819",
        status="live",
        etd_utc="2026-12-21T09:40:00Z",
        eta_utc="2026-12-21T10:50:00Z",
        timing={"code": "delayed", "label": "DELAYED", "delay_min": 35},
        pilot={"id": "pilot-a", "name": "Alice"},
    )
    snaps = [mobile.mobile_flight(prev, now)]
    opts = {"aircraft": [15], "departure": [], "delay": [999], "digest": [], "tod10": []}
    from app.db import session

    with session() as conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (mobile.NOTIFIED_KEY,))
        conn.commit()
        due, _ = mobile.due_notifications(conn, snaps, now, "pilot-a", options=opts)
        conn.execute("DELETE FROM settings WHERE key = ?", (mobile.NOTIFIED_KEY,))
        conn.commit()
    assert not [p for _, p in due if p.get("kind") == "aircraft"]


def test_sustained_vertical_trend_requires_history_window():
    from app.db import session
    from app.services import flights as flights_service
    from app.services.times import iso, now_utc
    from datetime import timedelta

    now = now_utc()
    fid = 987654
    with session() as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("DELETE FROM track_snapshot WHERE flight_id = ?", (fid,))
        rows = [
            (now - timedelta(seconds=40), 30000.0),
            (now - timedelta(seconds=20), 30200.0),
            (now, 30400.0),
        ]
        for at, alt in rows:
            conn.execute(
                "INSERT INTO track_snapshot (flight_id, source, observed_at, alt_ft) VALUES (?, ?, ?, ?)",
                (fid, "test", iso(at), alt),
            )
        conn.commit()
        assert flights_service._sustained_vertical_trend(conn, fid, now) == "climb"
        # A single spike / short window is not a sustained trend.
        conn.execute("DELETE FROM track_snapshot WHERE flight_id = ?", (fid,))
        conn.execute(
            "INSERT INTO track_snapshot (flight_id, source, observed_at, alt_ft) VALUES (?, ?, ?, ?)",
            (fid, "test", iso(now - timedelta(seconds=5)), 30400.0),
        )
        conn.execute(
            "INSERT INTO track_snapshot (flight_id, source, observed_at, alt_ft) VALUES (?, ?, ?, ?)",
            (fid, "test", iso(now), 30300.0),
        )
        conn.commit()
        assert flights_service._sustained_vertical_trend(conn, fid, now) == ""
        # Sustained descent over the ~45 s window.
        conn.execute("DELETE FROM track_snapshot WHERE flight_id = ?", (fid,))
        for at, alt in [
            (now - timedelta(seconds=40), 30400.0),
            (now - timedelta(seconds=20), 30200.0),
            (now, 30000.0),
        ]:
            conn.execute(
                "INSERT INTO track_snapshot (flight_id, source, observed_at, alt_ft) VALUES (?, ?, ?, ?)",
                (fid, "test", iso(at), alt),
            )
        conn.commit()
        assert flights_service._sustained_vertical_trend(conn, fid, now) == "descent"
        conn.execute("DELETE FROM track_snapshot WHERE flight_id = ?", (fid,))
        conn.commit()


def test_mobile_pilot_week_stats_for_welcome_hero():
    from app.db import session
    from datetime import datetime, timezone

    now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)  # Wednesday
    items = [
        {
            "status": "completed",
            "pilot": {"id": "pilot-a"},
            "pax": 150,
            "distance_nm": 500,
            "fuel_burn_kg": 3000,
            "block_min": 75,
            "ofp_plan": {"briefing": {"weights": {"payload": 14000}}},
            "track": {
                "out_utc": "2026-12-22T10:00:00Z",
                "in_utc": "2026-12-22T11:15:00Z",
            },
        },
        {
            "status": "completed",
            "pilot": {"id": "pilot-a"},
            "pax": 100,
            "distance_nm": 300,
            "fuel_burn_kg": 2000,
            "block_min": 60,
            "track": {"out_utc": "2026-12-14T10:00:00Z", "in_utc": "2026-12-14T11:00:00Z"},
        },
        {
            "status": "completed",
            "pilot": {"id": "pilot-b"},
            "pax": 900,
            "distance_nm": 900,
            "fuel_burn_kg": 9000,
            "block_min": 300,
            "track": {"out_utc": "2026-12-22T10:00:00Z", "in_utc": "2026-12-22T15:00:00Z"},
        },
    ]
    with session() as conn:
        stats = mobile._pilot_stats(conn, items, "pilot-a", now)
    assert stats["pax"] == 150
    assert stats["dist"] == 500
    assert stats["fuel"] == 3000
    assert stats["cargo"] == 14000
    assert stats["hours"] == 1.3
    assert stats["flights"] == 1


def test_gate_change_notifies_live_deboarding_but_not_completed():
    now = _ts("2026-12-21T11:00:00Z")
    # Live flight parked at the stand for deboarding: a gate change must still alert.
    f = _flight(
        status="live",
        track={
            "status": "in_block",
            "on_utc": "2026-12-21T10:50:00Z",
            "in_utc": "2026-12-21T10:55:00Z",
            "deboarding_required": True,
        },
    )
    snap = mobile.mobile_flight(f, now)
    snap["gates"] = {"departure": "A48", "arrival": "B12"}
    seen = {
        "7:gate_seen:departure": "A48",
        "7:gate_seen:arrival": "B10",
        f"7:landed:{f['track']['on_utc']}": "sent",
    }
    ev = mobile._event_for_flight(snap, now, seen)
    assert ev is not None
    assert ev[1]["kind"] == "gate" and ev[1]["title"] == "Gate changed"
    assert ev[1]["body"] == "The gate for flight LX123 has changed. The new gate is gate B12."
    # Completed flights stay terminal: no gate alerts afterwards.
    done = {**snap, "status": "completed"}
    assert mobile._event_for_flight(done, now, seen) is None


def test_mobile_forecast_takeoff_climb_does_not_balloon_eta():
    f = _flight()
    now = _ts("2026-12-21T10:01:00Z")
    f["track"] = {
        "status": "airborne",
        "off_utc": "2026-12-21T10:00:00Z",
        "position": {
            "lat": 47.46, "lon": 8.55, "gs_kt": 170, "alt_ft": 2500,
            "vs_fpm": 2200, "on_ground": 0,
        },
    }
    fc = mobile.flight_forecast(f, now)
    # Raw distance/GS at 170 kt would be hours; the planned navlog profile wins during climb.
    assert fc["etaMs"] < now + 90 * 60 * 1000
    assert abs(fc["etaMs"] - _ts("2026-12-21T10:45:00Z")) <= 6 * 60 * 1000


def test_followed_friend_flight_gets_phone_notifications():
    from app.db import session, set_setting

    now = _ts("2026-12-21T10:45:00Z")
    f = _flight(status="completed")
    f["pilot"] = {"id": "other-pilot", "name": "Friend"}
    f["track"] = {
        "status": "in_block",
        "out_utc": "2026-12-21T10:00:00Z",
        "off_utc": "2026-12-21T10:10:00Z",
        "on_utc": "2026-12-21T10:38:00Z",
        "in_utc": "2026-12-21T10:42:00Z",
        "position": {},
    }
    f["gates"] = {"departure": "A48", "arrival": "B12"}
    snap = mobile.mobile_flight(f, now)
    with session() as conn:
        conn.execute("DELETE FROM settings WHERE key = 'follow_flight_id'")
        conn.commit()
        due, _ = mobile.due_notifications(conn, [snap], now, "my-uid", options={})
        assert not any(p.get("kind") == "landing" for _, p in due)
        set_setting(conn, "follow_flight_id", str(f["id"]))
        assert mobile.followed_flight_id(conn) == f["id"]
        conn.commit()
        due_followed, _ = mobile.due_notifications(conn, [snap], now, "my-uid", options={})
        assert any(p.get("kind") == "landing" for _, p in due_followed)


def test_new_news_items_trigger_phone_notification_once(monkeypatch):
    from app.db import row, session
    from app.services import mobile, news

    items = [{"link": "https://newsroom.swiss.com/en/old/", "title": "Old story", "source": "SWISS"}]
    monkeypatch.setattr(news, "items", lambda: list(items))
    with session() as conn:
        conn.execute("DELETE FROM settings WHERE key = 'mobile_news_seen'")
        conn.commit()
        # First run seeds the seen list without pushing a backlog.
        assert mobile._collect_new_news(conn) == []
        # A newly published story is detected and only once.
        items.append({"link": "https://newsroom.swiss.com/en/new/", "title": "New story", "source": "SWISS"})
        fresh = mobile._collect_new_news(conn)
        assert [f["title"] for f in fresh] == ["New story"]
        assert mobile._collect_new_news(conn) == []


def test_news_notification_pref_default_and_group():
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "news: true" in js
    assert "['news', 'Latest news'" in js


def test_broadcast_delivers_live_alerts_to_subscribed_phones_only_and_prunes_dead_ones(monkeypatch):
    # End of the live alert pipeline: a due event (e.g. 10 NM from TOD) is fanned out to the
    # Web Push subscriptions that want it, dead subscriptions (404/410) are removed, muted /
    # different-threshold devices are skipped, and the 410 device does not count as sent.
    import asyncio

    calls = []

    def fake_push_sync(subscription, payload, private_pem):
        calls.append((subscription.get("endpoint"), payload.get("kind"), payload.get("title"), private_pem))
        if subscription.get("endpoint") == "https://push.example/dead":
            return False, 410
        return True, None

    deleted = []

    async def fake_delete_event(client, row_id):
        deleted.append(row_id)

    monkeypatch.setattr(mobile, "_send_push_sync", fake_push_sync)
    monkeypatch.setattr(mobile, "_delete_event", fake_delete_event)

    def sub(sid, endpoint, prefs=None):
        return {
            "id": sid,
            "subscription": {"endpoint": endpoint, "keys": {"p256dh": "x", "auth": "y"}},
            "prefs": prefs or {},
        }

    subs = [
        sub("ok-1", "https://push.example/ok"),
        sub("dead", "https://push.example/dead"),
        sub("muted", "https://push.example/muted", {"tod10": False}),
        sub("far", "https://push.example/far", {"tod10_nm": 20}),
    ]
    payload = {"kind": "tod10", "title": "10 NM from TOD", "body": "Flight LX123 from ZRH to GVA", "threshold": 10}
    sent = asyncio.run(mobile._broadcast(None, subs, payload, "vpem"))
    assert sent == 1
    assert [(c[0], c[1]) for c in calls] == [
        ("https://push.example/ok", "tod10"),
        ("https://push.example/dead", "tod10"),
    ]
    assert deleted == ["dead"]

    # Without a VAPID private key nothing is delivered.
    assert asyncio.run(mobile._broadcast(None, subs[:1], payload, "")) == 0

    # A test push ignores notification prefs and reaches every subscribed device.
    calls.clear()
    deleted.clear()
    sent_test = asyncio.run(
        mobile._broadcast(None, [subs[0], subs[2], subs[3]], {"kind": "test", "title": "SWISS Dispatch test", "body": "..."}, "vpem")
    )
    assert sent_test == 3
    assert len(calls) == 3


def test_mobile_forecast_ignores_stale_eibt_during_initial_climb():
    # Climbing out 5 min after take-off with a stale tracker EIBT (planned from the
    # scheduled ETD). The remaining flight time must come from live position + GS, never
    # from the tracker estimate that would show only a few minutes left.
    now = _ts("2026-12-27T20:29:30Z")
    track = {
        "status": "airborne",
        "off_utc": "2026-12-27T20:24:22Z",
        "updated_at": "2026-12-27T20:29:15Z",
        "position": {
            "lat": 44.9966, "lon": 19.9050, "alt_ft": 15000, "gs_kt": 275,
            "vs_fpm": 2900, "on_ground": 0,
            "est_in_utc": "2026-12-27T20:45:00Z", "est_on_utc": "2026-12-27T20:35:00Z",
        },
    }
    # Without a navlog (great-circle fallback).
    f = _flight(
        origin={"icao": "LYBE", "iata": "BEG", "lat": 44.8184, "lon": 20.3091},
        dest={"icao": "LSZH", "iata": "ZRH", "lat": 47.4581, "lon": 8.5481},
        eta_utc="2026-12-27T22:07:54Z", ofp_plan={}, track=track,
    )
    fc = mobile.flight_forecast(f, now)
    assert fc["etaSource"] == "live"
    mins = (fc["landingMs"] - now) / 60000.0
    assert 90 < mins < 120, mins
    # With a navlog (the desktop/plan path must behave the same way).
    f2 = _flight(track=track, eta_utc="2026-12-27T20:43:00Z")
    fc2 = mobile.flight_forecast(f2, now)
    assert fc2["etaSource"] == "live"
    mins2 = (fc2["landingMs"] - now) / 60000.0
    assert mins2 > 8, mins2


def test_mobile_state_publish_throttle_skips_snapshot_hashing_when_not_due():
    rt = mobile._runtime
    saved = {k: rt.get(k) for k in ("state_sent_at", "state_sig")}
    try:
        rt["state_sent_at"] = 100.0
        rt["state_sig"] = None
        snap = {"updated_at": "x", "flights": [{"id": 1, "status": "live"}]}
        # Inside the 6 s live throttle: no publish and no signature work (empty sig).
        assert mobile._state_publish_due(snap, 102.0) == (False, "")
        # Inside the 10 s live throttle even at +7 s: still no publish.
        assert mobile._state_publish_due(snap, 107.0) == (False, "")
        # Once the throttle has passed a real signature is computed and publish is due.
        due, sig = mobile._state_publish_due(snap, 111.0)
        assert due is True and len(sig) == 40
    finally:
        for k, v in saved.items():
            rt[k] = v

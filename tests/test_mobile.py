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
        assert info["configured"] is False  # tests have no Supabase service key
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
    assert payload["body"].startswith("LX123 ZRH -> GVA")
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
    assert payload["title"] == "Departure in 25 min"
    assert "Gate A48" in payload["body"]
    # Already sent -> silent.
    assert mobile._event_for_flight(snap, now - 25 * 60_000, {**seen, key: "sent"}) is None
    # 5 minutes before ETD -> 10-minute reminder.
    snap2 = mobile.mobile_flight(upcoming, now - 5 * 60_000)
    _, payload2 = mobile._event_for_flight(snap2, now - 5 * 60_000, {**seen, key: "sent"})
    assert payload2["tag"].endswith(":dep10")
    # After ETD -> no negative-countdown departure alert.
    snap3 = mobile.mobile_flight(upcoming, now + 2 * 60_000)
    assert mobile._event_for_flight(snap3, now + 2 * 60_000, dict(seen)) is None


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
    assert payload["kind"] == "gate" and "Departure gate assigned A48" == payload["title"]
    # Gate changed -> new event; same gate after seen -> no gate event.
    snap_changed = {**snap, "gates": {"departure": "B12", "arrival": None}}
    ev2 = mobile._event_for_flight(snap_changed, now, {"7:gate_seen:departure": "A48"})
    assert ev2 is not None and "changed to B12" in ev2[1]["title"]

    # Delay >= 15 min.
    delayed = {**snap, "timing": {"code": "delayed", "label": "DELAYED", "delay_min": 25}}
    ev3 = mobile._event_for_flight(delayed, now, dict(base_seen))
    assert ev3 is not None and ev3[1]["kind"] == "delay" and ev3[1]["title"] == "Flight delayed +25 min"

    # GSX boarding / pushback before off-blocks.
    pre = mobile.mobile_flight(_flight(status="upcoming", track={"status": "scheduled", "position": {}}, ofp_plan=None), now)
    ev4 = mobile._event_for_flight(pre, now, dict(base_seen), gsx={"available": True, "phase": "Boarding", "airport": {"icao": "LSZH"}})
    assert ev4 is not None and ev4[1]["kind"] == "boarding" and ev4[1]["title"] == "Boarding started"
    ev5 = mobile._event_for_flight(pre, now, dict(base_seen), gsx={"available": True, "phase": "Pushback", "airport": {"icao": "LSZH"}})
    assert ev5 is not None and ev5[1]["title"] == "Pushback started"

    # Takeoff.
    ev6 = mobile._event_for_flight(snap, now, dict(base_seen))
    assert ev6 is not None and ev6[1]["kind"] == "takeoff" and ev6[1]["title"].startswith("Airborne")

    # Approach soon (about 20 min to landing) and TOD seen.
    snap_app = {**snap, "forecast": {**snap["forecast"], "todPassed": True}}
    now_app = now + 10 * 60_000
    seen = {**base_seen, f"7:takeoff:{snap['track']['off_utc']}": "sent", "7:tod:2026-12-21T10:00:00Z": "sent"}
    ev7 = mobile._event_for_flight(snap_app, now_app, seen)
    assert ev7 is not None and ev7[1]["kind"] == "approach" and "Approach soon" in ev7[1]["title"]

    # Landed and on blocks (completed flight still gets arrival alerts).
    landed = {**snap, "status": "completed", "track": {**snap["track"], "on_utc": "2026-12-21T10:38:00Z", "in_utc": "2026-12-21T10:43:00Z", "status": "in_block"}}
    ev8 = mobile._event_for_flight(landed, now, {})
    assert ev8 is not None and ev8[1]["kind"] == "landing" and ev8[1]["title"] == "Landed at GVA"
    ev9 = mobile._event_for_flight(landed, now, {ev8[0]: "sent"})
    assert ev9 is not None and ev9[1]["kind"] == "landing" and ev9[1]["title"].startswith("On blocks")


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

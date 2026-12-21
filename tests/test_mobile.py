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

    event = mobile._event_for_flight(snap, now_before_tod, {})
    assert event is not None
    key, payload = event
    assert payload["kind"] == "tod10" and payload["title"] == "10 NM from TOD"
    assert payload["body"].startswith("LX123 ZRH -> GVA")
    # Already notified -> no duplicate.
    assert mobile._event_for_flight(snap, now_before_tod, {key: "sent"}) is None

    # 10 minutes later: TOD passed -> descent alert.
    now_after_tod = _ts("2026-12-21T10:00:00Z") + 920_000.0
    snap2 = mobile.mobile_flight(f, now_after_tod)
    assert snap2["forecast"]["todPassed"] is True
    event2 = mobile._event_for_flight(snap2, now_after_tod, {key: "sent"})
    assert event2 is not None
    _, payload2 = event2
    assert payload2["kind"] == "tod" and payload2["title"].startswith("TOD reached")

    # Completed flights produce no alerts.
    done = mobile.mobile_flight(_flight(status="completed"), now_after_tod)
    assert mobile._event_for_flight(done, now_after_tod, {}) is None


def test_mobile_departure_reminders_thresholds():
    upcoming = _flight(
        status="upcoming",
        track={"status": "scheduled", "position": {}},
        ofp_plan=None,
    )
    now = _ts("2026-12-21T10:00:00Z")
    # 25 minutes before ETD -> the 30-minute reminder (not 60).
    snap = mobile.mobile_flight(upcoming, now - 25 * 60_000)
    event = mobile._event_for_flight(snap, now - 25 * 60_000, {})
    assert event is not None
    key, payload = event
    assert payload["kind"] == "departure" and payload["tag"].endswith(":dep30")
    assert payload["title"] == "Departure in 25 min"
    assert "Gate A48" in payload["body"]
    # Already sent -> silent.
    assert mobile._event_for_flight(snap, now - 25 * 60_000, {key: "sent"}) is None
    # 5 minutes before ETD -> 10-minute reminder.
    snap2 = mobile.mobile_flight(upcoming, now - 5 * 60_000)
    _, payload2 = mobile._event_for_flight(snap2, now - 5 * 60_000, {key: "sent"})
    assert payload2["tag"].endswith(":dep10")
    # After ETD -> no negative-countdown departure alert.
    snap3 = mobile.mobile_flight(upcoming, now + 2 * 60_000)
    assert mobile._event_for_flight(snap3, now + 2 * 60_000, {}) is None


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

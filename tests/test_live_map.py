from fastapi.testclient import TestClient

from app.main import app
from app.services import live_map as live_map_service


ELEVATEX_SAMPLE = [
    {
        "id": "e1", "callsign": "SWR14", "flightNumber": "LX14",
        "aircraftRegistration": "HB-JNE", "aircraftIcao": "B77W",
        "simulator": "MSFS2024", "user": {"username": "SierraEcho_"},
        "origin": {"icao": "LSZH", "iata": "ZRH", "name": "Zurich",
                   "municipality": "Zurich", "latitude": 47.46, "longitude": 8.55},
        "destination": {"icao": "KJFK", "iata": "JFK", "name": "Kennedy",
                        "municipality": "New York", "latitude": 40.64, "longitude": -73.78},
        "aobt": "2026-12-21T01:00:00Z", "atot": "2026-12-21T01:10:00Z",
        "position": {"latitude": 50.0, "longitude": -10.0, "altitude": 10000.0,
                     "groundSpeed": 240.0, "heading": 270.0, "verticalSpeed": 0.0},
        "atcRoute": "LSZH/28 DEGE5L DCT KJFK/22L",
        "updatedAt": "2026-12-21T03:00:00Z",
    },
    {
        "id": "e2", "callsign": "CANCELLED", "cancelled": True,
        "position": {"latitude": 50.0, "longitude": 10.0},
    },
    {"id": "e3", "callsign": "NO_POSITION", "position": {}},
]

VOLANTA_SAMPLE = [
    {
        "id": "v1", "callsign": "NSZ2084", "flightNumber": "D82084",
        "originIcao": "ENGM", "destinationIcao": "EFHK", "aircraftIcao": "B738",
        "aircraftRegistration": "LN-ENR", "networkUserName": "d.jansen",
        "simulatorAbbreviation": "msfs24", "atcRoute": "ENGM/19R DCT EFHK/15",
        "position": {"latitude": 60.19, "longitude": 11.1, "altitude": 32000,
                     "groundSpeed": 430, "headingTrue": 196.0, "onGround": False,
                     "time": "2026-12-21T11:35:02Z"},
    },
    {
        "id": "v2", "originIcao": "LSZH", "position": {
            "latitude": 47.46, "longitude": 8.55, "altitude": 1400,
            "groundSpeed": 0, "onGround": True},
    },
]


def test_normalize_elevatex_and_volanta_build_map_records():
    airports = {
        "ENGM": {"icao": "ENGM", "iata": "OSL", "name": "Gardermoen", "city": "Oslo",
                 "lat": 60.19, "lon": 11.1},
        "EFHK": {"icao": "EFHK", "iata": "HEL", "name": "Vantaa", "city": "Helsinki",
                 "lat": 60.32, "lon": 24.96},
        "LSZH": {"icao": "LSZH", "iata": "ZRH", "name": "Zurich", "city": "Zurich",
                 "lat": 47.46, "lon": 8.55},
    }
    el = live_map_service.normalize_elevatex(ELEVATEX_SAMPLE, airports)
    assert len(el) == 1
    item = el[0]
    assert item["source"] == "elevatex" and item["flight"] == "LX14" and item["reg"] == "HB-JNE"
    assert item["alt_ft"] == 32808 and item["gs_kt"] == 467
    assert item["on_ground"] is False and item["pilot"] == "SierraEcho_"
    assert item["origin"]["icao"] == "LSZH" and item["origin"]["lat"] == 47.46
    assert item["dest"]["icao"] == "KJFK" and item["dest"]["iata"] == "JFK"
    assert "DEGE5L" in item["route"]

    va = live_map_service.normalize_volanta(VOLANTA_SAMPLE, airports)
    assert len(va) == 2
    air = va[0]
    assert air["source"] == "volanta" and air["on_ground"] is False
    assert air["alt_ft"] == 32000 and air["gs_kt"] == 430 and air["heading"] == 196.0
    assert air["origin"]["iata"] == "OSL" and air["origin"]["lat"] == 60.19
    assert air["dest"]["iata"] == "HEL" and air["dest"]["lon"] == 24.96
    ground = va[1]
    assert ground["on_ground"] is True and ground["dest"] is None
    assert ground["origin"]["lat"] == 47.46


def test_live_map_endpoint_merges_sources_caches_and_keeps_last_good(monkeypatch):
    live_map_service.clear_cache()
    calls = {"elevatex": 0, "volanta": 0}
    state = {"fail_volanta": False}

    async def fake_elevatex(conn):
        calls["elevatex"] += 1
        return ELEVATEX_SAMPLE

    async def fake_volanta(conn):
        calls["volanta"] += 1
        if state["fail_volanta"]:
            raise RuntimeError("Volanta down")
        return VOLANTA_SAMPLE

    monkeypatch.setattr(live_map_service, "fetch_elevatex", fake_elevatex)
    monkeypatch.setattr(live_map_service, "fetch_volanta", fake_volanta)

    with TestClient(app) as client:
        first = client.get("/api/live-map")
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["cached"] is False
        assert body["counts"] == {"total": 3, "airborne": 2, "elevatex": 1, "volanta": 2}
        assert body["sources"]["elevatex"]["ok"] is True
        assert body["sources"]["volanta"]["ok"] is True
        # Airborne aircraft are listed first so the map draws them on top.
        assert body["aircraft"][0]["on_ground"] is False
        assert any(a["flight"] == "LX14" and a["dest"]["iata"] == "JFK" for a in body["aircraft"])

        # Second call is served from the short cache.
        again = client.get("/api/live-map").json()
        assert again["cached"] is True and calls == {"elevatex": 1, "volanta": 1}

        # refresh=true fetches again; a failing source keeps its last good snapshot.
        state["fail_volanta"] = True
        refreshed = client.get("/api/live-map?refresh=true").json()
        assert calls == {"elevatex": 2, "volanta": 2}
        assert refreshed["sources"]["volanta"]["ok"] is False
        assert refreshed["sources"]["volanta"]["stale"] is True
        assert "Volanta down" in refreshed["sources"]["volanta"]["error"]
        assert refreshed["counts"]["volanta"] == 2
        assert refreshed["counts"]["elevatex"] == 1

        # When only required fields are available, records still serialize.
        state["fail_volanta"] = False
        ok = client.get("/api/live-map?refresh=true").json()
        assert ok["sources"]["volanta"]["ok"] is True and ok["counts"]["total"] == 3
    live_map_service.clear_cache()

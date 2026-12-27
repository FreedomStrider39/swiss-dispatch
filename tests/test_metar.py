from fastapi.testclient import TestClient

from app.main import app
from app.services import metar as metar_service

LSZH_ITEM = {
    "icaoId": "LSZH",
    "reportTime": "2026-12-20T00:00:00.000Z",
    "temp": 4,
    "dewp": 4,
    "wdir": 130,
    "wspd": 5,
    "visib": 4.97,
    "altim": 996,
    "rawOb": "METAR LSZH 192350Z AUTO 13005KT 8000 FEW042 04/04 Q0996 TEMPO SHRA",
    "cover": "FEW",
    "clouds": [{"cover": "FEW", "base": 4200}],
    "fltCat": "MVFR",
}


class _FakeResponse:
    status_code = 200
    text = ""

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _FakeClient:
    last_params: dict = {}

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, params=None, headers=None):
        _FakeClient.last_params = dict(params or {})
        return _FakeResponse([LSZH_ITEM])


def test_metar_endpoint_returns_weather_summary(monkeypatch):
    metar_service._cache.clear()
    monkeypatch.setattr(metar_service.httpx, "AsyncClient", _FakeClient)
    try:
        with TestClient(app) as client:
            data = client.get("/api/metar?force=true").json()
    finally:
        metar_service._cache.clear()

    assert _FakeClient.last_params["ids"] == "LSZH"
    assert data["raw"] == LSZH_ITEM["rawOb"]
    assert data["station"] == "LSZH"
    weather = data["weather"]
    assert weather["condition"] == "partly_cloudy"
    assert weather["label"] == "Partly cloudy"
    assert weather["temperature_c"] == 4
    assert weather["dewpoint_c"] == 4
    assert weather["humidity_pct"] == 100
    assert weather["wind_dir"] == 130
    assert weather["wind_speed_kt"] == 5
    assert weather["wind_gust_kt"] is None
    assert weather["visibility_km"] == 8
    assert weather["qnh_hpa"] == 996
    assert weather["clouds"] == [{"cover": "FEW", "base_ft": 4200}]
    assert weather["flight_category"] == "MVFR"
    # TEMPO SHRA is a temporary forecast group and must not drive the icon.
    assert weather["phenomena"] == []


def test_metar_weather_parses_raw_fallbacks_and_conditions():
    thunder = metar_service.parse_weather(
        {},
        "METAR LSZH 200020Z 24012G25KT 3000 +TSRA BKN020CB 18/16 Q1008",
    )
    assert thunder["condition"] == "thunderstorm"
    assert thunder["temperature_c"] == 18 and thunder["dewpoint_c"] == 16
    assert thunder["wind_dir"] == 240 and thunder["wind_speed_kt"] == 12
    assert thunder["wind_gust_kt"] == 25
    assert thunder["visibility_km"] == 3
    assert thunder["qnh_hpa"] == 1008
    assert thunder["clouds"] == [{"cover": "BKN", "base_ft": 2000}]
    assert thunder["flight_category"] == "IFR"

    snow = metar_service.parse_weather(
        {},
        "METAR LSZH 200020Z 02008KT 1200 R14/1500N -SN BKN004 M02/M03 Q1015",
    )
    assert snow["condition"] == "snow"
    assert snow["temperature_c"] == -2 and snow["dewpoint_c"] == -3
    assert snow["visibility_km"] == 1.2
    assert snow["qnh_hpa"] == 1015
    assert snow["flight_category"] == "LIFR"

    fog = metar_service.parse_weather(
        {},
        "METAR LSZH 200020Z 00000KT 0300 FG VV002 02/02 Q1020",
    )
    assert fog["condition"] == "fog"
    assert fog["wind_dir"] == 0 and fog["wind_speed_kt"] == 0
    assert fog["visibility_km"] == 0.3
    assert fog["clouds"] == [{"cover": "VV", "base_ft": 200}]

    clear = metar_service.parse_weather(
        {},
        "METAR LSZH 200020Z 25004KT CAVOK 12/05 Q1025",
    )
    assert clear["condition"] == "clear"
    assert clear["visibility_km"] == 10.0
    assert clear["clouds"] == []
    assert clear["flight_category"] == "VFR"

    variable = metar_service.parse_weather(
        {},
        "METAR LSZH 200020Z VRB03KT 9999 SCT030 20/10 Q1013",
    )
    assert variable["wind_dir"] == "VRB" and variable["wind_speed_kt"] == 3
    assert variable["visibility_km"] == 10.0
    assert variable["condition"] == "partly_cloudy"

    rain = metar_service.parse_weather(
        {
            "temp": 9,
            "dewp": 8,
            "wdir": 290,
            "wspd": 14,
            "visib": 3.1,
            "altim": 1003,
            "cover": "OVC",
            "clouds": [{"cover": "OVC", "base": 900}],
            "rawOb": "METAR LSZH 200020Z 29014KT 5000 -RA OVC009 09/08 Q1003",
        },
        "METAR LSZH 200020Z 29014KT 5000 -RA OVC009 09/08 Q1003",
    )
    assert rain["condition"] == "rain"
    assert rain["visibility_km"] == 4.99
    assert rain["flight_category"] == "IFR"  # ceiling 900 ft
    assert rain["clouds"] == [{"cover": "OVC", "base_ft": 900}]



def test_metar_cold_start_uses_persisted_last_known_report_then_refreshes(monkeypatch, tmp_path):
    # App just launched / updated: the in-memory cache is empty. The last persisted report is
    # served instantly (stale) while a background refresh runs, so a slow aviationweather.gov
    # never turns the home base into "Weather unavailable".
    import asyncio

    monkeypatch.setattr(metar_service.config, "DB_PATH", tmp_path / "dispatch.db")
    metar_service._cache.clear()
    metar_service._refreshing.discard("LSZH")
    metar_service._last_attempt.pop("LSZH", None)
    good = metar_service._from_item(LSZH_ITEM, "LSZH")
    metar_service._write_persisted("LSZH", good)
    calls = []

    async def fake_remote(station, cached):
        calls.append((station, bool(cached and cached.get("weather"))))
        return {**good, "daily": [], "stale": False}

    monkeypatch.setattr(metar_service, "_load_metar_remote", fake_remote)

    async def run():
        data = await metar_service.fetch_metar("LSZH")
        await asyncio.sleep(0.05)
        return data

    try:
        data = asyncio.run(run())
        assert data["weather"]["condition"] == "partly_cloudy"
        assert data["stale"] is True
        assert calls and calls[0] == ("LSZH", True)
    finally:
        metar_service._cache.clear()
        metar_service._refreshing.discard("LSZH")
        metar_service._last_attempt.pop("LSZH", None)


def test_metar_remote_failure_falls_back_to_last_known_instead_of_unavailable(monkeypatch, tmp_path):
    import asyncio

    import httpx

    monkeypatch.setattr(metar_service.config, "DB_PATH", tmp_path / "dispatch.db")
    metar_service._cache.clear()
    metar_service._write_persisted("LSZH", metar_service._from_item(LSZH_ITEM, "LSZH"))

    class BoomClient(_FakeClient):
        async def get(self, url, params=None, headers=None):
            raise httpx.ConnectTimeout("timed out")

    monkeypatch.setattr(metar_service.httpx, "AsyncClient", BoomClient)
    try:
        data = asyncio.run(metar_service.fetch_metar("LSZH", force=True))
    finally:
        metar_service._cache.clear()
    assert data["weather"]["condition"] == "partly_cloudy"
    assert data["stale"] is True
    assert "refresh failed" in (data.get("error") or "")

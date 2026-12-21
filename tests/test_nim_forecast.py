import asyncio
import json
from datetime import datetime, timezone

from app.services import assistant, nim_forecast
from app.services import settings as runtime_settings


def _ts(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000.0


def test_nim_parse_review_clamps_and_handles_fences():
    content = "```json\n" + json.dumps({
        "eta_adjustment_min": 99,
        "tod_adjustment_min": -99,
        "confidence": "HIGH",
        "summary": "Stronger headwind than planned on the remaining legs.",
        "factors": ["wind", "METAR", 123, "extra", "too many"],
    }) + "\n```"
    review = nim_forecast._parse_review(content, "test-model")
    assert review is not None
    assert review["eta_adjustment_min"] == nim_forecast.ETA_MAX_ADJ_MIN
    assert review["tod_adjustment_min"] == -nim_forecast.TOD_MAX_ADJ_MIN
    assert review["confidence"] == "high"
    assert len(review["factors"]) == 4
    assert review["model"] == "test-model"
    assert nim_forecast._parse_review("not json at all", "m") is None
    assert nim_forecast._parse_review("{broken", "m") is None


def test_nim_apply_review_bounded_and_confidence_scaled():
    now = _ts("2026-12-21T10:15:00Z")
    fc = {
        "completed": False, "etaSource": "live",
        "etaMs": _ts("2026-12-21T11:00:00Z"),
        "todMs": _ts("2026-12-21T10:35:00Z"),
        "todPassed": False, "taxiInMin": 5.0, "eteMin": 45.0, "todInMin": 20.0,
    }
    review = {
        "eta_adjustment_min": 4.0, "tod_adjustment_min": -2.0,
        "confidence": "medium", "summary": "Weather at destination may add holding.",
        "factors": ["destination METAR"], "model": "m", "reviewed_at": "2026-12-21T10:15:00Z",
    }
    nim_forecast.apply_review_to_forecast(fc, review, now)
    assert fc["aiAssisted"] is True
    assert fc["aiReview"]["confidence"] == "medium"
    # Medium confidence scales by 0.75 -> ETA +3 min, TOD -1.5 min.
    assert abs(fc["aiEtaAdjustmentMin"] - 3.0) < 1e-6
    assert abs(fc["aiTodAdjustmentMin"] - (-1.5)) < 1e-6
    assert abs(fc["etaMs"] - _ts("2026-12-21T11:03:00Z")) < 1000
    assert abs(fc["todMs"] - _ts("2026-12-21T10:33:30Z")) < 1000
    assert abs(fc["eteMin"] - 48.0) < 0.01
    assert abs(fc["landingMs"] - _ts("2026-12-21T10:58:00Z")) < 1000

    # Low confidence never changes the numbers.
    fc2 = {
        "completed": False, "etaSource": "live",
        "etaMs": _ts("2026-12-21T11:00:00Z"), "todMs": _ts("2026-12-21T10:35:00Z"),
        "todPassed": False, "taxiInMin": 5.0, "eteMin": 45.0, "todInMin": 20.0,
    }
    nim_forecast.apply_review_to_forecast(fc2, {**review, "confidence": "low"}, now)
    assert fc2["aiAssisted"] is False
    assert fc2["etaMs"] == _ts("2026-12-21T11:00:00Z")
    assert fc2["todMs"] == _ts("2026-12-21T10:35:00Z")

    # Passed TOD is never moved; completed flights are not adjusted.
    fc3 = {"completed": False, "etaSource": "live", "etaMs": _ts("2026-12-21T11:00:00Z"), "todMs": now, "todPassed": True}
    nim_forecast.apply_review_to_forecast(fc3, review, now)
    assert fc3["todMs"] == now
    fc4 = {"completed": True, "etaSource": "actual", "etaMs": now, "todMs": now}
    nim_forecast.apply_review_to_forecast(fc4, review, now)
    assert fc4["aiAssisted"] is False


def test_nim_review_flight_mocked(monkeypatch):
    nim_forecast._CACHE.clear()
    flight = {
        "id": 501, "flight_number": "LX900", "status": "live",
        "origin": {"icao": "LSZH"}, "dest": {"icao": "LSGG"},
        "etd_utc": "2026-12-21T10:00:00Z", "eta_utc": "2026-12-21T10:50:00Z",
        "ofp_plan": {
            "tod": 1, "off_utc": "2026-12-21T10:00:00Z", "taxi_in_s": 300,
            "fixes": [
                {"id": "LSZH", "lat": 47.46, "lon": 8.55, "d": 0, "t": 0, "gs": 400, "wd": 270, "ws": 40, "oat": -20},
                {"id": "TOD", "lat": 47.0, "lon": 7.2, "d": 100, "t": 900, "gs": 400, "wd": 270, "ws": 40, "oat": -20},
                {"id": "LSGG", "lat": 46.24, "lon": 6.11, "d": 200, "t": 1800, "gs": 300, "wd": 270, "ws": 30, "oat": -5},
            ],
        },
        "track": {
            "status": "airborne", "off_utc": "2026-12-21T10:00:00Z",
            "position": {"lat": 47.2, "lon": 7.9, "gs_kt": 420, "wind_dir": 270, "wind_kt": 40, "oat_c": -20, "on_ground": 0, "alt_ft": 35000},
        },
    }
    captured = {}

    async def fake_metar(station):
        return {"station": station, "raw": f"{station} 211020Z 27010KT CAVOK 05/02 Q1013"}

    async def fake_completion(api_key, base_url, payload):
        captured["payload"] = payload
        captured["key"] = api_key
        return {"choices": [{"message": {"content": json.dumps({
            "eta_adjustment_min": 2.5, "tod_adjustment_min": 1.0,
            "confidence": "high", "summary": "Destination METAR shows a steady surface headwind.",
            "factors": ["destination wind", "winds aloft"],
        })}}]}

    monkeypatch.setattr(runtime_settings, "nvidia_api_key", lambda conn: "nvapi-test")
    monkeypatch.setattr(runtime_settings, "nvidia_model", lambda conn: "test-model")
    monkeypatch.setattr(nim_forecast, "_metar_brief", fake_metar)
    monkeypatch.setattr(assistant, "_post_completion", fake_completion)
    now = datetime(2026, 12, 21, 10, 12, tzinfo=timezone.utc)
    review = asyncio.run(nim_forecast.review_flight(None, flight, now))
    assert review["confidence"] == "high"
    assert review["eta_adjustment_min"] == 2.5
    assert review["tod_adjustment_min"] == 1.0
    assert review["model"] == "test-model"
    assert captured["key"] == "nvapi-test"
    # Context passed to NIM includes remaining winds and both METARs.
    user = json.loads(captured["payload"]["messages"][1]["content"])
    assert user["weather"]["origin_metar"]["station"] == "LSZH"
    assert user["weather"]["destination_metar"]["station"] == "LSGG"
    assert user["remaining_fixes"]
    assert user["deterministic_forecast"]["etaMs"] is not None
    # Second call is served from the cache (no new NIM request).
    captured.pop("payload", None)
    again = asyncio.run(nim_forecast.review_flight(None, flight, now))
    assert again["eta_adjustment_min"] == 2.5
    assert "payload" not in captured

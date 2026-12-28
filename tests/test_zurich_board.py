from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.main import app
from app.services import zurich_board


def _raw(day="2026-12-24"):
    return [
        {
            "id": "d1", "flightType": "D", "FLC": "LX", "FLN": "430", "airline": "SWISS",
            "PDS": "LGW", "cityEn": "London", "airportName": "London Gatwick Airport",
            "SDT": day, "STD": f"{day}T06:00:00Z", "ETD": f"{day}T06:10:00Z",
            "ATD": f"{day}T06:16:01Z", "GAT": "D38", "CAM": "1", "REG": "YLABT",
            "ICT": "BCS3", "statusCode": 4, "statusTextEn": "Departed",
            "codeShare": "BA 1234", "airlineLogo": "https://example.test/swiss.svg",
        },
        {
            "id": "d2", "flightType": "D", "FLC": "WK", "FLN": "52", "airline": "Edelweiss",
            "PDS": "TFS", "cityEn": "Tenerife", "SDT": day,
            "STD": f"{day}T09:00:00Z", "GAT": "A10", "statusCode": 3,
            "statusTextEn": "Boarding",
        },
        {
            "id": "d3", "flightType": "D", "FLC": "2L", "FLN": "701", "airline": "Helvetic Airways",
            "PDS": "GVA", "cityEn": "Geneva", "SDT": day,
            "STD": f"{day}T07:00:00Z", "GAT": "B4", "statusTextEn": None, "statusCode": 90,
        },
        {
            "id": "d3b", "flightType": "D", "FLC": "EDW", "FLN": "88", "airline": "Edelweiss",
            "PDS": "PMI", "cityEn": "Palma", "SDT": day,
            "STD": f"{day}T08:15:00Z", "GAT": "A12", "statusTextEn": "Scheduled",
        },
        {
            "id": "d3c", "flightType": "D", "FLC": "OAW", "FLN": "702", "airline": "Helvetic Airways",
            "PDS": "BSL", "cityEn": "Basel", "SDT": day,
            "STD": f"{day}T08:25:00Z", "GAT": "B6", "statusTextEn": "Scheduled",
        },
        {
            "id": "d2b", "flightType": "D", "FLC": "WK", "FLN": "759", "airline": "Edelweiss",
            "PDS": "LUX", "cityEn": "Luxembourg", "SDT": day,
            "STD": f"{day}T09:10:00Z", "GAT": "A11", "callsign": "SWR759G",
            "statusTextEn": "Scheduled",
        },
        {
            "id": "d4", "flightType": "D", "FLC": "LH", "FLN": "1234", "airline": "Lufthansa",
            "PDS": "FRA", "cityEn": "Frankfurt", "SDT": day,
            "STD": f"{day}T07:30:00Z", "GAT": "A1", "statusTextEn": "Boarding",
        },
        {
            "id": "d5", "flightType": "D", "FLC": "XXG", "FLN": "746", "airline": None,
            "PDS": "LSXU", "cityEn": "Untervaz", "SDT": day,
            "STD": f"{day}T07:40:00Z",
        },
        {
            "id": "d6", "flightType": "D", "FLC": "CS", "FLN": "444", "airline": "Chair Airlines",
            "PDS": "HRG", "cityEn": "Hurghada", "SDT": day,
            "STD": f"{day}T10:00:00Z", "GAT": "D40", "statusTextEn": "Scheduled",
        },
        {
            "id": "a1", "flightType": "A", "FLC": "LX", "FLN": "017", "airline": "SWISS",
            "POR": "JFK", "cityEn": "New York", "SDT": day,
            "STA": f"{day}T05:15:00Z", "ETA": f"{day}T05:10:00Z",
            "ATA": f"{day}T05:11:01Z", "TER": "2", "BDC": 4, "GAT": "E23",
            "statusCode": 7, "statusTextEn": "Landed", "REG": "HBJHH", "ICT": "A333",
        },
        {
            "id": "a2", "flightType": "A", "FLC": "LX", "FLN": "15", "airline": "SWISS",
            "POR": "LAX", "cityEn": "Los Angeles", "SDT": day,
            "STA": f"{day}T12:00:00Z", "ETA": f"{day}T12:35:00Z",
            "statusTextEn": None, "statusCode": None,
        },
        {
            "id": "old", "flightType": "D", "FLC": "LX", "FLN": "99", "airline": "SWISS",
            "SDT": "2026-12-23", "STD": "2026-12-23T10:00:00Z",
        },
    ]


def test_zurich_board_filters_carriers_and_normalizes(monkeypatch):
    zurich_board.clear_cache()
    monkeypatch.setattr(zurich_board, "_fetch_day", lambda day: _raw(day))
    now = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
    payload = zurich_board.board_payload(date="2026-12-24", now=now)
    assert payload["stale"] is False and payload["error"] is None
    assert payload["carriers"] == ["LX", "WK", "2L", "CS"]
    deps = payload["departures"]
    arrs = payload["arrivals"]
    assert [r["flight_number"] for r in deps] == ["LX430", "2L701", "WK88", "2L702", "WK52", "WK759", "CS444"]
    by_no = {r["flight_number"]: r for r in deps}
    assert by_no["WK88"]["airline"] == "Edelweiss" and by_no["WK88"]["carrier_code"] == "WK"
    assert by_no["2L702"]["airline"] == "Helvetic" and by_no["2L702"]["carrier_code"] == "2L"
    assert by_no["WK759"]["callsign"] == "SWR759G"  # real callsign, when feed supplies one
    # The airport feed has no callsign field: never invent one.
    assert by_no["LX430"]["callsign"] == ""
    assert by_no["WK52"]["callsign"] == ""
    assert by_no["CS444"]["airline"] == "Chair" and by_no["CS444"]["carrier_code"] == "CS"
    assert by_no["CS444"]["airport_iata"] == "HRG" and by_no["CS444"]["city"] == "Hurghada"
    assert all(r["carrier_code"] in ("LX", "WK", "2L", "CS") for r in deps + arrs)
    lx = deps[0]
    assert lx["city"] == "London" and lx["airport_iata"] == "LGW"
    assert lx["scheduled_local"] == "07:00"  # 06:00Z in Zurich (CET = UTC+1)
    assert lx["estimated_local"] == "07:10" and lx["actual_local"] == "07:16"
    assert lx["gate"] == "D38" and lx["status"] == "Departed"
    assert lx["codeshares"] == "BA 1234" and lx["registration"] == "YLABT"
    assert [r["flight_number"] for r in arrs] == ["LX17", "LX15"]
    first_arr = arrs[0]
    assert first_arr["airport_iata"] == "JFK" and first_arr["terminal"] == "2"
    assert first_arr["belt"] == "4" and first_arr["status"] == "Landed"
    assert arrs[1]["status"] == "Estimated"
    assert arrs[1]["estimated_local"] == "13:35"
    assert payload["updated_at"].startswith("2026-12-24T10:00:00")


def test_zurich_board_cache_and_stale_fallback(monkeypatch):
    zurich_board.clear_cache()
    calls = {"n": 0}

    def fake(day):
        calls["n"] += 1
        if calls["n"] == 1:
            return _raw(day)
        raise RuntimeError("airport offline")

    monkeypatch.setattr(zurich_board, "_fetch_day", fake)
    now = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
    first = zurich_board.board_payload(date="2026-12-24", now=now)
    second = zurich_board.board_payload(date="2026-12-24", now=now)
    assert calls["n"] == 1
    assert second["cached"] is True and second["stale"] is False
    stale = zurich_board.board_payload(date="2026-12-24", now=now, force=True)
    assert calls["n"] == 2
    assert stale["stale"] is True and stale["error"] == "airport offline"
    assert stale["departures"] == first["departures"]


def test_zurich_board_endpoint(monkeypatch):
    zurich_board.clear_cache()
    monkeypatch.setattr(zurich_board, "_fetch_day", lambda day: _raw(day))
    with TestClient(app) as client:
        res = client.get("/api/zurich-board?date=2026-12-24")
    assert res.status_code == 200
    data = res.json()
    assert data["date"] == "2026-12-24"
    assert [r["flight_number"] for r in data["departures"]] == ["LX430", "2L701", "WK88", "2L702", "WK52", "WK759", "CS444"]
    assert "departures" in data and "arrivals" in data


def test_zurich_flight_suggestion_autofill_for_group_carriers(monkeypatch):
    zurich_board.clear_cache()
    monkeypatch.setattr(zurich_board, "_fetch_day", lambda day: _raw(day))
    now = datetime(2026, 12, 24, 5, 30, tzinfo=timezone.utc)
    hit = zurich_board.flight_suggestion("LX430", date="2026-12-24", now=now)
    assert hit["found"] is True and hit["direction"] == "D"
    assert hit["flight_number"] == "LX430" and hit["airline"] == "SWISS"
    assert hit["airline_icao"] == "SWR"
    assert hit["origin"]["icao"] == "LSZH" and hit["origin_iata"] == "ZRH"
    assert hit["dest_iata"] == "LGW" and hit["city"] == "London"
    assert hit["gate"] == "D38" and hit["scheduled_utc"] == "2026-12-24T06:00:00Z"
    assert hit["scheduled_local"] == "07:00"
    # Callsign prefixes (SWR / EDW / OAW) resolve to the same canonical flight.
    assert zurich_board.flight_suggestion("SWR430", date="2026-12-24", now=now)["flight_number"] == "LX430"
    cs_hit = zurich_board.flight_suggestion("", callsign="SWR430", date="2026-12-24", now=now)
    assert cs_hit["found"] is True and cs_hit["flight_number"] == "LX430"
    # Edelweiss and Helvetic flights keep their airline / callsign prefix mapping.
    wk = zurich_board.flight_suggestion("EDW52", date="2026-12-24", now=now)
    assert wk["found"] is True and wk["carrier_code"] == "WK"
    assert wk["airline"] == "Edelweiss" and wk["airline_icao"] == "EDW"
    hv = zurich_board.flight_suggestion("OAW701", date="2026-12-24", now=now)
    assert hv["found"] is True and hv["carrier_code"] == "2L"
    assert hv["airline"] == "Helvetic" and hv["airline_icao"] == "OAW"
    assert hv["dest_iata"] == "GVA"
    # Arrivals to Zurich return origin = other airport, dest = LSZH.
    arr = zurich_board.flight_suggestion("LX17", date="2026-12-24", now=now)
    assert arr["found"] is True and arr["direction"] == "A"
    assert arr["origin_iata"] == "JFK" and arr["origin"]["icao"] == ""
    assert arr["dest"]["icao"] == "LSZH" and arr["dest_iata"] == "ZRH"
    assert arr["airline_icao"] == "SWR" and arr["gate"] == "E23"
    # Direction hint breaks ties in favour of the arrival when filing to Zurich.
    assert zurich_board.flight_suggestion(
        "LX17", date="2026-12-24", origin="JFK", dest="LSZH", now=now,
    )["direction"] == "A"
    # Chair Airlines (CS / CSW / EIGER callsign) resolves too.
    for probe, kwargs in (("CS444", {}), ("CSW444", {}), ("", {"callsign": "EIGER444"})):
        chair = zurich_board.flight_suggestion(probe, date="2026-12-24", now=now, **kwargs)
        assert chair["found"] is True and chair["flight_number"] == "CS444"
        assert chair["carrier_code"] == "CS" and chair["airline"] == "Chair"
        assert chair["airline_icao"] == "CSW" and chair["dest_iata"] == "HRG"
    # Non-SWISS carriers and unknown numbers are never suggested.
    assert zurich_board.flight_suggestion("LH1234", date="2026-12-24", now=now)["found"] is False
    assert zurich_board.flight_suggestion("LX99999", date="2026-12-24", now=now)["found"] is False


def test_zurich_flight_suggestion_endpoint(monkeypatch):
    zurich_board.clear_cache()
    monkeypatch.setattr(zurich_board, "_fetch_day", lambda day: _raw(day))
    with TestClient(app) as client:
        res = client.get("/api/zurich-flight-suggestion?flight_number=WK52&date=2026-12-24")
    assert res.status_code == 200
    data = res.json()
    assert data["found"] is True and data["flight_number"] == "WK52"
    assert data["origin"]["icao"] == "LSZH" and data["dest_iata"] == "TFS"


def test_zurich_gate_suggestion_only_departed_today_from_zurich(monkeypatch):
    zurich_board.clear_cache()
    monkeypatch.setattr(zurich_board, "_fetch_day", lambda day: _raw(day))
    now = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
    hit = zurich_board.gate_suggestion("LX430", date="2026-12-24", now=now)
    assert hit["found"] is True and hit["gate"] == "D38"
    assert hit["flight_number"] == "LX430" and hit["city"] == "London"
    # WK52 has not actually departed yet (only scheduled/boarding) -> no suggestion.
    assert zurich_board.gate_suggestion("WK52", date="2026-12-24", now=now)["found"] is False
    assert zurich_board.gate_suggestion("LH1234", date="2026-12-24", now=now)["found"] is False

import asyncio
from urllib.parse import parse_qs, urlparse

import pytest

from app.services.simbrief import (
    _ofp_pdf_url,
    build_ofp_url,
    build_prefill_url,
    extract_ofp_plan,
    normalize_fl,
    normalize_flight_number,
    ofp_matches_flight,
    parse_latest_ofp,
)


def test_ofp_pdf_url_from_simbrief_files_block():
    # Real SimBrief JSON: files.directory + files.pdf.link (filename).
    payload = {
        "files": {
            "directory": "https://www.simbrief.com/ofp/flightplans/",
            "pdf": {"link": "LSZHEDDB_PDF_1797706338.pdf", "name": "PDF Document"},
        }
    }
    assert _ofp_pdf_url(payload) == (
        "https://www.simbrief.com/ofp/flightplans/LSZHEDDB_PDF_1797706338.pdf"
    )
    # Absolute links are kept as-is; missing link/pdf blocks return None.
    assert _ofp_pdf_url({"files": {"pdf": {"link": "https://cdn.example/brief.pdf"}}}) == (
        "https://cdn.example/brief.pdf"
    )
    assert _ofp_pdf_url({"files": {"pdf": {"link": ""}}}) is None
    assert _ofp_pdf_url({"files": {}}) is None
    assert _ofp_pdf_url({}) is None


def test_prefill_url_contains_expected_params():
    url = build_prefill_url(
        planned_id=7,
        flight_number="LH1022",
        airline_icao="DLH",
        type_icao="A320",
        reg="D-AIZZ",
        orig="EDDF",
        dest="EDDB",
        etd_utc="2026-07-15T04:30:00Z",
        origin_tz="Europe/Berlin",
        pax=153,
        cost_index="25",
        taxi_out=25,
        taxi_in=10,
    )
    parsed = urlparse(url)
    assert parsed.netloc == "dispatch.simbrief.com"
    assert parsed.path == "/options/custom"
    query = parse_qs(parsed.query)
    assert query["airline"] == ["DLH"]
    assert query["fltnum"] == ["1022"]
    assert query["type"] == ["A320"]
    assert query["reg"] == ["D-AIZZ"]
    assert query["orig"] == ["EDDF"]
    assert query["dest"] == ["EDDB"]
    # SimBrief redirect API: deph/depm are departure UTC, date is UTC, steh/stem is enroute time.
    assert query["date"] == ["15JUL26"]
    assert query["deph"] == ["4"]
    assert query["depm"] == ["30"]
    assert query["steh"] == ["0"] and query["stem"] == ["0"]
    assert query["pax"] == ["153"]
    assert query["civalue"] == ["25"]
    assert query["taxiout"] == ["25"]
    assert query["taxiin"] == ["10"]
    assert query["static_id"] == ["DISPATCH_7"]
    assert query["navlog"] == ["1"]
    assert query["tlr"] == ["1"]


def test_ofp_url_needs_userid():
    assert build_ofp_url("DISPATCH_7", "") is None
    assert "static_id=DISPATCH_7" in build_ofp_url("DISPATCH_7", "123")


def _sample_simbrief_payload(**overrides):
    payload = {
        "fetch": {"userid": "123456", "status": "Success"},
        "params": {"userid": "123456", "time_generated": "1813024200", "units": "kgs"},
        "general": {
            "icao_airline": "SWR",
            "flight_number": "1022",
            "route": "LSZH/28 DEGES1S DEGES Z2 GVA",
            "route_ifps": "LSZH/28 DEGES1S DEGES Z2 GVA",
            "initial_altitude": "35000",
            "costindex": "25",
            "passengers": "148",
        },
        "origin": {
            "icao_code": "LSZH",
            "iata_code": "ZRH",
            "name": "ZURICH",
            "timezone": "2",
            "plan_rwy": "28",
        },
        "destination": {
            "icao_code": "EDDB",
            "iata_code": "BER",
            "name": "BERLIN BRANDENBURG",
            "timezone": "2",
            "plan_rwy": "25R",
        },
        "alternate": {"icao_code": "LSGG", "iata_code": "GVA", "name": "GENEVA"},
        "aircraft": {
            "icao_code": "A320",
            "icaocode": "A320",
            "reg": "HB-IJB",
            "name": "Airbus A320-214",
            "fin": "205",
            "selcal": "ABCD",
            "hexcode": "4B1234",
            "equip_navigation": "SDE3FGHIRWY",
            "equip_transponder": "LB1",
        },
        "atc": {"callsign": "SWR1022", "flight_rules": "I", "flight_type": "S"},
        "weights": {"pax_count": "148"},
        "times": {
            # 2027-06-15 04:30Z / 05:40Z (CEST = UTC+2 -> 06:30 / 07:40 local)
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
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(payload.get(key), dict):
            payload[key] = {**payload[key], **value}
        else:
            payload[key] = value
    return payload


_FLEET = [
    {"reg": "HB-IJB", "airline_icao": "SWR", "airline_iata": "LX"},
    {"reg": "HB-IJN", "airline_icao": "SWR", "airline_iata": "LX"},
]
_AIRPORTS = {
    "LSZH": {"icao": "LSZH", "iata": "ZRH", "name": "Zurich", "tz": "Europe/Zurich"},
    "EDDB": {"icao": "EDDB", "iata": "BER", "name": "Berlin Brandenburg", "tz": "Europe/Berlin"},
    "LSGG": {"icao": "LSGG", "iata": "GVA", "name": "Geneva", "tz": "Europe/Zurich"},
}


def test_ofp_matches_flight_requires_exact_identity_and_date():
    payload = _sample_simbrief_payload()
    exact = dict(
        flight_number="LX1022",
        origin_icao="LSZH",
        dest_icao="EDDB",
        etd_utc="2027-06-15T04:30:00Z",
        filed_etd_utc="2027-06-15T04:30:00Z",
        origin_tz="Europe/Zurich",
    )
    assert ofp_matches_flight(payload, **exact) is True
    # Carrier aliases normalise; the suffix stays exact (LX214A != LX214B).
    assert normalize_flight_number("SWR1022") == "LX1022"
    assert normalize_flight_number("EDW214A") == normalize_flight_number("WK214A") == "WK214A"
    assert normalize_flight_number("OAW214") == normalize_flight_number("HVL214") == "2L214"
    assert normalize_flight_number("LX1022A") != normalize_flight_number("LX1022")
    # Same route + digits but another carrier is a different flight plan.
    edw = _sample_simbrief_payload(general={"icao_airline": "EDW", "flight_number": "1022"})
    assert ofp_matches_flight(edw, **exact) is False
    # Same flight number and route on another departure date must not overwrite.
    wrong_day = _sample_simbrief_payload(times={**payload["times"], "sched_out": "1812947400", "est_out": "1812947400"})
    assert ofp_matches_flight(wrong_day, **exact) is False
    # Another route or another suffix/number is rejected too.
    wrong_route = _sample_simbrief_payload(destination={"icao_code": "LSGG"})
    assert ofp_matches_flight(wrong_route, **exact) is False
    assert ofp_matches_flight(payload, **{**exact, "flight_number": "LX1022A"}) is True
    # SimBrief suffix when Dispatch has none is a different flight; another suffix is rejected.
    suffix_sim = _sample_simbrief_payload(general={"icao_airline": "SWR", "flight_number": "SWR1022B"})
    assert ofp_matches_flight(suffix_sim, **{**exact, "flight_number": "LX1022A"}) is False
    assert ofp_matches_flight(suffix_sim, **{**exact, "flight_number": "LX1022"}) is False
    assert ofp_matches_flight(payload, **{**exact, "flight_number": "WK1022"}) is False
    # Missing schedule data cannot be verified, so it is not loaded.
    no_times = _sample_simbrief_payload()
    no_times["times"] = {}
    assert ofp_matches_flight(no_times, **exact) is False
    # Only the explicit static_id path may skip the date check; identity still has to match.
    relaxed = {**exact, "require_date": False}
    assert ofp_matches_flight(wrong_day, **relaxed) is True
    assert ofp_matches_flight(wrong_route, **relaxed) is False
    assert ofp_matches_flight(edw, **relaxed) is False
    assert ofp_matches_flight(suffix_sim, **{**relaxed, "flight_number": "LX1022A"}) is False


def test_fetch_matching_ofp_accepts_own_static_id_across_a_one_day_date_drift(monkeypatch):
    from app.services import flights as flights_service
    from app.services import simbrief as simbrief_service

    payload = _sample_simbrief_payload()
    payload["params"]["static_id"] = "DISPATCH_39"
    # SimBrief's schedule is the day after the filed flight date (midnight/timezone drift).
    payload["times"]["sched_out"] = str(int(payload["times"]["sched_out"]) + 86400)
    payload["times"]["est_out"] = payload["times"]["sched_out"]
    airports = {11: {"icao": "LSZH", "tz": "Europe/Zurich"}, 22: {"icao": "EDDB", "tz": "Europe/Berlin"}}
    monkeypatch.setattr(flights_service, "row", lambda conn, sql, params: airports.get(params[0]))
    calls = []

    async def fake_fetch(pilot, static_id=None):
        calls.append(static_id)
        return payload

    monkeypatch.setattr(simbrief_service, "_fetch_ofp_json", fake_fetch)
    base = {
        "id": 39, "flight_number": "LX1022", "origin_id": 11, "dest_id": 22,
        "etd_utc": "2027-06-15T04:30:00Z", "filed_etd_utc": "2027-06-15T04:30:00Z",
    }
    # The flight's own DISPATCH_39 OFP is accepted even though the dates differ by a day.
    assert flights_service.static_id_for(39) == "DISPATCH_39"
    assert asyncio.run(flights_service._fetch_matching_ofp(None, 39, base, "123456")) is payload
    assert calls[0] == "DISPATCH_39"

    # A different static id with the same date drift is not accepted (and the latest strict
    # fallback also refuses it), so unrelated recurring OFPs can never overwrite the flight.
    payload["params"]["static_id"] = "DISPATCH_OTHER"
    with pytest.raises(ValueError, match="no OFP matching"):
        asyncio.run(flights_service._fetch_matching_ofp(None, 39, base, "123456"))

    # Even the right static id cannot import a different route or flight number.
    payload["params"]["static_id"] = "DISPATCH_39"
    payload["destination"]["icao_code"] = "LSGG"
    with pytest.raises(ValueError, match="no OFP matching"):
        asyncio.run(flights_service._fetch_matching_ofp(None, 39, base, "123456"))


def test_parse_latest_ofp_maps_simbrief_fields_to_filing():
    preview = parse_latest_ofp(_sample_simbrief_payload(), fleet=_FLEET, airports=_AIRPORTS)
    assert preview["flight_number"] == "LX1022"
    assert preview["airline_icao"] == "SWR"
    assert preview["airline_iata"] == "LX"
    assert preview["origin"]["icao"] == "LSZH"
    assert preview["dest"]["icao"] == "EDDB"
    assert preview["alternate"]["icao"] == "LSGG"
    assert preview["aircraft"]["reg"] == "HB-IJB"
    assert preview["aircraft"]["in_fleet"] is True
    assert preview["aircraft"]["fleet_reg"] == "HB-IJB"
    # 04:30Z in Zurich (CEST) = 06:30 local; 70 min block.
    assert preview["date"] == "2027-06-15"
    assert preview["etd_local"] == "06:30"
    assert preview["std_local"] == "06:30"
    assert preview["etd_utc"] == "2027-06-15T04:30:00Z"
    assert preview["eta_utc"] == "2027-06-15T05:40:00Z"
    assert preview["block_min"] == 70
    assert preview["flight_level"] == "FL350"
    assert preview["cost_index"] == "25"
    assert preview["pax"] == 148
    assert preview["route"].startswith("LSZH/28")
    assert preview["can_file"] is True
    assert preview["issues"] == []
    assert preview["warnings"] == []
    assert preview["filing"]["flight_number"] == "LX1022"
    assert preview["filing"]["origin"] == "LSZH"
    assert preview["filing"]["dest"] == "EDDB"
    assert preview["filing"]["date"] == "2027-06-15"
    assert preview["filing"]["etd_local"] == "06:30"
    assert preview["filing"]["block_min"] == 70
    assert preview["filing"]["alternate"] == "LSGG"
    assert preview["filing"]["flight_level"] == "FL350"
    assert preview["filing"]["cost_index"] == "25"
    assert preview["filing"]["pax"] == 148
    # The remaining SimBrief New Flight form parameters are carried through.
    sb = preview["simbrief_params"]
    assert preview["filing"]["simbrief_params"] == sb
    assert sb["callsign"] == "SWR1022"
    # SimBrief's aircraft registration and its fin / SELCAL / hex / equipment are ignored:
    # Dispatch fills those from the selected fleet airframe instead.
    for ignored in ("fin", "selcal", "hexcode", "equipment", "transponder"):
        assert ignored not in sb
    assert sb["origrwy"] == "28" and sb["destrwy"] == "25R"
    assert sb["flightrules"] == "i" and sb["flighttype"] == "s"
    assert sb["taxiout"] == "20" and sb["taxiin"] == "8"
    assert sb["stehour"] == "1" and sb["stemin"] == "10"
    assert sb["pounds"] == "0"


def test_parse_latest_ofp_flags_unknown_airport_and_foreign_aircraft():
    payload = _sample_simbrief_payload(
        origin={"icao_code": "KJFK", "iata_code": "JFK", "name": "KENNEDY"},
        aircraft={"icao_code": "A320", "reg": "N320SB", "name": "A320-200"},
    )
    preview = parse_latest_ofp(payload, fleet=_FLEET, airports=_AIRPORTS)
    assert preview["can_file"] is False
    assert any("KJFK" in issue for issue in preview["issues"])
    assert preview["aircraft"]["in_fleet"] is False
    # The foreign SimBrief registration is silently ignored (no warning banner in filing).
    assert not any("N320SB" in warning for warning in preview["warnings"])


def test_normalize_fl():
    assert normalize_fl("35000") == "FL350"
    assert normalize_fl("350") == "FL350"
    assert normalize_fl("FL350") == "FL350"
    assert normalize_fl("FL 90") == "FL090"
    assert normalize_fl("") is None
    assert normalize_fl({}) is None


def test_prefill_url_includes_route_fl_and_alternate_when_set():
    url = build_prefill_url(
        planned_id=9,
        flight_number="LX1022",
        airline_icao="SWR",
        type_icao="A320",
        reg="HB-IJB",
        orig="LSZH",
        dest="EDDB",
        etd_utc="2027-06-15T04:30:00Z",
        origin_tz="Europe/Zurich",
        pax=148,
        cost_index="25",
        taxi_out=20,
        taxi_in=8,
        route="DEGES1S DEGES Z2 GVA",
        flight_level="FL350",
        alternate="LSGG",
    )
    query = parse_qs(urlparse(url).query)
    assert query["route"] == ["DEGES1S DEGES Z2 GVA"]
    assert query["fl"] == ["FL350"]
    assert query["altn"] == ["LSGG"]


def test_prefill_url_carries_simbrief_form_extras():
    url = build_prefill_url(
        planned_id=10,
        flight_number="LX1022",
        airline_icao="SWR",
        type_icao="A320",
        reg="HB-IJB",
        orig="LSZH",
        dest="EDDB",
        etd_utc="2027-06-15T04:30:00Z",
        origin_tz="Europe/Zurich",
        pax=148,
        cost_index="25",
        taxi_out=20,
        taxi_in=8,
        manualrmk="EXPECT HOLD",
        extra_params={
            "callsign": "SWR1022",
            "fin": "205",
            "origrwy": "28",
            "stehour": "1",
            "stemin": "10",
            "navlog": "1",
            "pid": "123456",
            # Reserved core params must never be duplicated from extras.
            "orig": "XXXX",
            "fltnum": "9999",
            "taxiout": "99",
            "unknown_key": "nope",
        },
    )
    query = parse_qs(urlparse(url).query)
    assert query["manualrmk"] == ["EXPECT HOLD"]
    assert query["callsign"] == ["SWR1022"]
    assert query["fin"] == ["205"]
    assert query["origrwy"] == ["28"]
    # Enroute time comes from block_min/stehour+stemin and uses official steh/stem.
    assert query["steh"] == ["1"] and query["stem"] == ["10"]
    assert "stehour" not in query and "stemin" not in query
    assert query["navlog"] == ["1"] and query["pid"] == ["123456"]
    assert query["orig"] == ["LSZH"]
    assert query["fltnum"] == ["1022"]
    assert query["taxiout"] == ["20"]
    assert "unknown_key" not in query


def test_prefill_leaves_pax_auto_when_not_specified():
    url = build_prefill_url(
        planned_id=7,
        flight_number="LX1022",
        airline_icao="SWR",
        type_icao="A320",
        reg="HB-IJL",
        orig="LSZH",
        dest="EDDB",
        etd_utc="2026-07-15T04:30:00Z",
        origin_tz="Europe/Zurich",
        pax=None,
        cost_index="25",
        taxi_out=20,
        taxi_in=10,
    )
    query = parse_qs(urlparse(url).query)
    assert "pax" not in query
    assert "cargo" not in query and "addedfuel" not in query
    # Explicit values are still sent.
    explicit = parse_qs(urlparse(build_prefill_url(
        planned_id=7, flight_number="LX1022", airline_icao="SWR", type_icao="A320",
        reg="HB-IJL", orig="LSZH", dest="EDDB", etd_utc="2026-07-15T04:30:00Z",
        origin_tz="Europe/Zurich", pax=150, cost_index="25", taxi_out=20, taxi_in=10,
        extra_params={"cargo": "1.2"},
    )).query)
    assert explicit["pax"] == ["150"]
    assert explicit["cargo"] == ["1.2"]


def test_extract_ofp_plan_keeps_ils_frequencies():
    payload = {
        "origin": {"icao_code": "LSZH"},
        "destination": {"icao_code": "LKPR"},
        "times": {"est_off": "1797871980", "est_on": "1797875406", "est_in": "1797875586", "est_out": "1797871800"},
        "navlog": {"fix": [
            {"ident": "LSZH", "pos_lat": "47.46", "pos_long": "8.55", "stage": "ORI"},
            {"ident": "DEGES", "pos_lat": "47.41", "pos_long": "9.20", "via_airway": "DEGES1Y", "frequency": {}, "stage": "CLB"},
            {"ident": "LKPR", "pos_lat": "50.10", "pos_long": "14.26", "stage": "DSC"},
        ]},
        "tlr": {
            "takeoff": {"runway": [
                {"identifier": "28", "ils_frequency": "109.75"},
                {"identifier": "32", "ils_frequency": {}},
            ]},
            "landing": {"runway": [
                {"identifier": "24", "ils_frequency": "109.10"},
            ]},
        },
    }
    plan = extract_ofp_plan(payload)
    assert plan["freqs"]["orig"] == {"icao": "LSZH", "ils": [{"rwy": "28", "freq": "109.75"}]}
    assert plan["freqs"]["dest"] == {"icao": "LKPR", "ils": [{"rwy": "24", "freq": "109.10"}]}


def test_extract_ofp_plan_carries_briefing_fuel_weights_and_general():
    payload = _sample_simbrief_payload(
        general={
            "icao_airline": "SWR", "flight_number": "1022",
            "route": "DEGES1S DEGES Z2 GVA", "initial_altitude": "35000",
            "costindex": "25", "passengers": "148", "cruise_profile": "M78",
            "climb_profile": "250/280/78", "descent_profile": "78/280/250",
            "route_distance": "420", "air_distance": "410", "gc_distance": "390",
            "cruise_tas": "450", "cruise_mach": ".78",
        },
        weights={
            "pax_count": "148", "pax_count_actual": "146", "bag_count": "145",
            "payload": "15200", "cargo": "3400", "oew": "42100",
            "est_zfw": "57300", "max_zfw": "62500",
            "est_tow": "66200", "max_tow": "77000",
            "est_ldw": "62800", "max_ldw": "66000", "est_ramp": "66500",
        },
        fuel={
            "taxi": "250", "enroute_burn": "7200", "contingency": "1080",
            "alternate_burn": "1200", "reserve": "900", "extra": "0",
            "plan_takeoff": "10630", "plan_ramp": "10880",
            "plan_landing": "3430", "avg_fuel_flow": "2400",
        },
        navlog={"fix": [
            {"ident": "LSZH", "pos_lat": "47.46", "pos_long": "8.55", "stage": "ORI"},
            {"ident": "DEGES", "pos_lat": "47.41", "pos_long": "9.20", "stage": "CLB"},
            {"ident": "EDDB", "pos_lat": "52.36", "pos_long": "13.50", "stage": "DSC"},
        ]},
    )
    plan = extract_ofp_plan(payload)
    b = plan["briefing"]
    assert b["units"] == "kg"
    assert b["cruise_alt_ft"] == 35000
    assert b["cost_index"] == "25"
    assert b["passengers"] == 148
    assert b["fuel"]["ramp"] == 10880
    assert b["fuel"]["trip"] == 7200
    assert b["fuel"]["landing"] == 3430
    assert b["weights"]["est_tow"] == 66200
    assert b["weights"]["max_ldw"] == 66000
    assert b["aircraft"]["reg"] == "HB-IJB"


def test_extract_ofp_plan_carries_simbrief_tlr_performance():
    payload = _sample_simbrief_payload(
        navlog={"fix": [
            {"ident": "LSZH", "pos_lat": "47.46", "pos_long": "8.55", "stage": "ORI"},
            {"ident": "DEGES", "pos_lat": "47.41", "pos_long": "9.20", "stage": "CLB"},
            {"ident": "EDDB", "pos_lat": "52.36", "pos_long": "13.50", "stage": "DSC"},
        ]},
        tlr={
            "takeoff": {
                "conditions": {
                    "airport_icao": "LSZH", "planned_runway": "28", "planned_weight": "66000",
                    "wind_direction": "270", "wind_speed": "8", "temperature": "12",
                    "altimeter": "29.92", "surface_condition": "dry",
                },
                "runway": [{
                    "identifier": "28", "length": "8202", "length_tora": "8202",
                    "length_toda": "8399", "length_asda": "8202", "length_lda": "8202",
                    "elevation": "1417", "gradient": "-0.3", "magnetic_course": "273",
                    "headwind_component": "8", "crosswind_component": "0",
                    "ils_frequency": "109.75", "flap_setting": "1+F", "thrust_setting": "TO-1",
                    "bleed_setting": "ON", "anti_ice_setting": "OFF", "flex_temperature": "48",
                    "max_temperature": "55", "max_weight": "68000", "limit_code": "C",
                    "speeds_v1": "145", "speeds_vr": "148", "speeds_v2": "152",
                    "speeds_v2_id": "2", "speeds_other": "205", "speeds_other_id": "GREEN DOT",
                    "distance_decide": "5200", "distance_reject": "7400",
                    "distance_margin": "2800", "distance_continue": "6900",
                }],
            },
            "landing": {
                "conditions": {
                    "airport_icao": "EDDB", "planned_runway": "25R", "planned_weight": "61000",
                    "flap_setting": "FULL", "wind_direction": "250", "wind_speed": "6",
                    "temperature": "14", "altimeter": "29.90", "surface_condition": "dry",
                },
                "distance_dry": {
                    "weight": "61000", "flap_setting": "FULL", "brake_setting": "MAX MAN",
                    "reverser_credit": "YES", "speeds_vref": "132",
                    "actual_distance": "3200", "factored_distance": "4100",
                },
                "distance_wet": {
                    "weight": "61000", "flap_setting": "FULL", "brake_setting": "MAX MAN",
                    "reverser_credit": "NO", "speeds_vref": "132",
                    "actual_distance": "3600", "factored_distance": "4700",
                },
                "runway": [{
                    "identifier": "25R", "length": "11811", "length_tora": "11811",
                    "length_toda": "12139", "length_asda": "11811", "length_lda": "11811",
                    "elevation": "157", "gradient": "0", "magnetic_course": "248",
                    "headwind_component": "6", "crosswind_component": "0",
                    "ils_frequency": "110.30", "max_weight_dry": "65000", "max_weight_wet": "64000",
                }],
            },
        },
    )
    plan = extract_ofp_plan(payload)
    to = plan["perf"]["takeoff"]
    assert to["conditions"]["runway"] == "28"
    assert to["conditions"]["weight"] == 66000
    rwy = to["runways"][0]
    assert rwy["v1"] == 145 and rwy["vr"] == 148 and rwy["v2"] == 152
    assert rwy["flap"] == "1+F" and rwy["flex_temp"] == 48
    assert rwy["dist_decide"] == 5200 and rwy["dist_continue"] == 6900
    ld = plan["perf"]["landing"]
    assert ld["conditions"]["runway"] == "25R"
    assert ld["dry"]["vref"] == 132 and ld["dry"]["factored_ft"] == 4100
    assert ld["wet"]["actual_ft"] == 3600
    assert ld["runways"][0]["ils"] == "110.30"
    assert ld["runways"][0]["max_weight_wet"] == 64000


def test_extract_ofp_plan_collects_origin_and_destination_notams():
    payload = _sample_simbrief_payload(
        navlog={"fix": [
            {"ident": "LSZH", "pos_lat": "47.46", "pos_long": "8.55", "stage": "ORI"},
            {"ident": "DEGES", "pos_lat": "47.41", "pos_long": "9.20", "stage": "CLB"},
            {"ident": "EDDB", "pos_lat": "52.36", "pos_long": "13.50", "stage": "DSC"},
        ]},
        notams={
            "notam": [
                {"icao": "LSZH", "notam": "A1234/26 LSZH TWY A CLSD"},
                {"icao": "EDDB", "notam": "B5678/26 EDDB RWY 25R WIP"},
                {"icao": "LSGG", "notam": "C9999/26 LSGG UNRELATED"},
            ]
        },
    )
    plan = extract_ofp_plan(payload)
    assert plan["notams"]["LSZH"] == ["A1234/26 LSZH TWY A CLSD"]
    assert plan["notams"]["EDDB"] == ["B5678/26 EDDB RWY 25R WIP"]
    assert "LSGG" not in plan["notams"]
    assert plan["briefing"]["origin"]["notams"] == ["A1234/26 LSZH TWY A CLSD"]
    assert plan["briefing"]["dest"]["notams"] == ["B5678/26 EDDB RWY 25R WIP"]


def test_simbrief_block_time_floors_seconds_like_the_ofp_display():
    payload = _sample_simbrief_payload()
    est_block = 2 * 3600 + 46 * 60 + 40  # 02:46:40 -> SimBrief shows 02:46
    payload["times"]["est_block"] = str(est_block)
    preview = parse_latest_ofp(payload, fleet=_FLEET, airports=_AIRPORTS)
    assert preview["block_min"] == 166
    assert preview["filing"]["block_min"] == 166

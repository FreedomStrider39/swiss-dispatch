from pathlib import Path

from app.services import flights as flights_service
from app.services import simbrief as simbrief_service


def _sb_record(nid, icao, text, report, qcode="QMXLT", nrc="NOTAMR", effective="202612091227", expire="202703102259"):
    return {
        "source_id": "I", "account_id": "LSSNYNYX", "notam_id": nid, "notam_part": "1",
        "cns_location_id": "LSAS", "icao_id": icao, "icao_name": "ZURICH FLUGHAFEN", "total_parts": "1",
        "notam_created_dtg": effective, "notam_effective_dtg": effective,
        "notam_expire_dtg_estimated": expire, "notam_lastmod_dtg": effective,
        "notam_inserted_dtg": effective, "notam_text": text, "notam_report": report,
        "notam_nrc": nrc, "notam_qcode": qcode,
    }


def test_simbrief_notams_are_parsed_as_structured_records_not_flat_tokens():
    payload = {"notams": {"notamdrec": [
        _sb_record("A0892/26", "LSZH", "A0892/26 NOTAMR A0851/26\nQ) LSAS/QMXLT/IV/M/A/000/999\nE) TWY J SOUTH OF TWY A RESTRICTED TO CODE C ACFT.", "TWY J SOUTH OF TWY A RESTRICTED TO CODE C ACFT."),
        _sb_record("A0893/26", "LSZH", "A0893/26\nQ) LSAS/QMXLT/IV/M/A/000/999\nE) TWY K NO CL LGT.", "TWY K NO CENTRELINE LIGHTS."),
        _sb_record("B2197/26", "LSAS", "B2197/26 FIR NOTAM", "FIR NOTAM"),
    ]}}
    got = simbrief_service._extract_notams(payload, "LSZH", "BIKF")
    ls = got["LSZH"]
    assert len(ls) == 2 and all(isinstance(x, dict) for x in ls)
    assert ls[0]["id"] == "A0892/26" and ls[0]["icao"] == "LSZH" and ls[0]["qcode"] == "QMXLT"
    assert ls[0]["effective"] == "2026-12-09T12:27:00Z" and ls[0]["expire"] == "2027-03-10T22:59:00Z"
    assert "TWY J SOUTH OF TWY A" in ls[0]["text"] and "TWY J SOUTH" in ls[0]["report"]
    assert ls[1]["id"] == "A0893/26" and "NO CL LGT" in ls[1]["text"]
    # FIR records not matching origin/destination are excluded.
    assert all(x["id"] != "B2197/26" for x in ls)


def test_airport_notams_keeps_structured_records_and_cleans_legacy_token_soup():
    rec = {"id": "A0892/26", "icao": "LSZH", "kind": "NOTAM", "qcode": "QMXLT", "text": "A0892/26 ...", "report": "TWY restriction."}
    assert flights_service._airport_notams({"notams": {"LSZH": [rec]}}, "LSZH") == [rec]
    # Legacy broken OFP: flattened token list -> only full raw NOTAM strings survive.
    legacy = ["I", "LSSNYNYX", "A0892/26", "LSZH", "ZURICH", "Airport", "A0892/26 NOTAMR A0851/26\nQ) LSAS/QMXLT\nE) TWY J RESTRICTED.", "NOTAMR", "QMXLT", "Taxiway", "Limited"]
    got = flights_service._airport_notams({"notams": {"LSZH": legacy}}, "LSZH")
    assert len(got) == 1 and got[0].startswith("A0892/26 NOTAMR") and "Q) LSAS" in got[0]
    assert "LSSNYNYX" not in got


def test_notam_ui_readable_flat_rows():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert "function notamPlainText(value)" in js and "function renderNotamList(notams)" in js
    assert "const notamHtml = notamListHtml" not in js  # old variable removed
    assert "const notamHtml = renderNotamList(notams);" in js
    assert 'class="notam-item"' in js and 'class="notam-summary"' in js and 'class="notam-raw"' in js
    assert "Raw NOTAM text" in js and "notam-valid mono" in js
    assert "<div class=\"ops-notam\">" not in js
    for rule in (".notam-item", ".notam-head", ".notam-summary", ".notam-raw-text", ".notam-valid"):
        assert rule in css, rule


def test_fleet_map_spreads_colocated_aircraft_when_zoomed_in():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert "function applyFleetMapSpread(fm)" in js
    assert "map.on('zoomend', () => { try { applyFleetMapSpread(FLEET_MAP_STATE); }" in js
    assert "const spread = zoom >= 8 ? Math.min(1, (zoom - 7) / 2) : 0;" in js
    assert "const cols = Math.max(1, Math.ceil(Math.sqrt(n)));" in js
    assert "dx = (col - (rowCount - 1) / 2) * 104 * spread;" in js
    assert "inner.style.setProperty('--fleet-dx', `${dx}px`);" in js
    assert "fm.points = points;" in js and "applyFleetMapSpread(fm);" in js
    assert "transform: translate(var(--fleet-dx, 0px), var(--fleet-dy, 0px));" in css


def test_my_flight_balanced_columns_full_width_map_and_planned_route_labels():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    page = js.split("function renderMyFlightPage() {", 1)[1].split("function updateMyFlightRouteMap", 1)[0]
    ops = page.split("const opsCol = `", 1)[1].split("const sideCol = `", 1)[0]
    side = page.split("const sideCol = `", 1)[1].split("const airportRow = `", 1)[0]
    assert "renderOfpBriefingCard(f)" in ops and "renderRouteBriefingCard(f)" in ops and "renderTimelineCard(f, forecast)" in ops
    assert "renderDelayReasonCard(f)" not in ops and "renderEvents(f)" not in ops
    assert "renderDelayReasonCard(f)" in side and "renderTurnaroundDropdown(f)" in side and "renderEvents(f)" in side
    assert "renderFullRouteStrip(f)" not in page
    fn = js.split("function renderRouteBriefingCard(f) {", 1)[1].split("function renderAirportWeatherBox", 1)[0]
    assert "<h4>Planned route &amp; navlog</h4>" in fn
    assert '<span class="mf-route-label">Planned route</span>' in fn
    assert "Planned values only &mdash; from the SimBrief OFP briefing / navlog" in fn
    assert "/* My flight route map: full-width" in css
    assert ".mf-route-wrap { max-width: 1520px;" in css


def test_dep_arr_perf_pages_flat_clean_no_bubbles():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    fn = js.split("function renderMyFlightPerfView(f, side) {", 1)[1]
    end = fn.index("\nfunction ", 10)
    body = fn[:end]
    assert "mf-perf2" in body and "perf2-head" in body and "perf2-metrics" in body
    assert "perf2-section" in body and "perf2-rows" in body and "perf2-rwy-btn" in body and "perf2-table" in body
    assert "Landing distance \\u2014 runway" in body or "Landing distance — runway" in body
    for bubble in ("fcard", "chip", "badge", "mf-perf-speed", "mf-detail-grid", "mf-perf-subcard"):
        assert bubble not in body, bubble
    for required in ("V1", "VR", "V2", "Flex temp", "TORA", "TODA", "ASDA", "LDA", "Max takeoff weight", "Limit code",
                     "VREF", "Dry runway", "Wet runway", "Factored landing distance", "Max landing weight wet", "All runways"):
        assert required in body, required
    for rule in (".mf-perf2", ".perf2-metrics", ".perf2-section", ".perf2-row", ".perf2-rwy-btn", ".perf2-table", ".perf2-note"):
        assert rule in css, rule
    # Old rounded speed/detail styles must not be reused by the new page.
    assert "mf-perf-speed" not in body

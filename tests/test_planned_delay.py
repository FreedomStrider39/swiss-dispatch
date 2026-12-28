from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.services import mobile as mobile_service
from app.services import opsmeta

AT = "2027-06-15T03:00:00Z"
DAY = "2027-06-15"


def _file(client: TestClient) -> dict:
    payload = {
        "aircraft": "HB-IJL",
        "flight_number": "LX1022",
        "origin": "LSZH",
        "dest": "EDDB",
        "date": DAY,
        "etd_local": "06:30",
        "block_min": 70,
    }
    res = client.post(f"/api/flights?at={AT}", json=payload)
    assert res.status_code == 200, res.text
    return res.json()["flight"]


def test_opsmeta_planned_delay_helpers_roundtrip():
    params = opsmeta.params_with_planned_delay({}, 35)
    assert params[opsmeta.PLANNED_DELAY_KEY] == "35"
    assert opsmeta.planned_delay_min_from_params(params) == 35
    assert opsmeta.planned_delay_min_from_params(opsmeta.params_with_planned_delay(dict(params), 0)) is None
    assert opsmeta.planned_delay_min_from_params(opsmeta.params_with_planned_delay(dict(params), None)) is None
    assert opsmeta.PLANNED_DELAY_KEY in opsmeta.SPECIAL_KEYS
    for bad in (-5, 24 * 60 + 1):
        try:
            opsmeta.params_with_planned_delay({}, bad)
        except ValueError:
            pass
        else:  # pragma: no cover
            raise AssertionError(f"planned delay {bad} should be rejected")
    # Unrelated ops keys survive planned delay updates and vice versa.
    with_reason = opsmeta.params_with_delay_reason(dict(params), "Weather")
    assert opsmeta.planned_delay_min_from_params(with_reason) == 35
    assert opsmeta.delay_reason_from_params(opsmeta.params_with_planned_delay(dict(with_reason), 45)) == "Weather"


def test_planned_delay_saved_cleared_and_carried_to_phone_review():
    with TestClient(app) as client:
        f = _file(client)
        fid = f["id"]
        assert f["planned_delay_min"] is None and f["delay_reason"] is None

        saved = client.patch(
            f"/api/flights/{fid}?at={AT}", json={"planned_delay_min": 35, "delay_reason": "Weather"}
        )
        assert saved.status_code == 200, saved.text
        body = saved.json()
        assert body["release_voided"] is False
        flight = body["flight"]
        assert flight["planned_delay_min"] == 35
        assert flight["delay_reason"] == "Weather"

        # The phone snapshot (and therefore its flight review page) carries both values.
        snap = mobile_service.mobile_flight(flight, 1_800_000_000_000)
        assert snap["planned_delay_min"] == 35 and snap["delay_reason"] == "Weather"

        # Updating only the reason keeps the planned delay; clearing works with 0.
        only_reason = client.patch(f"/api/flights/{fid}?at={AT}", json={"delay_reason": "Air traffic control"})
        assert only_reason.status_code == 200, only_reason.text
        assert only_reason.json()["flight"]["planned_delay_min"] == 35
        assert only_reason.json()["flight"]["delay_reason"] == "Air traffic control"

        # Invalid values are rejected and leave the saved planned delay untouched.
        assert client.patch(f"/api/flights/{fid}?at={AT}", json={"planned_delay_min": -1}).status_code == 400
        assert client.patch(f"/api/flights/{fid}?at={AT}", json={"planned_delay_min": 1441}).status_code == 400
        listed = client.get(f"/api/flights?at={AT}").json()["flights"]
        mine = next(x for x in listed if x["id"] == fid)
        assert mine["planned_delay_min"] == 35

        # A normal flight edit (e.g. notes) keeps the Dispatch-only planned delay + reason.
        noted = client.patch(f"/api/flights/{fid}?at={AT}", json={"notes": "Keep this"})
        assert noted.status_code == 200, noted.text
        assert noted.json()["flight"]["planned_delay_min"] == 35
        assert noted.json()["flight"]["delay_reason"] == "Air traffic control"

        cleared = client.patch(f"/api/flights/{fid}?at={AT}", json={"planned_delay_min": 0})
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["flight"]["planned_delay_min"] is None
        assert cleared.json()["flight"]["delay_reason"] == "Air traffic control"


def test_planned_delay_ui_my_flight_and_reviews():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    mobile = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    card = js.split("function renderDelayReasonCard(f) {")[1].split("async function savePlannedDelay(")[0]
    assert 'id="mf-planned-delay"' in card and "data-planned-delay-save" in card
    assert "Planned delay" in card and "Delay reason" in card
    assert "function parsePlannedDelayInput(raw)" in js and "function fmtPlannedDelay(min)" in js
    assert "async function savePlannedDelay(fid, raw, btn = null)" in js
    assert "body: JSON.stringify({ planned_delay_min: minutes })" in js
    assert "data-planned-delay-save" in js and "ev.target.closest?.('#mf-planned-delay')" in js
    # PC flight recap (review) shows planned delay, actual departure/arrival delay and reason.
    recap = js.split("function renderRecapPage")[1].split("function renderTimelineCard")[0]
    assert "item('Planned delay'" in recap
    assert "item('Actual departure delay', recapSignedMin(stats.departure_delay_min)" in recap
    assert "item('Actual arrival delay', recapSignedMin(stats.arrival_delay_min)" in recap
    assert "item('Delay reason'" in recap
    # Phone flight review has a Delay section with planned, actual departure/arrival and reason.
    rev = mobile.split("function renderFlightReviewPage(f) {")[1].split("function renderHomeTab()")[0]
    assert "<h2>Delay</h2>" in rev
    assert "cell('Planned delay'" in rev and "cell('Actual departure delay'" in rev
    assert "cell('Actual arrival delay'" in rev and "cell('Delay reason'" in rev
    assert "f.planned_delay_min" in rev and "f.delay_reason" in rev
    assert ".delay-reason-card .delay-planned-row" in css and ".delay-planned-badge" in css
    # Phone snapshot field is sent by the backend.
    assert '"planned_delay_min": f.get("planned_delay_min"),' in Path("app/services/mobile.py").read_text(encoding="utf-8")

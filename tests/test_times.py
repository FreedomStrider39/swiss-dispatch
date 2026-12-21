from datetime import date, timedelta

from app.services.times import (
    countdown,
    default_milestones,
    iso,
    local_to_utc,
    parse_iso,
)

STD = "2026-07-01T04:30:00Z"
STA = "2026-07-01T05:40:00Z"


def test_countdown_states():
    milestones = default_milestones()

    before = parse_iso(STD) - timedelta(minutes=90)
    cd = countdown(STD, STA, milestones, before)
    assert cd["phase"] == "pre_departure"
    assert cd["seconds_to_etd"] == 90 * 60
    assert cd["next"]["code"] == "OFP"
    assert [m["state"] for m in cd["milestones"]] == [
        "next", "pending", "pending", "pending", "pending",
    ]
    assert cd["milestones"][0]["at_utc"] == "2026-07-01T03:30:00Z"

    mid = parse_iso(STD) - timedelta(minutes=50)
    cd = countdown(STD, STA, milestones, mid)
    assert [m["state"] for m in cd["milestones"]][:2] == ["done", "next"]
    assert cd["next"]["code"] == "GSX"

    airborne = parse_iso(STD) + timedelta(minutes=10)
    cd = countdown(STD, STA, milestones, airborne)
    assert cd["phase"] == "airborne"
    assert all(m["state"] == "done" for m in cd["milestones"])
    assert cd["next"] is None

    landed = parse_iso(STA) + timedelta(minutes=5)
    assert countdown(STD, STA, milestones, landed)["phase"] == "arrived"


def test_local_to_utc_handles_cet_and_cest():
    assert iso(local_to_utc(date(2026, 1, 15), "06:30", "Europe/Berlin")) == "2026-01-15T05:30:00Z"
    assert iso(local_to_utc(date(2026, 7, 15), "06:30", "Europe/Berlin")) == "2026-07-15T04:30:00Z"

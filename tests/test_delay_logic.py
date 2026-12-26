import json
from datetime import timedelta

from app.services import chain, eta
from app.services.times import parse_iso


def _plan():
    # 300 nm route, 40 min air time plus 10 min taxi-in; filed schedule in-block 10:50Z.
    return {
        "off_utc": "2027-06-15T10:00:00Z",
        "on_utc": "2027-06-15T10:40:00Z",
        "in_utc": "2027-06-15T10:50:00Z",
        "taxi_in_s": 600,
        "taxi_out_s": 1200,
        "tod": 4,
        "fixes": [
            {"id": "F1", "lat": 47.50, "lon": 8.60, "d": 5, "t": 60, "gs": 180, "alt": 2000, "st": "CLB"},
            {"id": "F2", "lat": 48.00, "lon": 9.00, "d": 20, "t": 240, "gs": 300, "alt": 12000, "st": "CLB"},
            {"id": "F3", "lat": 50.00, "lon": 11.00, "d": 150, "t": 1500, "gs": 430, "alt": 35000, "st": "CRZ"},
            {"id": "F4", "lat": 51.00, "lon": 12.00, "d": 250, "t": 2100, "gs": 420, "alt": 35000, "st": "CRZ"},
            {"id": "TOD", "lat": 51.40, "lon": 12.50, "d": 280, "t": 2280, "gs": 400, "alt": 35000, "st": "TOD"},
            {"id": "DEST", "lat": 51.50, "lon": 12.60, "d": 300, "t": 2400, "gs": 250, "alt": 1000, "st": "DSC"},
        ],
    }


def _flight(off_utc="2027-06-15T10:00:00Z"):
    return {
        "track_status": "airborne",
        "actual_off_utc": off_utc,
        "simbrief_params_json": json.dumps({"_ofp_plan": json.dumps(_plan())}),
    }


def test_navlog_projection_during_initial_climb_uses_planned_climb_profile():
    plan = _plan()
    # Just after take-off: low GS (180 kt) and 3,000 ft climbing. Raw distance/GS
    # would add ~55 min; the OFP profile already includes the slow climb legs.
    pos = {
        "lat": 47.52, "lon": 8.65, "alt_ft": 3000, "gs_kt": 180.0,
        "vs_fpm": 2200, "on_ground": 0, "wind_dir": 250, "wind_kt": 25, "oat_c": 10,
    }
    now = parse_iso("2027-06-15T10:01:00Z")
    projected = eta.project_in_block(plan, _flight(), pos, now)
    assert projected is not None
    target = parse_iso("2027-06-15T10:50:00Z")
    assert abs((projected - target).total_seconds()) <= 180

    # A 15-minute late take-off shifts the projection by 15 minutes, not by hours.
    late_off = parse_iso("2027-06-15T10:15:00Z")
    now2 = parse_iso("2027-06-15T10:16:00Z")
    projected2 = eta.project_in_block(plan, _flight("2027-06-15T10:15:00Z"), pos, now2)
    assert projected2 is not None
    assert abs((projected2 - (late_off + timedelta(minutes=50))).total_seconds()) <= 180


def test_live_projection_anchors_to_track_observation_time():
    # A stale tracker position must not keep sliding the estimate later on every poll:
    # the projection is anchored to when the position was observed (track_updated_at).
    pos = {
        "lat": 51.00, "lon": 12.00, "alt_ft": 35000, "gs_kt": 420.0,
        "vs_fpm": 0, "on_ground": 0, "wind_dir": 270, "wind_kt": 30, "oat_c": -50,
    }
    flight = {
        **_flight(),
        "position_json": json.dumps(pos),
        "track_updated_at": "2027-06-15T10:35:00Z",
    }
    at_obs, basis = chain.live_in_block_projection(
        None, flight, parse_iso("2027-06-15T10:35:00Z")
    )
    # Same stale observation evaluated 12 minutes later.
    later, _ = chain.live_in_block_projection(
        None, flight, parse_iso("2027-06-15T10:47:00Z")
    )
    target = parse_iso("2027-06-15T10:50:00Z")
    assert basis == "projected_live"
    assert abs((at_obs - target).total_seconds()) <= 180
    assert later == at_obs


def test_navlog_projection_still_uses_live_performance_in_cruise():
    plan = _plan()
    # In cruise at F4 (250 nm), 10:35Z is 35 min after takeoff (planned t=2100s).
    pos = {
        "lat": 51.00, "lon": 12.00, "alt_ft": 35000, "gs_kt": 420.0,
        "vs_fpm": 0, "on_ground": 0, "wind_dir": 270, "wind_kt": 30, "oat_c": -50,
    }
    now = parse_iso("2027-06-15T10:35:00Z")
    projected = eta.project_in_block(plan, _flight(), pos, now)
    assert projected is not None
    target = parse_iso("2027-06-15T10:50:00Z")
    assert abs((projected - target).total_seconds()) <= 180


def test_chain_prefers_navlog_projection_over_raw_climb_ground_speed():
    flight = {
        **_flight(),
        "position_json": json.dumps({
            "lat": 47.52, "lon": 8.65, "alt_ft": 3000, "gs_kt": 180.0,
            "vs_fpm": 2200, "on_ground": 0,
        }),
    }
    now = parse_iso("2027-06-15T10:01:00Z")
    projected, basis = chain.live_in_block_projection(None, flight, now)
    assert basis == "projected_live"
    target = parse_iso("2027-06-15T10:50:00Z")
    assert abs((projected - target).total_seconds()) <= 180


def test_chain_falls_back_to_raw_projection_without_ofp_plan():
    # No navlog: during initial climb the raw distance/GS projection is ignored
    # so the stable take-off + planned air-time fallback wins.
    flight = {
        "track_status": "airborne",
        "actual_off_utc": "2027-06-15T10:00:00Z",
        "position_json": json.dumps({
            "lat": 47.52, "lon": 8.65, "alt_ft": 3000, "gs_kt": 180.0,
            "vs_fpm": 2200, "on_ground": 0,
        }),
    }
    now = parse_iso("2027-06-15T10:01:00Z")
    assert chain.live_in_block_projection(None, flight, now) is None

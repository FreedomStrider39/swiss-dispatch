"""OFP-trajectory ETA projection (climb / cruise / descent aware).

Real-world flight-planning and EFB systems do not extrapolate the current
instantaneous ground speed over the whole remaining distance: during the
initial climb that speed is still building and would invent huge delays that
melt away minutes later. Instead they follow the planned vertical/lateral
profile from the OFP navlog: locate the aircraft along the route, take the
planned remaining leg times (including the slow climb legs), and adjust for
the live wind anomaly and performance ratio.

This module holds the shared pure-math helpers used by the timing / chain
projection. ``app.services.mobile`` keeps its own copy of the wind model for
the mobile forecast card.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta

from .times import parse_iso


def _num(value) -> float:
    try:
        if value is None or value == "":
            return float("nan")
        return float(value)
    except (TypeError, ValueError):
        return float("nan")


def _leg_projection(lat: float, lon: float, a: dict, b: dict) -> dict:
    kx = math.cos(((float(a["lat"]) + float(b["lat"])) / 2.0) * math.pi / 180.0) * 60.04
    ky = 60.04
    ax = (float(b["lon"]) - float(a["lon"])) * kx
    ay = (float(b["lat"]) - float(a["lat"])) * ky
    px = (lon - float(a["lon"])) * kx
    py = (lat - float(a["lat"])) * ky
    len2 = ax * ax + ay * ay
    t = (px * ax + py * ay) / len2 if len2 > 0 else 0.0
    t = max(0.0, min(1.0, t))
    dx = px - t * ax
    dy = py - t * ay
    return {"t": t, "cross": math.sqrt(dx * dx + dy * dy)}


def _plan_at(fixes: list[dict], key: str, d_nm: float) -> float:
    if not fixes or not math.isfinite(d_nm):
        return float("nan")
    if d_nm <= _num(fixes[0].get("d")):
        return _num(fixes[0].get(key))
    prev = fixes[0]
    for cur in fixes[1:]:
        if _num(cur.get("d")) >= d_nm:
            span = _num(cur.get("d")) - _num(prev.get("d"))
            frac = (d_nm - _num(prev.get("d"))) / span if span > 0 else 0.0
            va, vb = _num(prev.get(key)), _num(cur.get(key))
            fa, fb = math.isfinite(va), math.isfinite(vb)
            if not fa and not fb:
                return float("nan")
            if not fa:
                return vb
            if not fb:
                return va
            return va + frac * (vb - va)
        prev = cur
    return _num(fixes[-1].get(key))


def _along_at_time(fixes: list[dict], elapsed_s: float) -> float:
    if not fixes or not math.isfinite(elapsed_s):
        return float("nan")
    if elapsed_s <= _num(fixes[0].get("t")):
        return _num(fixes[0].get("d"))
    prev = fixes[0]
    for cur in fixes[1:]:
        if _num(cur.get("t")) >= elapsed_s:
            span = _num(cur.get("t")) - _num(prev.get("t"))
            frac = (elapsed_s - _num(prev.get("t"))) / span if span > 0 else 0.0
            return _num(prev.get("d")) + frac * (_num(cur.get("d")) - _num(prev.get("d")))
        prev = cur
    return _num(fixes[-1].get("d"))


def _wind_vec(dir_deg: float, speed_kt: float) -> dict | None:
    if not (math.isfinite(dir_deg) and math.isfinite(speed_kt)) or speed_kt < 0:
        return None
    r = math.radians(dir_deg)
    # Meteorological wind FROM direction -> drift vector (towards) in east/north knots.
    return {"east": -speed_kt * math.sin(r), "north": -speed_kt * math.cos(r)}


def _route_bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlon = lon2 - lon1
    if dlon > 180:
        dlon -= 360
    if dlon < -180:
        dlon += 360
    dl = math.radians(dlon)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def _wind_at_distance(fixes: list[dict], d_nm: float) -> dict | None:
    if not fixes or not math.isfinite(d_nm):
        return None
    a, b, frac = fixes[0], fixes[0], 0.0
    first, last = _num(fixes[0].get("d")), _num(fixes[-1].get("d"))
    if first < d_nm < last:
        for i in range(1, len(fixes)):
            if _num(fixes[i].get("d")) >= d_nm:
                a, b = fixes[i - 1], fixes[i]
                span = _num(b.get("d")) - _num(a.get("d"))
                frac = max(0.0, min(1.0, (d_nm - _num(a.get("d"))) / span)) if span > 0 else 0.0
                break
    elif d_nm >= last:
        a = b = fixes[-1]
    awd, aws = _num(a.get("wd")), _num(a.get("ws"))
    bwd, bws = _num(b.get("wd")), _num(b.get("ws"))
    aok = a.get("wd") is not None and a.get("ws") is not None and math.isfinite(awd) and math.isfinite(aws)
    bok = b.get("wd") is not None and b.get("ws") is not None and math.isfinite(bwd) and math.isfinite(bws)
    if not aok and not bok:
        return None
    if aok and bok:
        diff = ((bwd - awd + 540.0) % 360.0) - 180.0
        wdir = (awd + diff * frac + 360.0) % 360.0
        wspd = aws + (bws - aws) * frac
    elif aok:
        wdir, wspd = awd, aws
    else:
        wdir, wspd = bwd, bws
    vec = _wind_vec(wdir, wspd)
    if vec is None:
        return None
    return {"dir": wdir, "speed": wspd, "east": vec["east"], "north": vec["north"]}


def _leg_plan_gs(fixes: list[dict], i: int) -> float:
    a, b = fixes[i - 1], fixes[i]
    dd = _num(b.get("d")) - _num(a.get("d"))
    dt = _num(b.get("t")) - _num(a.get("t"))
    gs = (dd / dt) * 3600.0 if dt > 0 and dd > 0 else (_num(a.get("gs")) + _num(b.get("gs"))) / 2.0
    if not math.isfinite(gs) or gs < 40:
        cand = _num(b.get("gs"))
        if not math.isfinite(cand) or cand < 40:
            cand = _num(a.get("gs"))
        gs = cand if math.isfinite(cand) and cand >= 40 else 400.0
    return gs


def _leg_tas(fixes: list[dict], i: int) -> float:
    a, b = fixes[i - 1], fixes[i]
    gs = _leg_plan_gs(fixes, i)
    headwind = 0.0
    coords = [_num(a.get("lat")), _num(a.get("lon")), _num(b.get("lat")), _num(b.get("lon"))]
    if all(math.isfinite(v) for v in coords):
        brg = _route_bearing_deg(coords[0], coords[1], coords[2], coords[3])
        w = _wind_at_distance(fixes, (_num(a.get("d")) + _num(b.get("d"))) / 2.0)
        if w:
            ue, un = math.sin(math.radians(brg)), math.cos(math.radians(brg))
            headwind = -(w["east"] * ue + w["north"] * un)
    return max(70.0, min(620.0, gs + headwind))


def _wind_adjusted_seconds(fixes: list[dict], start_nm: float, end_nm: float, opts: dict) -> float:
    total_sec = 0.0
    for i in range(1, len(fixes)):
        a, b = fixes[i - 1], fixes[i]
        d0, d1 = _num(a.get("d")), _num(b.get("d"))
        if not (d1 > d0):
            continue
        s, e = max(start_nm, d0), min(end_nm, d1)
        if not (e > s):
            continue
        frac = (e - s) / (d1 - d0)
        plan_dt = max(0.0, _num(b.get("t")) - _num(a.get("t")))
        plan_gs = _leg_plan_gs(fixes, i)
        adj_gs = plan_gs
        if opts.get("hasLiveWind"):
            coords = [_num(a.get("lat")), _num(a.get("lon")), _num(b.get("lat")), _num(b.get("lon"))]
            brg = _route_bearing_deg(coords[0], coords[1], coords[2], coords[3]) if all(math.isfinite(v) for v in coords) else 0.0
            mid_d = (_num(a.get("d")) + _num(b.get("d"))) / 2.0
            w = _wind_at_distance(fixes, mid_d) or {"east": 0.0, "north": 0.0}
            delta_nm = max(0.0, mid_d - float(opts.get("fromNm") or 0.0))
            decay = math.exp(-delta_nm / max(120.0, float(opts.get("decayNm") or 900.0)))
            east = w["east"] + float(opts.get("anomalyE") or 0.0) * decay
            north = w["north"] + float(opts.get("anomalyN") or 0.0) * decay
            ue, un = math.sin(math.radians(brg)), math.cos(math.radians(brg))
            tailwind = east * ue + north * un
            model_gs = _leg_tas(fixes, i) * float(opts.get("perfRatio") or 1.0) * float(opts.get("tempFactor") or 1.0) + tailwind
            if math.isfinite(model_gs) and model_gs > 80:
                adj_gs = max(plan_gs * 0.6, min(plan_gs * 1.5, model_gs))
        else:
            adj_gs = plan_gs * float(opts.get("fallbackRatio") or 1.0)
        if not math.isfinite(adj_gs) or adj_gs < 40:
            adj_gs = plan_gs
        total_sec += plan_dt * frac * (plan_gs / adj_gs)
    return total_sec


def route_along_nm(fixes: list[dict], lat: float, lon: float) -> float:
    """Along-track route distance (nm) of a live position, or NaN."""
    best = None
    for i in range(1, len(fixes)):
        a, b = fixes[i - 1], fixes[i]
        try:
            al, ao, bl, bo = _num(a.get("lat")), _num(a.get("lon")), _num(b.get("lat")), _num(b.get("lon"))
        except Exception:
            continue
        if not all(math.isfinite(v) for v in (al, ao, bl, bo)):
            continue
        pr = _leg_projection(lat, lon, {"lat": al, "lon": ao}, {"lat": bl, "lon": bo})
        if best is None or pr["cross"] < best["cross"]:
            best = {**pr, "i": i}
    if not best or best["cross"] > 220:
        return float("nan")
    a, b = fixes[best["i"] - 1], fixes[best["i"]]
    return _num(a.get("d")) + best["t"] * (_num(b.get("d")) - _num(a.get("d")))


def project_in_block(plan: dict, flight: dict, pos: dict, now: datetime) -> datetime | None:
    """Projected in-block time from the OFP navlog profile + live position/wind.

    Returns a timezone-aware datetime rounded to the nearest minute, or None
    when the plan has no usable navlog.
    """
    if not isinstance(plan, dict):
        return None
    fixes = plan.get("fixes")
    if not isinstance(fixes, list) or len(fixes) < 2:
        return None
    lat, lon = _num(pos.get("lat")), _num(pos.get("lon"))
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    total_nm = _num(fixes[-1].get("d"))
    total_s = _num(fixes[-1].get("t"))
    if not (math.isfinite(total_nm) and total_nm > 0 and math.isfinite(total_s) and total_s > 0):
        return None
    along_nm = route_along_nm(fixes, lat, lon)
    if not math.isfinite(along_nm):
        off_raw = flight.get("actual_off_utc") or plan.get("off_utc")
        if not off_raw:
            return None
        try:
            elapsed_s = max(0.0, (now - parse_iso(off_raw)).total_seconds())
        except (TypeError, ValueError):
            return None
        along_nm = _along_at_time(fixes, elapsed_s)
    if not math.isfinite(along_nm):
        return None
    along_nm = max(0.0, min(total_nm, along_nm))
    plan_elapsed_s = _plan_at(fixes, "t", along_nm)
    if not math.isfinite(plan_elapsed_s):
        return None

    gs_live = _num(pos.get("gs_kt"))
    gs_plan_now = _plan_at(fixes, "gs", along_nm)
    # Initial climb: the planned navlog already includes the slow climb legs, so
    # do not judge whole-route performance from the still-building climb GS or
    # apply the low-level wind to the remaining cruise/descent legs.
    initial_climb = False
    off_raw = flight.get("actual_off_utc") or plan.get("off_utc")
    if off_raw:
        try:
            elapsed_min = (now - parse_iso(off_raw)).total_seconds() / 60.0
            alt_ft = _num(pos.get("alt_ft"))
            vs_fpm = _num(pos.get("vs_fpm"))
            initial_climb = (
                elapsed_min < 20.0 and (
                    (math.isfinite(alt_ft) and alt_ft < 15000.0)
                    or (math.isfinite(vs_fpm) and vs_fpm > 600.0)
                )
            ) or (elapsed_min < 12.0 and math.isfinite(gs_live) and gs_live < 250.0)
        except (TypeError, ValueError):
            pass
    tod_idx = plan.get("tod") if isinstance(plan.get("tod"), int) else -1
    if tod_idx <= 0:
        tod_idx = next(
            (i for i, x in enumerate(fixes)
             if str(x.get("st") or "").upper() == "TOD" or str(x.get("id") or "").upper() == "TOD"),
            -1,
        )
    tod_d_nm = _num(fixes[tod_idx].get("d")) if tod_idx > 0 else float("nan")
    before_tod = along_nm < tod_d_nm if math.isfinite(tod_d_nm) else True
    live_ok = (
        not initial_climb
        and math.isfinite(gs_live) and gs_live > 90
        and math.isfinite(gs_plan_now) and gs_plan_now > 90
    )
    gs_ratio = max(0.7, min(1.4, gs_live / gs_plan_now)) if live_ok else 1.0
    cruise_scale = gs_ratio if before_tod else 1 + (gs_ratio - 1) * 0.3

    wind_dir_live = _num(pos.get("wind_dir"))
    wind_kt_live = _num(pos.get("wind_kt"))
    has_live_wind = (
        not initial_climb
        and math.isfinite(wind_dir_live) and math.isfinite(wind_kt_live) and wind_kt_live >= 2
    )
    perf_ratio = 1.0
    temp_factor = 1.0
    anomaly_e = anomaly_n = 0.0
    live_model_gs = float("nan")
    wind_active = False
    if has_live_wind:
        live_vec = _wind_vec(wind_dir_live, wind_kt_live)
        plan_now = _wind_at_distance(fixes, along_nm)
        if live_vec:
            plan_e = plan_now["east"] if plan_now else 0.0
            plan_n = plan_now["north"] if plan_now else 0.0
            anomaly_e = live_vec["east"] - plan_e
            anomaly_n = live_vec["north"] - plan_n
            cur_leg = len(fixes) - 1
            for i in range(1, len(fixes)):
                if _num(fixes[i].get("d")) > along_nm:
                    cur_leg = i
                    break
            ca, cb = fixes[cur_leg - 1], fixes[cur_leg]
            coords = [_num(ca.get("lat")), _num(ca.get("lon")), _num(cb.get("lat")), _num(cb.get("lon"))]
            cur_brg = _route_bearing_deg(coords[0], coords[1], coords[2], coords[3]) if all(math.isfinite(v) for v in coords) else 0.0
            ue, un = math.sin(math.radians(cur_brg)), math.cos(math.radians(cur_brg))
            tail_plan_now = plan_e * ue + plan_n * un
            tail_live_now = live_vec["east"] * ue + live_vec["north"] * un
            tas_now = gs_plan_now - tail_plan_now if math.isfinite(gs_plan_now) else _leg_tas(fixes, cur_leg)
            plan_oat = _plan_at(fixes, "oat", along_nm)
            oat_live = _num(pos.get("oat_c"))
            if math.isfinite(oat_live) and math.isfinite(plan_oat) and oat_live > -80 and plan_oat > -80:
                temp_factor = max(0.97, min(1.03, math.sqrt((oat_live + 273.15) / (plan_oat + 273.15))))
            live_model_gs = tas_now * temp_factor + tail_live_now
            if live_ok and math.isfinite(live_model_gs) and live_model_gs > 90:
                perf_ratio = max(0.82, min(1.18, gs_live / live_model_gs))
            wind_active = True
    wind_opts = {
        "hasLiveWind": wind_active,
        "anomalyE": anomaly_e,
        "anomalyN": anomaly_n,
        "perfRatio": perf_ratio,
        "tempFactor": temp_factor,
        "fallbackRatio": gs_ratio,
        "fromNm": along_nm,
        "decayNm": 900.0,
    }

    taxi_in_s = _num(plan.get("taxi_in_s"))
    if not math.isfinite(taxi_in_s):
        p_in = parse_iso(plan["in_utc"]) if plan.get("in_utc") else None
        p_on = parse_iso(plan["on_utc"]) if plan.get("on_utc") else None
        taxi_in_s = max(0.0, (p_in - p_on).total_seconds()) if p_in and p_on else 0.0
    taxi_in_s = max(0.0, taxi_in_s)

    rem_plan_s = max(0.0, total_s - plan_elapsed_s)
    rem_s = (
        _wind_adjusted_seconds(fixes, along_nm, total_nm, wind_opts)
        if wind_active else rem_plan_s / cruise_scale
    )
    if not (rem_s > 0) and rem_plan_s > 0:
        rem_s = rem_plan_s / cruise_scale
    if not (rem_s > 0):
        rem_s = 0.0
    projected = now + timedelta(seconds=rem_s + taxi_in_s)
    secs = projected.second + projected.microsecond / 1_000_000
    projected = projected.replace(second=0, microsecond=0)
    if secs >= 30:
        projected += timedelta(minutes=1)
    return projected

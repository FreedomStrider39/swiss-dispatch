"""Mobile companion (installable PWA) relay, live state publisher and Web Push.

The phone PWA (docs/mobile, hosted on GitHub Pages) never talks to the desktop PC
directly. Instead it exchanges a small amount of data through Supabase using the
existing ``public.flight_events`` table as a mailbox:

  * ``mobile_state_<pair-token>``  one row kept updated by this desktop backend with the
    live flights, schedules, GSX gate/phase and the Web Push VAPID public key.
  * ``mobile_push_<token>_<device>`` rows created by the phone with its Web Push
    subscription and notification preferences.
  * ``mobile_cmd_<token>`` rows created by the phone for commands such as ``pause`` /
    ``resume`` MSFS at TOD and ``test_push``.

The local backend uses the Supabase service_role key from .env for the relay (the phone
signs in with its normal pilot account and reads/writes via RLS). When the service key is
not configured the companion is simply inactive; the rest of Dispatch is unaffected.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import html as html_lib
import json
import math
import os
import re
import secrets
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from .. import config
from ..db import row, rows, session, set_setting
from . import cloud as cloud_service
from . import flights as flights_service
from . import metar as metar_service
from . import news as news_service
from . import volanta_public
from .times import iso, now_utc, parse_iso
from ..tracking import gsx as gsx_service
from ..tracking.base import TrackerError
from ..tracking.service import apply_gsx_in_block, poll_tracker, tracker_health

PWA_URL = "https://freedomstrider39.github.io/swiss-dispatch/mobile/"
TOKEN_KEY = "mobile_pair_token"
VAPID_PRIVATE_KEY = "mobile_vapid_private_pem"
VAPID_PUBLIC_KEY = "mobile_vapid_public_key"
STATE_ROW_KEY = "mobile_state_row_id"
PROFILE_ROW_KEY = "mobile_profile_row_id"
PROFILE_HASH_KEY = "mobile_profile_hash"
TIMING_MARKS_KEY = "mobile_timing_marks"
NOTIFIED_KEY = "mobile_notified"
NEWS_SEEN_KEY = "mobile_news_seen"
TEST_PUSH_KEY = "mobile_test_push"
WORKER_SECONDS = 1.5  # legacy minimum; the worker now adapts between live and idle
WORKER_ACTIVE_SECONDS = 3.0
WORKER_BUSY_SECONDS = 5.0
WORKER_IDLE_SECONDS = 20.0
CLOUD_PULL_SECONDS = 60.0
# Reduced mode = desktop window minimised/hidden. The UI stops all timers and the worker
# below slows down (idle 20s -> 60s, hot live 3s -> 5s) and pulls the cloud less often.
REDUCED_IDLE_SECONDS = 60.0
REDUCED_LIVE_SECONDS = 5.0
# Request budgets for the Cloudflare Worker relay (free plan: 100k requests/day).
# Poll the phone->desktop command row, connected devices, push subscriptions and the
# profile row on their own slow timers instead of every worker cycle. While a flight is
# live (or an own flight departs within the next hour, or GSX is active) the HOT timers
# below apply so live tracking/phone pause commands stay fast; otherwise the much
# slower IDLE timers apply (roughly 70% fewer Worker requests on a quiet PC).
COMMANDS_POLL_SECONDS = 10.0
COMMANDS_POLL_IDLE_SECONDS = 30.0
CLIENTS_POLL_SECONDS = 60.0
CLIENTS_POLL_IDLE_SECONDS = 300.0
PROFILE_RECHECK_SECONDS = 300.0
PROFILE_RECHECK_IDLE_SECONDS = 1800.0
# A live flight whose tracker track_updated_at is older than this is stale for CADENCE
# purposes only (it still displays as live and can still complete normally).
LIVE_TRACK_STALE_MS = 12 * 60 * 1000
SUBS_REFRESH_SECONDS = 120.0
SUBS_REFRESH_IDLE_SECONDS = 900.0
STATE_IDLE_MIN_INTERVAL_SECONDS = 30.0
STATE_IDLE_HEARTBEAT_SECONDS = 900.0
TRACKER_INTERVAL = 1.0
STATE_KIND_PREFIX = "mobile_state_"
PUSH_KIND_PREFIX = "mobile_push_"
CMD_KIND_PREFIX = "mobile_cmd_"
CLIENT_KIND_PREFIX = "mobile_client_"
NEWS_URL = "https://simpleflying.com/feed/"
NEWS_SOURCE_URL = "https://simpleflying.com/"
NEWS_REFRESH_SECONDS = 900.0
NEWS_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"

_runtime: dict[str, Any] = {
    "task": None,
    "last_sync": None,
    "last_error": "",
    "devices": 0,
    "last_event": "",
    "last_command": "",
    "clients": 0,
    "clients_at": 0.0,
}
_subs: list[dict] = []
_subs_at: float = 0.0
_track_at: dict[str, float] = {}
_news: list[dict] = []
_news_at: float = 0.0
_news_fetched: str = ""
_news_error: str = ""
# Heavy per-flight track history (charts / map trail / landing metrics) is static for
# completed or landed flights; cache it by flight + newest snapshot so an idle worker
# does not re-read every track_snapshot raw_json row on each cycle.
_heavy_cache: dict[str, tuple[tuple, dict]] = {}
# Aircraft photo/spec media cache: short TTL so PC refreshes/photo uploads/airline moves
# reach the phone snapshot quickly. Values are (monotonic_cached_at, media_dict).
_MEDIA_CACHE_TTL_SEC = 15.0
_MEDIA_CACHE_MAX = 64
_media_cache: dict[str, tuple[float, dict]] = {}


_relay_auth = {"apikey": "", "bearer": ""}


def _set_relay_auth(apikey: str, bearer: str) -> None:
    _relay_auth["apikey"] = str(apikey or "")
    _relay_auth["bearer"] = str(bearer or "")


def relay_configured(conn=None) -> bool:
    """True when the phone relay can authenticate.

    Priority: service_role key (if configured), then the signed-in pilot's Supabase
    access token, then the public anon relay key (requires the mobile_* RLS policies
    from supabase/schema.sql).
    """
    if not (config.SUPABASE_URL and config.SUPABASE_ANON_KEY):
        return False
    if config.SUPABASE_SERVICE_ROLE_KEY:
        return True
    if conn is not None:
        try:
            if cloud_service.authenticated(conn):
                return True
        except Exception:  # noqa: BLE001
            pass
    return True


def enabled() -> bool:
    # Worker starts whenever Supabase is configured; _cycle waits for the pilot sign-in
    # (or service key) before publishing. DISPATCH_MOBILE_RELAY=off is an emergency
    # kill-switch to stop all phone relay traffic against Supabase.
    val = os.getenv("DISPATCH_MOBILE_RELAY", "1").strip().lower()
    if val in ("0", "off", "false", "no", "disabled"):
        return False
    return bool(config.SUPABASE_URL and (config.SUPABASE_SERVICE_ROLE_KEY or config.SUPABASE_ANON_KEY))


def _simconnect_detected() -> bool:
    try:
        from . import simpause as simpause_service
        return bool(simpause_service.connected())
    except Exception:  # noqa: BLE001
        return False


def _setting(conn, key: str) -> str:
    found = row(conn, "SELECT value FROM settings WHERE key = ?", (key,))
    return str(found["value"]) if found and found.get("value") is not None else ""


def _setting_json(conn, key: str, default: Any) -> Any:
    raw = _setting(conn, key)
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


def _save_json(conn, key: str, value: Any) -> None:
    set_setting(conn, key, json.dumps(value, separators=(",", ":")))


PAIR_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PAIR_CODE_LEN = 8


def _new_pair_token() -> str:
    return "".join(secrets.choice(PAIR_ALPHABET) for _ in range(PAIR_CODE_LEN))


def get_pair_token(conn) -> str:
    token = _setting(conn, TOKEN_KEY).strip()
    canonical = token.upper()
    if re.fullmatch(r"[A-Z0-9]{6,80}", canonical):
        if token != canonical:
            # Migrate an old mixed-case code to uppercase; the phone also tries
            # uppercase/lowercase variants so an already-paired phone keeps working.
            set_setting(conn, TOKEN_KEY, canonical)
            token = canonical
        return token
    token = _new_pair_token()
    set_setting(conn, TOKEN_KEY, token)
    conn.execute(
        "DELETE FROM settings WHERE key IN (?, ?, ?)",
        (STATE_ROW_KEY, PROFILE_ROW_KEY, PROFILE_HASH_KEY),
    )
    return token


def reset_pair_token(conn) -> str:
    token = _new_pair_token()
    set_setting(conn, TOKEN_KEY, token)
    set_setting(conn, STATE_ROW_KEY, "")
    set_setting(conn, PROFILE_ROW_KEY, "")
    set_setting(conn, PROFILE_HASH_KEY, "")
    _subs.clear()
    _subs_at = 0.0
    return token


def ensure_vapid(conn) -> tuple[str, str]:
    """Return (private_pem, public_key_base64url); generate and persist on first use."""
    private_pem = _setting(conn, VAPID_PRIVATE_KEY)
    public_b64 = _setting(conn, VAPID_PUBLIC_KEY)
    if private_pem and public_b64:
        return private_pem, public_b64
    try:
        from cryptography.hazmat.primitives import serialization
        from py_vapid import Vapid

        vapid = Vapid()
        vapid.generate_keys()
        private_pem = vapid.private_pem().decode("utf-8")
        raw_pub = vapid.public_key.public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        public_b64 = base64.urlsafe_b64encode(raw_pub).rstrip(b"=").decode("ascii")
    except Exception:  # pragma: no cover - dependency missing in an old install
        return "", ""
    set_setting(conn, VAPID_PRIVATE_KEY, private_pem)
    set_setting(conn, VAPID_PUBLIC_KEY, public_b64)
    return private_pem, public_b64


def relay_token(conn) -> str:
    """Relay key shared with the phone.

    When the desktop is signed in, the pilot's Supabase user id is used: the phone is
    signed into the same account, so it finds this desktop automatically without any
    QR code or manual code. Otherwise the manual pairing code is used.
    """
    try:
        user = cloud_service.current_user(conn) or {}
        uid = str(user.get("id") or "").strip()
        if uid:
            return uid
    except Exception:  # noqa: BLE001
        pass
    return get_pair_token(conn)


def pairing_info(conn) -> dict:
    token = relay_token(conn)
    auto_account = bool(str((cloud_service.current_user(conn) or {}).get("id") or "").strip())
    _, public_b64 = ensure_vapid(conn)
    return {
        "configured": relay_configured(conn),
        "token": token,
        "auto_account": auto_account,
        "pwa_url": f"{PWA_URL}#pair={token}",
        "vapid_public_key": public_b64,
        "devices": int(_runtime.get("devices") or 0),
        "last_sync": _runtime.get("last_sync"),
        "last_error": _runtime.get("last_error") or "",
        "last_event": _runtime.get("last_event") or "",
        "last_command": _runtime.get("last_command") or "",
    }


# ---------------------------------------------------------------------------
# Small helpers + Python port of the live ETA / TOD forecast
# ---------------------------------------------------------------------------

def _num(value: Any) -> float:
    try:
        out = float(value)
        return out if math.isfinite(out) else float("nan")
    except (TypeError, ValueError):
        return float("nan")


def _ms(value: Any) -> float:
    if not value:
        return float("nan")
    try:
        dt = parse_iso(str(value))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp() * 1000.0
    except Exception:
        return float("nan")


def _iso_from_ms(ms: float) -> str | None:
    if not math.isfinite(ms):
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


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


def flight_forecast(f: dict, now_ms: float | None = None) -> dict:
    """Port of the desktop's wind-aware ETA/TOD forecast (used for mobile + alerts)."""
    now_ms = float(now_ms if now_ms is not None else time.time() * 1000.0)
    t = f.get("track") or {}
    pos = t.get("position") or {}
    plan = f.get("ofp_plan") or {}
    fixes = plan.get("fixes") if isinstance(plan.get("fixes"), list) else []
    off_ms = _ms(t.get("off_utc"))
    on_ms = _ms(t.get("on_utc"))
    in_ms = _ms(t.get("in_utc"))
    track_status = str(t.get("status") or "").lower()
    completed = (
        f.get("status") == "completed"
        or math.isfinite(in_ms)
        or math.isfinite(on_ms)
        or track_status in ("landed", "in_block")
    )
    eta_planned_ms = _ms(f.get("eta_utc"))
    est_in_ms = _ms(pos.get("est_in_utc"))
    est_on_ms = _ms(pos.get("est_on_utc"))
    lat, lon = _num(pos.get("lat")), _num(pos.get("lon"))
    gs_live = _num(pos.get("gs_kt"))
    alt_ft = _num(pos.get("alt_ft"))
    has_pos = (
        math.isfinite(lat) and math.isfinite(lon)
        and abs(lat) <= 90 and abs(lon) <= 180
        and not (abs(lat) < 1e-9 and abs(lon) < 1e-9)
    )
    og_raw = pos.get("on_ground")
    on_ground_now = og_raw in (True, 1, "1", "true", "True")
    airborne = (not completed) and (not on_ground_now) and (
        math.isfinite(off_ms)
        or track_status == "airborne"
        or (math.isfinite(alt_ft) and og_raw in (0, "0", False))
    )

    out = {
        "completed": bool(completed),
        "airborne": bool(airborne),
        "hasPlan": len(fixes) > 1,
        "plannedEtaMs": eta_planned_ms,
        "estInMs": est_in_ms,
        "estOnMs": est_on_ms,
        "gsLive": gs_live,
        "altFt": alt_ft,
        "etaMs": float("nan"),
        "etaSource": "",
        "todMs": float("nan"),
        "todSource": "",
        "todPassed": False,
        "todIdent": "",
        "todDistNm": float("nan"),
        "distToTodNm": float("nan"),
        "alongNm": float("nan"),
        "remainingNm": float("nan"),
        "flownNm": float("nan"),
        "totalNm": float("nan"),
        "eteMin": float("nan"),
        "todInMin": float("nan"),
        "gsPlan": float("nan"),
        "gsRatio": 1.0,
        "stage": "",
        "landingMs": float("nan"),
        "taxiInMin": float("nan"),
    }
    if completed:
        actual = in_ms if math.isfinite(in_ms) else (on_ms if math.isfinite(on_ms) else eta_planned_ms)
        out.update({"etaMs": actual, "etaSource": "actual"})
        if len(fixes) > 1:
            done_nm = _num(fixes[-1].get("d"))
            if math.isfinite(done_nm) and done_nm > 0:
                out.update({
                    "totalNm": done_nm, "alongNm": done_nm,
                    "flownNm": done_nm, "remainingNm": 0.0,
                })
        else:
            done_nm = _gc_route_nm(f)
            if math.isfinite(done_nm) and done_nm > 0:
                out.update({
                    "totalNm": done_nm, "alongNm": done_nm,
                    "flownNm": done_nm, "remainingNm": 0.0,
                })
        return out

    if len(fixes) < 2:
        # Friend / shared flights often have no SimBrief navlog yet (the OFP plan is not
        # always synced). Fall back to the great-circle origin->dest route and the live
        # position so progress, remaining distance, ETA and TOD still work. Never invent a
        # TOD from altitude alone: TOD is where the remaining distance equals the descent
        # distance, so a climb-out hours from destination can never fire "TOD reached".
        total_nm = _gc_route_nm(f)
        rem_nm = float("nan")
        along_nm = float("nan")
        if airborne and has_pos:
            dest = f.get("dest") or {}
            dlat, dlon = _num(dest.get("lat")), _num(dest.get("lon"))
            if math.isfinite(dlat) and math.isfinite(dlon):
                rem_nm = _nm_between(lat, lon, dlat, dlon)
        if math.isfinite(total_nm) and total_nm > 0:
            if math.isfinite(rem_nm):
                along_nm = max(0.0, min(total_nm, total_nm - rem_nm))
            elif airborne:
                plan_dur_s = float("nan")
                if math.isfinite(eta_planned_ms) and math.isfinite(off_ms) and eta_planned_ms > off_ms:
                    plan_dur_s = (eta_planned_ms - off_ms) / 1000.0
                else:
                    block_min = _num(f.get("air_time_min"))
                    if not (math.isfinite(block_min) and block_min > 0):
                        block_min = _num(f.get("block_min"))
                    if math.isfinite(block_min) and block_min > 0:
                        plan_dur_s = block_min * 60.0
                if math.isfinite(plan_dur_s) and plan_dur_s > 0 and math.isfinite(off_ms):
                    frac = max(0.0, min(1.0, ((now_ms - off_ms) / 1000.0) / plan_dur_s))
                    along_nm = total_nm * frac
            else:
                along_nm = 0.0
        if math.isfinite(total_nm) and total_nm > 0 and math.isfinite(along_nm):
            out.update({
                "totalNm": total_nm,
                "alongNm": along_nm,
                "flownNm": along_nm,
                "remainingNm": max(0.0, total_nm - along_nm),
            })

        eta_ms = eta_planned_ms
        out["etaSource"] = "plan"
        # Anchor position-based ETA/TOD to when the tracker position was observed. If the
        # feed goes quiet, the countdown keeps counting down to a fixed arrival time instead
        # of re-adding the same remaining distance/GS every tick (which froze 2h48 left).
        track_ms = _ms(t.get("updated_at"))
        anchor_ms = now_ms
        if math.isfinite(track_ms) and track_ms <= now_ms:
            anchor_ms = track_ms
        if airborne:
            vs_fpm = _num(pos.get("vs_fpm"))
            trend = str(t.get("trend") or "").lower()
            climbing = (math.isfinite(vs_fpm) and vs_fpm > 400) or trend == "climb"
            # Always use the live position + actual ground speed once airborne, including
            # the initial climb: great-circle remaining distance / current GS is the same
            # flight-time-remaining formula ElevateX shows. The tracker EIBT/ELDT can be
            # stale (scheduled ETD + planned duration) and must never shorten the remaining
            # time below what the aircraft can physically fly.
            if (
                math.isfinite(rem_nm) and rem_nm >= 0
                and math.isfinite(gs_live) and gs_live > 80
            ):
                rem_s = (rem_nm / gs_live) * 3600.0
                eta_ms = anchor_ms + rem_s * 1000.0
                out["etaSource"] = "live"
                out["eteMin"] = (eta_ms - now_ms) / 60000.0
            else:
                tracker_eta = est_in_ms if math.isfinite(est_in_ms) else est_on_ms
                min_eta = (
                    anchor_ms + (rem_nm / 700.0) * 3600.0 * 1000.0
                    if math.isfinite(rem_nm) and rem_nm > 0 else -math.inf
                )
                if (
                    math.isfinite(tracker_eta) and tracker_eta > now_ms + 30000.0
                    and tracker_eta >= min_eta
                ):
                    eta_ms = tracker_eta
                    out["etaSource"] = "tracker"
                if math.isfinite(eta_ms) and eta_ms > now_ms:
                    out["eteMin"] = (eta_ms - now_ms) / 60000.0
        out["etaMs"] = eta_ms
        out["landingMs"] = eta_ms

        # Rule-based TOD only when the live position and altitude are valid, the climb is
        # over, and the remaining distance has actually closed to the descent distance.
        if (
            airborne and has_pos and not climbing
            and math.isfinite(rem_nm) and rem_nm >= 0 and math.isfinite(alt_ft)
            and math.isfinite(gs_live) and gs_live > 80
        ):
            elev = _num(((f.get("arrival_briefing") or {}).get("airport") or {}).get("elevation_ft"))
            if not math.isfinite(elev):
                elev = _num((f.get("dest") or {}).get("elevation_ft"))
            dest_elev = elev if math.isfinite(elev) else 0.0
            to_descend = alt_ft - dest_elev
            if to_descend > 4000:
                descent_nm = max(20.0, (to_descend / 1000.0) * 3.0 + 8.0)
                if alt_ft < 30000:
                    descent_nm = max(descent_nm, 80.0)
                dist_to_tod = rem_nm - descent_nm
                if math.isfinite(total_nm):
                    out["todDistNm"] = max(0.0, total_nm - descent_nm)
                if dist_to_tod <= 0.5:
                    out["todMs"] = now_ms
                    out["todSource"] = "passed"
                    out["todPassed"] = True
                    out["distToTodNm"] = 0.0
                    out["todInMin"] = 0.0
                else:
                    tod_s = (dist_to_tod / gs_live) * 3600.0
                    tod_ms = anchor_ms + tod_s * 1000.0
                    out["todMs"] = tod_ms
                    out["todSource"] = "rule"
                    out["distToTodNm"] = dist_to_tod
                    out["todInMin"] = (tod_ms - now_ms) / 60000.0
        return out

    last = fixes[-1]
    total_nm = _num(last.get("d"))
    total_s = _num(last.get("t"))
    planned_off_ms = _ms(plan.get("off_utc"))
    ref_off_ms = off_ms if math.isfinite(off_ms) else planned_off_ms
    tod_idx = plan.get("tod") if isinstance(plan.get("tod"), int) else next(
        (i for i, x in enumerate(fixes) if str(x.get("st") or "").upper() == "TOD" or str(x.get("id") or "").upper() == "TOD"),
        -1,
    )
    if not (isinstance(tod_idx, int) and tod_idx > 0):
        tod_idx = -1

    along_nm = float("nan")
    along_from_pos = False
    if has_pos and airborne:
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
        if best and best["cross"] <= 220:
            a, b = fixes[best["i"] - 1], fixes[best["i"]]
            along_nm = _num(a.get("d")) + best["t"] * (_num(b.get("d")) - _num(a.get("d")))
            along_from_pos = True
    elapsed_s = (now_ms - off_ms) / 1000.0 if math.isfinite(off_ms) else float("nan")
    using_live = airborne and (math.isfinite(along_nm) or math.isfinite(elapsed_s))
    if not math.isfinite(along_nm):
        if not airborne:
            # On the ground the route has not started: progress stays at the departure end and
            # never advances with the clock (same rule as the desktop forecast).
            plan_elapsed_s = 0.0
        elif math.isfinite(elapsed_s):
            plan_elapsed_s = max(0.0, min(total_s, elapsed_s))
        else:
            plan_elapsed_s = max(0.0, min(total_s, (now_ms - ref_off_ms) / 1000.0)) if math.isfinite(ref_off_ms) else 0.0
        along_nm = 0.0
        for i in range(1, len(fixes)):
            a, b = fixes[i - 1], fixes[i]
            if _num(b.get("t")) >= plan_elapsed_s:
                span = _num(b.get("t")) - _num(a.get("t"))
                frac = (plan_elapsed_s - _num(a.get("t"))) / span if span > 0 else 0.0
                along_nm = _num(a.get("d")) + frac * (_num(b.get("d")) - _num(a.get("d")))
                break
            along_nm = _num(b.get("d"))
    else:
        plan_elapsed_s = _plan_at(fixes, "t", along_nm)
    along_nm = max(0.0, min(total_nm, along_nm)) if math.isfinite(total_nm) else 0.0

    # 2) Wind-aware ground speed model. Planned wind at each navlog fix + live wind from
    #    the tracker: propagate the live-vs-planned wind anomaly with distance decay and
    #    scale leg TAS by live performance, then rebuild ETA/TOD leg by leg.
    gs_plan_now = _plan_at(fixes, "gs", along_nm)
    tod_d_nm = _num(fixes[tod_idx].get("d")) if tod_idx > 0 else float("nan")
    before_tod = along_nm < tod_d_nm if math.isfinite(tod_d_nm) else True
    # Initial climb: right after take-off the ground speed is still low and building.
    # Raw distance/GS would show hours of remaining air time; keep the planned navlog
    # climb profile (same rule as eta.project_in_block) until the aircraft is established.
    initial_climb = False
    if airborne:
        off_raw = t.get("off_utc") or plan.get("off_utc")
        off_raw_ms = _ms(off_raw)
        if math.isfinite(off_raw_ms):
            elapsed_min = (now_ms - off_raw_ms) / 60000.0
            vs_fpm = _num(pos.get("vs_fpm"))
            initial_climb = (
                elapsed_min < 20.0 and (
                    (math.isfinite(alt_ft) and alt_ft < 15000.0)
                    or (math.isfinite(vs_fpm) and vs_fpm > 600.0)
                )
            ) or (elapsed_min < 12.0 and math.isfinite(gs_live) and gs_live < 250.0)
    live_ok = (
        not initial_climb
        and math.isfinite(gs_live) and gs_live > 90 and math.isfinite(gs_plan_now) and gs_plan_now > 90
    )
    gs_ratio = max(0.7, min(1.4, gs_live / gs_plan_now)) if live_ok else 1.0
    cruise_scale = gs_ratio if before_tod else 1 + (gs_ratio - 1) * 0.3
    wind_dir_live = _num(pos.get("wind_dir"))
    wind_kt_live = _num(pos.get("wind_kt"))
    has_live_wind = (
        airborne and not initial_climb
        and math.isfinite(wind_dir_live) and math.isfinite(wind_kt_live) and wind_kt_live >= 2
    )
    perf_ratio = 1.0
    temp_factor = 1.0
    anomaly_e = anomaly_n = 0.0
    wind_delta_kt = float("nan")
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
            wind_delta_kt = tail_live_now - tail_plan_now
            tas_now = gs_plan_now - tail_plan_now if math.isfinite(gs_plan_now) else _leg_tas(fixes, cur_leg)
            oat_live = _num(pos.get("oat_c"))
            oat_plan = _plan_at(fixes, "oat", along_nm)
            if math.isfinite(oat_live) and math.isfinite(oat_plan) and oat_live > -80 and oat_plan > -80:
                # Constant-Mach TAS scales with sqrt(temperature): apply live-vs-planned OAT deviation.
                temp_factor = max(0.97, min(1.03, math.sqrt((oat_live + 273.15) / (oat_plan + 273.15))))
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

    # 3) ETA & TOD. The last navlog fix is touchdown; SimBrief's on-blocks ETA adds taxi-in.
    taxi_in_s = _num(plan.get("taxi_in_s"))
    if not math.isfinite(taxi_in_s):
        p_in, p_on = _ms(plan.get("in_utc")), _ms(plan.get("on_utc"))
        taxi_in_s = max(0.0, (p_in - p_on) / 1000.0) if math.isfinite(p_in) and math.isfinite(p_on) else 0.0
    taxi_in_s = max(0.0, taxi_in_s)
    taxi_out_s = _num(plan.get("taxi_out_s"))
    if not math.isfinite(taxi_out_s):
        p_out, p_off = _ms(plan.get("out_utc")), _ms(plan.get("off_utc"))
        taxi_out_s = max(0.0, (p_off - p_out) / 1000.0) if math.isfinite(p_out) and math.isfinite(p_off) else 0.0
    taxi_out_s = max(0.0, taxi_out_s)

    eta_ms = tod_ms = float("nan")
    effective_ratio = 1.0
    tod_source = ""
    tod_passed = False
    tod_in_min = float("nan")
    tod_dist_nm = float("nan")
    if using_live:
        rem_plan_s = max(0.0, total_s - plan_elapsed_s)
        rem_s = (
            _wind_adjusted_seconds(fixes, along_nm, total_nm, wind_opts)
            if wind_active else rem_plan_s / cruise_scale
        )
        if not (rem_s > 0) and rem_plan_s > 0:
            rem_s = rem_plan_s / cruise_scale
        # Same formula as ElevateX's live map client: great-circle distance from the live
        # aircraft position to the destination airport / ACTUAL current ground speed.
        # As the aircraft slows for approach, live GS drops and the ETE extends naturally.
        live_ete_s = float("nan")
        rem_dist_now = float("nan")
        if has_pos:
            dest = f.get("dest") or {}
            dlat, dlon = _num(dest.get("lat")), _num(dest.get("lon"))
            if math.isfinite(dlat) and math.isfinite(dlon):
                rem_dist_nm = _nm_between(lat, lon, dlat, dlon)
                if math.isfinite(rem_dist_nm):
                    rem_dist_now = rem_dist_nm
                    if math.isfinite(gs_live) and gs_live >= 80:
                        live_ete_s = (rem_dist_nm / gs_live) * 3600.0
        # Used also in the initial climb - the tracker EIBT/ELDT is only a fallback when
        # no live position/GS is available and it is physically plausible.
        if math.isfinite(live_ete_s) and live_ete_s > 0:
            rem_s = live_ete_s
        if rem_s > 0 and rem_plan_s > 0:
            effective_ratio = rem_plan_s / rem_s
        eta_ms = now_ms + rem_s * 1000.0 + taxi_in_s * 1000.0
        out["etaSource"] = "live"
        tracker_eta_ms = (
            est_in_ms
            if math.isfinite(est_in_ms)
            else (est_on_ms + taxi_in_s * 1000.0 if math.isfinite(est_on_ms) else float("nan"))
        )
        min_tracker_eta = (
            now_ms + (rem_dist_now / 700.0) * 3600.0 * 1000.0 + taxi_in_s * 1000.0
            if math.isfinite(rem_dist_now) and rem_dist_now > 0 else -math.inf
        )
        if (
            not (math.isfinite(live_ete_s) and live_ete_s > 0)
            and math.isfinite(tracker_eta_ms) and tracker_eta_ms > now_ms + 30000.0
            and tracker_eta_ms >= min_tracker_eta
        ):
            eta_ms = tracker_eta_ms
            out["etaSource"] = "tracker"
        if tod_idx > 0:
            tod_dist_nm = tod_d_nm
            if along_nm >= tod_d_nm - 0.5:
                tod_passed = True
                tod_ms = now_ms
                tod_source = "passed"
            else:
                rem_to_tod_s = max(0.0, _num(fixes[tod_idx].get("t")) - plan_elapsed_s)
                to_tod_s = (
                    _wind_adjusted_seconds(fixes, along_nm, tod_d_nm, wind_opts)
                    if wind_active else rem_to_tod_s / cruise_scale
                )
                if not (to_tod_s > 0) and rem_to_tod_s > 0:
                    to_tod_s = rem_to_tod_s / cruise_scale
                tod_ms = now_ms + to_tod_s * 1000.0
                tod_source = "live"
                tod_in_min = to_tod_s / 60.0
    else:
        # Not airborne yet: shift the planned take-off for a delayed schedule or an actual
        # pushback, so the forecast on-blocks time already reflects the departure delay.
        out_ms = _ms(t.get("out_utc"))
        etd_now_ms = _ms(f.get("etd_utc"))
        candidates = []
        if math.isfinite(ref_off_ms):
            candidates.append(ref_off_ms)
        if math.isfinite(etd_now_ms):
            candidates.append(etd_now_ms + taxi_out_s * 1000.0)
        if math.isfinite(out_ms):
            candidates.append(out_ms + taxi_out_s * 1000.0)
        base_off_ms = max(candidates) if candidates else float("nan")
        eta_ms = base_off_ms + total_s * 1000.0 + taxi_in_s * 1000.0 if math.isfinite(base_off_ms) else eta_planned_ms
        out["etaSource"] = "plan"
        if tod_idx > 0:
            tod_dist_nm = tod_d_nm
            tod_ms = base_off_ms + _num(fixes[tod_idx].get("t")) * 1000.0 if math.isfinite(base_off_ms) else float("nan")
            tod_source = "plan"
            tod_in_min = max(0.0, (tod_ms - now_ms) / 60000.0) if math.isfinite(tod_ms) else float("nan")
    out["gsRatio"] = effective_ratio if math.isfinite(effective_ratio) else 1.0
    out["perfRatio"] = perf_ratio
    out["windAdjusted"] = bool(wind_active)
    out["windDeltaKt"] = wind_delta_kt
    out["tempFactor"] = temp_factor
    out["liveModelGs"] = live_model_gs

    dist_to_tod = float("nan")
    if tod_idx > 0 and math.isfinite(tod_d_nm):
        dist_to_tod = 0.0 if tod_passed else max(0.0, tod_d_nm - along_nm)
    next_fix = next((x for x in fixes if _num(x.get("d")) > along_nm), last)
    out.update({
        "etaMs": eta_ms,
        "etaSource": out.get("etaSource") or "",
        "todMs": tod_ms,
        "todSource": tod_source,
        "todPassed": bool(tod_passed),
        "todInMin": tod_in_min,
        "todDistNm": tod_dist_nm,
        "distToTodNm": dist_to_tod,
        "todIdent": str(fixes[tod_idx].get("id") or "TOD") if tod_idx > 0 else "",
        "alongNm": along_nm,
        "remainingNm": max(0.0, total_nm - along_nm),
        "flownNm": along_nm,
        "totalNm": total_nm,
        "eteMin": max(0.0, (eta_ms - now_ms) / 60000.0) if math.isfinite(eta_ms) else float("nan"),
        "gsPlan": gs_plan_now,
        "gsRatio": gs_ratio,
        "stage": str(next_fix.get("st") or ""),
        "landingMs": eta_ms - taxi_in_s * 1000.0 if math.isfinite(eta_ms) else float("nan"),
        "taxiInMin": taxi_in_s / 60.0,
    })
    return out


# ---------------------------------------------------------------------------
# Mobile snapshot payloads
# ---------------------------------------------------------------------------

def _nm_between(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius_nm = 3440.065
    to_rad = math.pi / 180.0
    p1, p2 = lat1 * to_rad, lat2 * to_rad
    dp, dl = (lat2 - lat1) * to_rad, (lon2 - lon1) * to_rad
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius_nm * math.asin(min(1.0, math.sqrt(a)))


def _gc_route_nm(f: dict) -> float:
    """Great-circle origin -> destination distance in NM, or NaN when coordinates are missing."""
    o = f.get("origin") or {}
    d = f.get("dest") or {}
    olat, olon = _num(o.get("lat")), _num(o.get("lon"))
    dlat, dlon = _num(d.get("lat")), _num(d.get("lon"))
    if not all(math.isfinite(v) for v in (olat, olon, dlat, dlon)):
        return float("nan")
    if abs(olat) > 90 or abs(dlat) > 90 or abs(olon) > 180 or abs(dlon) > 180:
        return float("nan")
    if abs(olat) < 1e-9 and abs(olon) < 1e-9:
        return float("nan")
    if abs(dlat) < 1e-9 and abs(dlon) < 1e-9:
        return float("nan")
    return _nm_between(olat, olon, dlat, dlon)


def _flight_curve(f: dict) -> list[list[float]]:
    """SimBrief OFP route as [lat, lon] points (origin -> fixes -> destination)."""
    o = f.get("origin") or {}
    d = f.get("dest") or {}
    olat, olon = _num(o.get("lat")), _num(o.get("lon"))
    dlat, dlon = _num(d.get("lat")), _num(d.get("lon"))
    if not (math.isfinite(olat) and math.isfinite(olon)):
        return []
    fixes = (f.get("ofp_plan") or {}).get("fixes") if isinstance(f.get("ofp_plan"), dict) else None
    fixes = fixes if isinstance(fixes, list) else []
    valid = []
    for x in fixes:
        if not isinstance(x, dict):
            continue
        la, lo = _num(x.get("lat")), _num(x.get("lon"))
        if math.isfinite(la) and math.isfinite(lo) and not (la == 0 and lo == 0):
            valid.append([la, lo])
    pts: list[list[float]] = []
    if valid:
        if _nm_between(olat, olon, valid[0][0], valid[0][1]) > 2.0:
            pts.append([olat, olon])
        for p in valid:
            if not pts or _nm_between(pts[-1][0], pts[-1][1], p[0], p[1]) > 0.05:
                pts.append(p)
        if math.isfinite(dlat) and math.isfinite(dlon) and _nm_between(pts[-1][0], pts[-1][1], dlat, dlon) > 2.0:
            pts.append([dlat, dlon])
    if len(pts) < 2 and math.isfinite(dlat) and math.isfinite(dlon):
        return [[olat, olon], [dlat, dlon]]
    return pts


def mobile_flight(f: dict, now_ms: float) -> dict:
    fc = flight_forecast(f, now_ms)
    t = f.get("track") or {}
    status = f.get("status")
    total_nm = _num(fc.get("totalNm"))
    along_nm = _num(fc.get("alongNm"))
    track_status = str(t.get("status") or "").lower()
    landed_or_done = bool(
        status == "completed"
        or fc.get("completed")
        or t.get("on_utc") or t.get("in_utc")
        or track_status in ("landed", "in_block")
    )
    if landed_or_done:
        progress = 1.0
    elif (
        status == "live"
        and fc.get("airborne")
        and math.isfinite(total_nm)
        and total_nm > 0
        and math.isfinite(along_nm)
    ):
        progress = max(0.0, min(1.0, along_nm / total_nm))
    else:
        progress = 0.0
    # On the ground the route progress has not started: never report flown distance/nm
    # to the phone until the aircraft is actually airborne.
    if not landed_or_done and not fc.get("airborne"):
        fc["alongNm"] = 0.0
        fc["flownNm"] = 0.0
        if math.isfinite(total_nm) and total_nm > 0:
            fc["remainingNm"] = total_nm
    # The flight form can leave cruise level / alternate blank even when a SimBrief OFP
    # has been imported. Fall back to the OFP briefing so the phone's Flight information
    # card shows the real level, alternate and route instead of N/A.
    plan = f.get("ofp_plan") if isinstance(f.get("ofp_plan"), dict) else {}
    briefing = plan.get("briefing") if isinstance(plan.get("briefing"), dict) else {}
    flight_level = f.get("flight_level")
    if not flight_level and briefing.get("cruise_alt_ft") not in (None, ""):
        try:
            cruise_alt = float(briefing.get("cruise_alt_ft"))
            if cruise_alt >= 1000:
                flight_level = f"FL{int(round(cruise_alt / 100))}"
        except (TypeError, ValueError):
            pass
    alternate = f.get("alternate")
    if not alternate and isinstance(briefing.get("alternate"), dict):
        altn = briefing["alternate"]
        alternate = altn.get("icao") or altn.get("iata") or None
    route = f.get("route") or briefing.get("route") or None
    return _clean({
        "id": f.get("id"),
        "flight_number": f.get("flight_number"),
        "callsign": f.get("callsign"),
        "status": status,
        "timing": f.get("timing"),
        "origin": {
            "icao": (f.get("origin") or {}).get("icao"),
            "iata": (f.get("origin") or {}).get("iata"),
            "name": (f.get("origin") or {}).get("name"),
            "city": (f.get("origin") or {}).get("city"),
            "tz": (f.get("origin") or {}).get("tz"),
            "lat": (f.get("origin") or {}).get("lat"),
            "lon": (f.get("origin") or {}).get("lon"),
        },
        "dest": {
            "icao": (f.get("dest") or {}).get("icao"),
            "iata": (f.get("dest") or {}).get("iata"),
            "name": (f.get("dest") or {}).get("name"),
            "city": (f.get("dest") or {}).get("city"),
            "tz": (f.get("dest") or {}).get("tz"),
            "lat": (f.get("dest") or {}).get("lat"),
            "lon": (f.get("dest") or {}).get("lon"),
        },
        "curve": _flight_curve(f),
        "aircraft": f.get("aircraft"),
        "gates": f.get("gates"),
        "etd_utc": f.get("etd_utc"),
        "eta_utc": f.get("eta_utc"),
        "filed_etd_utc": f.get("filed_etd_utc"),
        "filed_eta_utc": f.get("filed_eta_utc"),
        "block_min": f.get("block_min"),
        "air_time_min": f.get("air_time_min"),
        "distance_nm": f.get("distance_nm"),
        "fuel_burn_kg": f.get("fuel_burn_kg"),
        "fuel_flow_kg_h": f.get("fuel_flow_kg_h"),
        "pax": f.get("pax"),
        # Compact SimBrief plan figures for the phone flight review (fuel, weights, distances).
        "plan": {
            "total_burn": briefing.get("total_burn"),
            "route_distance_nm": briefing.get("route_distance_nm"),
            "air_distance_nm": briefing.get("air_distance_nm"),
            "gc_distance_nm": briefing.get("gc_distance_nm"),
            "passengers": briefing.get("passengers"),
            "pax_actual": briefing.get("pax_actual"),
            "fuel": briefing.get("fuel") if isinstance(briefing.get("fuel"), dict) else {},
            "weights": briefing.get("weights") if isinstance(briefing.get("weights"), dict) else {},
            "times": briefing.get("times") if isinstance(briefing.get("times"), dict) else {},
            "aircraft": {
                "max_passengers": (
                    (briefing.get("aircraft") or {}).get("max_passengers")
                    if isinstance(briefing.get("aircraft"), dict) else None
                ),
            },
        },
        "waypoints": [
            str(fix.get("id") or "").strip()
            for fix in (plan.get("fixes") if isinstance(plan.get("fixes"), list) else [])
            if isinstance(fix, dict) and str(fix.get("id") or "").strip()
        ][:80],
        "milestones": [
            {"code": m.get("code"), "offset_min": m.get("offset_min")}
            for m in (f.get("milestones") or [])
            if isinstance(m, dict)
        ],
        "route": route,
        "alternate": alternate,
        "flight_level": flight_level,
        "released": f.get("released"),
        "delay_reason": f.get("delay_reason"),
        "planned_delay_min": f.get("planned_delay_min"),
        "pilot": f.get("pilot"),
        "airline": f.get("airline"),
        "simbrief_url": f.get("simbrief_url"),
        "track": {
            "status": t.get("status"),
            "source": t.get("source"),
            "updated_at": t.get("updated_at"),
            "out_utc": t.get("out_utc"),
            "off_utc": t.get("off_utc"),
            "on_utc": t.get("on_utc"),
            "in_utc": t.get("in_utc"),
            "deboarding_required": bool(t.get("deboarding_required")),
            "deboarding_done_utc": t.get("deboarding_done_utc"),
            "position": t.get("position") or {},
            "trend": t.get("trend") or "",
        },
        "forecast": fc,
        "progress": progress,
        "updated_at": f.get("updated_at"),
    })


def _strip_html(value: Any, limit: int = 260) -> str:
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", str(value or ""))
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "\u2026"
    return text


def parse_simple_flying_feed(xml_text: str) -> list[dict]:
    """Latest Simple Flying RSS items -> compact news cards for the mobile Home/News tab."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    out: list[dict] = []
    for item in root.findall(".//item")[:14]:
        def child_text(tag: str) -> str:
            found = item.find(tag)
            return (found.text or "").strip() if found is not None and found.text else ""

        title = _strip_html(child_text("title"), 180)
        link = child_text("link")
        if not title or not link:
            continue
        image = ""
        for enc in item.findall("enclosure"):
            if str(enc.attrib.get("type") or "").startswith("image/") and enc.attrib.get("url"):
                image = str(enc.attrib.get("url"))
                break
        if not image:
            for el in item.iter():
                if str(el.tag).endswith("}content") or str(el.tag).endswith("}thumbnail"):
                    url = el.attrib.get("url")
                    if url:
                        image = str(url)
                        break
        desc = _strip_html(child_text("description"), 260)
        if not image:
            content = item.find("{http://purl.org/rss/1.0/modules/content/}encoded")
            m = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', content.text or "" if content is not None else "")
            if m:
                image = m.group(1)
        creator_el = item.find("{http://purl.org/dc/elements/1.1/}creator")
        author = _strip_html(creator_el.text if creator_el is not None else "", 80)
        categories = [_strip_html(c.text, 40) for c in item.findall("category") if c.text][:4]
        out.append({
            "title": title,
            "link": link,
            "summary": desc,
            "image": image,
            "published": child_text("pubDate"),
            "author": author,
            "categories": categories,
            "source": "Simple Flying",
        })
    return out


def _collect_new_news(conn) -> list[dict]:
    """Return newly published official news items since the last worker cycle.

    The first run only seeds the seen list so old headlines are never pushed as a
    backlog when the phone/worker starts up.
    """
    current = [it for it in news_service.items() if isinstance(it, dict)]
    seen = _setting_json(conn, NEWS_SEEN_KEY, None)
    if not isinstance(seen, list):
        # Wait for the first successful feed load before seeding the seen list; seeding
        # an empty list would push old headlines as a backlog once the feed arrives.
        if not current:
            return []
        links = [str(it.get("link") or "").strip() for it in current if it.get("link")]
        _save_json(conn, NEWS_SEEN_KEY, links[-200:])
        conn.commit()
        return []
    seen_set = {str(x) for x in seen if x}
    fresh: list[dict] = []
    for item in current:
        link = str(item.get("link") or "").strip()
        if link and link not in seen_set:
            fresh.append(item)
            seen_set.add(link)
            seen.append(link)
    if fresh:
        _save_json(conn, NEWS_SEEN_KEY, seen[-200:])
        conn.commit()
    return fresh


async def _refresh_news(client: httpx.AsyncClient) -> None:
    global _news, _news_at, _news_fetched, _news_error
    try:
        res = await client.get(
            NEWS_URL,
            headers={"User-Agent": NEWS_UA, "Accept": "application/rss+xml, application/xml, text/xml, */*"},
            timeout=12.0,
        )
        res.raise_for_status()
        items = parse_simple_flying_feed(res.text)
        if items:
            _news = items
            _news_at = time.monotonic()
            _news_fetched = iso(now_utc())
            _news_error = ""
        else:
            _news_error = "Simple Flying feed returned no items"
    except Exception as exc:  # noqa: BLE001 - news is best effort
        _news_error = f"{type(exc).__name__}: {exc}"[:180]
        # Do not wipe already cached headlines on a transient network error.
        if _news:
            _news_at = time.monotonic() - NEWS_REFRESH_SECONDS + 120.0


def _own_uid(conn) -> str | None:
    return _setting(conn, "cloud_user_id") or None


def followed_flight_id(conn) -> int | None:
    """Flight the desktop pilot is following (locked on the map + phone alerts)."""
    raw = str(_setting(conn, "follow_flight_id") or "").strip()
    try:
        fid = int(raw)
    except (TypeError, ValueError):
        return None
    return fid if fid > 0 else None


def _pilot_name(conn) -> str:
    return (
        _setting(conn, "pilot_name")
        or _setting(conn, "profile_full_name")
        or _setting(conn, "cloud_display_name")
        or "Pilot"
    )


def _profile_info(conn) -> dict:
    """Pilot profile card data (same details as the desktop pilot card)."""
    full_name = _setting(conn, "profile_full_name") or _setting(conn, "cloud_display_name") or _pilot_name(conn)
    return {
        "name": _pilot_name(conn),
        "full_name": full_name,
        "email": _setting(conn, "cloud_email"),
        "simbrief_user": _setting(conn, "simbrief_user") or config.SIMBRIEF_USER,
        "date_of_birth": _setting(conn, "profile_dob"),
        "home_bases": list(config.HOME_AIRPORTS),
        "photo": _setting(conn, "profile_photo"),
        "signature": _setting(conn, "profile_signature"),
    }


def apply_timing_marks(conn, snapshot: dict) -> None:
    """Record where along the route the timing code changed (on time -> delayed -> late).

    The mobile progress bar uses these marks to fade from the timing colour up to the
    point the flight became delayed/late, then continue in orange/red from there.
    """
    flights = snapshot.get("flights") if isinstance(snapshot, dict) else None
    if not isinstance(flights, list):
        return
    raw = _setting_json(conn, TIMING_MARKS_KEY, {})
    if not isinstance(raw, dict):
        raw = {}
    next_map: dict[str, list[dict]] = {}
    for f in flights:
        status = f.get("status")
        if status == "cancelled":
            continue
        code = str((f.get("timing") or {}).get("code") or "on_time")
        track = f.get("track") or {}
        anchor = track.get("off_utc") or f.get("etd_utc") or ""
        key = f"{f.get('id')}:{anchor}"
        prog = max(0.0, min(1.0, _num(f.get("progress")) if math.isfinite(_num(f.get("progress"))) else 0.0))
        marks = raw.get(key) if isinstance(raw.get(key), list) else []
        clean_marks = []
        for m in marks:
            if not isinstance(m, dict) or not isinstance(m.get("code"), str):
                continue
            at = _num(m.get("at"))
            if not math.isfinite(at):
                continue
            clean_marks.append({"at": max(0.0, min(1.0, at)), "code": m["code"]})
        clean_marks.sort(key=lambda m: m["at"])
        if not clean_marks:
            clean_marks = [{"at": 0.0, "code": code}]
        elif clean_marks[-1]["code"] != code:
            last_at = clean_marks[-1]["at"]
            at = max(prog, last_at)
            new_mark = {"at": round(at, 4), "code": code}
            if len(clean_marks) > 1 and at - last_at < 0.002:
                clean_marks[-1] = new_mark
            else:
                clean_marks.append(new_mark)
        # Never show a transition beyond the currently flown portion when progress is 0.
        next_map[key] = clean_marks
        f["timing_marks"] = clean_marks
    if next_map != raw:
        _save_json(conn, TIMING_MARKS_KEY, next_map)


def clear_airframe_media_cache(reg: Any = None) -> None:
    """Drop cached mobile aircraft media (all, or one registration)."""
    code = str(reg or "").strip().upper()
    if code:
        _media_cache.pop(code, None)
    else:
        _media_cache.clear()


def _airframe_media(conn, reg: Any) -> dict:
    """Aircraft photo/spec details for the mobile FR24-style flight page.

    Synced from the SAME data the PC profile uses: the airframe database, the fleet
    airline assignment and a manually uploaded fleet photo (which wins over the
    database photo). Short cache TTL so changes on the PC reach the phone.
    """
    code = str(reg or "").strip().upper()
    if not code:
        return {}
    now_mono = time.monotonic()
    cached = _media_cache.get(code)
    if cached is not None and now_mono - float(cached[0]) < _MEDIA_CACHE_TTL_SEC:
        return dict(cached[1])
    try:
        found = row(
            conn,
            "SELECT photo_url, photo_thumb_url, photo_credit, photo_page_url, manufacturer, model, operator, "
            "msn, line_number, engines, built, first_flight, registered, operator_icao, owner, country, aircraft_type "
            "FROM airframe_db WHERE UPPER(reg) = ?",
            (code,),
        )
        fleet = row(
            conn,
            """SELECT ac.type_icao, ac.type_name, ac.notes,
                      al.icao AS airline_icao, al.name AS airline_name,
                      ap.photo AS custom_photo
               FROM aircraft ac
               LEFT JOIN airline al ON al.id = ac.airline_id
               LEFT JOIN aircraft_photo ap ON UPPER(ap.reg) = UPPER(ac.reg)
               WHERE UPPER(ac.reg) = ?""",
            (code,),
        )
    except Exception:  # noqa: BLE001 - minimal DBs may not have all tables
        return {}
    media: dict[str, Any] = {}
    if found:
        keys = (
            "photo_url", "photo_thumb_url", "photo_credit", "photo_page_url",
            "manufacturer", "model", "photo_url", "msn", "line_number", "engines",
            "built", "first_flight", "registered", "operator_icao", "owner",
            "country", "aircraft_type",
        )
        for key in keys:
            if found.get(key):
                media[key] = found.get(key)
        if found.get("operator"):
            media["operator"] = found.get("operator")
    if fleet:
        # The fleet assignment (moved in Fleet settings on the PC) is authoritative for
        # the airline/operator shown on the phone, not the older airframe-db operator.
        if fleet.get("airline_name"):
            media["operator"] = fleet.get("airline_name")
            media["airline_name"] = fleet.get("airline_name")
        if fleet.get("airline_icao"):
            media["operator_icao"] = fleet.get("airline_icao")
            media["airline_icao"] = fleet.get("airline_icao")
        for key in ("type_icao", "type_name"):
            if fleet.get(key):
                media[key] = fleet.get(key)
        if fleet.get("custom_photo"):
            # Same precedence as the PC airframe profile: manual fleet photo wins.
            media["photo_url"] = fleet.get("custom_photo")
            media["photo_thumb_url"] = fleet.get("custom_photo")
            media["photo_credit"] = "Custom photo"
            media["photo_custom"] = True
            media.pop("photo_page_url", None)
    if len(_media_cache) >= _MEDIA_CACHE_MAX and code not in _media_cache:
        for old_code, _ in sorted(_media_cache.items(), key=lambda kv: kv[1][0])[: max(1, len(_media_cache) - _MEDIA_CACHE_MAX + 1)]:
            _media_cache.pop(old_code, None)
    _media_cache[code] = (now_mono, media)
    return dict(media)


def _track_chart_series(
    conn, flight_id: Any, max_points: int = 90, points: list[dict] | None = None
) -> list[dict]:
    """Compact altitude/speed samples for the mobile map card graph."""
    if flight_id is None and points is None:
        return []
    if points is None:
        try:
            from . import recap as recap_service

            pts = recap_service.track_points(conn, int(flight_id), limit=5000)
        except Exception:  # noqa: BLE001 - chart is best effort
            return []
    else:
        pts = points
    series: list[dict] = []
    for p in pts:
        t = p.get("t")
        if not t:
            continue
        alt = _num(p.get("alt_ft"))
        gs = _num(p.get("gs_kt"))
        if not (math.isfinite(alt) or math.isfinite(gs)):
            continue
        series.append({
            "t": t,
            "alt_ft": int(round(alt)) if math.isfinite(alt) else None,
            "gs_kt": round(gs, 1) if math.isfinite(gs) else None,
        })
    if len(series) > max_points:
        step = (len(series) - 1) / float(max_points - 1)
        series = [series[int(round(i * step))] for i in range(max_points)]
    return series


GSX_STAND_PHASES = frozenset({
    "on stand", "boarding", "deboarding", "refueling", "catering", "cleaning", "lavatory",
    "water", "de-icing", "services completed", "gsx ready", "gpu", "jetway", "stairs",
})


def _promote_gsx_stand_flight(flight_snaps: list[dict], gsx: dict | None, desktop_uid: str | None) -> None:
    """Mark the next own upcoming flight LIVE while GSX reports the aircraft at the stand."""
    if not isinstance(gsx, dict) or not gsx.get("available"):
        return
    phase = str(gsx.get("phase") or "").strip().lower()
    if phase not in GSX_STAND_PHASES:
        return

    def is_own(sf: dict) -> bool:
        pilot = (sf.get("pilot") or {}).get("id") if isinstance(sf.get("pilot"), dict) else None
        return not desktop_uid or not pilot or pilot == desktop_uid

    own = [sf for sf in flight_snaps if is_own(sf) and sf.get("status") != "cancelled"]
    if any(sf.get("status") == "live" for sf in own):
        return
    upcoming = [sf for sf in own if sf.get("status") == "upcoming"]
    if not upcoming:
        return
    def departure(sf: dict) -> float:
        ms = _ms(sf.get("etd_utc"))
        return ms if math.isfinite(ms) else float("inf")
    target = min(upcoming, key=departure)
    target["status"] = "live"


def _gsx_target_flight_id(
    flight_snaps: list[dict],
    gsx: dict | None,
    desktop_uid: str | None,
    now_ms: float,
) -> Any:
    """The single own flight GSX on this PC belongs to.

    GSX reports one shared cockpit state (airport, gate, phase). Applying "boarding"
    to every upcoming flight at that airport alerts all future flights at once; scope
    it to the live/nearest own flight at the GSX airport (and matching gate if known).
    """
    if not isinstance(gsx, dict) or not gsx.get("available"):
        return None
    airport = gsx.get("airport") if isinstance(gsx.get("airport"), dict) else {}
    gsx_ap = str(airport.get("icao") or "").strip().upper()
    gsx_gate = re.sub(r"[^A-Z0-9]", "", str(gsx.get("gate") or "").upper())

    def is_own(sf: dict) -> bool:
        pilot = (sf.get("pilot") or {}).get("id") if isinstance(sf.get("pilot"), dict) else None
        return not desktop_uid or not pilot or pilot == desktop_uid

    def grounded(sf: dict) -> bool:
        track = sf.get("track") if isinstance(sf.get("track"), dict) else {}
        return bool(
            track.get("on_utc") or track.get("in_utc")
            or str(track.get("status") or "").strip().lower() in ("landed", "in_block")
        )

    def matches(sf: dict) -> bool:
        if not isinstance(sf, dict) or not is_own(sf):
            return False
        if sf.get("status") in ("completed", "cancelled"):
            return False
        if not gsx_ap:
            return True  # airport unknown (e.g. log fallback): gate/time scoring still picks one flight
        side = "dest" if grounded(sf) else "origin"
        ap = sf.get(side) if isinstance(sf.get(side), dict) else {}
        return str(ap.get("icao") or "").strip().upper() == gsx_ap

    def gate_match(sf: dict) -> bool:
        if not gsx_gate:
            return False
        gates = sf.get("gates") if isinstance(sf.get("gates"), dict) else {}
        side = "arrival" if grounded(sf) else "departure"
        gate = re.sub(r"[^A-Z0-9]", "", str(gates.get(side) or "").upper())
        return bool(gate) and gate == gsx_gate

    def score(sf: dict) -> tuple:
        ms = _ms(sf.get("etd_utc"))
        diff = abs(ms - now_ms) if math.isfinite(ms) else float("inf")
        return (
            0 if sf.get("status") == "live" else 1,
            0 if gate_match(sf) else 1,
            diff,
        )

    candidates = [sf for sf in (flight_snaps or []) if matches(sf)]
    if not candidates:
        return None
    return min(candidates, key=score).get("id")


def _pilot_stats(conn, items: list[dict], desktop_uid: str | None, now: datetime) -> dict:
    """This-week totals for the mobile welcome hero (mirrors the desktop home stats)."""
    def num(value) -> float:
        if value in (None, ""):
            return float("nan")
        try:
            n = float(value)
        except (TypeError, ValueError):
            return float("nan")
        return n if math.isfinite(n) else float("nan")

    home = row(conn, "SELECT tz FROM airport WHERE icao = ?", (config.HOME_AIRPORT,)) or {}
    try:
        tz = ZoneInfo(home.get("tz") or "UTC")
    except Exception:  # noqa: BLE001
        tz = timezone.utc
    local_today = now.astimezone(tz).date()
    week_start = local_today - timedelta(days=local_today.weekday())
    totals = {"pax": 0.0, "dist": 0.0, "fuel": 0.0, "cargo": 0.0, "hours": 0.0}
    flight_count = 0
    for f in items or []:
        if not isinstance(f, dict) or f.get("status") != "completed":
            continue
        pilot = f.get("pilot") if isinstance(f.get("pilot"), dict) else {}
        if desktop_uid and pilot.get("id") and pilot.get("id") != desktop_uid:
            continue
        track = f.get("track") if isinstance(f.get("track"), dict) else {}
        ref_iso = (
            track.get("out_utc") or track.get("off_utc")
            or f.get("filed_etd_utc") or f.get("etd_utc")
        )
        try:
            ref_date = parse_iso(ref_iso).astimezone(tz).date()
        except Exception:  # noqa: BLE001
            continue
        if ref_date < week_start or ref_date > local_today:
            continue
        plan = f.get("ofp_plan") if isinstance(f.get("ofp_plan"), dict) else {}
        briefing = plan.get("briefing") if isinstance(plan.get("briefing"), dict) else {}
        weights = briefing.get("weights") if isinstance(briefing.get("weights"), dict) else {}
        pax = num(f.get("pax"))
        if not math.isfinite(pax) or pax <= 0:
            pax = next(
                (v for v in (
                    num(briefing.get("passengers")),
                    num(briefing.get("pax_actual")),
                    num(weights.get("pax_count")),
                ) if math.isfinite(v) and v > 0),
                float("nan"),
            )
        if math.isfinite(pax) and pax > 0:
            totals["pax"] += pax
        dist = num(briefing.get("route_distance_nm"))
        if not math.isfinite(dist) or dist <= 0:
            dist = num(f.get("distance_nm"))
        if math.isfinite(dist) and dist > 0:
            totals["dist"] += dist
        fuel = num(briefing.get("total_burn"))
        if not math.isfinite(fuel) or fuel <= 0:
            fuel = num(f.get("fuel_burn_kg"))
        if math.isfinite(fuel) and fuel > 0:
            totals["fuel"] += fuel
        cargo = num(weights.get("payload"))
        if not math.isfinite(cargo):
            cargo = num(weights.get("cargo"))
        if math.isfinite(cargo) and cargo > 0:
            totals["cargo"] += cargo
        try:
            out_dt = parse_iso(track.get("out_utc"))
            in_dt = parse_iso(track.get("in_utc"))
            minutes = (in_dt - out_dt).total_seconds() / 60.0 if in_dt > out_dt else float("nan")
        except Exception:  # noqa: BLE001
            minutes = float("nan")
        if not math.isfinite(minutes) or minutes <= 0:
            minutes = num(f.get("block_min"))
        if math.isfinite(minutes) and minutes > 0:
            totals["hours"] += minutes / 60.0
        flight_count += 1
    return {
        "period": "this week",
        "flights": flight_count,
        "pax": int(round(totals["pax"])),
        "dist": int(round(totals["dist"])),
        "fuel": int(round(totals["fuel"])),
        "cargo": int(round(totals["cargo"])),
        "hours": math.floor(totals["hours"] * 10.0 + 0.5) / 10.0,
    }


def build_snapshot(conn, items: list[dict], gsx: dict | None, now: datetime, weather: list[dict] | None = None) -> dict:
    now_ms = now.timestamp() * 1000.0
    _, public_b64 = ensure_vapid(conn)
    token = get_pair_token(conn)
    gsx = gsx or {}
    desktop_uid = _own_uid(conn)
    flight_snaps = []
    for f in items:
        sf = mobile_flight(f, now_ms)
        ac = sf.get("aircraft") if isinstance(sf.get("aircraft"), dict) else {}
        media = _airframe_media(conn, ac.get("reg"))
        if media:
            sf["aircraft"] = {**ac, **media}
        flight_snaps.append(sf)
    _promote_gsx_stand_flight(flight_snaps, gsx, desktop_uid)
    latest_snap: dict[str, int] = {}
    try:
        for tr in rows(
            conn,
            "SELECT flight_id, MAX(id) AS max_id FROM track_snapshot "
            "WHERE flight_id IS NOT NULL GROUP BY flight_id",
        ):
            latest_snap[str(tr.get("flight_id"))] = int(tr.get("max_id") or 0)
    except Exception:  # noqa: BLE001 - cache is best effort
        latest_snap = {}
    for f, sf in zip(items, flight_snaps):
        track = sf.get("track") if isinstance(sf.get("track"), dict) else {}
        landed = bool(
            sf.get("status") == "completed"
            or track.get("on_utc") or track.get("in_utc")
        )
        needs_points = sf.get("status") == "live" or landed
        if not needs_points or f.get("id") is None:
            continue
        fid = str(f.get("id"))
        cache_key = (
            fid,
            str(f.get("updated_at") or ""),
            str(f.get("created_at") or ""),
            str(f.get("etd_utc") or ""),
            str(f.get("eta_utc") or ""),
            str(f.get("flight_number") or ""),
            latest_snap.get(fid, 0),
            str(sf.get("status") or ""),
            bool(landed),
            str(track.get("on_utc") or ""),
            str(track.get("in_utc") or ""),
        )
        cached = _heavy_cache.get(fid)
        if cached and cached[0] == cache_key:
            for key, value in cached[1].items():
                sf[key] = value
            continue
        pts = None
        try:
            from . import recap as recap_service

            pts = recap_service.track_points(conn, int(f["id"]), limit=5000)
        except Exception:  # noqa: BLE001
            pts = None
        heavy: dict = {}
        if sf.get("status") == "live" or landed:
            chart_series = _track_chart_series(conn, f.get("id"), points=pts)
            if chart_series:
                heavy["track_series"] = chart_series
        if sf.get("status") == "live":
            # Actual flown path (lat/lon/altitude) for the altitude-coloured map trail.
            # Only live flights need the large trail; completed reviews use track_series.
            if pts:
                try:
                    trail_pts = [
                        p for p in pts
                        if p.get("lat") is not None and p.get("lon") is not None
                    ]
                    if len(trail_pts) > 500:
                        step = (len(trail_pts) - 1) / 499.0
                        trail_pts = [trail_pts[int(round(i * step))] for i in range(500)]
                    heavy["trail"] = [
                        {
                            "lat": round(float(p["lat"]), 5),
                            "lon": round(float(p["lon"]), 5),
                            "alt_ft": (
                                int(round(float(p["alt_ft"])))
                                if p.get("alt_ft") is not None else None
                            ),
                        }
                        for p in trail_pts
                    ]
                except Exception:  # noqa: BLE001 - trail is best effort
                    pass
        if landed and pts:
            try:
                metrics = recap_service.tracker_landing_metrics(conn, int(f["id"]))
                if metrics.get("fpm") is not None:
                    heavy["landing_fpm"] = metrics["fpm"]
                if metrics.get("g") is not None:
                    heavy["landing_g"] = metrics["g"]
                if metrics.get("speed_kt") is not None:
                    heavy["landing_speed_kt"] = metrics["speed_kt"]
                if metrics.get("fpm") is None:
                    on_ms = _ms(track.get("on_utc") or track.get("in_utc"))
                    fpm = recap_service._landing_fpm(
                        pts, on_ms if math.isfinite(on_ms) else None
                    )
                    if fpm is not None:
                        heavy["landing_fpm"] = fpm
            except Exception:  # noqa: BLE001
                pass
        for key, value in heavy.items():
            sf[key] = value
        if len(_heavy_cache) > 96:
            for old_key in list(_heavy_cache.keys())[:-64]:
                _heavy_cache.pop(old_key, None)
        _heavy_cache[fid] = (cache_key, heavy)
    test_push = _setting_json(conn, TEST_PUSH_KEY, None)
    if isinstance(test_push, dict):
        # Test pushes are one-shot signals: keep them in the snapshot for 10 minutes
        # so every phone can pick them up, then drop them so an old test can never
        # pop again on a later app launch.
        try:
            tp_at = parse_iso(str(test_push.get("at") or ""))
            if (now - tp_at).total_seconds() > 600:
                test_push = None
        except Exception:  # noqa: BLE001
            test_push = None
    profile = _profile_info(conn)
    # Large binary profile assets (photo + ID signature) ride in their own profile row.
    profile_public = {k: v for k, v in profile.items() if k not in ("photo", "signature")}
    profile_hash = hashlib.sha1(
        json.dumps(profile, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return _clean({
        "v": 1,
        "updated_at": iso(now),
        "relay_configured": relay_configured(conn),
        "pair_token_hint": token[:4],
        "desktop_user_id": desktop_uid,
        "pilot_name": _pilot_name(conn),
        "profile": profile_public,
        "profile_hash": profile_hash,
        "pilot_stats": _pilot_stats(conn, items, desktop_uid, now),
        "vapid_public_key": public_b64,
        "test_push": test_push,
        "sim_paused": _setting(conn, "sim_paused").strip() == "1" and _simconnect_detected(),
        "follow_flight_id": followed_flight_id(conn),
        "flights": flight_snaps,
        "tracker": (
            (lambda th: (
                {**th, "error": None}
                if (not any(
                        str(f.get("status") or "") == "live"
                        and not (f.get("track") or {}).get("on_utc")
                        and not (f.get("track") or {}).get("in_utc")
                        and str((f.get("track") or {}).get("status") or "").lower() not in ("landed", "in_block", "cancelled", "diverted")
                        for f in flight_snaps)
                    and "not found" in str(th.get("error") or "").lower())
                else th
            ))(tracker_health())
        ),
        "gsx": {
            "available": bool(gsx.get("available")),
            "running": bool(gsx.get("running")),
            "phase": gsx.get("phase") or "",
            "detail": gsx.get("detail") or "",
            "gate": gsx.get("gate") or "",
            "airport": (gsx.get("airport") or {}).get("icao") if isinstance(gsx.get("airport"), dict) else "",
            "services": [
                {
                    "id": s.get("id"),
                    "name": s.get("name"),
                    "state": s.get("state"),
                    "active": bool(s.get("active")),
                }
                for s in (gsx.get("services") or [])
                if isinstance(s, dict)
            ][:12],
        },
        "weather": weather or [],
        "news": news_service.items(),
        "news_updated_at": news_service.updated_at() or None,
        "news_source": {"name": "SWISS Group Newsroom", "url": "https://newsroom.swiss.com/en/"},
        "news_sources": news_service.source_list(),
        "news_error": news_service.error(),
    })


# ---------------------------------------------------------------------------
# Supabase relay over REST (service_role key)
# ---------------------------------------------------------------------------

def _headers() -> dict:
    key = _relay_auth.get("apikey") or config.SUPABASE_SERVICE_ROLE_KEY or config.SUPABASE_ANON_KEY
    bearer = _relay_auth.get("bearer") or config.SUPABASE_SERVICE_ROLE_KEY or key
    return {
        "apikey": key,
        "Authorization": f"Bearer {bearer}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _rest(path: str) -> str:
    return f"{config.SUPABASE_URL.rstrip('/')}/rest/v1/{path.lstrip('/')}"


def _relay_is_hot(snapshot: dict) -> bool:
    """True while fast relay timers are worth their Worker requests.

    Hot = any live flight, an own/upcoming flight within one hour of departure (also
    the first hour overdue), or GSX actively running on this PC. Everything else uses
    the slow IDLE timers (commands 30 s, devices 5 min, subscriptions 15 min, profile
    probe 30 min, idle heartbeat 15 min).
    """
    try:
        now_ms = now_utc().timestamp() * 1000.0
    except Exception:  # noqa: BLE001
        now_ms = time.time() * 1000.0
    for f in snapshot.get("flights") or []:
        if not isinstance(f, dict):
            continue
        status = str(f.get("status") or "")
        if status == "live":
            return True
        if status == "upcoming":
            etd = _ms(f.get("etd_utc"))
            if math.isfinite(etd) and -60 * 60000 <= (now_ms - etd) <= 60 * 60000:
                return True
    gsx = snapshot.get("gsx")
    if isinstance(gsx, dict) and gsx.get("available") and gsx.get("running"):
        return True
    return False


def _state_publish_due(snapshot: dict, now_mono: float) -> tuple[bool, str]:
    """Throttle + dedupe the big mobile state row to stop Supabase egress burn."""
    last_at = float(_runtime.get("state_sent_at") or 0.0)
    last_sig = _runtime.get("state_sig")
    hot = _relay_is_hot(snapshot)
    min_interval = 10.0 if hot else STATE_IDLE_MIN_INTERVAL_SECONDS
    heartbeat = 120.0 if hot else STATE_IDLE_HEARTBEAT_SECONDS
    # Throttled: don't JSON-dump + SHA-1 the whole snapshot on every worker tick when no
    # publish can happen yet (the caller only uses the signature when this returns True).
    if now_mono - last_at < min_interval:
        return False, ""
    body = {k: v for k, v in snapshot.items() if k != "updated_at"}
    sig = hashlib.sha1(
        json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    if sig == last_sig and now_mono - last_at < heartbeat:
        return False, sig
    return True, sig


async def _publish_state(client: httpx.AsyncClient, token: str, snapshot: dict) -> None:
    detail = json.dumps(snapshot, separators=(",", ":"), ensure_ascii=False)
    row_id = None
    with session() as conn:
        raw_id = _setting(conn, STATE_ROW_KEY)
        if raw_id.isdigit():
            row_id = int(raw_id)
    kind = f"{STATE_KIND_PREFIX}{token}"
    headers = {**_headers(), "Prefer": "return=representation"}
    now_iso = iso(now_utc())
    if row_id is not None:
        res = await client.patch(
            _rest(f"flight_events?id=eq.{row_id}"),
            headers=headers,
            json={"kind": kind, "detail": detail, "at_utc": now_iso},
        )
        res.raise_for_status()
        if res.json():
            _runtime["devices"] = int(_runtime.get("devices") or 0)
            return
    res = await client.post(
        _rest("flight_events"),
        headers=headers,
        json={"kind": kind, "detail": detail, "at_utc": now_iso},
    )
    res.raise_for_status()
    created = res.json()
    if isinstance(created, list) and created:
        new_id = created[0].get("id")
        if new_id is not None:
            with session() as conn:
                set_setting(conn, STATE_ROW_KEY, str(new_id))


async def _publish_profile(
    client: httpx.AsyncClient,
    token: str,
    profile: dict,
    profile_hash: str,
) -> None:
    """Keep the (potentially large) pilot photo in its own row, updated only on change."""
    kind = f"mobile_profile_{token}"
    # The stored marker includes the relay key (account id): if the desktop switches
    # from a legacy pairing token to the pilot account, the existing row is re-keyed
    # so phones reading mobile_profile_<account> find the photo immediately.
    marker = f"{kind}|{profile_hash}"
    now_mono = time.monotonic()
    with session() as conn:
        old_hash = _setting(conn, PROFILE_HASH_KEY)
        raw_id = _setting(conn, PROFILE_ROW_KEY)
    if old_hash == marker and raw_id:
        # The local marker can outlive the relay row (row purged / removed remotely). Do a
        # light existence check every 60 s and recreate the row when it is missing, so the
        # phone gets the photo + signature again instead of silently showing initials.
        checked = float(_runtime.get("profile_checked_at") or 0.0)
        recheck_every = PROFILE_RECHECK_SECONDS if _runtime.get("relay_hot") else PROFILE_RECHECK_IDLE_SECONDS
        if now_mono - checked < recheck_every:
            return
        try:
            probe = await client.get(
                _rest(f"flight_events?id=eq.{raw_id}&select=id,kind&limit=1"),
                headers=_headers(),
            )
            probe.raise_for_status()
            rows_probe = probe.json() if isinstance(probe.json(), list) else []
            exists = any(str(r.get("kind") or "") == kind for r in rows_probe if isinstance(r, dict))
        except Exception:  # noqa: BLE001 - network hiccup: retry next cycle, never duplicate rows
            return
        if exists:
            _runtime["profile_checked_at"] = now_mono
            return
        with session() as conn:
            set_setting(conn, PROFILE_ROW_KEY, "")
            set_setting(conn, PROFILE_HASH_KEY, "")
        raw_id = ""
    detail = json.dumps(profile, separators=(",", ":"), ensure_ascii=False)
    row_id = int(raw_id) if raw_id.isdigit() else None
    headers = {**_headers(), "Prefer": "return=representation"}
    now_iso = iso(now_utc())
    if row_id is not None:
        res = await client.patch(
            _rest(f"flight_events?id=eq.{row_id}"),
            headers=headers,
            json={"kind": kind, "detail": detail, "at_utc": now_iso},
        )
        res.raise_for_status()
        if res.json():
            with session() as conn:
                set_setting(conn, PROFILE_HASH_KEY, marker)
            _runtime["profile_checked_at"] = time.monotonic()
            return
        # Row was deleted remotely: fall through and create a fresh one.
    res = await client.post(
        _rest("flight_events"),
        headers=headers,
        json={"kind": kind, "detail": detail, "at_utc": now_iso},
    )
    res.raise_for_status()
    created = res.json()
    if isinstance(created, list) and created and created[0].get("id") is not None:
        with session() as conn:
            set_setting(conn, PROFILE_ROW_KEY, str(created[0]["id"]))
            set_setting(conn, PROFILE_HASH_KEY, marker)
        _runtime["profile_checked_at"] = time.monotonic()


async def _fetch_subscriptions(client: httpx.AsyncClient, token: str) -> list[dict]:
    res = await client.get(
        _rest(f"flight_events?kind=like.{PUSH_KIND_PREFIX}{token}_*&select=id,kind,detail&limit=100"),
        headers=_headers(),
    )
    res.raise_for_status()
    out: list[dict] = []
    for item in res.json() if isinstance(res.json(), list) else []:
        try:
            detail = json.loads(item.get("detail") or "{}")
        except ValueError:
            continue
        sub = detail.get("subscription") if isinstance(detail, dict) else None
        if not isinstance(sub, dict) or not sub.get("endpoint"):
            continue
        if detail.get("token") and detail.get("token") != token:
            continue
        prefs = detail.get("prefs") if isinstance(detail.get("prefs"), dict) else {}
        out.append({
            "id": item.get("id"),
            "subscription": sub,
            "prefs": prefs,
            "label": detail.get("label") or "",
        })
    # Device count is computed separately from client presence rows + active push subs.
    _runtime["devices"] = max(int(_runtime.get("clients") or 0), len(out))
    return out


async def _delete_event(client: httpx.AsyncClient, row_id: Any) -> None:
    if row_id is None:
        return
    try:
        await client.delete(_rest(f"flight_events?id=eq.{row_id}"), headers=_headers())
    except Exception:  # noqa: BLE001
        pass


async def _fetch_commands(client: httpx.AsyncClient, token: str) -> list[dict]:
    res = await client.get(
        _rest(f"flight_events?kind=eq.{CMD_KIND_PREFIX}{token}&select=id,detail&order=id.desc&limit=25"),
        headers=_headers(),
    )
    res.raise_for_status()
    data = res.json()
    out: list[dict] = []
    if isinstance(data, list):
        for item in data:
            try:
                detail = json.loads(item.get("detail") or "{}")
            except ValueError:
                continue
            if isinstance(detail, dict):
                out.append({"id": item.get("id"), "detail": detail})
    out.reverse()
    return out


async def _fetch_client_count(client: httpx.AsyncClient, token: str) -> int:
    """Count phones currently connected (fresh mobile_client_<token>_<device> rows)."""
    try:
        res = await client.get(
            _rest(
                f"flight_events?kind=like.{CLIENT_KIND_PREFIX}{token}_*"
                "&select=id,detail,at_utc&limit=100"
            ),
            headers=_headers(),
        )
        if res.status_code >= 400:
            return int(_runtime.get("clients") or 0)
        data = res.json()
    except Exception:  # noqa: BLE001
        return int(_runtime.get("clients") or 0)
    now = now_utc()
    active_devices: set[str] = set()
    for item in data if isinstance(data, list) else []:
        try:
            detail = json.loads(item.get("detail") or "{}")
        except (TypeError, ValueError):
            detail = {}
        if not isinstance(detail, dict):
            continue
        if detail.get("token") and str(detail.get("token")) != token:
            continue
        stamp = detail.get("updated_at") or item.get("at_utc")
        try:
            seen = parse_iso(stamp) if stamp else None
        except (TypeError, ValueError):
            seen = None
        if seen is not None and (now - seen).total_seconds() <= 120:
            device = str(detail.get("device_id") or item.get("kind") or item.get("id") or "").strip()
            if device:
                active_devices.add(device)
    count = len(active_devices)
    _runtime["clients"] = count
    _runtime["devices"] = max(count, len(_subs if isinstance(_subs, list) else []))
    return count


async def _update_command(client: httpx.AsyncClient, row_id: Any, detail: dict) -> None:
    if row_id is None:
        return
    try:
        await client.patch(
            _rest(f"flight_events?id=eq.{row_id}"),
            headers=_headers(),
            json={"detail": json.dumps(detail, separators=(",", ":"), ensure_ascii=False)},
        )
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------------------
# SimConnect pause / resume
# ---------------------------------------------------------------------------

def set_sim_pause(paused: bool) -> tuple[bool, str]:
    try:
        from SimConnect import AircraftEvents, SimConnect
    except Exception as exc:  # noqa: BLE001
        return False, f"SimConnect helper unavailable: {exc}"
    sm = None
    try:
        sm = SimConnect()
        events = AircraftEvents(sm)
        event = events.find("PAUSE_ON" if paused else "PAUSE_OFF")
        if event is not None:
            event()
        else:
            # Fallback for SimConnect builds without the discrete pause events.
            setter = events.find("PAUSE_SET")
            if setter is None:
                return False, "Pause event not available in SimConnect"
            setter(1 if paused else 0)
        # Give SimConnect a moment to transmit the event before disconnecting.
        time.sleep(0.25)
        return True, "MSFS paused" if paused else "MSFS resumed"
    except ConnectionError:
        return False, "MSFS is not running"
    except Exception as exc:  # noqa: BLE001
        return False, f"SimConnect error: {exc}"
    finally:
        if sm is not None:
            try:
                sm.exit()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
# Web Push delivery
# ---------------------------------------------------------------------------

def _send_push_sync(subscription: dict, payload: dict, private_pem: str) -> tuple[bool, Any]:
    try:
        from pywebpush import WebPushException, webpush

        try:
            webpush(
                subscription_info=subscription,
                data=json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
                vapid_private_key=private_pem,
                vapid_claims={"sub": "mailto:dispatch@swiss-dispatch.local"},
                ttl=900,
                timeout=12,
            )
            return True, None
        except WebPushException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            return False, status
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


async def _send_push(
    client: httpx.AsyncClient,
    sub: dict,
    payload: dict,
    private_pem: str,
) -> bool:
    if not private_pem:
        return False
    ok, err = await asyncio.to_thread(_send_push_sync, sub["subscription"], payload, private_pem)
    if ok:
        return True
    if err in (404, 410):
        await _delete_event(client, sub.get("id"))
    return False


def _sub_accepts(sub: dict, kind: str, payload: dict | None = None) -> bool:
    if kind == "test":
        return True
    prefs = sub.get("prefs") if isinstance(sub.get("prefs"), dict) else {}
    if kind in prefs and prefs.get(kind) is False:
        return False
    payload = payload if isinstance(payload, dict) else {}
    if kind == "departure":
        if payload.get("threshold") is not None:
            try:
                return int(payload.get("threshold")) in _preflight_times(prefs)
            except (TypeError, ValueError):
                return False
        return True
    if kind in _PREF_OPTION_VALUES:
        selected = _pref_option(prefs, kind)
        wanted = (selected,)
        field = "hour" if kind == "digest" else "threshold"
        if payload.get(field) is not None:
            try:
                if int(payload.get(field)) not in wanted:
                    return False
            except (TypeError, ValueError):
                return False
    return True


async def _broadcast(
    client: httpx.AsyncClient,
    subs: list[dict],
    payload: dict,
    private_pem: str,
) -> int:
    kind = str(payload.get("kind") or "")
    sent = 0
    for sub in list(subs):
        if not _sub_accepts(sub, kind, payload):
            continue
        if await _send_push(client, sub, payload, private_pem):
            sent += 1
    return sent


# ---------------------------------------------------------------------------
# Notification rules (departure reminders + TOD + rotation delays)
# ---------------------------------------------------------------------------

_PREF_OPTION_VALUES = {
    "departure": ("departure_min", (0, 60, 45, 30, 20, 15, 10, 5), 0),
    "tod10": ("tod10_nm", (30, 20, 15, 10, 5), 10),
    "delay": ("delay_min", (60, 45, 30, 20, 15), 15),
    "digest": ("digest_hour", (11, 10, 9, 8, 7, 6, 5), 8),
    "aircraft": ("aircraft_min", (60, 45, 30, 20, 15, 10), 15),
}


def _pref_option(prefs: dict, kind: str) -> int:
    key, allowed, default = _PREF_OPTION_VALUES[kind]
    raw = prefs.get(key, default)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = default
    return value if value in allowed else default


PREFLIGHT_ALLOWED = (1440, 720, 480, 360, 240, 180, 120, 90, 60, 45, 30, 15, 10, 5)
PREFLIGHT_DEFAULT = (60, 30, 10)


def _normalize_preflight_times(raw: Any) -> list[int] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]
    elif isinstance(raw, (list, tuple, set)):
        parts = list(raw)
    else:
        return []
    out: list[int] = []
    for item in parts:
        try:
            value = int(item)
        except (TypeError, ValueError):
            continue
        if value in PREFLIGHT_ALLOWED and value not in out:
            out.append(value)
    return sorted(out, reverse=True)[:4]


def _preflight_times(prefs: dict) -> list[int]:
    """Multi-select pre-flight reminder lead times (minutes before ETD)."""
    prefs = prefs if isinstance(prefs, dict) else {}
    if "preflight_times" in prefs:
        times = _normalize_preflight_times(prefs.get("preflight_times"))
        return times if times is not None else []
    # Legacy single-choice departure_min fallback (0 meant 60 / 30 / 10).
    raw = prefs.get("departure_min", 0)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 0
    if value not in (0, 60, 45, 30, 20, 15, 10, 5):
        value = 0
    if value == 0:
        return [60, 30, 10]
    return [value]


def _wanted_options() -> dict[str, list[int]]:
    """Timing options wanted by any subscribed Web Push device (safe defaults otherwise)."""
    subs = _subs if isinstance(_subs, list) else []
    defaults = {"departure": (60, 30, 10), "tod10": (10,),
                "delay": (15,), "digest": (8,), "aircraft": (15,)}
    out: dict[str, list[int]] = {}
    for kind, default_vals in defaults.items():
        if kind == "departure":
            if not subs:
                out["departure"] = sorted(default_vals)
                continue
            dep_vals: set[int] = set()
            for sub in subs:
                if not isinstance(sub, dict):
                    continue
                prefs = sub.get("prefs") if isinstance(sub.get("prefs"), dict) else {}
                if prefs.get("departure") is False:
                    continue
                dep_vals.update(_preflight_times(prefs))
            out["departure"] = sorted(dep_vals)
            continue
        vals: set[int] = set()
        for sub in subs:
            if not isinstance(sub, dict):
                continue
            prefs = sub.get("prefs") if isinstance(sub.get("prefs"), dict) else {}
            if prefs.get(kind) is False:
                continue
            value = _pref_option(prefs, kind)
            vals.add(value)
        if not vals:
            vals.update(default_vals)
        out[kind] = sorted(vals)
    allow_idle = True
    if subs:
        allow_idle = any(
            not (isinstance(sub, dict)
                 and isinstance(sub.get("prefs"), dict)
                 and sub["prefs"].get("idle") is False)
            for sub in subs
        )
    out["idle"] = [1] if allow_idle else []
    return out

def _hhmm_z(value: Any) -> str:
    ms = _ms(value)
    if not math.isfinite(ms):
        return "N/A"
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%H:%MZ")


def _hhmm_z_ms(ms: float) -> str:
    if not math.isfinite(ms):
        return "N/A"
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%H:%MZ")


def _fmt_delay_amount(minutes: float) -> str:
    """Human delay duration, e.g. '35 minutes' or '2 hours 15 minutes'."""
    m = max(1, int(round(minutes)))
    if m >= 120:
        h, rem = divmod(m, 60)
        out = f"{h} hour{'s' if h != 1 else ''}"
        if rem:
            out += f" {rem} minutes"
        return out
    return f"{m} minutes"


def _eta_message(ms: float, tz: str | None) -> str:
    """Arrival time for passengers: local airport time plus Zulu, e.g. '12:08 local (11:08Z)'."""
    if not math.isfinite(ms) or ms <= 0:
        return "N/A"
    zulu = _hhmm_z_ms(ms)
    tz_text = str(tz or "").strip()
    if tz_text:
        try:
            local = datetime.fromtimestamp(ms / 1000.0, tz=ZoneInfo(tz_text)).strftime("%H:%M")
            if local != zulu[:5]:
                return f"{local} local ({zulu})"
        except Exception:  # noqa: BLE001 - unknown/invalid timezone
            pass
    return zulu


# ---------------------------------------------------------------------------
# Departure-card operational status (go to gate -> GSX services -> SWISS
# boarding groups -> last call -> gate closed), hidden once off-blocks.
# ---------------------------------------------------------------------------

SWISS_BOARDING_STAGES = {
    "continental": ("Pre-boarding", "Group 1", "Group 2", "Group 3", "Group 4", "Group 5"),
    "intercontinental": (
        "Pre-boarding", "Group 1", "Group 2", "Group 3", "Group 4", "Group 5", "Group 6",
    ),
}
_OPS_SERVICE_PRIORITY = ("Refueling", "DeIce", "Catering", "Cleaning", "Lavatory", "Water", "GPU")
_OPS_SERVICE_META = {
    "Refueling": ("ops_refuel", "REFUELING", "Refueling"),
    "DeIce": ("ops_services", "DE-ICING", "De-icing"),
    "Catering": ("ops_services", "CATERING", "Catering"),
    "Cleaning": ("ops_services", "CLEANING", "Cleaning"),
    "Lavatory": ("ops_services", "LAVATORY", "Lavatory"),
    "Water": ("ops_services", "WATER", "Water"),
    "GPU": ("ops_services", "GPU", "GPU"),
}
_OPS_PHASE_SERVICE = {
    "refueling": "Refueling",
    "de-icing": "DeIce",
    "deicing": "DeIce",
    "catering": "Catering",
    "cleaning": "Cleaning",
    "lavatory": "Lavatory",
    "water": "Water",
    "gpu": "GPU",
    "jetway": "__services__",
    "stairs": "__services__",
}
_OPS_LEFT_PHASES = frozenset({
    "pushback", "push-back", "taxiing", "taxi", "airborne", "departing", "cruising",
    "landing", "on blocks", "in_block", "landed",
})


def _ops_milestone_offset(f: dict, code: str, default: int) -> int:
    for m in f.get("milestones") or []:
        if isinstance(m, dict) and str(m.get("code") or "").upper() == code:
            try:
                return int(m.get("offset_min"))
            except (TypeError, ValueError):
                break
    return default


def _ops_intercontinental(f: dict) -> bool:
    ac = f.get("aircraft") if isinstance(f.get("aircraft"), dict) else {}
    if str(ac.get("category") or "").lower() in ("heavy", "widebody", "super"):
        return True
    type_code = str(ac.get("type_icao") or ac.get("type_name") or "").upper()
    if re.match(r"^(A33|A34|A35|A38|B74|B76|B77|B78)", type_code):
        return True
    return _num(f.get("block_min")) >= 300


def _ops_service_status(f: dict, gsx: dict | None) -> dict | None:
    """GSX refueling / ground services currently in progress for this flight."""
    if not isinstance(gsx, dict) or not gsx.get("available"):
        return None
    if gsx.get("running") is False:
        return None
    gsx_ap = ""
    if isinstance(gsx.get("airport"), dict):
        gsx_ap = str(gsx["airport"].get("icao") or "").strip().upper()
    orig = str((f.get("origin") or {}).get("icao") or "").strip().upper()
    if gsx_ap and orig and gsx_ap != orig:
        return None
    phase = str(gsx.get("phase") or "").strip().lower()
    if phase in _OPS_LEFT_PHASES:
        return None
    services = gsx.get("services") if isinstance(gsx.get("services"), list) else []
    active_ids: set[str] = set()
    for s in services:
        if not isinstance(s, dict):
            continue
        state = str(s.get("state") or "").strip().lower()
        is_active = bool(s.get("active")) or state in ("requested", "in progress", "completing")
        if not is_active:
            continue
        sid = str(s.get("id") or "")
        name = str(s.get("name") or "")
        if sid in _OPS_SERVICE_META:
            active_ids.add(sid)
        if name in _OPS_SERVICE_META:
            active_ids.add(name)
    picked = next((sid for sid in _OPS_SERVICE_PRIORITY if sid in active_ids), None)
    if picked is None and active_ids:
        meta = ("ops_services", "GROUND SERVICES", "Ground services")
        return {"kind": meta[0], "key": "services", "caption": "GSX", "label": meta[1], "service": meta[2]}
    if picked is None:
        picked = _OPS_PHASE_SERVICE.get(phase)
        if not picked:
            return None
        if picked == "__services__":
            return {"kind": "ops_services", "key": "services", "caption": "GSX",
                    "label": "GROUND SERVICES", "service": "Ground services"}
    meta = _OPS_SERVICE_META.get(picked, ("ops_services", "GROUND SERVICES", "Ground services"))
    return {
        "kind": meta[0],
        "key": picked.lower(),
        "caption": "GSX",
        "label": meta[1],
        "service": meta[2],
    }


def _departure_ops_status(f: dict, now_ms: float, gsx: dict | None = None) -> dict | None:
    """Operational status shown on the right of the departure card, or None."""
    if not isinstance(f, dict):
        return None
    status = str(f.get("status") or "")
    if status in ("completed", "cancelled", "diverted"):
        return None
    track = f.get("track") if isinstance(f.get("track"), dict) else {}
    if any(track.get(k) for k in ("out_utc", "off_utc", "on_utc", "in_utc")):
        return None
    track_status = str(track.get("status") or "").strip().lower()
    if track_status in _OPS_LEFT_PHASES:
        return None
    gsx_phase = ""
    if isinstance(gsx, dict):
        gsx_phase = str(gsx.get("phase") or "").strip().lower()
    if gsx_phase in _OPS_LEFT_PHASES:
        return None
    etd_ms = _ms(f.get("etd_utc"))
    if not math.isfinite(etd_ms):
        return None
    ofp_off = _ops_milestone_offset(f, "OFP", -60)
    board_off = _ops_milestone_offset(f, "BOARD", -35)
    close_off = _ops_milestone_offset(f, "CLOSE", -10)
    go_to_gate_ms = etd_ms + ofp_off * 60000.0
    boarding_start = etd_ms + board_off * 60000.0
    gate_close = etd_ms + close_off * 60000.0
    if gate_close <= boarding_start:
        gate_close = boarding_start + 60000.0
    last_call_start = max(boarding_start + 60000.0, gate_close - 3 * 60000.0)
    if now_ms < go_to_gate_ms:
        return None
    if now_ms < boarding_start:
        service = _ops_service_status(f, gsx)
        if service:
            service["boarding_start_ms"] = boarding_start
            return service
        if "boarding" in gsx_phase:
            stages = SWISS_BOARDING_STAGES[
                "intercontinental" if _ops_intercontinental(f) else "continental"
            ]
            return {
                "kind": "ops_boarding", "key": "boarding", "caption": "BOARDING",
                "label": stages[0].upper(), "stage": 0, "group": stages[0],
                "boarding_start_ms": boarding_start, "gate_close_ms": gate_close,
            }
        return {
            "kind": "ops_gate", "key": "go_to_gate", "caption": "STATUS",
            "label": "GO TO GATE", "boarding_start_ms": boarding_start,
            "gate_close_ms": gate_close,
        }
    if now_ms < last_call_start:
        stages = SWISS_BOARDING_STAGES[
            "intercontinental" if _ops_intercontinental(f) else "continental"
        ]
        span = max(1.0, last_call_start - boarding_start)
        frac = max(0.0, min(0.999999, (now_ms - boarding_start) / span))
        idx = min(len(stages) - 1, int(frac * len(stages)))
        return {
            "kind": "ops_boarding", "key": "boarding", "caption": "BOARDING",
            "label": stages[idx].upper(), "stage": idx, "group": stages[idx],
            "boarding_start_ms": boarding_start, "gate_close_ms": gate_close,
        }
    if now_ms < gate_close:
        return {
            "kind": "ops_lastcall", "key": "last_call", "caption": "BOARDING",
            "label": "LAST CALL", "gate_close_ms": gate_close,
        }
    return {
        "kind": "ops_gateclosed", "key": "gate_closed", "caption": "STATUS",
        "label": "GATE CLOSED", "gate_close_ms": gate_close,
    }


def _ops_notification(
    f: dict,
    ops: dict,
    now_ms: float,
    gsx: dict | None = None,
) -> tuple[str, dict]:
    fid = f.get("id")
    flt = f.get("flight_number") or "Flight"
    origin = (f.get("origin") or {}).get("iata") or (f.get("origin") or {}).get("icao") or "N/A"
    dest = (f.get("dest") or {}).get("iata") or (f.get("dest") or {}).get("icao") or "N/A"
    gates = f.get("gates") or {}
    dep_gate = gates.get("departure") or "N/A"
    etd_z = _hhmm_z(f.get("etd_utc"))
    board_ms = _num(ops.get("boarding_start_ms"))
    board_z = _hhmm_z_ms(board_ms) if math.isfinite(board_ms) else "N/A"
    close_ms = _num(ops.get("gate_close_ms"))
    close_z = _hhmm_z_ms(close_ms) if math.isfinite(close_ms) else "N/A"
    anchor = f.get("etd_utc") or ""
    key_part = f"ops:{ops['key']}"
    if ops["kind"] == "ops_boarding":
        key_part += f":{ops.get('stage', 0)}"
    key = f"{fid}:{key_part}:{anchor}"
    kind = ops["kind"]
    base = f"Flight {flt} from {origin} to {dest}"
    if kind == "ops_gate":
        title = "Go to gate"
        body = f"{base} - Your flight is departing soon! Please head over to gate {dep_gate}."
    elif kind in ("ops_refuel", "ops_services"):
        what = ops.get("service") or ("Refueling" if kind == "ops_refuel" else "Ground services")
        title = f"{what} started" if kind == "ops_refuel" else f"{what} in progress"
        body = f"{base} - GSX {what} at gate {dep_gate}. Boarding starts {board_z}; ETD {etd_z}."
    elif kind == "ops_boarding":
        group = ops.get("group") or ops.get("label") or ""
        title = f"Boarding - {group}"
        body = f"{base} - SWISS boarding: {group} at gate {dep_gate}. ETD {etd_z}."
    elif kind == "ops_lastcall":
        title = "Last call - boarding closing"
        body = f"{base} - final boarding call at gate {dep_gate}; gate closes {close_z}."
    else:
        title = f"Gate closed - {flt}"
        body = f"{base} - gate {dep_gate} closed at {close_z}; waiting for pushback."
    return key, {
        "kind": kind,
        "title": title,
        "body": body,
        "tag": f"{fid}:{ops['key']}",
        "url": f"./?flight={fid}",
        "flight_id": fid,
    }


def _gate_event(f: dict, notified: dict) -> tuple[str, dict] | None:
    """Gate assigned / changed alert for an upcoming or live flight."""
    status = f.get("status")
    if status not in ("upcoming", "live"):
        return None
    fid = f.get("id")
    flt = f.get("flight_number") or "Flight"
    origin = (f.get("origin") or {}).get("iata") or (f.get("origin") or {}).get("icao") or "N/A"
    dest = (f.get("dest") or {}).get("iata") or (f.get("dest") or {}).get("icao") or "N/A"
    gates = f.get("gates") or {}
    dep_gate = gates.get("departure") or ""
    arr_gate = gates.get("arrival") or ""
    for side, gate, ap in (("departure", dep_gate, origin), ("arrival", arr_gate, dest)):
        if not gate:
            continue
        seen_key = f"{fid}:gate_seen:{side}"
        prev = notified.get(seen_key)
        ev_key = f"{fid}:gate:{side}:{gate}"
        if str(prev or "").upper() != str(gate).upper() and not notified.get(ev_key):
            if prev:
                title = "Gate changed"
                body = f"The gate for flight {flt} has changed. The new gate is gate {gate}."
            else:
                title = "Gate assigned"
                body = f"Flight {flt} has been assigned gate {gate} in {ap}."
            return ev_key, {
                "kind": "gate",
                "title": title,
                "body": body,
                "tag": f"{fid}:gate:{side}",
                "url": f"./?flight={fid}",
                "flight_id": fid,
                "_seen_key": seen_key,
                "_seen_val": gate,
            }
    return None


_PREFLIGHT_TITLES = {
    "far": (
        "Your upcoming flight",
        "Your flight to {dest}",
        "Coming up: {flt}",
    ),
    "mid": (
        "Your flight to {dest}",
        "Your upcoming flight {flt}",
        "Flight {flt} is coming up",
    ),
    "soon": (
        "Your flight departs soon",
        "Your flight to {dest} is coming up",
        "Departure reminder",
    ),
    "close": (
        "Your flight is departing soon",
        "Your flight to {dest} departs soon",
        "Departure reminder",
    ),
}

_PREFLIGHT_BODIES = {
    "far": (
        "Your flight {flt} to {dest} is scheduled to depart from {origin} {when}. {gate} "
        "We hope you have a pleasant flight with SWISS. Tap for more information on your upcoming flight.",
        "Your upcoming flight {flt} to {dest} is scheduled to depart from {origin} {when}. {gate} "
        "We look forward to welcoming you on board. Tap for more information on your upcoming flight.",
        "Your flight {flt} to {dest} leaves {origin} {when}. {gate} "
        "We wish you a pleasant journey with SWISS. Tap for more information on your upcoming flight.",
    ),
    "mid": (
        "Your flight to {dest} is scheduled to depart from {origin} {when}. {gate} "
        "We hope you have a pleasant flight with SWISS. Tap for more information on your upcoming flight.",
        "Your flight {flt} from {origin} to {dest} is scheduled to depart {when}. {gate} "
        "We look forward to seeing you on board. Tap for more information on your upcoming flight.",
        "Get ready for your flight to {dest}: {flt} is scheduled to depart from {origin} {when}. {gate} "
        "We wish you a pleasant flight with SWISS. Tap for more information on your upcoming flight.",
    ),
    "soon": (
        "Your flight to {dest} is scheduled to depart from {origin} {when}. {gate} "
        "Please make your way to the airport. We hope you have a pleasant flight with SWISS. "
        "Tap for more information on your upcoming flight.",
        "Your flight {flt} from {origin} to {dest} departs {when}. {gate} "
        "We look forward to welcoming you on board. Tap for more information on your upcoming flight.",
        "Your flight to {dest} departs {when}. {gate} "
        "We wish you a pleasant flight with SWISS. Tap for more information on your upcoming flight.",
    ),
    "close": (
        "Your flight to {dest} is departing from {origin} {when}. {gate} "
        "Please make your way to the gate. We hope you have a pleasant flight with SWISS. "
        "Tap for more information on your upcoming flight.",
        "Your flight {flt} to {dest} departs {when}. {gate} "
        "Please have your boarding pass ready. We wish you a pleasant flight with SWISS. "
        "Tap for more information on your upcoming flight.",
        "Final reminder: your flight from {origin} to {dest} departs {when}. {gate} "
        "We look forward to welcoming you on board. Tap for more information on your upcoming flight.",
    ),
}

_PREFLIGHT_GATE_LINES = (
    "Departure gate {gate}.",
    "Gate {gate}.",
    "Please proceed to gate {gate}.",
)

_NO_GATE_LINE = "Please keep an eye on the information screens for the Gate number."


def _fmt_preflight_wait(minutes: float) -> str:
    m = max(0, int(round(minutes)))
    if m < 1:
        return "in less than a minute"
    if m < 60:
        return f"in {m} minute{'s' if m != 1 else ''}"
    hours, rem = divmod(m, 60)
    out = f"in {hours} hour{'s' if hours != 1 else ''}"
    if rem:
        out += f" {rem} minute{'s' if rem != 1 else ''}"
    return out


def _airport_city(airport: Any, fallback: str) -> str:
    if not isinstance(airport, dict):
        return fallback
    for key in ("city", "name", "iata", "icao"):
        value = str(airport.get(key) or "").strip()
        if value:
            return value
    return fallback


def _preflight_notification(
    f: dict,
    flt: str,
    origin: str,
    dest: str,
    dep_gate: str,
    remaining_min: float,
    variant_index: int,
) -> tuple[str, str]:
    """SWISS-style passenger pre-flight message; wording adapts to how far ahead it is."""
    origin_city = _airport_city(f.get("origin"), origin)
    dest_city = _airport_city(f.get("dest"), dest)
    mins = max(0.0, float(remaining_min))
    if mins >= 240:
        bucket = "far"
    elif mins >= 90:
        bucket = "mid"
    elif mins >= 30:
        bucket = "soon"
    else:
        bucket = "close"
    titles = _PREFLIGHT_TITLES[bucket]
    bodies = _PREFLIGHT_BODIES[bucket]
    idx = max(0, int(variant_index)) % len(bodies)
    gate = str(dep_gate or "").strip()
    gate_line = (
        _PREFLIGHT_GATE_LINES[idx % len(_PREFLIGHT_GATE_LINES)].format(gate=gate)
        if gate else _NO_GATE_LINE
    )
    values = {
        "flt": flt,
        "origin": origin_city,
        "dest": dest_city,
        "when": _fmt_preflight_wait(mins),
        "gate": gate_line,
    }
    title = titles[idx % len(titles)].format(**values)
    body = bodies[idx].format(**values)
    return title, " ".join(body.split())


def _event_for_flight(
    f: dict,
    now_ms: float,
    notified: dict,
    gsx: dict | None = None,
    rotation: dict | None = None,
    options: dict | None = None,
) -> tuple[str, dict] | None:
    """Return (dedupe-key, notification-payload) for the next alert due, if any."""
    opts = options or {}
    dep_raw = opts.get("departure", (10, 30, 60))
    dep_thresholds = sorted({int(x) for x in dep_raw}) if dep_raw is not None else [10, 30, 60]
    tod10_thresholds = sorted({int(x) for x in (opts.get("tod10") or (10,))})
    delay_thresholds = sorted({int(x) for x in (opts.get("delay") or (15,))})
    aircraft_thresholds = sorted({int(x) for x in (opts.get("aircraft") or (15,))})
    fid = f.get("id")
    flt = f.get("flight_number") or "Flight"
    origin = (f.get("origin") or {}).get("iata") or (f.get("origin") or {}).get("icao") or "N/A"
    dest = (f.get("dest") or {}).get("iata") or (f.get("dest") or {}).get("icao") or "N/A"
    orig_icao = str((f.get("origin") or {}).get("icao") or "").upper()
    dest_icao = str((f.get("dest") or {}).get("icao") or "").upper()
    status = f.get("status")
    track = f.get("track") or {}
    fc = f.get("forecast") or {}
    gates = f.get("gates") or {}
    dep_gate = gates.get("departure") or ""
    arr_gate = gates.get("arrival") or ""
    if status == "cancelled":
        return None
    off_utc = track.get("off_utc")
    on_utc = track.get("on_utc")
    in_utc = track.get("in_utc")
    track_status = str(track.get("status") or "").lower()
    eta_ms = _num(fc.get("etaMs"))
    eta_z = _hhmm_z(f.get("eta_utc"))
    eta_txt = eta_z if eta_z != "N/A" else _hhmm_z(eta_ms)

    # 0) Landing only (no separate on-blocks notification), including once the
    # flight has moved to Completed. Keep the legacy dedupe anchor (on-block or
    # scheduled ETA) and only alert for a recent touchdown, so an app update or
    # fresh notification state never replays every old completed flight.
    still_airborne = (
        status == "live" and bool(fc.get("airborne"))
        and not on_utc and not in_utc
    )
    landed_now = not still_airborne and (
        status == "completed" or bool(on_utc or in_utc) or track_status in ("landed", "in_block")
    )
    if landed_now:
        if on_utc or track_status in ("landed", "in_block"):
            key = f"{fid}:landed:{on_utc or f.get('eta_utc') or ''}"
            if not notified.get(key):
                event_ms = _ms(on_utc or in_utc or (track.get("updated_at") if isinstance(track, dict) else None) or f.get("eta_utc"))
                recent = (
                    math.isfinite(event_ms)
                    and (now_ms - event_ms) <= 3 * 3600 * 1000
                    and event_ms <= now_ms + 10 * 60 * 1000
                )
                if recent:
                    return key, {
                        "kind": "landing",
                        "title": f"Flight {flt} has landed",
                        "body": f"Flight {flt} from {origin} to {dest} has landed, flight will park at gate {arr_gate or 'N/A'}.",
                        "tag": f"{fid}:landed",
                        "url": f"./?flight={fid}",
                        "flight_id": fid,
                    }
        # Completed flights never receive other alerts. A live flight still at the
        # stand for deboarding may still get a gate-change alert.
        if status == "completed":
            return None
        return _gate_event(f, notified)

    # 1) Gate assigned / changed (from GSX or manual entry).
    gate_event = _gate_event(f, notified)
    if gate_event:
        return gate_event

    # 2) Delay / schedule change (threshold configurable per device).
    timing = f.get("timing") or {}
    delay_min = _num(timing.get("delay_min"))
    if status in ("upcoming", "live") and math.isfinite(delay_min):
        due_delay = [th for th in delay_thresholds if delay_min >= th]
        if due_delay:
            threshold = max(due_delay)
            delay = int(round(delay_min))
            # Stable per filed schedule/threshold: the delay value itself moves every
            # few seconds during climb and coordinated ETDs drift with live tracking,
            # so neither belongs in the dedupe key. A controlled follow-up is allowed
            # only when the delay worsens by at least 30 minutes since the last alert.
            anchor = f.get("filed_etd_utc") or f.get("etd_utc") or ""
            key = f"{fid}:delay:{anchor}:{threshold}"
            state_key = f"{fid}:delay_state:{anchor}:{threshold}"
            last_raw = notified.get(state_key)
            last_sent_delay = None
            if last_raw is not None:
                try:
                    last_sent_delay = int(round(float(last_raw)))
                except (TypeError, ValueError):
                    last_sent_delay = None
            should_send = not notified.get(key)
            if not should_send:
                if last_sent_delay is None:
                    last_sent_delay = delay  # legacy dedupe entry without state
                elif delay >= last_sent_delay + 30:
                    should_send = True
            if should_send:
                timing_code = str(timing.get("code") or "").lower()
                severity = "late" if (timing_code == "late" or delay >= 45) else "delayed"
                eta_ms_msg = _num(fc.get("etaMs"))
                if off_utc:
                    if not (math.isfinite(eta_ms_msg) and eta_ms_msg > 0):
                        eta_ms_msg = _ms(f.get("eta_utc"))
                else:
                    eta_ms_msg = _ms(f.get("eta_utc"))
                    if not (math.isfinite(eta_ms_msg) and eta_ms_msg > 0):
                        eta_ms_msg = _num(fc.get("etaMs"))
                dest_tz = (f.get("dest") or {}).get("tz") if isinstance(f.get("dest"), dict) else None
                eta_msg = _eta_message(eta_ms_msg, dest_tz)
                if eta_msg == "N/A":
                    eta_msg = eta_txt
                route = f"Flight {flt} from {origin} to {dest}"
                reason = str(f.get("delay_reason") or "").strip().rstrip(".")
                due = f" due to {reason}" if reason else ""
                if severity == "late":
                    title = f"Flight {flt} late"
                    lead = (
                        f"{route} is late by approximately {delay} minutes{due}."
                        if off_utc else
                        f"{route} will be late by approximately {delay} minutes{due}."
                    )
                    body = (
                        f"{lead} The new estimated time of arrival (ETA) is {eta_msg}. "
                        "We apologize for the inconvenience. For passengers with connections, "
                        "please check the SWISS App for more information. In case of tight "
                        "connections, free rebookings will be available."
                    )
                else:
                    title = f"Flight {flt} delayed"
                    lead = (
                        f"{route} has a delay of approximately {delay} minutes{due}."
                        if off_utc else
                        f"{route} will have a delay of approximately {delay} minutes{due}."
                    )
                    body = (
                        f"{lead} The new estimated time of arrival (ETA) is {eta_msg}. "
                        "We apologize for the inconvenience. For passengers with a connection flight, "
                        "please check the SWISS App for more information regarding connections."
                    )
                return key, {
                    "kind": "delay",
                    "title": title,
                    "body": body,
                    "tag": f"{fid}:delay",
                    "url": f"./?flight={fid}",
                    "flight_id": fid,
                    "threshold": threshold,
                    "_state_key": state_key,
                    "_state_val": str(delay),
                }

    # 2b) Aircraft rotation: the earlier flight on the same registration is running late.
    # Only an AIRBORNE live previous flight has a reliable enough ETA to warn about the
    # next flight; scheduled/boarding/taxi/landed flights never trigger this alert.
    prev = rotation if (rotation and status in ("upcoming", "live")) else None
    if prev is not None:
        prev_track = prev.get("track") if isinstance(prev.get("track"), dict) else {}
        prev_live_airborne = (
            prev.get("status") == "live"
            and str(prev_track.get("status") or "").strip().lower() == "airborne"
            and not prev_track.get("on_utc") and not prev_track.get("in_utc")
        )
        if not prev_live_airborne:
            prev = None
    if prev is not None:
        prev_timing = prev.get("timing") or {}
        prev_delay = _num(prev_timing.get("delay_min"))
        due_aircraft = [th for th in aircraft_thresholds if math.isfinite(prev_delay) and prev_delay >= th]
        if due_aircraft:
            threshold = max(due_aircraft)
            delay = int(round(prev_delay))
            prev_id = prev.get("id")
            prev_etd = prev.get("etd_utc") or ""
            key = f"{fid}:aircraft:{prev_id}:{prev_etd}:{delay}:{threshold}"
            if not notified.get(key):
                reg = str((f.get("aircraft") or {}).get("reg") or "Aircraft")
                amount = _fmt_delay_amount(prev_delay)
                return key, {
                    "kind": "aircraft",
                    "title": f"{reg} running late",
                    "body": (
                        f"{reg} is running late and will have a delay of about {amount}. "
                        f"The next flight operating as {flt} to {dest} with ETD "
                        f"{_hhmm_z(f.get('etd_utc'))} may be affected."
                    ),
                    "tag": f"{fid}:aircraft",
                    "url": f"./?flight={fid}",
                    "flight_id": fid,
                    "threshold": threshold,
                }

    # 3) Pre-flight reminders: configurable multiple lead times before ETD.
    # SWISS-style passenger wording adapts to how far ahead the reminder is sent.
    if status in ("upcoming", "live") and not off_utc:
        etd_ms = _ms(f.get("etd_utc"))
        if math.isfinite(etd_ms):
            mins = (etd_ms - now_ms) / 60000.0
            threshold = next((t for t in dep_thresholds if 0 <= mins <= t), None)
            if threshold is not None:
                key = f"{fid}:dep{threshold}:{iso(parse_iso(f.get('etd_utc')))}"
                if not notified.get(key):
                    desc = sorted(dep_thresholds, reverse=True)
                    variant_index = desc.index(threshold) if threshold in desc else 0
                    title, body = _preflight_notification(
                        f, flt, origin, dest, dep_gate, max(0.0, mins), variant_index,
                    )
                    return key, {
                        "kind": "departure",
                        "title": title,
                        "body": body,
                        "tag": f"{fid}:dep{threshold}",
                        "url": f"./?flight={fid}",
                        "flight_id": fid,
                        "threshold": threshold,
                    }

    # 4) GSX boarding / pushback (ground operations at the origin). Only for the LIVE
    # flight (detected in the sim) whose origin/gate matches the GSX cockpit state, so a
    # boarding phase can never be sent for another upcoming flight at the same airport.
    if status == "live" and not off_utc and gsx and gsx.get("available"):
        phase = str(gsx.get("phase") or "").strip().lower()
        gsx_ap = str((gsx.get("airport") or {}).get("icao") or "").upper() if isinstance(gsx.get("airport"), dict) else ""
        gsx_gate = re.sub(r"[^A-Z0-9]", "", str(gsx.get("gate") or "").upper())
        dep_gate_norm = re.sub(r"[^A-Z0-9]", "", str(dep_gate or "").upper())
        gate_ok = (not gsx_gate) or (not dep_gate_norm) or gsx_gate == dep_gate_norm
        if (not gsx_ap or not orig_icao or gsx_ap == orig_icao) and gate_ok:
            anchor = f.get("etd_utc") or ""
            if "boarding" in phase:
                key = f"{fid}:boarding:{anchor}"
                if not notified.get(key):
                    return key, {
                        "kind": "boarding",
                        "title": "Boarding started",
                        "body": f"Flight {flt} from {origin} to {dest} - boarding at gate {dep_gate or 'N/A'}. ETD {_hhmm_z(f.get('etd_utc'))}.",
                        "tag": f"{fid}:boarding",
                        "url": f"./?flight={fid}",
                        "flight_id": fid,
                    }
            if "pushback" in phase or "push-back" in phase:
                # Same dedupe key as the departure-card Gate closed status: one Gate closed alert.
                key = f"{fid}:ops:gate_closed:{anchor}"
                if not notified.get(key):
                    return key, {
                        "kind": "ops_gateclosed",
                        "title": f"Gate closed - {flt}",
                        "body": f"Flight {flt} from {origin} to {dest} - gate {dep_gate or 'N/A'} closed; doors closed and pushback is starting.",
                        "tag": f"{fid}:gateclosed",
                        "url": f"./?flight={fid}",
                        "flight_id": fid,
                    }

    # 4b) Departure-card operational statuses. Only go-to-gate, last call and
    # gate closed are sent to passengers; GSX refueling/services and the
    # individual SWISS boarding groups are ignored for phone notifications.
    # Once off-blocks is reported the statuses disappear (and no alerts are sent).
    if status in ("upcoming", "live") and not off_utc:
        ops = _departure_ops_status(f, now_ms, gsx)
        if ops and ops.get("kind") in ("ops_gate", "ops_lastcall", "ops_gateclosed"):
            if ops["kind"] == "ops_gate" and not dep_gate:
                ops = None  # hold go-to-gate until a departure gate exists
            if ops:
                key, payload = _ops_notification(f, ops, now_ms, gsx)
                if not notified.get(key):
                    return key, payload

    # 5) Flight departed (wheels up).
    if status == "live" and off_utc:
        key = f"{fid}:takeoff:{off_utc}"
        if not notified.get(key):
            tod_z = _hhmm_z(fc.get("todMs"))
            tod_txt = f" - TOD {tod_z}" if tod_z != "N/A" else ""
            return key, {
                "kind": "takeoff",
                "title": "Flight departed",
                "body": f"Flight {flt} from {origin} to {dest} - ETA {eta_txt}{tod_txt}. Live tracking is active.",
                "tag": f"{fid}:takeoff",
                "url": f"./?flight={fid}",
                "flight_id": fid,
            }

    # 6) TOD alerts only once airborne during a live flight, with a real route distance
    #    (never from the old altitude-only timer that fired minutes after climb-out).
    if status == "live" and fc.get("airborne") and not fc.get("completed"):
        tod_ms = _num(fc.get("todMs"))
        dist = _num(fc.get("distToTodNm"))
        passed = bool(fc.get("todPassed"))
        total_nm = _num(fc.get("totalNm"))
        has_route = math.isfinite(total_nm) and total_nm > 0
        anchor = off_utc or f.get("etd_utc") or ""
        arrival_txt = _hhmm_z_ms(eta_ms) if math.isfinite(eta_ms) else eta_txt
        if has_route and math.isfinite(tod_ms) and (passed or (math.isfinite(dist) and dist <= 0.5)):
            key = f"{fid}:tod:{anchor}"
            if not notified.get(key):
                return key, {
                    "kind": "tod",
                    "title": "TOD reached - start descent",
                    "body": f"Flight {flt} from {origin} to {dest} - You will arrive at {dest} at {arrival_txt}. At the TOD, tap to pause the flight.",
                    "tag": f"{fid}:tod",
                    "url": f"./?flight={fid}",
                    "flight_id": fid,
                    "requireInteraction": True,
                }
        elif has_route and math.isfinite(dist) and math.isfinite(tod_ms):
            tod_th = next((t for t in tod10_thresholds if 0.5 < dist <= t), None)
            if tod_th is not None:
                key = f"{fid}:tod10:{anchor}:{tod_th}"
                if not notified.get(key):
                    return key, {
                        "kind": "tod10",
                        "title": f"{tod_th} NM from TOD",
                        "body": f"Flight {flt} from {origin} to {dest} - You will arrive at {dest} at {arrival_txt}. At the TOD, tap to pause the flight.",
                        "tag": f"{fid}:tod10",
                        "url": f"./?flight={fid}",
                        "flight_id": fid,
                        "threshold": tod_th,
                    }
    return None


def _digest_event(
    flights: list[dict],
    desktop_user_id: str | None,
    now_ms: float,
    notified: dict,
    hours: tuple[int, ...] | list[int] | None = None,
) -> tuple[str, dict] | None:
    """Morning Daily Ops digest at the configured local hour when today has flights."""
    local_now = datetime.fromtimestamp(now_ms / 1000.0).astimezone()
    wanted_hours = sorted({int(h) for h in (hours or (8,)) if 0 <= int(h) <= 23}) or [8]
    due_hours = [h for h in wanted_hours if local_now.hour >= h]
    if not due_hours:
        return None
    today = local_now.date()
    day_key = ""
    chosen_hour = due_hours[0]
    for hour in due_hours:
        if not notified.get(f"digest:{today.isoformat()}:{hour}"):
            chosen_hour = hour
            day_key = f"digest:{today.isoformat()}:{hour}"
            break
    if not day_key:
        return None
    today_flights: list[dict] = []
    for f in flights:
        if f.get("status") == "cancelled":
            continue
        pilot = (f.get("pilot") or {}).get("id") if isinstance(f.get("pilot"), dict) else None
        if desktop_user_id and pilot and pilot != desktop_user_id:
            continue
        etd_ms = _ms(f.get("etd_utc"))
        if not math.isfinite(etd_ms):
            continue
        if datetime.fromtimestamp(etd_ms / 1000.0).astimezone().date() != today:
            continue
        today_flights.append(f)
    if not today_flights:
        return None
    today_flights.sort(key=lambda x: _ms(x.get("etd_utc")))
    parts = []
    for f in today_flights[:3]:
        origin = (f.get("origin") or {}).get("iata") or (f.get("origin") or {}).get("icao") or "N/A"
        dest = (f.get("dest") or {}).get("iata") or (f.get("dest") or {}).get("icao") or "N/A"
        parts.append(
            f"{f.get('flight_number') or 'Flight'} at {_hhmm_z(f.get('etd_utc'))} from {origin} to {dest}"
        )
    more = f" · +{len(today_flights) - 3} more" if len(today_flights) > 3 else ""
    block_min = sum(int(_num(f.get("block_min"))) for f in today_flights if math.isfinite(_num(f.get("block_min"))))
    block_txt = f" · {block_min // 60}h {block_min % 60:02d}m block" if block_min > 0 else ""
    n = len(today_flights)
    return day_key, {
        "kind": "digest",
        "title": f"Today's flights - {n} scheduled",
        "body": (f"{' · '.join(parts)}{more}{block_txt}")[:240],
        "tag": f"daily-digest-{chosen_hour}",
        "url": "./",
        "hour": chosen_hour,
    }


IDLE_MESSAGES = (
    "Where are we going, captain?",
    "Time to fly!",
    "No flights on the board — where to next, captain?",
    "The cockpit is ready — time to fly!",
)


def _idle_event(
    flights: list[dict],
    desktop_user_id: str | None,
    now_ms: float,
    notified: dict,
) -> tuple[str, dict] | None:
    """Friendly once-a-day nudge when the pilot has no live or upcoming flights."""
    local_now = datetime.fromtimestamp(now_ms / 1000.0).astimezone()
    if not (8 <= local_now.hour < 22):
        return None
    for f in flights:
        if f.get("status") not in ("live", "upcoming"):
            continue
        pilot = (f.get("pilot") or {}).get("id") if isinstance(f.get("pilot"), dict) else None
        if desktop_user_id and pilot and pilot != desktop_user_id:
            continue
        return None
    today = local_now.date()
    key = f"idle:{today.isoformat()}"
    if notified.get(key):
        return None
    message = IDLE_MESSAGES[today.toordinal() % len(IDLE_MESSAGES)]
    return key, {
        "kind": "idle",
        "title": message,
        "body": "No live or upcoming flights in your schedule — file a flight when you're ready.",
        "tag": "idle-reminder",
        "url": "./",
    }


def _rotation_previous(all_flights: list[dict], f: dict) -> dict | None:
    """Immediate earlier non-cancelled flight on the same aircraft registration."""
    reg = str((f.get("aircraft") or {}).get("reg") or "").upper()
    etd_ms = _ms(f.get("etd_utc"))
    if not reg or not math.isfinite(etd_ms):
        return None
    best: dict | None = None
    best_ms = float("-inf")
    for other in all_flights:
        if other is f or other.get("id") == f.get("id"):
            continue
        if other.get("status") == "cancelled":
            continue
        oreg = str((other.get("aircraft") or {}).get("reg") or "").upper()
        if oreg != reg:
            continue
        oetd = _ms(other.get("etd_utc"))
        if not math.isfinite(oetd) or oetd >= etd_ms:
            continue
        if oetd > best_ms:
            best = other
            best_ms = oetd
    return best


def due_notifications(
    conn,
    snapshot_flights: list[dict],
    now_ms: float,
    desktop_user_id: str | None,
    gsx: dict | None = None,
    options: dict | None = None,
) -> tuple[list[tuple[str, dict]], dict]:
    notified = _setting_json(conn, NOTIFIED_KEY, {})
    if not isinstance(notified, dict):
        notified = {}
    opts = options or _wanted_options()
    due: list[tuple[str, dict]] = []
    digest = _digest_event(snapshot_flights, desktop_user_id, now_ms, notified, hours=opts.get("digest"))
    if digest:
        due.append(digest)
    if opts.get("idle"):
        idle = _idle_event(snapshot_flights, desktop_user_id, now_ms, notified)
        if idle:
            due.append(idle)
    followed_id = str(followed_flight_id(conn) or "")
    gsx_target = _gsx_target_flight_id(snapshot_flights, gsx, desktop_user_id, now_ms)
    for f in snapshot_flights:
        pilot = (f.get("pilot") or {}).get("id") if isinstance(f.get("pilot"), dict) else None
        # Followed flights (e.g. a friend's flight locked on the map) get the same
        # notifications as the pilot's own flights on the phone.
        if (
            desktop_user_id and pilot and pilot != desktop_user_id
            and str(f.get("id")) != followed_id
        ):
            continue
        rotation = _rotation_previous(snapshot_flights, f)
        flight_gsx = gsx if (gsx_target is not None and str(f.get("id")) == str(gsx_target)) else None
        event = _event_for_flight(f, now_ms, notified, flight_gsx, rotation=rotation, options=opts)
        if event:
            due.append(event)
    # Keep the dedupe map bounded (recent events only).
    if len(notified) > 400:
        notified = dict(list(notified.items())[-250:])
    return due, notified


# ---------------------------------------------------------------------------
# Worker cycle
# ---------------------------------------------------------------------------

async def _tracker_targets(conn, now: datetime) -> list[dict]:
    now_ms = now.timestamp() * 1000.0
    targets = []
    for ac in rows(
        conn,
        "SELECT DISTINCT ac.* FROM aircraft ac JOIN flight f ON f.aircraft_id = ac.id "
        "WHERE LOWER(COALESCE(f.track_status, '')) NOT IN ('cancelled')",
    ):
        targets.append(ac)
    return targets


async def _poll_live_trackers(conn, now: datetime) -> list[dict]:
    now_ms = now.timestamp() * 1000.0
    events: list[dict] = []
    # Lightweight candidate query: do not build 24 full flight payloads twice per cycle
    # just to find which aircraft the tracker should poll.
    candidates = rows(
        conn,
        """SELECT ac.*, f.etd_utc, f.track_status, f.actual_out_utc, f.actual_off_utc,
                  f.actual_on_utc, f.actual_in_utc, f.position_json,
                  f.deboarding_required, f.deboarding_done_utc
           FROM aircraft ac
           JOIN flight f ON f.aircraft_id = ac.id
           WHERE LOWER(COALESCE(f.track_status, '')) NOT IN ('cancelled', 'diverted')""",
    )
    by_reg: dict[str, dict] = {}
    for item in candidates:
        status = str(item.get("track_status") or "").strip().lower()
        etd_ms = _ms(item.get("etd_utc"))
        near = math.isfinite(etd_ms) and (now_ms >= etd_ms - 25 * 60000 and now_ms <= etd_ms + 90 * 60000)
        deboarding = bool(item.get("deboarding_required")) and not item.get("deboarding_done_utc")
        active = (
            (status in ("airborne", "taxi", "landed", "boarding") and (not item.get("actual_in_utc") or deboarding))
            or bool(item.get("actual_out_utc") or item.get("actual_off_utc") or item.get("actual_on_utc"))
            or deboarding
        )
        if not active and not near:
            try:
                pos = json.loads(item.get("position_json") or "{}")
            except (TypeError, ValueError):
                pos = {}
            if isinstance(pos, dict):
                og = pos.get("on_ground")
                if og in (False, 0, "0", "false", "False"):
                    active = True
                else:
                    try:
                        active = og in (True, 1, "1", "true", "True") and float(pos.get("gs_kt") or 0) > 50
                    except (TypeError, ValueError):
                        active = False
        if active or near:
            reg = str(item.get("reg") or "").strip()
            if reg:
                by_reg[reg] = item
    for reg, ac in by_reg.items():
        mono = time.monotonic()
        if mono - _track_at.get(str(ac["id"]), 0.0) < TRACKER_INTERVAL:
            continue
        try:
            outcome = await poll_tracker(conn, ac, now)
            events.extend(outcome.get("events") or [])
            _track_at[str(ac["id"])] = mono
        except TrackerError:
            _track_at[str(ac["id"])] = mono
    return events


_HOME_WEATHER_NAMES = {"LSZH": "Zurich", "LSGG": "Geneva"}


def _compact_weather(station: str, data: dict | None) -> dict:
    data = data or {}
    w = data.get("weather") if isinstance(data.get("weather"), dict) else {}
    return _clean({
        "station": station,
        "name": _HOME_WEATHER_NAMES.get(station, station),
        "raw": data.get("raw"),
        "observed_at": data.get("observed_at"),
        "flight_category": data.get("flight_category") or w.get("flight_category"),
        "stale": bool(data.get("stale")),
        "error": data.get("error"),
        "daily": data.get("daily") if isinstance(data.get("daily"), list) else [],
        "weather": {
            "condition": w.get("condition"),
            "label": w.get("label"),
            "temperature_c": w.get("temperature_c"),
            "dewpoint_c": w.get("dewpoint_c"),
            "humidity_pct": w.get("humidity_pct"),
            "wind_dir": w.get("wind_dir"),
            "wind_speed_kt": w.get("wind_speed_kt"),
            "wind_gust_kt": w.get("wind_gust_kt"),
            "visibility_km": w.get("visibility_km"),
            "qnh_hpa": w.get("qnh_hpa"),
            "cloud_cover": w.get("cloud_cover"),
            "clouds": w.get("clouds") if isinstance(w.get("clouds"), list) else [],
            "phenomena": w.get("phenomena") if isinstance(w.get("phenomena"), list) else [],
        },
    })


async def _home_weather() -> list[dict]:
    stations = list(config.HOME_AIRPORTS) or ["LSZH", "LSGG"]
    out = []
    for station in stations[:2]:
        try:
            data = await metar_service.fetch_metar(station)
        except Exception:  # noqa: BLE001
            data = None
        out.append(_compact_weather(station, data))
    return out


async def _cycle(client: httpx.AsyncClient) -> None:
    global _subs, _subs_at
    now = now_utc()
    # Relay credentials: service_role key if configured, otherwise the signed-in
    # pilot's access token (works on any install without a local .env secret).
    if config.SUPABASE_SERVICE_ROLE_KEY:
        _set_relay_auth(config.SUPABASE_ANON_KEY, config.SUPABASE_SERVICE_ROLE_KEY)
    else:
        pilot_token = ""
        try:
            with session() as auth_conn:
                if cloud_service.authenticated(auth_conn):
                    try:
                        pilot_token = cloud_service._ensure_token(auth_conn)
                        auth_conn.commit()
                    except Exception:  # noqa: BLE001 - expired login can still use anon relay
                        pilot_token = ""
        except Exception:  # noqa: BLE001
            pilot_token = ""
        if pilot_token:
            _set_relay_auth(config.SUPABASE_ANON_KEY, pilot_token)
        else:
            # Anonymous mobile relay fallback: works without desktop sign-in when the
            # mobile relay RLS policies from supabase/schema.sql are installed.
            _set_relay_auth(config.SUPABASE_ANON_KEY, config.SUPABASE_ANON_KEY)
    gsx_data = None
    # Keep the shared fleet current even while the desktop window is minimised/suspended:
    # the mobile snapshot is built from the local SQLite cache, so pull cloud flights here.
    try:
        from . import cloud as cloud_service

        if cloud_service.configured():
            mono = time.monotonic()
            last_pull = float(_runtime.get("cloud_pull_at") or 0.0)
            pull_every = CLOUD_PULL_SECONDS
            try:
                with session() as live_conn:
                    if _setting(live_conn, "window_minimized").strip() == "1":
                        pull_every = CLOUD_PULL_SECONDS * 2
                    if cloud_service.has_live_friend_flight(live_conn):
                        pull_every = cloud_service.LIVE_FRIEND_PULL_INTERVAL_SEC
            except Exception:  # noqa: BLE001
                pull_every = CLOUD_PULL_SECONDS
            if mono - last_pull >= pull_every:
                def _pull_shared() -> None:
                    with session() as pull_conn:
                        if cloud_service.authenticated(pull_conn):
                            cloud_service.pull(pull_conn, include_flights=True)
                            pull_conn.commit()

                await asyncio.to_thread(_pull_shared)
                _runtime["cloud_pull_at"] = time.monotonic()
                _runtime["cloud_pull_error"] = ""
    except Exception as exc:  # noqa: BLE001 - phone sync stays best effort
        _runtime["cloud_pull_error"] = f"{type(exc).__name__}: {exc}"[:200]
    with session() as conn:
        token = relay_token(conn)
        private_pem, _ = ensure_vapid(conn)
        tracker_events: list[dict] = []
        try:
            tracker_events = await _poll_live_trackers(conn, now)
        except Exception:  # noqa: BLE001 - tracking is best effort
            pass
        conn.commit()
        # Push own-flight position/actual changes to the shared cloud even when the
        # desktop window is minimised/hidden (its UI polling is paused/throttled).
        if tracker_events and cloud_service.configured() and cloud_service.authenticated(conn):
            try:
                def _push_tracker_changes() -> None:
                    with session() as push_conn:
                        cloud_service.push_flights(push_conn)
                        push_conn.commit()

                await asyncio.to_thread(_push_tracker_changes)
            except Exception:  # noqa: BLE001 - relay sync stays best effort
                pass
        try:
            gsx_data = await gsx_service.get_gsx_status(now)
        except Exception:  # noqa: BLE001
            gsx_data = None
        if gsx_data and gsx_data.get("available"):
            try:
                aircraft = rows(conn, "SELECT DISTINCT ac.* FROM aircraft ac JOIN flight f ON f.aircraft_id = ac.id")
                for ac in aircraft:
                    try:
                        apply_gsx_in_block(conn, ac, gsx_data, now)
                    except Exception:  # noqa: BLE001
                        pass
                conn.commit()
            except Exception:  # noqa: BLE001
                pass
        await news_service.refresh(client)
        fresh_news = _collect_new_news(conn)
        # Friend flights: overlay fresher public Volanta positions (only when a friend
        # flight is live/nearby; cached 15 s, own flights untouched).
        try:
            await volanta_public.refresh_friend_flights(conn, now)
        except Exception:  # noqa: BLE001 - best effort only
            pass
        items = flights_service.list_flights(conn, now)
        weather_data = await _home_weather()
        snapshot = build_snapshot(conn, items, gsx_data, now, weather_data)
        apply_timing_marks(conn, snapshot)
        hot = _relay_is_hot(snapshot)
        _runtime["relay_hot"] = hot
        profile_full = _profile_info(conn)
        profile_hash = snapshot.get("profile_hash") or ""
        desktop_uid = snapshot.get("desktop_user_id")
        # Local notification rules use the same snapshot fields the phone sees.
        due, notified = due_notifications(
            conn, snapshot.get("flights") or [], now.timestamp() * 1000.0, desktop_uid, gsx_data
        )
        notified_before = dict(notified)

    # State is the critical phone link: publish it first, and never let a profile
    # photo/row error block or delay the live state update. Throttle/dedupe: live changes
    # at most every 6 s, idle unchanged snapshot heartbeat only every 3 min.
    due_state, state_sig = _state_publish_due(snapshot, time.monotonic())
    if due_state:
        await _publish_state(client, token, snapshot)
        _runtime["state_sig"] = state_sig
        _runtime["state_sent_at"] = time.monotonic()
    try:
        await _publish_profile(client, token, profile_full, profile_hash)
    except Exception:  # noqa: BLE001
        pass

    # Subscriptions are refreshed periodically (and once at worker start) - slow when idle.
    subs_every = SUBS_REFRESH_SECONDS if hot else SUBS_REFRESH_IDLE_SECONDS
    if not _subs or time.monotonic() - _subs_at > subs_every:
        try:
            _subs = await _fetch_subscriptions(client, token)
            _subs_at = time.monotonic()
        except Exception:  # noqa: BLE001
            pass
    # Connected-device count (native + PWA phone presence) - 60 s hot / 5 min idle.
    clients_every = CLIENTS_POLL_SECONDS if hot else CLIENTS_POLL_IDLE_SECONDS
    if time.monotonic() - float(_runtime.get("clients_at") or 0.0) >= clients_every:
        await _fetch_client_count(client, token)
        _runtime["clients_at"] = time.monotonic()

    # Latest-news alerts: push newly published SWISS Group newsroom stories.
    for item in fresh_news[:3]:
        link = str(item.get("link") or "").strip()
        source = str(item.get("source") or "SWISS Group").strip() or "SWISS Group"
        title_text = str(item.get("title") or "").strip() or "New announcement"
        summary = str(item.get("summary") or "").strip()
        tag_seed = hashlib.sha1(link.encode("utf-8")).hexdigest()[:12] if link else secrets.token_hex(6)
        payload = {
            "kind": "news",
            "title": f"{source} news",
            "body": title_text + (f" \u2014 {summary}" if summary and summary != title_text else ""),
            "tag": f"lx-news-{tag_seed}",
            "url": link or "./",
            "news_url": link,
        }
        sent = await _broadcast(client, _subs, payload, private_pem)
        if sent > 0:
            _runtime["last_event"] = f"News: {title_text[:60]} -> {sent} device(s)"

    # Phone -> desktop commands (own timer: 10 s while hot, 30 s when idle).
    commands = []
    commands_every = COMMANDS_POLL_SECONDS if hot else COMMANDS_POLL_IDLE_SECONDS
    if time.monotonic() - float(_runtime.get("commands_at") or 0.0) >= commands_every:
        _runtime["commands_at"] = time.monotonic()
        try:
            commands = await _fetch_commands(client, token)
        except Exception:  # noqa: BLE001
            commands = []
    for cmd in commands:
        detail = cmd.get("detail") or {}
        if str(detail.get("token") or "") != token:
            continue
        status = str(detail.get("status") or "pending")
        if status in ("done", "error"):
            continue
        action = str(detail.get("command") or "").lower()
        ok, message = False, "Unknown command"
        if action in ("pause", "resume"):
            ok, message = await asyncio.to_thread(set_sim_pause, action == "pause")
            if ok:
                # Remember the sim pause state so the phone does not show the "start
                # ElevateX / not connected" alert while MSFS is deliberately paused (ElevateX
                # stops publishing a frozen aircraft) and the pause button stays in sync.
                with session() as pause_conn:
                    set_setting(pause_conn, "sim_paused", "1" if action == "pause" else "0")
                    pause_conn.commit()
        elif action in ("follow", "unfollow"):
            with session() as cmd_conn:
                if action == "unfollow":
                    cmd_conn.execute("DELETE FROM settings WHERE key = 'follow_flight_id'")
                    ok, message = True, "Stopped following"
                else:
                    raw_fid = detail.get("flight_id")
                    try:
                        fid = int(raw_fid)
                    except (TypeError, ValueError):
                        fid = 0
                    if fid > 0 and row(cmd_conn, "SELECT id FROM flight WHERE id = ?", (fid,)):
                        set_setting(cmd_conn, "follow_flight_id", str(fid))
                        ok, message = True, "Following flight"
                    else:
                        message = "Flight not found"
                cmd_conn.commit()
        elif action == "test_push":
            payload = {
                "kind": "test",
                "title": "SWISS Dispatch test",
                "body": "Mobile notifications are working. TOD and departure alerts will arrive here.",
                "tag": "lx-test",
                "url": "./",
            }
            sent = await _broadcast(client, _subs, payload, private_pem)
            ok = sent > 0
            message = f"Test notification sent to {sent} device(s)" if ok else "No subscribed phone accepted the notification"
        detail = {
            **detail,
            "status": "done" if ok else "error",
            "result": message,
            "done_at": iso(now_utc()),
        }
        await _update_command(client, cmd.get("id"), detail)
        _runtime["last_command"] = message

    # Notification rules -> Web Push to every subscribed device that wants this kind.
    notified_changed = False
    follow_landing_pending = False
    try:
        with session() as conn:
            _follow_raw = str(_setting(conn, "follow_flight_id") or "").strip()
    except Exception:  # noqa: BLE001
        _follow_raw = ""
    for key, payload in due:
        send_payload = {k: v for k, v in payload.items() if not k.startswith("_")}
        sent = await _broadcast(client, _subs, send_payload, private_pem)
        if sent > 0:
            notified[key] = iso(now_utc())
            if payload.get("_seen_key"):
                notified[payload["_seen_key"]] = payload.get("_seen_val")
            if payload.get("_state_key"):
                notified[payload["_state_key"]] = payload.get("_state_val")
            notified_changed = True
            _runtime["last_event"] = f"{payload.get('title')} -> {sent} device(s)"
        elif payload.get("kind") == "landing" and _follow_raw and str(payload.get("flight_id")) == _follow_raw:
            # Keep following a completed friend's flight until its landing alert is delivered
            # (phone offline / no subscribed device right now) so it is not silently lost.
            follow_landing_pending = True
    if notified_changed or notified != notified_before:
        with session() as conn:
            _save_json(conn, NOTIFIED_KEY, notified)
    # Stop following a flight once it has completed/cancelled (after its landing alert
    # has had this cycle to go out), so the phone follow banner clears cleanly.
    try:
        with session() as conn:
            follow_raw = _setting(conn, "follow_flight_id")
            if follow_raw and not follow_landing_pending:
                followed = next(
                    (x for x in (snapshot.get("flights") or []) if str(x.get("id")) == str(follow_raw)),
                    None,
                )
                if followed is None or followed.get("status") in ("completed", "cancelled"):
                    conn.execute("DELETE FROM settings WHERE key = 'follow_flight_id'")
                    conn.commit()
    except Exception:  # noqa: BLE001
        pass
    delay = _worker_sleep_seconds(snapshot, gsx_data, now.timestamp() * 1000.0)
    try:
        with session() as conn:
            if _setting(conn, "window_minimized").strip() == "1":
                if delay <= WORKER_ACTIVE_SECONDS + 0.01:
                    delay = max(delay, REDUCED_LIVE_SECONDS)
                else:
                    delay = max(delay, REDUCED_IDLE_SECONDS)
    except Exception:  # noqa: BLE001
        pass
    return delay


_GSX_ACTIVE_PHASES = frozenset({
    "boarding", "deboarding", "refueling", "catering", "cleaning", "lavatory",
    "water", "de-icing", "pushback", "push-back", "taxiing", "taxi", "airborne",
    "departing", "cruising", "landing", "on blocks", "pre-boarding",
    "services completed", "gsx ready", "gpu", "jetway", "stairs",
})


def _worker_sleep_seconds(snapshot: dict | None, gsx: dict | None, now_ms: float) -> float:
    """Adaptive worker cadence: fast only while flying / boarding, slow when idle."""
    flights = (snapshot or {}).get("flights") or []
    live_active = False
    busy = False
    for f in flights:
        status = str(f.get("status") or "")
        if status == "live":
            track = f.get("track") or {}
            # Cadence-only stale guard: a live flight with no fresh tracker update must
            # not pin the worker to the 2 s active loop forever (display/completion logic
            # is untouched). New tracker/GSX updates immediately restore the fast cadence.
            updated_ms = _ms(track.get("updated_at"))
            fresh_track = math.isfinite(updated_ms) and (now_ms - updated_ms) <= LIVE_TRACK_STALE_MS
            if not fresh_track:
                continue
            tstatus = str(track.get("status") or "").lower()
            if track.get("on_utc") or track.get("in_utc") or tstatus in ("landed", "in_block"):
                busy = True
            else:
                live_active = True
        elif status == "upcoming":
            etd = _ms(f.get("etd_utc"))
            if math.isfinite(etd) and abs(now_ms - etd) <= 20 * 60000:
                busy = True
    g = gsx or {}
    phase = str(g.get("phase") or "").strip().lower()
    services = g.get("services") if isinstance(g.get("services"), list) else []
    if phase in _GSX_ACTIVE_PHASES or any(isinstance(s, dict) and s.get("active") for s in services):
        live_active = True
    if live_active:
        return WORKER_ACTIVE_SECONDS
    if busy:
        return WORKER_BUSY_SECONDS
    return WORKER_IDLE_SECONDS


async def _worker_loop() -> None:
    await asyncio.sleep(1.5)
    interval = WORKER_IDLE_SECONDS
    async with httpx.AsyncClient(timeout=20.0) as client:
        while True:
            try:
                next_interval = await _cycle(client)
                if isinstance(next_interval, (int, float)) and next_interval > 0:
                    interval = float(next_interval)
                _runtime["last_sync"] = iso(now_utc())
                _runtime["last_error"] = ""
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                _runtime["last_error"] = f"{type(exc).__name__}: {exc}"[:240]
                interval = WORKER_BUSY_SECONDS
            await asyncio.sleep(interval)


def start_background() -> bool:
    if not enabled():
        return False
    if _runtime.get("task") is not None and not _runtime["task"].done():
        return False
    try:
        _runtime["task"] = asyncio.create_task(_worker_loop(), name="mobile-companion")
        return True
    except RuntimeError:
        return False


def stop_background() -> None:
    task = _runtime.get("task")
    if task is not None and not task.done():
        task.cancel()
    _runtime["task"] = None


async def send_test_push() -> dict:
    if not relay_configured():
        return {"ok": False, "detail": "Supabase URL/keys are not configured."}
    title = "SWISS Dispatch test"
    body = "Mobile notifications are working. TOD and departure alerts will arrive here."
    # Queue a snapshot-level test so the native Android app (which polls the snapshot
    # directly via its background service) also fires a notification immediately, even
    # without a browser Web Push subscription.
    test_obj = {
        "id": secrets.token_hex(12),
        "title": title,
        "body": body,
        "at": iso(now_utc()),
    }
    with session() as conn:
        _save_json(conn, TEST_PUSH_KEY, test_obj)
        conn.commit()
    sent = 0
    devices = 0
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            with session() as conn:
                token = relay_token(conn)
                private_pem, _ = ensure_vapid(conn)
            subs = await _fetch_subscriptions(client, token)
            devices = len(subs)
            if subs:
                payload = {
                    "kind": "test",
                    "title": title,
                    "body": body,
                    "tag": f"lx-test-{test_obj['id'][:8]}",
                    "url": "./",
                }
                sent = await _broadcast(client, subs, payload, private_pem)
    except Exception as exc:  # noqa: BLE001 - native snapshot queue still succeeds
        return {
            "ok": True,
            "sent": 0,
            "devices": 0,
            "queued": True,
            "detail": f"Test notification queued for the phone app ({exc}).",
        }
    if sent > 0:
        detail = f"Test notification sent to {sent} of {devices} device(s)."
    else:
        detail = "Test notification queued for the phone app — it will appear within a few seconds."
    return {
        "ok": True,
        "sent": sent,
        "devices": devices,
        "queued": True,
        "detail": detail,
    }


def status(conn) -> dict:
    return pairing_info(conn)

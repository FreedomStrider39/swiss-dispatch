"""NVIDIA NIM forecast reviewer: bounded, advisory ETA/TOD refinements.

The deterministic forecast in mobile.flight_forecast and the desktop JS model already
handle winds aloft, live wind anomaly, TAS performance and OAT temperature correction.
NIM is used as an independent dispatcher/weather reviewer: it receives the deterministic
numbers, remaining SimBrief winds, live wind/GS/OAT and departure/destination METAR, and
may suggest a small bounded ETA/TOD correction with a short explanation.

Safety rules:
  * only live airborne flights with a SimBrief OFP plan are reviewed;
  * NIM cannot replace the math - it can only nudge ETA by max +/-6 min and TOD by
    max +/-4 min, scaled by confidence (high 1.0, medium 0.75, low 0.0);
  * requests are cached per flight/route bucket for several minutes and run in the
    background in the mobile worker; any failure silently leaves the deterministic ETA/TOD.
"""
from __future__ import annotations

import asyncio
import json
import math
import sqlite3
import time
from datetime import datetime
from typing import Any

from .. import config
from ..db import row
from ..services import assistant as assistant_service
from ..services import metar as metar_service
from ..services import settings as runtime_settings
from ..services.times import iso, now_utc
from . import mobile as mobile_service

CACHE_TTL_SEC = 300.0
ALONG_BUCKET_NM = 20.0
ETA_MAX_ADJ_MIN = 6.0
TOD_MAX_ADJ_MIN = 4.0
_CONF_FACTOR = {"high": 1.0, "medium": 0.75, "low": 0.0}
_CACHE: dict[str, dict] = {}
_PENDING: set[str] = set()
_TASKS: set[asyncio.Task] = set()
_BG_TASK: asyncio.Task | None = None
BG_REFRESH_SEC = 15.0


class NimForecastError(RuntimeError):
    pass


def _num(value: Any) -> float:
    try:
        out = float(value)
        return out if math.isfinite(out) else float("nan")
    except (TypeError, ValueError):
        return float("nan")


def _sig(flight_id: Any, track_off: Any, etd: Any, along_nm: Any) -> str:
    along = _num(along_nm)
    bucket = int(max(0.0, along if math.isfinite(along) else 0.0) // ALONG_BUCKET_NM) if math.isfinite(along) else 0
    return f"{flight_id}:{track_off or etd or ''}:{bucket}"


def _review_public(review: dict) -> dict:
    return {
        "eta_adjustment_min": review.get("eta_adjustment_min", 0),
        "tod_adjustment_min": review.get("tod_adjustment_min", 0),
        "confidence": review.get("confidence", "low"),
        "summary": review.get("summary", ""),
        "factors": review.get("factors", []),
        "model": review.get("model", ""),
        "reviewed_at": review.get("reviewed_at", ""),
    }


def _effective_adjustments(review: dict) -> tuple[float, float]:
    conf = str(review.get("confidence") or "low").lower()
    factor = _CONF_FACTOR.get(conf, 0.0)
    eta = _num(review.get("eta_adjustment_min"))
    tod = _num(review.get("tod_adjustment_min"))
    eta = max(-ETA_MAX_ADJ_MIN, min(ETA_MAX_ADJ_MIN, eta)) if math.isfinite(eta) else 0.0
    tod = max(-TOD_MAX_ADJ_MIN, min(TOD_MAX_ADJ_MIN, tod)) if math.isfinite(tod) else 0.0
    eta *= factor
    tod *= factor
    if abs(eta) < 0.25:
        eta = 0.0
    if abs(tod) < 0.25:
        tod = 0.0
    return eta, tod


def apply_review_to_forecast(fc: dict, review: dict | None, now_ms: float) -> None:
    """Apply one validated NIM review to a forecast dict in place (bounded)."""
    if not isinstance(fc, dict) or not isinstance(review, dict):
        return
    fc["aiReview"] = _review_public(review)
    fc["aiAssisted"] = False
    if fc.get("completed") or fc.get("etaSource") != "live":
        return
    eta_adj, tod_adj = _effective_adjustments(review)
    if eta_adj and math.isfinite(_num(fc.get("etaMs"))):
        new_eta = max(now_ms + 30000.0, _num(fc.get("etaMs")) + eta_adj * 60000.0)
        fc["etaMs"] = new_eta
        fc["eteMin"] = max(0.0, (new_eta - now_ms) / 60000.0)
        taxi_min = _num(fc.get("taxiInMin"))
        fc["landingMs"] = new_eta - (taxi_min * 60000.0 if math.isfinite(taxi_min) else 0.0)
        fc["aiEtaAdjustmentMin"] = round(eta_adj, 2)
        fc["aiAssisted"] = True
    if tod_adj and math.isfinite(_num(fc.get("todMs"))) and not fc.get("todPassed"):
        new_tod = max(now_ms + 30000.0, _num(fc.get("todMs")) + tod_adj * 60000.0)
        fc["todMs"] = new_tod
        fc["todInMin"] = max(0.0, (new_tod - now_ms) / 60000.0)
        fc["aiTodAdjustmentMin"] = round(tod_adj, 2)
        fc["aiAssisted"] = True


def apply_cached_to_snapshot(snapshot: dict) -> None:
    if not isinstance(snapshot, dict):
        return
    for sf in snapshot.get("flights") or []:
        if not isinstance(sf, dict) or sf.get("status") != "live":
            continue
        fc = sf.get("forecast")
        if not isinstance(fc, dict):
            continue
        track = sf.get("track") or {}
        sig = _sig(sf.get("id"), track.get("off_utc"), sf.get("etd_utc"), fc.get("alongNm"))
        rec = _CACHE.get(str(sf.get("id")))
        if rec and rec.get("sig") == sig and isinstance(rec.get("review"), dict):
            apply_review_to_forecast(fc, rec["review"], time.time() * 1000.0)


async def _metar_brief(station: str) -> dict | None:
    if not station:
        return None
    try:
        data = await metar_service.fetch_metar(station)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict) or not data.get("raw"):
        return None
    return {
        "station": station,
        "raw": data.get("raw"),
        "flight_category": data.get("flight_category"),
        "weather": data.get("weather"),
        "observed_at": data.get("observed_at"),
    }


def _context(flight: dict, fc: dict, now: datetime, origin_metar: dict | None, dest_metar: dict | None) -> dict:
    plan = flight.get("ofp_plan") or {}
    fixes = plan.get("fixes") if isinstance(plan.get("fixes"), list) else []
    along = _num(fc.get("alongNm"))
    ahead = []
    for fx in fixes:
        if _num(fx.get("d")) >= along - 5.0:
            ahead.append({k: fx.get(k) for k in ("id", "d", "t", "gs", "wd", "ws", "alt", "oat", "st")})
        if len(ahead) >= 10:
            break
    track = flight.get("track") or {}
    pos = track.get("position") or {}
    return {
        "now_utc": iso(now),
        "flight": {
            "flight_number": flight.get("flight_number"),
            "origin": (flight.get("origin") or {}).get("icao"),
            "dest": (flight.get("dest") or {}).get("icao"),
            "aircraft": flight.get("aircraft"),
            "status": flight.get("status"),
            "route": flight.get("route"),
            "block_min": flight.get("block_min"),
            "scheduled_eta_utc": flight.get("eta_utc"),
            "gates": flight.get("gates"),
        },
        "live": {
            "lat": pos.get("lat"), "lon": pos.get("lon"), "alt_ft": pos.get("alt_ft"),
            "gs_kt": pos.get("gs_kt"), "wind_dir": pos.get("wind_dir"), "wind_kt": pos.get("wind_kt"),
            "oat_c": pos.get("oat_c"), "vs_fpm": pos.get("vs_fpm"), "track_status": track.get("status"),
            "off_utc": track.get("off_utc"),
        },
        "deterministic_forecast": {
            "etaMs": fc.get("etaMs"), "etaSource": fc.get("etaSource"),
            "todMs": fc.get("todMs"), "todPassed": fc.get("todPassed"),
            "todDistNm": fc.get("todDistNm"), "distToTodNm": fc.get("distToTodNm"),
            "alongNm": fc.get("alongNm"), "remainingNm": fc.get("remainingNm"), "totalNm": fc.get("totalNm"),
            "gsPlan": fc.get("gsPlan"), "gsRatio": fc.get("gsRatio"), "perfRatio": fc.get("perfRatio"),
            "windAdjusted": fc.get("windAdjusted"), "windDeltaKt": fc.get("windDeltaKt"),
            "tempFactor": fc.get("tempFactor"), "liveModelGs": fc.get("liveModelGs"),
        },
        "remaining_fixes": ahead,
        "weather": {"origin_metar": origin_metar, "destination_metar": dest_metar},
    }


_SYSTEM = """You are the SWISS Dispatch forecast reviewer: an experienced airline dispatcher and meteorologist.
You are given a deterministic top-of-descent (TOD) and ETA calculation that already uses SimBrief OFP winds aloft, the live wind anomaly vs planned wind (decaying along the remaining route), live TAS performance from ground speed, OAT temperature correction and planned taxi-in time.
Review it using the remaining leg winds, live wind/OAT/GS and the departure/destination METAR (surface wind, QNH, visibility/weather).
Your job is ONLY to suggest a small, conservative refinement - never replace the deterministic math and never invent data.
Return ONLY a valid JSON object with these keys:
- "eta_adjustment_min": number, how many minutes to add to the deterministic on-blocks ETA (negative = earlier, positive = later), between -6 and 6.
- "tod_adjustment_min": number, how many minutes to add to the deterministic TOD time (negative = earlier, positive = later), between -4 and 4.
- "confidence": "low", "medium" or "high".
- "summary": one short sentence (max 200 chars) explaining the main reason.
- "factors": up to 4 short bullet strings (winds, temperature, weather, performance).
Use 0 adjustments when the data does not clearly justify a change. Be conservative; if weather is missing, rely on winds/performance. Do not include markdown or any text outside the JSON object."""


def _parse_review(content: str, model: str) -> dict | None:
    text = str(content or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].lstrip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        raw = json.loads(text[start:end + 1])
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    conf = str(raw.get("confidence") or "low").strip().lower()
    if conf not in _CONF_FACTOR:
        conf = "low"
    eta = _num(raw.get("eta_adjustment_min"))
    tod = _num(raw.get("tod_adjustment_min"))
    eta = max(-ETA_MAX_ADJ_MIN, min(ETA_MAX_ADJ_MIN, eta)) if math.isfinite(eta) else 0.0
    tod = max(-TOD_MAX_ADJ_MIN, min(TOD_MAX_ADJ_MIN, tod)) if math.isfinite(tod) else 0.0
    summary = str(raw.get("summary") or "").strip()[:240]
    factors_raw = raw.get("factors") if isinstance(raw.get("factors"), list) else []
    factors = [str(x).strip()[:100] for x in factors_raw if str(x).strip()][:4]
    return {
        "eta_adjustment_min": round(eta, 2),
        "tod_adjustment_min": round(tod, 2),
        "confidence": conf,
        "summary": summary,
        "factors": factors,
        "model": model,
        "reviewed_at": iso(now_utc()),
    }


def cached_review(flight: dict, now_ms: float) -> dict | None:
    """Latest cached review only if it matches this flight's current route bucket."""
    if not isinstance(flight, dict) or flight.get("status") != "live":
        return None
    plan = flight.get("ofp_plan") or {}
    if not isinstance(plan.get("fixes"), list) or len(plan["fixes"]) < 2:
        return None
    fid = str(flight.get("id"))
    rec = _CACHE.get(fid)
    if not rec or time.monotonic() - float(rec.get("at") or 0) >= CACHE_TTL_SEC:
        return None
    fc = mobile_service.flight_forecast(flight, now_ms)
    track = flight.get("track") or {}
    sig = _sig(flight.get("id"), track.get("off_utc"), flight.get("etd_utc"), fc.get("alongNm"))
    if rec.get("sig") != sig:
        return None
    review = rec.get("review")
    return _review_public(review) if isinstance(review, dict) else None


async def _background_loop() -> None:
    """Refresh NIM reviews for live flights completely in the background."""
    await asyncio.sleep(4.0)
    while True:
        try:
            from ..db import session
            from . import flights as flights_service

            now = now_utc()
            with session() as conn:
                items = flights_service.list_flights(conn, now)
                for item in items:
                    if item.get("status") == "live" and item.get("ofp_plan"):
                        try:
                            ensure_review(conn, item, now)
                        except Exception:  # noqa: BLE001
                            pass
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - background loop must never die
            pass
        await asyncio.sleep(BG_REFRESH_SEC)


def start_background() -> bool:
    global _BG_TASK
    if _BG_TASK is not None and not _BG_TASK.done():
        return False
    try:
        _BG_TASK = asyncio.create_task(_background_loop(), name="nim-forecast-reviewer")
        return True
    except RuntimeError:
        return False


def stop_background() -> None:
    global _BG_TASK
    if _BG_TASK is not None and not _BG_TASK.done():
        _BG_TASK.cancel()
    _BG_TASK = None


async def _compute(api_key: str, model: str, flight: dict, fc: dict, now: datetime, sig: str) -> dict | None:
    origin = str((flight.get("origin") or {}).get("icao") or "")
    dest = str((flight.get("dest") or {}).get("icao") or "")
    origin_metar, dest_metar = await asyncio.gather(
        _metar_brief(origin), _metar_brief(dest), return_exceptions=True
    )
    if isinstance(origin_metar, Exception):
        origin_metar = None
    if isinstance(dest_metar, Exception):
        dest_metar = None
    context = _context(flight, fc, now, origin_metar, dest_metar)
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": json.dumps(context, separators=(",", ":"), ensure_ascii=True)},
        ],
        "temperature": 0.1,
        "top_p": 0.8,
        "max_tokens": 500,
        "stream": False,
    }
    base_url = config.NVIDIA_BASE_URL or assistant_service.DEFAULT_BASE_URL
    data = await assistant_service._post_completion(api_key, base_url, payload)
    try:
        content = data["choices"][0]["message"].get("content") or ""
    except (KeyError, IndexError, TypeError, AttributeError):
        return None
    review = _parse_review(content, model)
    if not review:
        return None
    _CACHE[str(flight.get("id"))] = {"sig": sig, "at": time.monotonic(), "review": review}
    return review


def _done(fid: str, task: asyncio.Task) -> None:
    _PENDING.discard(fid)
    _TASKS.discard(task)


def ensure_review(conn: sqlite3.Connection, flight: dict, now: datetime) -> dict | None:
    """Return a fresh cached review and schedule a background NIM refresh when needed."""
    if not isinstance(flight, dict) or flight.get("status") != "live":
        return None
    plan = flight.get("ofp_plan") or {}
    if not isinstance(plan.get("fixes"), list) or len(plan["fixes"]) < 2:
        return None
    api_key = runtime_settings.nvidia_api_key(conn)
    if not api_key:
        return None
    now_ms = now.timestamp() * 1000.0
    fc = mobile_service.flight_forecast(flight, now_ms)
    track = flight.get("track") or {}
    sig = _sig(flight.get("id"), track.get("off_utc"), flight.get("etd_utc"), fc.get("alongNm"))
    fid = str(flight.get("id"))
    rec = _CACHE.get(fid)
    if rec and rec.get("sig") == sig and time.monotonic() - float(rec.get("at") or 0) < CACHE_TTL_SEC:
        return rec.get("review")
    if fid in _PENDING:
        return rec.get("review") if rec and rec.get("sig") == sig else None
    model = runtime_settings.nvidia_model(conn) or assistant_service.DEFAULT_MODEL
    _PENDING.add(fid)

    async def runner() -> None:
        try:
            await _compute(api_key, model, flight, fc, now, sig)
        except Exception:  # noqa: BLE001 - AI review is strictly best effort
            pass

    try:
        task = asyncio.create_task(runner())
    except RuntimeError:
        _PENDING.discard(fid)
        return None
    _TASKS.add(task)
    task.add_done_callback(lambda t: _done(fid, t))
    return None


async def review_flight(conn: sqlite3.Connection, flight: dict, now: datetime | None = None) -> dict:
    """Await a fresh NIM review for the desktop API (cached when still valid)."""
    now = now or now_utc()
    if not isinstance(flight, dict):
        raise NimForecastError("Flight not found.")
    plan = flight.get("ofp_plan") or {}
    if not isinstance(plan.get("fixes"), list) or len(plan["fixes"]) < 2:
        raise NimForecastError("No SimBrief OFP navlog for this flight yet.")
    api_key = runtime_settings.nvidia_api_key(conn)
    if not api_key:
        raise NimForecastError(
            "NVIDIA NIM API key is not set. Open Settings -> Dispatcher Assistant and paste your key."
        )
    model = runtime_settings.nvidia_model(conn) or assistant_service.DEFAULT_MODEL
    now_ms = now.timestamp() * 1000.0
    fc = mobile_service.flight_forecast(flight, now_ms)
    track = flight.get("track") or {}
    sig = _sig(flight.get("id"), track.get("off_utc"), flight.get("etd_utc"), fc.get("alongNm"))
    fid = str(flight.get("id"))
    rec = _CACHE.get(fid)
    if rec and rec.get("sig") == sig and time.monotonic() - float(rec.get("at") or 0) < CACHE_TTL_SEC:
        return _review_public(rec["review"])
    try:
        review = await asyncio.wait_for(_compute(api_key, model, flight, fc, now, sig), timeout=35)
    except asyncio.TimeoutError as exc:
        raise NimForecastError("NVIDIA NIM review timed out.") from exc
    except NimForecastError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise NimForecastError(f"NVIDIA NIM review failed: {exc}") from exc
    if not review:
        raise NimForecastError("NVIDIA NIM returned an unusable review; keeping the deterministic forecast.")
    return _review_public(review)

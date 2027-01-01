from __future__ import annotations

import asyncio
import base64
import io
import json
import mimetypes
import re
import sys
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
import qrcode
import qrcode.image.svg
from pydantic import BaseModel

from . import config
from . import updater as updater_service
from .db import init_db, row, rows, session, set_setting
from .services import airframes as airframes_service
from .services import clock as clock_service
from .services import applog
from .services import cloud as cloud_service
from .services import discord_rpc as discord_rpc_service
from .services import flights as flights_service
from .services import maintenance as maintenance_service
from .services import metar as metar_service
from .services import news as news_service
from .services import mobile as mobile_service
from .services import music as music_service
from .services import recap as recap_service
from .services import settings as runtime_settings
from .services import simbrief as simbrief_service
from .services import simpause as simpause_service
from .services import volanta_public
from .services import zurich_board as zurich_board_service
from .services.times import iso, milestones_from_settings, now_utc, parse_iso, today_in
from .tracking import gsx as gsx_service
from .tracking.base import TrackerError, reset_trackers
from .tracking.service import (
    apply_gsx_in_block,
    detect_live_flight,
    poll_tracker,
    reset_tracker_health,
    tracker_health,
)
from .version import app_version
from . import whats_new as whats_new_service

STATIC_DIR = Path(__file__).parent / "static"
# SWISS web fonts (SwissHead / SwissText) are served from /static/fonts/swiss.
mimetypes.add_type("font/woff", ".woff")
mimetypes.add_type("font/woff2", ".woff2")
TRACKER_NAMES = ("elevatex", "volanta")
_LAST_CLOUD_PULL = 0.0
VOLANTA_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
MILESTONE_KEYS = (
    "ofp_offset_min",
    "gsx_offset_min",
    "boarding_offset_min",
    "close_offset_min",
    "push_offset_min",
)
SECRET_SETTING_KEYS = ("elevatex_api_key", "volanta_api_token")
TEXT_SETTING_KEYS = (
    "pilot_name",
    "simbrief_user",
    "elevatex_user_id",
    "elevatex_url",
    "elevatex_api_key",
    "volanta_username",
    "volanta_api_token",
    "app_close_behavior",
    "window_mode",
    "welcome_bg",
    "welcome_background",
)


def _resync_shared_after_clock_fix() -> None:
    """After a large clock correction, re-stamp own flights with real UTC and re-push.

    Rows written while the PC clock was behind carry timestamps in the past; other
    pilots pull incrementally by ``updated_at``/``track_updated_at`` so they would
    never see those changes. Bumping the timestamps and pushing fixes that once.
    """
    try:
        with session() as conn:
            if not (cloud_service.configured() and cloud_service.authenticated(conn)):
                return
            user = cloud_service.current_user(conn) or {}
            uid = str(user.get("id") or "")
            conn.execute(
                "DELETE FROM settings WHERE key IN ('cloud_flights_since', 'cloud_aircraft_since')"
            )
            now_iso = iso(now_utc())
            if uid:
                conn.execute(
                    "UPDATE flight SET updated_at = ? WHERE COALESCE(owner_id, '') IN (?, '')",
                    (now_iso, uid),
                )
            conn.commit()
            cloud_service.push_flights(conn)
            cloud_service.push_aircraft(conn)
            conn.commit()
            applog.log(
                "Clock corrected - own flights re-stamped with real UTC and re-pushed to the shared fleet",
                "INFO",
            )
    except Exception as exc:  # noqa: BLE001 - best effort
        applog.log(f"Clock-corrected cloud resync failed: {exc}", "WARNING")


@asynccontextmanager
async def lifespan(app: FastAPI):
    applog.setup_logging()
    init_db()
    applog.log(f"=== SWISS Dispatch {app_version()} starting | db={config.DB_PATH} | frozen={bool(getattr(sys, 'frozen', False))} ===")
    # The phone and other pilots' PCs use their own clocks: if this PC's clock is off,
    # correct all app times from trusted HTTPS Date headers before serving requests.
    clock_fixed = False
    if clock_service.enabled():
        try:
            skew = await asyncio.wait_for(asyncio.to_thread(clock_service.sync, 2.5), timeout=6.0)
            clock_service.start_background_sync(run_initial=False)
            if abs(float(skew or 0.0)) >= clock_service.MIN_SKEW_SEC:
                direction = "behind" if skew > 0 else "ahead of"
                applog.log(
                    f"PC clock is {clock_service.describe_skew(skew)} {direction} real UTC - "
                    "using network-corrected time for all app data",
                    "WARNING",
                )
            clock_fixed = abs(float(skew or 0.0)) >= 120.0
        except Exception as exc:  # noqa: BLE001 - clock sync is best effort
            applog.log(f"Clock sync skipped: {exc}", "WARNING")
    if clock_fixed:
        threading.Thread(target=_resync_shared_after_clock_fix, name="clock-cloud-resync", daemon=True).start()
    # Auto-update: only runs when the build knows its release feed (no-op in dev/tests).
    updater_service.start_background_checks()
    # A fresh launch starts with the window visible; never inherit a stale reduced-mode
    # flag from a previous session that was closed while minimised.
    try:
        with session() as conn:
            set_setting(conn, "window_minimized", "0")
            conn.commit()
    except Exception:  # noqa: BLE001
        pass
    # Mobile companion: publishes live state to Supabase, reads phone commands and
    # sends Web Push alerts while Supabase service_role is configured.
    mobile_service.start_background()
    # Slowly backfill missing aircraft first-flight/age data for the active fleet.
    airframes_service.start_background_enrichment()
    discord_rpc_service.start_background()
    # Real MSFS pause state through SimConnect -> "SIM PAUSED" instead of tracker lost.
    simpause_service.start_background()
    yield
    applog.log("SWISS Dispatch stopping")
    simpause_service.stop_background()
    airframes_service.stop_background_enrichment()
    discord_rpc_service.stop_background()
    mobile_service.stop_background()
    clock_service.stop_background_sync()


app = FastAPI(title="Dispatch", version=app_version(), lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def _request_logger(request, call_next):
    start = time.perf_counter()
    path = request.url.path
    try:
        response = await call_next(request)
    except Exception as exc:  # noqa: BLE001
        ms = (time.perf_counter() - start) * 1000.0
        applog.log(f"API {request.method} {path} FAILED in {ms:.0f} ms: {exc!r}", "ERROR")
        raise
    ms = (time.perf_counter() - start) * 1000.0
    if response.status_code >= 400 or ms >= 1000 or path in ("/api/meta", "/api/settings"):
        applog.log(f"API {request.method} {path} -> {response.status_code} in {ms:.0f} ms")
    return response


class FlightIn(BaseModel):
    aircraft: str
    flight_number: str
    callsign: str | None = None
    origin: str
    dest: str
    date: str
    etd_local: str
    etd_is_zulu: bool | None = None
    block_min: int | None = None
    notes: str | None = None
    alternate: str | None = None
    route: str | None = None
    flight_level: str | None = None
    cost_index: str | None = None
    pax: int | None = None
    simbrief_params: dict | None = None
    dep_gate: str | None = None
    arr_gate: str | None = None
    # Pilot confirmed a fast departure below the normal minimum turnaround.
    early_turnaround: bool | None = None
    # Pilot-planned delay in whole minutes (0 clears) for the flight review.
    planned_delay_min: int | None = None


class FlightPatch(BaseModel):
    aircraft: str | None = None
    flight_number: str | None = None
    callsign: str | None = None
    origin: str | None = None
    dest: str | None = None
    date: str | None = None
    etd_local: str | None = None
    etd_is_zulu: bool | None = None
    block_min: int | None = None
    notes: str | None = None
    alternate: str | None = None
    route: str | None = None
    flight_level: str | None = None
    cost_index: str | None = None
    pax: int | None = None
    simbrief_params: dict | None = None
    dep_gate: str | None = None
    arr_gate: str | None = None
    delay_reason: str | None = None
    # Per-flight minimum turnaround override in minutes (1 .. 10080 = 7 days); null clears it.
    turn_min: int | None = None
    full_stop: bool | None = None
    turnaround: bool | None = None
    # Soft cancel: the flight stays on file (shown in red) but leaves the aircraft's chain.
    cancelled: bool | None = None
    early_turnaround: bool | None = None
    # Pilot-selected reason for a delayed/late flight (shown in the UI and phone notifications).
    delay_reason: str | None = None
    # Pilot-planned delay in whole minutes (0 clears); ops-only, never voids the release.
    planned_delay_min: int | None = None


class SettingsPatch(BaseModel):
    ofp_offset_min: int | None = None
    gsx_offset_min: int | None = None
    boarding_offset_min: int | None = None
    close_offset_min: int | None = None
    push_offset_min: int | None = None
    tracker: Literal["elevatex", "volanta"] | None = None
    pilot_name: str | None = None
    simbrief_user: str | None = None
    elevatex_user_id: str | None = None
    elevatex_url: str | None = None
    elevatex_api_key: str | None = None
    volanta_username: str | None = None
    volanta_api_token: str | None = None
    discord_rpc: bool | None = None
    app_close_behavior: Literal["exit", "tray"] | None = None
    window_mode: Literal["fullscreen", "fullscreen_nobar", "windowed"] | None = None
    welcome_bg: str | None = None
    # Home background choice: video (default), photo or custom image (welcome_bg).
    welcome_background: Literal["video", "photo", "custom"] | None = None


class AircraftCreate(BaseModel):
    reg: str
    airline_icao: str | None = None
    category: Literal["light", "medium", "heavy"] | None = None
    min_turn: int | None = None
    notes: str | None = None
    livery: str | None = None
    type_icao: str | None = None
    type_name: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    msn: str | None = None
    line_number: str | None = None
    engines: str | None = None
    built: str | None = None
    first_flight: str | None = None
    registered: str | None = None
    operator: str | None = None
    owner: str | None = None
    country: str | None = None
    icao24: str | None = None
    skip_lookup: bool = False


class AircraftPatch(BaseModel):
    # Move the airframe to another operating airline (SWR / EDW / OAW / CSW).
    airline_icao: str | None = None
    # Manual current location override (ICAO); empty clears it back to flight-derived location.
    location_override: str | None = None
    category: Literal["light", "medium", "heavy"] | None = None
    min_turn: int | None = None
    active: bool | None = None
    notes: str | None = None
    livery: str | None = None
    # Hangar number / parking stand where the aircraft stays during maintenance.
    maint_location: str | None = None


class WindowStateIn(BaseModel):
    minimized: bool = False


class MusicPresenceIn(BaseModel):
    """Current song from the in-flight player (used for Discord 'Listening to ...' when idle)."""
    playing: bool = False
    title: str = ""
    artist: str = ""
    provider: str = ""


class AircraftPhotoIn(BaseModel):
    """Manual fleet photo as a resized image data URL; empty string clears it."""
    data: str = ""


class MaintenanceAssignIn(BaseModel):
    """Assign (or clear, with an empty user_name) the pilot for a maintenance delivery."""
    reg: str
    check_type: str
    user_id: str | None = None
    user_name: str | None = None


class AuthCredentials(BaseModel):
    email: str
    password: str
    display_name: str | None = None
    full_name: str | None = None
    date_of_birth: str | None = None
    simbrief_user: str | None = None


class AuthEmailIn(BaseModel):
    email: str


class AuthProfilePatch(BaseModel):
    display_name: str | None = None
    full_name: str | None = None
    date_of_birth: str | None = None
    simbrief_user: str | None = None
    photo: str | None = None
    signature: str | None = None


class ReleaseIn(BaseModel):
    signature: str
    signature_image: str | None = None


class ClientLogIn(BaseModel):
    level: str | None = None
    message: str | None = None
    detail: str | None = None
    url: str | None = None


def _settings_payload(conn) -> dict:
    """Settings safe to hand to the UI: no secret values, only flags for keys."""
    raw = {r["key"]: r["value"] for r in rows(conn, "SELECT * FROM settings")}
    allowed = set(TEXT_SETTING_KEYS) | set(MILESTONE_KEYS)
    values = {
        k: v for k, v in raw.items() if k not in SECRET_SETTING_KEYS and k in allowed
    }
    return {
        "values": values,
        "tracker": runtime_settings.tracker_name(conn),
        "discord_rpc": runtime_settings.discord_rpc_enabled(conn),
        "discord_rpc_status": discord_rpc_service.status(),
        "effective": runtime_settings.effective(conn),
        "configured": {
            "simbrief_user": bool(runtime_settings.simbrief_user(conn)),
            "elevatex_user_id": bool(runtime_settings.elevatex_user_id(conn)),
            "elevatex_api_key": bool(runtime_settings.elevatex_api_key(conn)),
            "volanta_username": bool(runtime_settings.volanta_username(conn)),
            "volanta_api_token": bool(runtime_settings.volanta_api_token(conn)),
        },
        "stored_secrets": {key: bool(raw.get(key)) for key in SECRET_SETTING_KEYS},
        "env_defaults": runtime_settings.env_defaults(),
    }


def _clock(at: str | None) -> datetime:
    if not at:
        return now_utc()
    try:
        return parse_iso(at)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Invalid at timestamp: {exc}") from exc


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, flights_service.AircraftLockedError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, TrackerError):
        return HTTPException(status_code=502, detail=str(exc))
    return HTTPException(status_code=500, detail="Internal error")


_last_track: dict[int, float] = {}


def _cloud_pre(conn, include_flights: bool = True) -> None:
    """Before a shared mutation: require pilot sign-in and pull cloud state."""
    if not cloud_service.configured():
        return
    if not cloud_service.authenticated(conn):
        raise HTTPException(status_code=401, detail="Sign in with your pilot profile first.")
    try:
        cloud_service.pull(conn, include_flights=include_flights)
        # Release the SQLite write transaction before the endpoint awaits network work /
        # holds the connection open (otherwise other requests can hit database is locked).
        conn.commit()
    except cloud_service.CloudError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


def _cloud_post(conn, deleted_flight_ids: list[str] | None = None) -> str | None:
    # Any flight/airframe mutation can change Discord presence (LIVE start, landing, edit).
    discord_rpc_service.notify()
    if not cloud_service.configured() or not cloud_service.authenticated(conn):
        return None
    try:
        cloud_service.sync_after_mutation(conn, deleted_flight_ids=deleted_flight_ids)
        conn.commit()
        return None
    except cloud_service.CloudError as exc:
        return str(exc)


def _assert_flight_owner(conn, flight_id: int) -> None:
    """Only the pilot flying a flight may change it; other pilots get a read-only preview.

    Active whenever a pilot is signed in (shared fleet): amending/cancelling, gates, release
    signing/voiding, the ground-time override and the OFP plan refresh are owner-only. In
    single-pilot local mode (no signed-in user) everything stays editable as before.
    """
    user = cloud_service.current_user(conn)
    if not user:
        return
    existing = row(conn, "SELECT owner_id FROM flight WHERE id = ?", (flight_id,))
    if not existing:
        return  # unknown flight: let the service raise its usual 404
    owner = str(existing.get("owner_id") or "")
    if owner and owner != str(user.get("id") or ""):
        raise HTTPException(
            status_code=403,
            detail=(
                "Only the pilot flying this flight can change it — other pilots see a "
                "read-only preview."
            ),
        )


# ---------------------------------------------------------------------------
# Pilot accounts (Supabase Auth)
# ---------------------------------------------------------------------------


@app.get("/api/auth/status")
def auth_status() -> dict:
    with session() as conn:
        return cloud_service.status(conn)


def _setting_text(conn, key: str) -> str:
    found = row(conn, "SELECT value FROM settings WHERE key = ?", (key,))
    return str(found["value"]) if found and found.get("value") is not None else ""


def _profile_payload(conn) -> dict:
    """Pilot identity-card profile: signed-in cloud pilot, or the local pilot in offline mode."""
    cloud = cloud_service.current_user(conn) or {}
    display = (cloud.get("display_name") or runtime_settings.pilot_name(conn) or "Pilot").strip() or "Pilot"
    full = (_setting_text(conn, "profile_full_name") or cloud.get("full_name") or display).strip()
    return {
        "signed_in": bool(cloud),
        "id": cloud.get("id") or "",
        "email": cloud.get("email") or "",
        "display_name": display,
        "full_name": full,
        "date_of_birth": _setting_text(conn, "profile_dob").strip(),
        "simbrief_user": (runtime_settings.simbrief_user(conn) or "").strip(),
        "photo": _setting_text(conn, "profile_photo").strip(),
        "signature": _setting_text(conn, "profile_signature").strip(),
        "home_bases": list(config.HOME_AIRPORTS),
    }


@app.post("/api/auth/signup")
def auth_signup(payload: AuthCredentials) -> dict:
    with session() as conn:
        try:
            result = cloud_service.sign_up(
                conn, payload.email, payload.password,
                display_name=payload.display_name,
                full_name=payload.full_name,
                date_of_birth=payload.date_of_birth,
                simbrief_user=payload.simbrief_user,
            )
            if isinstance(result, dict) and result.get("user"):
                result["profile"] = _profile_payload(conn)
            return result
        except cloud_service.CloudError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@app.post("/api/auth/login")
def auth_login(payload: AuthCredentials) -> dict:
    with session() as conn:
        try:
            return cloud_service.sign_in(conn, payload.email, payload.password)
        except cloud_service.CloudError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@app.post("/api/auth/resend")
def auth_resend(payload: AuthEmailIn) -> dict:
    try:
        return cloud_service.resend_confirmation(payload.email)
    except cloud_service.CloudError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@app.post("/api/auth/logout")
def auth_logout() -> dict:
    with session() as conn:
        cloud_service.logout(conn)
    return {"ok": True}


@app.patch("/api/auth/profile")
def auth_profile(payload: AuthProfilePatch) -> dict:
    with session() as conn:
        try:
            user = cloud_service.update_profile(
                conn,
                display_name=payload.display_name,
                full_name=payload.full_name,
                date_of_birth=payload.date_of_birth,
                simbrief_user=payload.simbrief_user,
                photo=payload.photo,
                signature=payload.signature,
            )
            profile = _profile_payload(conn)
        except cloud_service.CloudError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {"ok": True, "user": user, "profile": profile}


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health() -> dict:
    with session() as conn:
        tracker = runtime_settings.tracker_name(conn)
    return {"ok": True, "tracker": tracker, "now_utc": iso(now_utc()), "version": app_version()}


@app.get("/api/music/resolve")
def music_resolve(url: str) -> dict:
    """Resolve title/artist/thumbnail for a YouTube Music or Audiomack link."""
    try:
        return music_service.resolve(url)
    except music_service.MusicError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/music/search")
def music_search(q: str, provider: Literal["all", "youtube", "audiomack"] = "all") -> dict:
    """Search YouTube Music and/or Audiomack for songs (on-demand only, cached briefly)."""
    try:
        if provider == "youtube":
            results = music_service.search_youtube(q)
        elif provider == "audiomack":
            results = music_service.search_audiomack(q)
        else:
            results = music_service.search_all(q)
    except music_service.MusicError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"query": " ".join(q.split())[:100], "provider": provider, "results": results}


@app.post("/api/music/presence")
def music_presence_update(payload: MusicPresenceIn) -> dict:
    """Tell the Discord worker what is playing (only used while no flight is live)."""
    discord_rpc_service.set_music_presence(payload.model_dump())
    return {"ok": True}


@app.get("/api/whats-new")
def whats_new(since: str | None = None) -> dict:
    """Release notes for the What's New popup (versions newer than ``since``)."""
    return whats_new_service.notes_for(app_version(), since)


@app.get("/api/pilots")
def list_pilots() -> dict:
    """Known pilots/users that maintenance deliveries can be assigned to.

    Each entry: ``{"id": cloud user id or "", "name": display name, "simbrief": SimBrief ID}``.
    SimBrief IDs come from the pilot's own flights (``pid`` in the SimBrief params) and
    the current pilot's configured SimBrief user.
    """
    with session() as conn:
        roster: dict[str, dict] = {}

        def upsert(uid, name=None, simbrief=None) -> dict | None:
            uid = str(uid or "").strip()
            name = " ".join(str(name or "").split())
            sb = str(simbrief or "").strip()
            if not uid and not name:
                return None
            key = uid or name.lower()
            entry = roster.get(key)
            if entry is None:
                entry = {"id": uid, "name": name, "simbrief": ""}
                roster[key] = entry
            if name and not entry["name"]:
                entry["name"] = name
            if sb and not entry["simbrief"]:
                entry["simbrief"] = sb
            return entry

        user = cloud_service.current_user(conn) or {}
        local_sb = (runtime_settings.simbrief_user(conn) or "").strip()
        if user.get("id") or user.get("display_name"):
            upsert(user.get("id") or "",
                   user.get("display_name") or runtime_settings.pilot_name(conn) or "",
                   local_sb)
        # Flights on file: owner (id/name) + the SimBrief pilot id stored in the flight's
        # SimBrief params.  Newest first, so the latest display name / id wins.
        for r in rows(
            conn,
            "SELECT owner_id, owner_name, simbrief_params_json FROM flight "
            "WHERE COALESCE(owner_name, '') <> '' OR COALESCE(owner_id, '') <> '' "
            "ORDER BY id DESC",
        ):
            uid = str(r.get("owner_id") or "").strip()
            name = " ".join(str(r.get("owner_name") or "").split())
            sb = ""
            raw = r.get("simbrief_params_json")
            if raw:
                try:
                    params = json.loads(raw) if isinstance(raw, str) else raw
                    if isinstance(params, dict):
                        sb = str(params.get("pid") or params.get("userid")
                                 or params.get("username") or "").strip()
                except (TypeError, ValueError):
                    sb = ""
            if uid:
                upsert(uid, name, sb)
            elif name:
                upsert("", name, sb)
        # Offline / local pilot name (only if not already covered by a named account).
        local_name = runtime_settings.pilot_name(conn)
        if local_name and not any(p["name"].lower() == local_name.lower()
                                  for p in roster.values()):
            upsert("", local_name, local_sb)
        # Shared cloud pilot profiles (best-effort, only when signed in).
        if cloud_service.configured() and cloud_service.authenticated(conn):
            try:
                res = cloud_service.rest(
                    conn, "GET", "profiles", params={"select": "id,display_name"})
                profiles = res.json()
                if isinstance(profiles, list):
                    for p in profiles:
                        if isinstance(p, dict):
                            upsert(p.get("id") or "", p.get("display_name") or "")
            except Exception:  # noqa: BLE001 - roster is best-effort
                pass
        pilots = sorted(
            (p for p in roster.values() if p.get("name")),
            key=lambda p: (p["name"].lower(), p["id"]),
        )
    return {"pilots": pilots, "count": len(pilots)}


@app.get("/health")
def health_alias() -> dict:
    """Cheap liveness probe for external tools that request /health instead of /api/health."""
    return {"ok": True, "version": app_version()}


@app.post("/api/client-log")
def client_log(payload: ClientLogIn) -> dict:
    level = (payload.level or "INFO").upper()
    if level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        level = "INFO"
    msg = (payload.message or "")[:500]
    detail = (payload.detail or "")[:3000]
    url = (payload.url or "")[:300]
    applog.log(f"UI {level} {msg}{(' | ' + detail) if detail else ''}{(' | at ' + url) if url else ''}", level)
    return {"ok": True}


@app.get("/api/diagnostics/log")
def diagnostics_log(lines: int = 250) -> dict:
    return {"path": str(applog.log_path()), "lines": applog.tail(lines)}


@app.get("/api/news")
async def news_feed(refresh: bool = False) -> dict:
    """Official SWISS / Edelweiss / Helvetic / Chair news feed."""
    await news_service.refresh(force=refresh)
    return news_service.api_payload()


@app.get("/api/news/article")
async def news_article(url: str) -> dict:
    """Read an official SWISS Group newsroom article inside the app."""
    return await news_service.fetch_article(url)


@app.get("/api/zurich-board")
def zurich_board(date: str | None = None, refresh: bool = False) -> dict:
    """Live real-world Zurich Airport board (SWISS, Edelweiss, Helvetic and Chair only)."""
    return zurich_board_service.board_payload(date=date, force=refresh)


@app.get("/api/zurich-flight-suggestion")
def zurich_flight_suggestion(
    flight_number: str = "",
    callsign: str | None = None,
    date: str | None = None,
    origin: str | None = None,
    dest: str | None = None,
    refresh: bool = False,
) -> dict:
    """Real-world Zurich timetable autofill suggestion for a LX/WK/2L flight."""
    return zurich_board_service.flight_suggestion(
        flight_number, callsign=callsign, date=date, origin=origin, dest=dest, force=refresh,
    )


@app.get("/api/zurich-gate-suggestion")
def zurich_gate_suggestion(flight_number: str, date: str | None = None,
                           refresh: bool = False) -> dict:
    """Real-world LSZH departure gate suggestion for a filed flight number."""
    return zurich_board_service.gate_suggestion(flight_number, date=date, force=refresh)


@app.get("/api/update")
def update_status(refresh: bool = False) -> dict:
    """Auto-update state for the UI (does not hit the network unless ?refresh=true)."""
    return updater_service.status(refresh=refresh)


@app.post("/api/update/check")
def update_check() -> dict:
    """Check the release feed now; downloads run in the background and the UI polls status."""
    return updater_service.start_check_for_update()


@app.post("/api/update/apply")
def update_apply() -> dict:
    """Install the downloaded update: the exe is swapped and Dispatch restarts itself."""
    try:
        return updater_service.install_and_restart()
    except updater_service.UpdateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/welcome-bg")
def welcome_background_image() -> Response:
    """The pilot's custom home background image (only fetched in custom background mode)."""
    with session() as conn:
        stored = row(conn, "SELECT value FROM settings WHERE key = 'welcome_bg'")
    value = str(stored["value"] if stored else "").strip()
    if not value.startswith("data:image/") or "," not in value:
        raise HTTPException(status_code=404, detail="No custom welcome background saved.")
    header, b64 = value.split(",", 1)
    mime = header[5:].split(";")[0] or "image/jpeg"
    try:
        data = base64.b64decode(b64)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=404, detail="Custom welcome background is invalid.") from exc
    return Response(content=data, media_type=mime, headers={"Cache-Control": "no-store"})


@app.get("/api/meta")
def meta() -> dict:
    with session() as conn:
        # /api/meta is the UI bootstrap call: keep it local and instant. Cloud sync runs in
        # /api/flights (with its own throttle) so a slow network can never freeze startup.
        cloud_error = None
        home = row(conn, "SELECT * FROM airport WHERE icao = ?", (config.HOME_AIRPORT,)) or {}
        tz = home.get("tz") or "UTC"
        airlines = []
        # Swiss operating fleet: SWISS (SWR), Edelweiss (EDW), Helvetic (OAW), Chair (CSW).
        airline_rows = rows(
            conn,
            "SELECT * FROM airline ORDER BY CASE icao "
            "WHEN 'SWR' THEN 0 WHEN 'EDW' THEN 1 WHEN 'OAW' THEN 2 WHEN 'CSW' THEN 3 ELSE 4 END, name",
        )
        for airline in airline_rows:
            aircraft = airframes_service.fleet_for_airline(conn, airline["id"])
            airlines.append(
                {
                    "id": airline["id"],
                    "icao": airline["icao"],
                    "iata": airline["iata"],
                    "name": airline["name"],
                    "callsign": airline["callsign"],
                    "home_base": airline["home_base"],
                    "aircraft": aircraft,
                }
            )
        primary_airline = next(
            (a for a in airlines if a["icao"] == config.DEFAULT_AIRLINE),
            airlines[0] if airlines else None,
        )
        raw_settings = {r["key"]: r["value"] for r in rows(conn, "SELECT * FROM settings")}
        follow_raw = str(raw_settings.get("follow_flight_id") or "").strip()
        try:
            follow_flight_id = int(follow_raw) if int(follow_raw) > 0 else None
        except (TypeError, ValueError):
            follow_flight_id = None
        milestone_settings = {
            k: raw_settings[k] for k in MILESTONE_KEYS if k in raw_settings
        }
        airports_count = conn.execute("SELECT COUNT(*) FROM airport").fetchone()[0]
        tracker = runtime_settings.tracker_name(conn)
        simbrief_configured = bool(runtime_settings.simbrief_user(conn))
        elevatex_configured = bool(runtime_settings.elevatex_user_id(conn))
        volanta_configured = bool(runtime_settings.volanta_username(conn))
        cloud_user = cloud_service.current_user(conn)
        pilot_name = (cloud_user or {}).get("display_name") or runtime_settings.pilot_name(conn)
        auth = cloud_service.status(conn)
        auth["cloud_error"] = cloud_error
        profile = _profile_payload(conn)
        wb_row = row(conn, "SELECT value FROM settings WHERE key = 'welcome_bg'")
        welcome_has_custom = bool(wb_row and str(wb_row["value"] or "").strip())
        wbg_row = row(conn, "SELECT value FROM settings WHERE key = 'welcome_background'")
        welcome_background = str(wbg_row["value"] if wbg_row else "").strip().lower()
        if welcome_background not in ("video", "photo", "custom"):
            welcome_background = "video"
        sp_row = row(conn, "SELECT value FROM settings WHERE key = 'sim_paused'")
        sim_detected = bool(simpause_service.connected())
        # Paused only counts while SimConnect is actually attached; otherwise the UI says
        # SIM NOT DETECTED instead of a stale SIM PAUSED.
        sim_paused = bool(sp_row and str(sp_row["value"] or "").strip() == "1") and sim_detected
    return {
        "tracker": tracker,
        "trackers": list(TRACKER_NAMES),
        "pilot_name": pilot_name,
        "today": today_in(tz).isoformat(),
        "now_utc": iso(now_utc()),
        # Network-corrected UTC now + skew vs the raw PC clock (the UI uses it so
        # countdowns stay right even when Windows time is off).
        "server_now_utc": iso(now_utc()),
        "clock_skew_seconds": clock_service.skew_seconds(),
        "home": {
            "icao": home.get("icao"),
            "iata": home.get("iata"),
            "name": home.get("name"),
            "city": home.get("city"),
            "country": home.get("country"),
            "tz": tz,
        },
        "home_bases": list(config.HOME_AIRPORTS),
        "airline": primary_airline,
        "airlines": airlines,
        "airports_count": airports_count,
        "milestones": milestones_from_settings(milestone_settings),
        "settings": milestone_settings,
        "simbrief_configured": simbrief_configured,
        "elevatex_configured": elevatex_configured,
        "volanta_configured": volanta_configured,
        "auth": auth,
        "profile": profile,
        "welcome_video_url": (
            "/static/welcome-hero.mp4"
            if welcome_background == "video"
            and (Path(__file__).resolve().parent / "static" / "welcome-hero.mp4").exists()
            else ""
        ),
        "version": app_version(),
        "follow_flight_id": follow_flight_id,
        "welcome_background": welcome_background,
        "welcome_has_custom": welcome_has_custom,
        "sim_paused": sim_paused,
        "sim_detected": sim_detected,
    }


_AIRPORT_COLUMNS = (
    "icao, iata, name, city, country, tz, lat, lon, elevation_ft, airport_type, scheduled_service"
)


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@app.get("/api/airports")
def search_airports(q: str = "", limit: int = 25) -> dict:
    """Search the worldwide airport database by ICAO, IATA, name, city or country."""
    query = (q or "").strip()
    try:
        limit_n = max(1, min(int(limit), 50))
    except (TypeError, ValueError):
        limit_n = 25
    with session() as conn:
        if query:
            upper = query.upper()
            escaped = _like_escape(upper)
            contains = f"%{escaped}%"
            prefix = f"{escaped}%"
            airports = rows(
                conn,
                f"""SELECT {_AIRPORT_COLUMNS}
                    FROM airport
                    WHERE UPPER(icao) LIKE ? ESCAPE '\\'
                       OR UPPER(COALESCE(iata, '')) LIKE ? ESCAPE '\\'
                       OR UPPER(name) LIKE ? ESCAPE '\\'
                       OR UPPER(COALESCE(city, '')) LIKE ? ESCAPE '\\'
                       OR UPPER(COALESCE(country, '')) LIKE ? ESCAPE '\\'
                    ORDER BY
                      CASE
                        WHEN UPPER(icao) = ? OR UPPER(COALESCE(iata, '')) = ? THEN 0
                        WHEN UPPER(icao) LIKE ? ESCAPE '\\'
                          OR UPPER(COALESCE(iata, '')) LIKE ? ESCAPE '\\' THEN 1
                        WHEN scheduled_service = 1 AND COALESCE(iata, '') <> '' THEN 2
                        WHEN COALESCE(iata, '') <> '' THEN 3
                        WHEN scheduled_service = 1 THEN 4
                        ELSE 5
                      END,
                      CASE airport_type
                        WHEN 'large_airport' THEN 0
                        WHEN 'medium_airport' THEN 1
                        ELSE 2
                      END,
                      LENGTH(name), name COLLATE NOCASE
                    LIMIT ?""",
                (
                    contains,
                    contains,
                    contains,
                    contains,
                    contains,
                    upper,
                    upper,
                    prefix,
                    prefix,
                    limit_n,
                ),
            )
        else:
            airports = rows(
                conn,
                f"""SELECT {_AIRPORT_COLUMNS}
                    FROM airport
                    WHERE scheduled_service = 1 AND COALESCE(iata, '') <> ''
                    ORDER BY
                      CASE WHEN icao = ? THEN 0 ELSE 1 END,
                      CASE airport_type
                        WHEN 'large_airport' THEN 0
                        WHEN 'medium_airport' THEN 1
                        ELSE 2
                      END,
                      name COLLATE NOCASE
                    LIMIT ?""",
                (config.HOME_AIRPORT, limit_n),
            )
    return {"airports": airports, "count": len(airports)}


@app.get("/api/airports/{icao}")
def get_airport(icao: str) -> dict:
    """One airport (ICAO or IATA) plus its open runways."""
    code = (icao or "").strip().upper()
    with session() as conn:
        airport = row(
            conn,
            f"""SELECT {_AIRPORT_COLUMNS} FROM airport
                WHERE UPPER(icao) = ? OR UPPER(COALESCE(iata, '')) = ?
                LIMIT 1""",
            (code, code),
        )
        if not airport:
            raise HTTPException(status_code=404, detail=f"Unknown airport: {icao}")
        runways = rows(
            conn,
            """SELECT le_ident, he_ident, length_ft, width_ft, surface, lighted,
                      closed, le_heading_deg, he_heading_deg
               FROM runway
               WHERE airport_id = (SELECT id FROM airport WHERE icao = ?) AND closed = 0
               ORDER BY COALESCE(length_ft, 0) DESC, le_ident, he_ident""",
            (airport["icao"],),
        )
    return {"airport": airport, "runways": runways}


@app.get("/api/airframes/search")
def search_airframes(q: str = "", limit: int = 12) -> dict:
    """Instant local airframe database search (registration, MSN, type, operator)."""
    with session() as conn:
        items = airframes_service.search_airframes(conn, q, limit)
    return {"airframes": items, "count": len(items), "query": q}


@app.get("/api/airframes/lookup")
async def lookup_airframe(reg: str, live: bool = True, force: bool = False) -> dict:
    """One airframe profile; enriches from ADSBDB / Planespotters and caches it."""
    with session() as conn:
        try:
            profile = await airframes_service.lookup_airframe(
                conn, reg, allow_live=live, force=force
            )
        except airframes_service.AirframeError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    mobile_service.clear_airframe_media_cache(reg)
    return {"airframe": profile}


@app.post("/api/aircraft", status_code=201)
async def create_aircraft(payload: AircraftCreate) -> dict:
    """Register a new airframe in the SWISS fleet (from the database or manual)."""
    with session() as conn:
        _cloud_pre(conn)
        try:
            profile = await airframes_service.register_aircraft(
                conn, payload.model_dump(exclude_unset=True)
            )
        except airframes_service.AirframeError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        mobile_service.clear_airframe_media_cache(payload.reg)
        cloud_error = _cloud_post(conn)
    return {"ok": True, "aircraft": profile, "cloud_error": cloud_error}


@app.patch("/api/aircraft/{reg}")
def patch_aircraft(reg: str, payload: AircraftPatch) -> dict:
    """Update fleet-specific airframe settings (airline, category, gap, active, notes)."""
    with session() as conn:
        _cloud_pre(conn)
        try:
            result = airframes_service.update_aircraft(
                conn, reg, payload.model_dump(exclude_unset=True)
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        mobile_service.clear_airframe_media_cache(reg)
        cloud_error = _cloud_post(conn)
    return {"ok": True, **result, "cloud_error": cloud_error}


@app.put("/api/aircraft/{reg}/photo")
def put_aircraft_photo(reg: str, payload: AircraftPhotoIn) -> dict:
    """Save or clear a manually uploaded fleet photo for this airframe (local, not cloud)."""
    with session() as conn:
        try:
            result = airframes_service.set_aircraft_photo(conn, reg, payload.data)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        mobile_service.clear_airframe_media_cache(reg)
        cloud_error = None
        # Publish the custom photo (or its removal) to the shared fleet store so every
        # pilot and the phone relay use it instead of the default database photo.
        try:
            cloud_service.push_shared_aircraft_photo(
                conn, reg, payload.data if result.get("custom_photo") else ""
            )
        except cloud_service.CloudError as exc:
            cloud_error = str(exc)
    return {"ok": True, **result, "cloud_error": cloud_error}


@app.delete("/api/aircraft/{reg}")
def remove_aircraft(reg: str) -> dict:
    """Remove an airframe from the fleet (blocked while flights are filed on it)."""
    with session() as conn:
        _cloud_pre(conn)
        try:
            result = airframes_service.delete_aircraft(conn, reg)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except airframes_service.AirframeError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        cloud_error = None
        if cloud_service.configured() and cloud_service.authenticated(conn):
            try:
                cloud_service.delete_remote_aircraft(conn, result.get("removed") or reg)
            except cloud_service.CloudError as exc:
                cloud_error = str(exc)
    mobile_service.clear_airframe_media_cache(reg)
    return {**result, "cloud_error": cloud_error}


@app.post("/api/maintenance/assignments")
def assign_maintenance_flight(payload: MaintenanceAssignIn) -> dict:
    """Assign (or clear) the pilot responsible for an aircraft's maintenance delivery."""
    with session() as conn:
        try:
            result = maintenance_service.set_assignment(
                conn, payload.reg, payload.check_type,
                user_id=payload.user_id, user_name=payload.user_name,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "assignment": result}


@app.get("/api/maintenance/swaps")
def maintenance_swaps() -> dict:
    """Maintenance swap plan: deliveries timed for the day another aircraft comes out."""
    with session() as conn:
        return maintenance_service.plan_swaps(conn)


@app.get("/api/maintenance/{reg}")
def get_maintenance(reg: str) -> dict:
    """Maintenance status for one fleet aircraft (all four checks)."""
    with session() as conn:
        aircraft = row(conn, "SELECT id, reg, type_icao, airline_id FROM aircraft WHERE UPPER(reg) = UPPER(?)",
                       (reg.strip(),))
        if not aircraft:
            raise HTTPException(status_code=404, detail=f"Unknown registration: {reg}")
        maintenance_service.sync_completed_flight_accruals(conn, aircraft["id"])
        airline = row(conn, "SELECT icao FROM airline WHERE id = ?",
                      (aircraft["airline_id"],)) if aircraft["airline_id"] else None
        airline_icao = airline["icao"] if airline else None
        checks = maintenance_service.all_checks(conn, aircraft["id"], airline_icao)
        base = maintenance_service.maintenance_base_icao(
            aircraft["type_icao"], airline_icao)
    return {
        "reg": reg,
        "type_icao": aircraft["type_icao"],
        "checks": checks,
        "maintenance_base": base,
    }


@app.get("/api/maintenance")
def list_maintenance() -> dict:
    """Maintenance status for every active fleet aircraft."""
    with session() as conn:
        aircraft = rows(
            conn,
            """SELECT ac.id, ac.reg, ac.type_icao, al.icao AS airline_icao
               FROM aircraft ac
               JOIN airline al ON al.id = ac.airline_id
               WHERE ac.active = 1
               ORDER BY al.icao, ac.reg""",
        )
        out = []
        maintenance_service.sync_completed_flight_accruals(conn)
        for a in aircraft:
            checks = maintenance_service.all_checks(conn, a["id"], a["airline_icao"])
            base = maintenance_service.maintenance_base_icao(
                a["type_icao"], a["airline_icao"])
            out.append({
                "reg": a["reg"],
                "type_icao": a["type_icao"],
                "checks": checks,
                "maintenance_base": base,
                "blocked": any(c["status"] == "expired" for c in checks),
                "any_warning": any(c["status"] in ("warning", "critical") for c in checks),
            })
    return {"aircraft": out, "count": len(out)}


@app.post("/api/maintenance/{reg}/check/{check_type}")
def complete_maintenance_check(reg: str, check_type: str) -> dict:
    """Mark a maintenance check as complete for an aircraft.

    Resets the check's due point and resets the smaller checks.
    """
    if check_type not in maintenance_service.CHECK_TYPES:
        raise HTTPException(status_code=400, detail=f"Unknown check type: {check_type}")
    with session() as conn:
        aircraft = row(conn, "SELECT id FROM aircraft WHERE UPPER(reg) = UPPER(?)", (reg.strip(),))
        if not aircraft:
            raise HTTPException(status_code=404, detail=f"Unknown registration: {reg}")
        try:
            result = maintenance_service.complete_check(
                conn, aircraft["id"], check_type)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        cloud_error = _cloud_post(conn) if cloud_service.configured() else None
    return {"ok": True, "reg": reg, "check_type": check_type, **result,
            "cloud_error": cloud_error}


@app.get("/api/maintenance/check-flight/{reg}")
def check_flight_maintenance(reg: str, block_min: int) -> dict:
    """Pre-flight check: would a flight of ``block_min`` minutes breach any
    maintenance check? Returns blocked/warning plus per-check detail."""
    with session() as conn:
        aircraft = row(conn, "SELECT id FROM aircraft WHERE UPPER(reg) = UPPER(?)", (reg.strip(),))
        if not aircraft:
            raise HTTPException(status_code=404, detail=f"Unknown registration: {reg}")
        result = maintenance_service.flight_would_expire_check(
            conn, aircraft["id"], block_min)
    return {"reg": reg, "block_min": block_min, **result}


@app.get("/api/gsx")
async def gsx_status() -> dict:
    """GSX ground status on this PC (GSX Remote API, with a Couatl log fallback)."""
    return await gsx_service.get_gsx_status(now_utc())


@app.get("/api/mobile/info")
async def mobile_info() -> dict:
    """Pairing token, mobile PWA link and relay status for the desktop Settings."""
    with session() as conn:
        return mobile_service.pairing_info(conn)


@app.get("/api/mobile/qr")
def mobile_pair_qr() -> Response:
    """Pairing QR code (PNG) encoding the LX Dispatch Mobile pairing link."""
    with session() as conn:
        info = mobile_service.pairing_info(conn)
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_Q,
        box_size=10,
        border=4,
    )
    qr.add_data(info["pwa_url"])
    qr.make(fit=True)
    img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
    svg = img.to_string()
    if isinstance(svg, bytes):
        svg = svg.decode("utf-8")
    # Explicit white background so the QR stays high-contrast in dark mode and scans
    # reliably with phone cameras / the in-app jsQR scanner.
    if ">" in svg:
        svg = svg.replace(">", '><rect width="100%" height="100%" fill="#ffffff"/>', 1)
    return Response(
        content=svg,
        media_type="image/svg+xml",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.post("/api/mobile/pair/reset")
async def mobile_pair_reset() -> dict:
    """Generate a fresh mobile pairing code (old phones must pair again)."""
    with session() as conn:
        mobile_service.reset_pair_token(conn)
        info = mobile_service.pairing_info(conn)
    return {"ok": True, **info}


@app.post("/api/mobile/test-push")
async def mobile_test_push() -> dict:
    """Send a test Web Push notification to every paired phone."""
    return await mobile_service.send_test_push()


@app.get("/api/tracker/live-detect")
async def tracker_live_detect(at: str | None = None) -> dict:
    """Detect the pilot's current sim flight from the live tracker for filing autofill."""
    clock = _clock(at)
    try:
        with session() as conn:
            detected = await detect_live_flight(conn, clock)
    except Exception:  # noqa: BLE001 - detection must never break the filing form
        detected = None
    return {"detected": bool(detected), "flight": detected}


@app.get("/api/flights")
async def get_flights(
    at: str | None = None,
    reg: str | None = None,
    track: bool = True,
    force_track: bool = False,
) -> dict:
    clock = _clock(at)
    tracker_events: list[dict] = []
    tracker_error: str | None = None
    cloud_error: str | None = None
    cloud_active = False
    fleet_changed = False
    global _LAST_CLOUD_PULL
    with session() as conn:
        if cloud_service.configured() and cloud_service.authenticated(conn):
            cloud_active = True
            # Off the event loop + short TTL: polling /api/flights must never freeze the
            # server on a slow Supabase request or rewrite the shared fleet on every poll.
            now_mono = time.monotonic()
            pull_every = (
                cloud_service.LIVE_FRIEND_PULL_INTERVAL_SEC
                if cloud_service.has_live_friend_flight(conn) else 30.0
            )
            if at is not None or now_mono - _LAST_CLOUD_PULL >= pull_every:
                try:
                    def _pull_cloud() -> dict:
                        with session() as cloud_conn:
                            return cloud_service.pull(cloud_conn, include_flights=True) or {}

                    pull_counts = await asyncio.to_thread(_pull_cloud) or {}
                    # Aircraft moves or a newly synced shared fleet photo require the UI to
                    # reload /api/meta (fleet list, photo overrides, operator names).
                    fleet_changed = bool(pull_counts.get("aircraft") or pull_counts.get("aircraft_photos"))
                    _LAST_CLOUD_PULL = time.monotonic()
                except cloud_service.CloudError as exc:
                    cloud_error = str(exc)
                    cloud_active = False
                    applog.log(f"Cloud pull failed: {exc}", "WARNING")
        # Public Volanta live feed fallback for friend/shared flights: only fetches while a
        # friend flight is live/nearby, cached 15 s and strict-matched by reg/route/number.
        if at is None:
            try:
                await volanta_public.refresh_friend_flights(conn, clock)
            except Exception:  # noqa: BLE001 - friend fallback is best effort
                pass
        if reg:
            aircraft = row(conn, "SELECT * FROM aircraft WHERE UPPER(reg) = UPPER(?)", (reg,))
            if not aircraft:
                raise HTTPException(status_code=404, detail=f"Unknown registration: {reg}")
            targets = [aircraft]
        else:
            # Only poll the tracker for aircraft with a relevant live/near flight of
            # this pilot. Polling every aircraft that ever had a flight made each
            # /api/flights call fetch the whole tracker feed several times in series,
            # which made desktop flight details update several seconds late.
            win_start = iso(clock - timedelta(hours=2))
            win_end = iso(clock + timedelta(hours=6))
            recent_in = iso(clock - timedelta(minutes=30))
            owner_sql = ""
            params: tuple = (win_start, win_end, recent_in)
            if cloud_active:
                uid = str((cloud_service.current_user(conn) or {}).get("id") or "")
                if uid:
                    owner_sql = "AND (f.owner_id IS NULL OR f.owner_id = '' OR f.owner_id = ?)"
                    params = (win_start, win_end, recent_in, uid)
            targets = rows(
                conn,
                "SELECT DISTINCT ac.* FROM aircraft ac "
                "JOIN flight f ON f.aircraft_id = ac.id "
                "WHERE LOWER(COALESCE(f.track_status, '')) NOT IN ('cancelled') "
                "AND ( "
                "  (f.actual_in_utc IS NULL AND ("
                "     LOWER(COALESCE(f.track_status, '')) IN ('airborne', 'taxi', 'landed', 'boarding') "
                "     OR (f.etd_utc >= ? AND f.etd_utc <= ?)"
                "  )) "
                "  OR (f.actual_in_utc IS NOT NULL AND f.actual_in_utc >= ?) "
                "  OR (f.deboarding_required = 1 AND f.deboarding_done_utc IS NULL) "
                ") "
                f"{owner_sql} ORDER BY ac.reg",
                params,
            )

        if track:
            for aircraft in targets:
                now_mono = time.monotonic()
                throttled = (
                    at is None
                    and not force_track
                    and now_mono - _last_track.get(aircraft["id"], 0.0) < config.TRACKER_TTL_SEC
                )
                if throttled:
                    continue
                try:
                    outcome = await asyncio.wait_for(poll_tracker(conn, aircraft, clock), timeout=8.0)
                    tracker_events.extend(outcome["events"])
                    _last_track[aircraft["id"]] = now_mono
                except asyncio.TimeoutError:
                    tracker_error = "Tracker request timed out"
                    applog.log(f"Tracker timeout polling {aircraft.get('reg')}", "WARNING")
                    break
                except TrackerError as exc:
                    tracker_error = str(exc)
                    if "not found" not in tracker_error.lower():
                        applog.log(f"Tracker error polling {aircraft.get('reg')}: {exc}", "WARNING")
                    break

            # GSX: once the aircraft is on stand after landing, record its in-block when
            # the tracker has not (AIBT yet) and enforce GSX Deboarding as MANDATORY for
            # recent arrivals: the flight stays LIVE/DEBOARDING until GSX Deboarding
            # completes ("Complete now" sets deboarding_done_utc and bypasses this).
            recent_gsx_in = iso(clock - timedelta(hours=6))
            pending_in_block = rows(
                conn,
                """SELECT DISTINCT aircraft_id FROM flight
                   WHERE LOWER(COALESCE(track_status, '')) NOT IN ('cancelled', 'diverted')
                     AND (
                       (deboarding_required = 1 AND deboarding_done_utc IS NULL)
                       OR (
                         actual_in_utc IS NULL
                         AND (actual_on_utc IS NOT NULL OR LOWER(COALESCE(track_status, '')) = 'landed')
                       )
                       OR (
                         actual_in_utc IS NOT NULL AND actual_in_utc >= ?
                         AND deboarding_done_utc IS NULL AND deboarding_required = 0
                       )
                     )""",
                (recent_gsx_in,),
            )
            if pending_in_block:
                try:
                    gsx_live = await gsx_service.get_gsx_status(clock)
                except Exception:  # noqa: BLE001 - GSX is best-effort
                    gsx_live = None
                if gsx_live and gsx_live.get("available"):
                    for ac_id in {r["aircraft_id"] for r in pending_in_block}:
                        aircraft = row(conn, "SELECT * FROM aircraft WHERE id = ?", (ac_id,))
                        if not aircraft:
                            continue
                        try:
                            gsx_event = apply_gsx_in_block(conn, aircraft, gsx_live, clock)
                        except Exception:  # noqa: BLE001
                            gsx_event = None
                        if gsx_event:
                            tracker_events.append(gsx_event)

        if cloud_active and not cloud_error and tracker_events:
            try:
                def _push_cloud() -> None:
                    with session() as cloud_conn:
                        cloud_service.push_flights(cloud_conn)

                await asyncio.to_thread(_push_cloud)
            except cloud_service.CloudError as exc:
                cloud_error = str(exc)
        items = flights_service.list_flights(conn, clock, reg)
        suppressed_user_error = False

        # Only surface a wrong-ID warning while a flight is actually still flying; an
        # idle pilot or an arrived flight (landed / awaiting deboarding / completed)
        # is no longer in ElevateX/Volanta's active feed.
        def _still_flying(item):
            if str(item.get("status") or "") != "live":
                return False
            tr = item.get("track") or {}
            if tr.get("on_utc") or tr.get("in_utc"):
                return False
            if str(tr.get("status") or "").lower() in ("landed", "in_block", "cancelled", "diverted"):
                return False
            return True

        _no_flying = not any(_still_flying(f) for f in items)
        if tracker_error and "not found" in tracker_error.lower() and ("user" in tracker_error.lower() or "username" in tracker_error.lower()):
            if _no_flying:
                tracker_error = None
                suppressed_user_error = True
        floors = flights_service.live_floors(conn, clock)
        if reg:
            wanted_reg = str(reg).strip().upper()
            floor = next((f for f in floors if str(f.get("registration") or "").upper() == wanted_reg), None)
        else:
            floor = floors[-1] if floors else None
        tracker_name = runtime_settings.tracker_name(conn)
        auth_state = cloud_service.status(conn)
        followed_id = mobile_service.followed_flight_id(conn)
        sim_detected_state = bool(simpause_service.connected())
        sim_paused_state = bool(
            (row(conn, "SELECT value FROM settings WHERE key = 'sim_paused'") or {}).get("value") == "1"
        ) and sim_detected_state
    health = tracker_health()
    health["name"] = tracker_name
    _health_err_l = str(health.get("error") or "").lower()
    if "not found" in _health_err_l and ("user" in _health_err_l or "username" in _health_err_l):
        if suppressed_user_error or _no_flying:
            health["error"] = None
    if tracker_error:
        health["error"] = tracker_error
        health["detected"] = False
    # Fresh tracker/cloud state may have just made an own flight LIVE (or landed it).
    discord_rpc_service.notify()
    return {
        "now_utc": iso(clock),
        "flights": items,
        "filing_floor": floor,
        "filing_floors": floors,
        "tracker": {
            **health,
            "events": tracker_events,
            "error": health.get("error") or tracker_error,
        },
        "cloud": {"configured": auth_state["configured"], "error": cloud_error},
        "follow_flight_id": followed_id,
        "sim_paused": sim_paused_state,
        "sim_detected": sim_detected_state,
        "fleet_changed": fleet_changed,
    }


@app.post("/api/window-state")
def window_state(payload: WindowStateIn) -> dict:
    """Desktop window minimised/hidden -> reduced mode for the background worker."""
    with session() as conn:
        set_setting(conn, "window_minimized", "1" if payload.minimized else "0")
        conn.commit()
    discord_rpc_service.notify()
    return {"ok": True, "minimized": bool(payload.minimized)}


@app.get("/api/metar")
async def get_metar(station: str | None = None, force: bool = False) -> dict:
    with session() as conn:
        home = row(conn, "SELECT icao FROM airport WHERE icao = ?", (config.HOME_AIRPORT,)) or {}
    return await metar_service.fetch_metar(station or home.get("icao") or config.HOME_AIRPORT, force)


@app.get("/api/simbrief/latest")
async def get_simbrief_latest(
    userid: str | None = None, username: str | None = None
) -> dict:
    """Fetch the latest SimBrief OFP and map it onto Dispatch filing fields."""
    with session() as conn:
        pilot = (userid or username or runtime_settings.simbrief_user(conn) or "").strip()
        if not pilot:
            raise HTTPException(
                status_code=400,
                detail=(
                    "SimBrief Pilot ID is not set. Enter your Pilot ID on the Flight "
                    "Plan tab or in Settings."
                ),
            )
        try:
            return await simbrief_service.latest_preview(conn, pilot)
        except simbrief_service.SimBriefError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@app.post("/api/flights")
def create_flight(payload: FlightIn, at: str | None = None) -> dict:
    clock = _clock(at)
    try:
        with session() as conn:
            _cloud_pre(conn)
            # --- Maintenance pre-check: block if a check would expire before landing ---
            # Resolve the filing first so the check uses the real aircraft row and the
            # block time (including the auto-estimated block when none was supplied).
            data = payload.model_dump()
            fields = flights_service._resolve_filing(conn, data)
            ac_id = (fields.get("aircraft") or {}).get("id")
            block_min = int(fields.get("block_min") or 0)
            if ac_id and block_min > 0:
                if not maintenance_service.aircraft_is_active(conn, ac_id, clock):
                    # Previously idle airframe: its maintenance schedule starts now.
                    maintenance_service.activate_schedule(conn, ac_id, clock)
                mcheck = maintenance_service.flight_would_expire_check(
                    conn, ac_id, block_min, now=clock)
                if mcheck["blocked"]:
                    raise ValueError(
                        "Filing blocked: a maintenance check would expire "
                        "before landing. Service the aircraft first.")
                if mcheck["warning"]:
                    data["notes"] = (data.get("notes") or "") + (
                        ("; " if data.get("notes") else "") +
                        "MAINTENANCE WARNING: a check is due soon — "
                        "plan a base visit after this flight.")
            result = flights_service.create_flight(conn, data, clock)
            result["cloud_error"] = _cloud_post(conn)
            return result
    except (LookupError, ValueError) as exc:
        raise _http(exc) from exc


@app.get("/api/flights/{flight_id}")
def get_one_flight(flight_id: int, at: str | None = None) -> dict:
    clock = _clock(at)
    try:
        with session() as conn:
            return flights_service.flight_payload(conn, flight_id, clock)
    except LookupError as exc:
        raise _http(exc) from exc


@app.get("/api/flights/{flight_id}/track")
def get_flight_track(flight_id: int, limit: int = 5000) -> dict:
    """Chronological tracker snapshots for one flight (map trail + recap chart)."""
    with session() as conn:
        if not row(conn, "SELECT id FROM flight WHERE id = ?", (flight_id,)):
            raise HTTPException(status_code=404, detail="Flight not found")
        points = [
            point for point in recap_service.track_points(conn, flight_id, limit)
            if point.get("lat") is not None and point.get("lon") is not None
        ]
    return {"flight_id": flight_id, "count": len(points), "points": points}


@app.get("/api/flights/{flight_id}/recap")
def get_flight_recap(flight_id: int, at: str | None = None) -> dict:
    """Completed-flight recap payload: flight details, track samples and landing stats."""
    clock = _clock(at)
    try:
        with session() as conn:
            return recap_service.recap_payload(conn, flight_id, clock)
    except LookupError as exc:
        raise _http(exc) from exc


@app.post("/api/flights/{flight_id}/complete")
def complete_flight(flight_id: int, at: str | None = None) -> dict:
    """Complete a landed flight now instead of waiting for GSX deboarding."""
    clock = _clock(at)
    try:
        with session() as conn:
            _cloud_pre(conn)
            _assert_flight_owner(conn, flight_id)
            result = recap_service.complete_flight(conn, flight_id, clock)
            result["cloud_error"] = _cloud_post(conn)
            return result
    except (LookupError, ValueError) as exc:
        raise _http(exc) from exc


@app.patch("/api/flights/{flight_id}")
def patch_flight(flight_id: int, payload: FlightPatch, at: str | None = None) -> dict:
    clock = _clock(at)
    try:
        with session() as conn:
            _cloud_pre(conn)
            _assert_flight_owner(conn, flight_id)
            result = flights_service.update_flight(
                conn, flight_id, payload.model_dump(exclude_unset=True), clock
            )
            result["cloud_error"] = _cloud_post(conn)
            return result
    except (LookupError, ValueError) as exc:
        raise _http(exc) from exc


@app.post("/api/flights/{flight_id}/import-simbrief")
async def import_flight_simbrief(flight_id: int, at: str | None = None, static_only: bool = False) -> dict:
    """Import the latest SimBrief OFP route into an already scheduled flight.

    ``static_only=true`` waits for the OFP generated for this flight's own
    DISPATCH_<id> request (used by the in-app generate & auto-import flow).
    """
    clock = _clock(at)
    try:
        with session() as conn:
            _cloud_pre(conn)
            _assert_flight_owner(conn, flight_id)
            result = await flights_service.import_simbrief(conn, flight_id, clock, static_only=static_only)
            result["cloud_error"] = _cloud_post(conn)
            return result
    except (LookupError, ValueError) as exc:
        raise _http(exc) from exc


@app.post("/api/flights/{flight_id}/ofp-plan")
async def refresh_flight_ofp_plan(flight_id: int, at: str | None = None) -> dict:
    """Fetch the SimBrief OFP navlog for this flight (wind/TOD/ETA forecast)."""
    clock = _clock(at)
    try:
        with session() as conn:
            _cloud_pre(conn)
            _assert_flight_owner(conn, flight_id)
            result = await flights_service.refresh_ofp_plan(conn, flight_id, clock)
            result["cloud_error"] = _cloud_post(conn)
            return result
    except (LookupError, ValueError) as exc:
        raise _http(exc) from exc
    except simbrief_service.SimBriefError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@app.delete("/api/flights/{flight_id}")
def remove_flight(flight_id: int, at: str | None = None) -> dict:
    clock = _clock(at)
    try:
        with session() as conn:
            _cloud_pre(conn)
            _assert_flight_owner(conn, flight_id)
            existing = row(conn, "SELECT cloud_id FROM flight WHERE id = ?", (flight_id,))
            cloud_id = (existing or {}).get("cloud_id")
            result = flights_service.delete_flight(conn, flight_id, clock)
            result["cloud_error"] = _cloud_post(
                conn, deleted_flight_ids=[cloud_id] if cloud_id else None
            )
            return result
    except LookupError as exc:
        raise _http(exc) from exc


def _release_pic_name(conn) -> str:
    """Name the PIC must type to sign: the signed-in profile name, else the configured pilot name."""
    user = cloud_service.current_user(conn) or {}
    name = " ".join(str(user.get("display_name") or "").split())
    if name:
        return name
    try:
        return " ".join(str(runtime_settings.pilot_name(conn) or "").split())
    except Exception:  # noqa: BLE001 - fall back to basic validation only
        return ""


@app.post("/api/flights/{flight_id}/release")
async def release_flight(flight_id: int, payload: ReleaseIn, at: str | None = None) -> dict:
    """Sign the flight release / OFP as Pilot-in-Command."""
    clock = _clock(at)
    try:
        with session() as conn:
            _cloud_pre(conn)
            _assert_flight_owner(conn, flight_id)
            base = flights_service._base_flight(conn, flight_id)
            flights_service.validate_release_request(
                base, payload.signature, _release_pic_name(conn), payload.signature_image
            )
            conn.commit()  # release any SQLite lock before the SimBrief briefing check
            await flights_service.ensure_release_briefing_matches(conn, base)
            result = flights_service.sign_release(
                conn, flight_id, payload.signature, clock,
                expected_pilot=_release_pic_name(conn),
                signature_image=payload.signature_image,
            )
            result["cloud_error"] = _cloud_post(conn)
            return result
    except (LookupError, ValueError) as exc:
        raise _http(exc) from exc


@app.delete("/api/flights/{flight_id}/release")
def void_flight_release(flight_id: int, at: str | None = None) -> dict:
    """Void a signed flight release so it can be reviewed and signed again."""
    clock = _clock(at)
    try:
        with session() as conn:
            _cloud_pre(conn)
            _assert_flight_owner(conn, flight_id)
            result = flights_service.void_release(conn, flight_id, clock)
            result["cloud_error"] = _cloud_post(conn)
            return result
    except LookupError as exc:
        raise _http(exc) from exc


@app.get("/api/flights/{flight_id}/countdown")
def get_countdown(flight_id: int, at: str | None = None) -> dict:
    clock = _clock(at)
    try:
        with session() as conn:
            return flights_service.flight_payload(conn, flight_id, clock)["countdown"]
    except LookupError as exc:
        raise _http(exc) from exc


@app.get("/api/flights/{flight_id}/simbrief")
def get_simbrief(flight_id: int) -> dict:
    try:
        with session() as conn:
            payload = flights_service.flight_payload(conn, flight_id)
            return {
                "url": payload["simbrief_url"],
                "ofp_url": payload["ofp_url"],
                "static_id": payload["static_id"],
            }
    except LookupError as exc:
        raise _http(exc) from exc


@app.get("/api/flights/{flight_id}/briefing")
async def get_briefing_info(flight_id: int) -> dict:
    """Locate the SimBrief briefing PDF for this flight (static_id, else latest OFP)."""
    try:
        with session() as conn:
            flight = flights_service._base_flight(conn, flight_id)
            info = await simbrief_service.fetch_briefing(conn, flight)
    except LookupError as exc:
        raise _http(exc) from exc
    except simbrief_service.SimBriefError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {**info, "pdf_url": f"/api/flights/{flight_id}/briefing.pdf"}


@app.get("/api/flights/{flight_id}/briefing.pdf")
async def get_briefing_pdf(flight_id: int) -> Response:
    """Proxy SimBrief's full OFP briefing PDF for the in-app review / annotation view."""
    try:
        with session() as conn:
            flight = flights_service._base_flight(conn, flight_id)
            info = await simbrief_service.fetch_briefing(conn, flight)
        pdf_bytes = await simbrief_service.download_briefing_pdf(info["url"])
    except LookupError as exc:
        raise _http(exc) from exc
    except simbrief_service.SimBriefError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="briefing-{flight_id}.pdf"',
            "Cache-Control": "no-store",
            "X-Briefing-Source": str(info.get("source") or ""),
            "X-Briefing-Matches": "1" if info.get("matches") else "0",
        },
    )


class FollowIn(BaseModel):
    flight_id: int | None = None


@app.get("/api/follow")
def get_follow() -> dict:
    with session() as conn:
        return {"flight_id": mobile_service.followed_flight_id(conn)}


@app.post("/api/follow")
def set_follow(payload: FollowIn) -> dict:
    """Lock the computer map on a flight and turn on phone notifications for it."""
    with session() as conn:
        if payload.flight_id is None:
            conn.execute("DELETE FROM settings WHERE key = 'follow_flight_id'")
            conn.commit()
            return {"flight_id": None}
        found = row(conn, "SELECT id FROM flight WHERE id = ?", (payload.flight_id,))
        if not found:
            raise HTTPException(status_code=404, detail="Flight not found")
        set_setting(conn, "follow_flight_id", str(int(payload.flight_id)))
        conn.commit()
        return {"flight_id": int(payload.flight_id)}


@app.get("/api/settings")
def get_settings() -> dict:
    with session() as conn:
        return _settings_payload(conn)


@app.patch("/api/settings")
def patch_settings(payload: SettingsPatch) -> dict:
    updates = payload.model_dump(exclude_unset=True)
    with session() as conn:
        for key, value in updates.items():
            if value is None:
                continue
            if key == "tracker":
                if value not in TRACKER_NAMES:
                    raise HTTPException(status_code=400, detail=f"Unknown tracker: {value}")
                set_setting(conn, key, str(value))
                continue
            if key == "discord_rpc":
                set_setting(conn, key, "1" if value else "0")
                continue
            if key == "app_close_behavior":
                choice = "tray" if str(value).strip().lower() == "tray" else "exit"
                set_setting(conn, key, choice)
                continue
            if key == "window_mode":
                raw = str(value).strip().lower()
                choice = (
                    "windowed" if raw == "windowed"
                    else "fullscreen_nobar" if raw in ("fullscreen_nobar", "fullscreen-no-bar")
                    else "fullscreen"
                )
                set_setting(conn, key, choice)
                continue
            if key in MILESTONE_KEYS:
                number = int(value)
                if number < -480 or number > 120:
                    raise HTTPException(
                        status_code=400,
                        detail=f"{key} must be between -480 and 120 minutes",
                    )
                set_setting(conn, key, str(number))
                continue
            if key not in TEXT_SETTING_KEYS:
                raise HTTPException(status_code=400, detail=f"Unknown setting: {key}")
            text = str(value).strip()
            if key == "simbrief_user" and text and not text.isdigit():
                raise HTTPException(
                    status_code=400,
                    detail="SimBrief user ID must be numeric (your SimBrief Pilot ID).",
                )
            if key == "elevatex_url" and text and not text.startswith(("http://", "https://")):
                raise HTTPException(
                    status_code=400,
                    detail="ElevateX feed URL must start with http:// or https://",
                )
            if key == "welcome_background":
                choice = str(value or "").strip().lower()
                if choice not in ("video", "photo", "custom"):
                    choice = "video"
                if choice == "custom":
                    stored_bg = row(conn, "SELECT value FROM settings WHERE key = 'welcome_bg'")
                    if not stored_bg or not str(stored_bg["value"] or "").strip():
                        raise HTTPException(
                            status_code=400,
                            detail="Choose a custom background image before selecting the custom background.",
                        )
                set_setting(conn, key, choice)
                continue
            if key == "welcome_bg":
                if text and not (
                    text.startswith("data:image/png;base64,")
                    or text.startswith("data:image/jpeg;base64,")
                    or text.startswith("data:image/webp;base64,")
                ):
                    raise HTTPException(status_code=400, detail="Welcome background must be a PNG, JPEG or WebP image.")
                if len(text) > 4_500_000:
                    raise HTTPException(status_code=400, detail="Welcome background image is too large (max ~3 MB).")
                if not text:
                    conn.execute("DELETE FROM settings WHERE key = ?", (key,))
                else:
                    set_setting(conn, key, text)
                continue
            if key == "volanta_username":
                text = text.lstrip("@").strip()
                if text and not VOLANTA_USERNAME_RE.fullmatch(text):
                    raise HTTPException(
                        status_code=400,
                        detail="Volanta username may only contain letters, numbers, dots, underscores and hyphens.",
                    )
            if text == "":
                # Empty means "clear the override and fall back to .env / default".
                conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            else:
                set_setting(conn, key, text)
        _last_track.clear()  # a new tracker selection should apply immediately
        reset_trackers()
        reset_tracker_health()
        if (
            updates.get("pilot_name")
            and cloud_service.configured()
            and cloud_service.authenticated(conn)
        ):
            try:
                cloud_service.update_profile(conn, str(updates["pilot_name"]).strip())
            except cloud_service.CloudError:
                pass
        # Discord on/off, tracker choice and followed flight all affect presence.
        discord_rpc_service.notify()
        return _settings_payload(conn)

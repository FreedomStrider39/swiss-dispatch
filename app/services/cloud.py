"""Supabase pilot accounts + shared SWISS / Edelweiss / Helvetic fleet sync.

The local FastAPI backend talks to Supabase over HTTPS:
  * Auth: email + password accounts via Supabase Auth (GoTrue).
  * Shared data: aircraft + flights tables via PostgREST using the signed-in
    pilot's access token (Row Level Security: authenticated pilots only).
  * Local SQLite stays the working cache/engine (airports, airframe reference,
    turnaround chain); ``pull`` copies shared state down and ``push`` writes
    local changes back up.
"""
from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import threading
import uuid
from datetime import date, timedelta
from typing import Any

import httpx

from .. import config
from ..db import row, rows, set_setting
from . import opsmeta
from .times import iso, now_utc, parse_iso

SESSION_KEYS = (
    "cloud_access_token",
    "cloud_refresh_token",
    "cloud_user_id",
    "cloud_email",
    "cloud_display_name",
    "cloud_token_expires_at",
)
HTTP_TIMEOUT = 20.0
PAGE_SIZE = 1000
# Faster cloud pull only while a shared/live friend flight exists; idle stays slow.
LIVE_FRIEND_PULL_INTERVAL_SEC = 10.0

# Reuse one keep-alive HTTP client for all Supabase / Worker calls. Building a fresh
# httpx.Client (and its SSL context + TCP/TLS handshake) for every background pull was a
# steady CPU cost on idle desktops; httpx clients are safe to share across threads.
_HTTP_CLIENT: httpx.Client | None = None
_HTTP_CLIENT_LOCK = threading.Lock()

_FLIGHT_CLOUD_COLUMNS = (
    "owner_id", "owner_name", "flight_number", "callsign", "block_min",
    "filed_etd_utc", "etd_utc", "eta_utc", "notes", "route", "alternate_icao",
    "flight_level", "cost_index", "pax", "simbrief_params_json", "recalc_note",
    "released_at_utc", "released_by",
    "dep_gate", "arr_gate", "gate_source", "gate_ref",
    "actual_out_utc", "actual_off_utc", "actual_on_utc", "actual_in_utc",
    "track_status", "track_source", "track_updated_at", "position_json",
    "created_at", "updated_at",
)
_GATE_COLUMNS = ("dep_gate", "arr_gate", "gate_source", "gate_ref")
# None = not probed yet, True = remote flights table has the gate columns, False = no.
_GATE_SYNC: dict[str, bool | None] = {"supported": None}


class CloudError(RuntimeError):
    """Supabase/cloud error; ``status_code`` maps to HTTP."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def _supabase_base() -> str:
    """Direct Supabase origin for cloud sync/auth (falls back to SUPABASE_URL in tests)."""
    return str(getattr(config, "SUPABASE_ORIGIN", "") or getattr(config, "SUPABASE_URL", "") or "").rstrip("/")


def configured() -> bool:
    val = os.getenv("DISPATCH_CLOUD_SYNC", "1").strip().lower()
    if val in ("0", "off", "false", "no", "disabled"):
        return False
    return bool(_supabase_base() and config.SUPABASE_ANON_KEY)


def _get(conn: sqlite3.Connection, key: str) -> str:
    found = row(conn, "SELECT value FROM settings WHERE key = ?", (key,))
    return str(found["value"]) if found and found.get("value") is not None else ""


def _del(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM settings WHERE key = ?", (key,))


def _norm_ts(value: Any) -> str | None:
    if value is None or value == "":
        return None
    try:
        return iso(parse_iso(value))
    except (TypeError, ValueError):
        return str(value)


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _display_from_user(user: dict, hint: str | None = None) -> str:
    meta = user.get("user_metadata") if isinstance(user.get("user_metadata"), dict) else {}
    name = (
        _clean(hint)
        or _clean(meta.get("full_name"))
        or _clean(meta.get("display_name"))
        or _clean(user.get("email")).split("@")[0]
    )
    return (name or "Pilot")[:80]


# ---------------------------------------------------------------------------
# Pilot profile: full name, date of birth, SimBrief Pilot ID, photo
# ---------------------------------------------------------------------------

PROFILE_FULL_NAME_KEY = "profile_full_name"
PROFILE_DOB_KEY = "profile_dob"
PROFILE_PHOTO_KEY = "profile_photo"
PROFILE_SIGNATURE_KEY = "profile_signature"
MAX_PHOTO_CHARS = 450_000
MAX_SIGNATURE_CHARS = 200_000
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PHOTO_RE = re.compile(r"^data:image/(?:png|jpeg|jpg|webp);base64,[A-Za-z0-9+/=\s]+$")


def clean_full_name(value: Any, *, required: bool = True) -> str:
    name = " ".join(str(value or "").split())
    if not name:
        if required:
            raise CloudError("Please enter your full name.", 400)
        return ""
    if len(name) < 2:
        raise CloudError("Your full name must be at least 2 characters.", 400)
    if len(name) > 80:
        raise CloudError("Your full name must be at most 80 characters.", 400)
    return name


def clean_date_of_birth(value: Any, *, today: date | None = None) -> str:
    text = _clean(value)
    if not text:
        raise CloudError("Please enter your date of birth.", 400)
    if not _DATE_RE.fullmatch(text):
        raise CloudError("Enter your date of birth as YYYY-MM-DD.", 400)
    try:
        dob = date.fromisoformat(text)
    except ValueError as exc:
        raise CloudError("Enter a valid date of birth.", 400) from exc
    today = today or now_utc().date()
    if dob > today:
        raise CloudError("Date of birth cannot be in the future.", 400)
    age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
    if dob.year < 1900 or age > 120:
        raise CloudError("Enter a valid date of birth.", 400)
    return dob.isoformat()


def clean_simbrief_user(value: Any) -> str:
    text = _clean(value)
    if not text:
        return ""
    if not text.isdigit() or len(text) > 15:
        raise CloudError("SimBrief Pilot ID must be numeric (e.g. 123456).", 400)
    return text


def clean_profile_photo(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) > MAX_PHOTO_CHARS:
        raise CloudError("That photo is too large. Please choose a smaller image.", 400)
    if not _PHOTO_RE.match(text):
        raise CloudError("Photo must be a JPG, PNG or WebP image.", 400)
    return text


def clean_profile_signature(value: Any) -> str:
    """ID-card signature: empty clears it, otherwise a small image data URL."""
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) > MAX_SIGNATURE_CHARS:
        raise CloudError("That signature image is too large. Please sign again.", 400)
    if not _PHOTO_RE.match(text):
        raise CloudError("Signature must be a PNG, JPG or WebP image.", 400)
    return text


def _safe_meta_photo(value: Any) -> str:
    """Profile photo data URL from account metadata (never raises on bad/size values)."""
    text = str(value or "").strip()
    if not text or len(text) > MAX_PHOTO_CHARS or not _PHOTO_RE.match(text):
        return ""
    return text


def _metadata_from_user(user: dict) -> dict:
    meta = user.get("user_metadata") if isinstance(user.get("user_metadata"), dict) else {}
    return {
        "display_name": _clean(meta.get("display_name")),
        "full_name": " ".join(str(meta.get("full_name") or "").split())[:80],
        "date_of_birth": _clean(meta.get("date_of_birth"))[:10],
        "simbrief_user": _clean(meta.get("simbrief_user"))[:20],
        "photo": _safe_meta_photo(meta.get("photo")),
    }


def _push_user_metadata(conn: sqlite3.Connection, uid: str, meta: dict) -> None:
    """Write the profile fields to Supabase account metadata (no schema change needed)."""
    body = {
        "display_name": meta.get("display_name") or "Pilot",
        "full_name": meta.get("full_name") or meta.get("display_name") or "Pilot",
        "date_of_birth": meta.get("date_of_birth") or "",
        "simbrief_user": meta.get("simbrief_user") or "",
        # Profile picture (resized JPEG data URL) rides in account metadata so it follows
        # the account across devices (the shared profiles table has no photo column).
        "photo": _safe_meta_photo(meta.get("photo")),
    }
    if config.SUPABASE_SERVICE_ROLE_KEY:
        response = _request(
            "PUT", _auth_url(f"admin/users/{uid}"),
            headers=_anon_headers(service=True),
            json={"user_metadata": body},
        )
    else:
        response = _request(
            "PUT", _auth_url("user"),
            headers=_anon_headers(_get(conn, "cloud_access_token")),
            json={"data": body},
        )
    if response.status_code >= 400:
        raise CloudError(f"Supabase profile update failed: {_error_detail(response)}", 400)


def _edge_base() -> str:
    """Cloudflare Worker relay base URL when the app is routed through the edge."""
    base = str(getattr(config, "SUPABASE_URL", "") or "").rstrip("/")
    return base if "workers.dev" in base else ""


def _edge_avatar_get(conn: sqlite3.Connection, uid: str) -> str:
    """Fetch a pilot's profile photo from the D1 edge store ('' when none)."""
    base = _edge_base()
    if not base or not uid:
        return ""
    token = _ensure_token(conn)
    response = _request("GET", f"{base}/avatars/{uid}", headers=_anon_headers(token))
    if response.status_code == 404:
        return ""
    if response.status_code >= 400:
        raise CloudError(f"Avatar fetch failed: {_error_detail(response)}", 502)
    try:
        data = response.json()
    except ValueError:
        return ""
    return _safe_meta_photo(data.get("photo") if isinstance(data, dict) else "")


def _edge_avatar_put(conn: sqlite3.Connection, photo: str) -> bool:
    base = _edge_base()
    if not base:
        return False
    token = _ensure_token(conn)
    response = _request(
        "PUT", f"{base}/avatars/me", headers=_anon_headers(token), json={"photo": photo or ""}
    )
    if response.status_code >= 400:
        raise CloudError(f"Avatar upload failed: {_error_detail(response)}", 502)
    return True


def _edge_avatar_delete(conn: sqlite3.Connection) -> bool:
    base = _edge_base()
    if not base:
        return False
    token = _ensure_token(conn)
    response = _request("DELETE", f"{base}/avatars/me", headers=_anon_headers(token))
    if response.status_code >= 400:
        raise CloudError(f"Avatar removal failed: {_error_detail(response)}", 502)
    return True


def _error_detail(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text[:240] or f"HTTP {response.status_code}"
    if isinstance(data, dict):
        for key in ("error_description", "msg", "message", "error", "detail", "hint"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, dict):
                nested = value.get("message") or value.get("detail")
                if nested:
                    return str(nested)
        if data.get("error_code"):
            return str(data["error_code"])
    return f"HTTP {response.status_code}"


def _http_client() -> httpx.Client:
    global _HTTP_CLIENT
    client = _HTTP_CLIENT
    if client is not None and not client.is_closed:
        return client
    with _HTTP_CLIENT_LOCK:
        if _HTTP_CLIENT is None or _HTTP_CLIENT.is_closed:
            _HTTP_CLIENT = httpx.Client(
                timeout=HTTP_TIMEOUT,
                follow_redirects=True,
                limits=httpx.Limits(max_connections=10, max_keepalive_connections=6, keepalive_expiry=30.0),
            )
        return _HTTP_CLIENT


def _request(method: str, url: str, *, headers: dict, json: Any = None,
             params: dict | None = None) -> httpx.Response:
    try:
        return _http_client().request(method, url, headers=headers, json=json, params=params)
    except httpx.HTTPError as exc:
        raise CloudError(f"Could not reach Supabase: {exc.__class__.__name__}", 502) from exc


def _anon_headers(token: str | None = None, service: bool = False) -> dict:
    if service and config.SUPABASE_SERVICE_ROLE_KEY:
        key = config.SUPABASE_SERVICE_ROLE_KEY
    else:
        key = config.SUPABASE_ANON_KEY
    headers = {
        "apikey": key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if token or service:
        headers["Authorization"] = f"Bearer {token or key}"
    return headers


def _auth_url(path: str) -> str:
    return f"{_supabase_base()}/auth/v1/{path.lstrip('/')}"


# ---------------------------------------------------------------------------
# Auth session
# ---------------------------------------------------------------------------


def current_user(conn: sqlite3.Connection) -> dict | None:
    if not configured():
        return None
    user_id = _get(conn, "cloud_user_id")
    email = _get(conn, "cloud_email")
    if not user_id or not _get(conn, "cloud_access_token"):
        return None
    display = _get(conn, "cloud_display_name") or email.split("@")[0] or "Pilot"
    return {
        "id": user_id,
        "email": email,
        "display_name": display,
        "full_name": _get(conn, PROFILE_FULL_NAME_KEY) or display,
        "date_of_birth": _get(conn, PROFILE_DOB_KEY),
        "simbrief_user": _get(conn, "simbrief_user"),
        "photo": _get(conn, PROFILE_PHOTO_KEY),
    }


def authenticated(conn: sqlite3.Connection) -> bool:
    return current_user(conn) is not None


def status(conn: sqlite3.Connection) -> dict:
    return {
        "configured": configured(),
        "authenticated": authenticated(conn),
        "user": current_user(conn),
        "auto_confirm": bool(config.SUPABASE_SERVICE_ROLE_KEY),
    }


def _clear_session(conn: sqlite3.Connection) -> None:
    for key in SESSION_KEYS:
        _del(conn, key)


def _save_session(conn: sqlite3.Connection, data: dict, display_name_hint: str | None = None) -> dict:
    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    access = _clean(data.get("access_token"))
    if not access or not user.get("id"):
        raise CloudError("Supabase did not return a login session.", 502)
    expires_in = int(data.get("expires_in") or 3600)
    name = _display_from_user(user, display_name_hint)
    prev_uid = _get(conn, "cloud_user_id")
    switching = bool(prev_uid and prev_uid != _clean(user.get("id")))
    meta = _metadata_from_user(user)
    set_setting(conn, "cloud_access_token", access)
    set_setting(conn, "cloud_refresh_token", _clean(data.get("refresh_token")))
    set_setting(conn, "cloud_user_id", _clean(user.get("id")))
    set_setting(conn, "cloud_email", _clean(user.get("email")))
    set_setting(conn, "cloud_display_name", name)
    set_setting(conn, "cloud_token_expires_at", iso(now_utc() + timedelta(seconds=max(30, expires_in - 60))))
    set_setting(conn, "pilot_name", name)
    # Hydrate the pilot's profile fields from Supabase account metadata.
    if switching or meta["full_name"]:
        set_setting(conn, PROFILE_FULL_NAME_KEY, meta["full_name"] or name[:80])
    if switching or meta["date_of_birth"]:
        set_setting(conn, PROFILE_DOB_KEY, meta["date_of_birth"])
    if meta["simbrief_user"]:
        set_setting(conn, "simbrief_user", meta["simbrief_user"])
    elif switching:
        set_setting(conn, "simbrief_user", "")
    # Profile photo syncs through account metadata: signing in on another device (or a
    # token refresh) restores it; a photo removed elsewhere clears it locally.
    raw_meta = user.get("user_metadata") if isinstance(user.get("user_metadata"), dict) else {}
    local_photo = _get(conn, PROFILE_PHOTO_KEY)
    uid = _clean(user.get("id"))
    edge_photo = ""
    if _edge_base() and uid:
        try:
            edge_photo = _edge_avatar_get(conn, uid)
        except CloudError:
            edge_photo = ""
    if edge_photo:
        # Profile photos live in the Cloudflare D1 edge store (zero Supabase bytes).
        set_setting(conn, PROFILE_PHOTO_KEY, edge_photo)
        if meta["photo"]:
            # Legacy photo still in Supabase metadata: remove it now that the edge copy
            # is authoritative.
            try:
                _push_user_metadata(conn, uid, {**meta, "photo": ""})
            except CloudError:
                pass
    elif meta["photo"]:
        # Legacy photo only in Supabase account metadata: move it to the edge store once.
        moved = False
        if _edge_base() and uid:
            try:
                moved = _edge_avatar_put(conn, meta["photo"])
            except CloudError:
                moved = False
        set_setting(conn, PROFILE_PHOTO_KEY, meta["photo"])
        if moved:
            try:
                _push_user_metadata(conn, uid, {**meta, "photo": ""})
            except CloudError:
                pass
    elif switching or "photo" in raw_meta:
        set_setting(conn, PROFILE_PHOTO_KEY, "")
    elif local_photo and (meta.get("display_name") or meta.get("full_name")):
        # Photo already on this device from before sync existed: upload it once to the
        # edge store (fallback: account metadata when no edge relay is configured).
        uploaded = False
        if _edge_base():
            try:
                uploaded = _edge_avatar_put(conn, local_photo)
            except CloudError:
                uploaded = False
        if not uploaded:
            try:
                _push_user_metadata(conn, uid, {**meta, "photo": local_photo})
            except CloudError:
                pass
    return user


def _ensure_token(conn: sqlite3.Connection, force: bool = False) -> str:
    if not configured():
        raise CloudError("Supabase is not configured.", 503)
    token = _get(conn, "cloud_access_token")
    expires_at = _get(conn, "cloud_token_expires_at")
    stale = force or not token
    if not stale and expires_at:
        try:
            stale = parse_iso(expires_at) <= now_utc()
        except (TypeError, ValueError):
            stale = True
    if not stale:
        return token
    refresh_token = _get(conn, "cloud_refresh_token")
    if not refresh_token:
        _clear_session(conn)
        raise CloudError("Session expired. Please sign in again.", 401)
    response = _request(
        "POST",
        _auth_url("token?grant_type=refresh_token"),
        headers=_anon_headers(),
        json={"refresh_token": refresh_token},
    )
    if response.status_code >= 400:
        _clear_session(conn)
        raise CloudError("Session expired. Please sign in again.", 401)
    try:
        data = response.json()
    except ValueError as exc:
        raise CloudError("Supabase returned an invalid token response.", 502) from exc
    _save_session(conn, data)
    return _get(conn, "cloud_access_token")


def _finish_login(conn: sqlite3.Connection, data: dict, display_name: str | None = None) -> dict:
    user = _save_session(conn, data, display_name)
    _upsert_profile(conn, user, display_name)
    bootstrap(conn)
    return current_user(conn) or {}


def _upsert_profile(conn: sqlite3.Connection, user: dict, display_name: str | None = None) -> None:
    current = current_user(conn) or {}
    uid = _clean(user.get("id")) or current.get("id")
    if not uid:
        return
    existing_name = ""
    try:
        existing = rest(
            conn, "GET", "profiles",
            params={"select": "display_name", "id": f"eq.{uid}", "limit": 1},
        ).json()
        if isinstance(existing, list) and existing:
            existing_name = _clean(existing[0].get("display_name"))
    except (CloudError, ValueError):
        existing_name = ""
    name = existing_name or _display_from_user(user, display_name or current.get("display_name"))
    body = {
        "id": uid,
        "email": _clean(user.get("email")) or current.get("email"),
        "display_name": name,
        "updated_at": iso(now_utc()),
    }
    rest(
        conn, "POST", "profiles",
        params={"on_conflict": "id"}, json=body,
        prefer="resolution=merge-duplicates,return=minimal",
    )
    set_setting(conn, "cloud_display_name", name)
    set_setting(conn, "pilot_name", name)


def sign_up(
    conn: sqlite3.Connection,
    email: str,
    password: str,
    display_name: str | None = None,
    full_name: str | None = None,
    date_of_birth: str | None = None,
    simbrief_user: str | None = None,
) -> dict:
    if not configured():
        raise CloudError("Supabase is not configured.", 503)
    email = _clean(email).lower()
    password = str(password or "")
    if "@" not in email or "." not in email.split("@")[-1]:
        raise CloudError("Enter a valid email address.", 400)
    if len(password) < 6:
        raise CloudError("Password must be at least 6 characters.", 400)
    # Registration asks for the pilot's full name and date of birth so the
    # identity card data is accurate. (display_name is accepted as a fallback.)
    name = clean_full_name(full_name if full_name is not None else display_name)
    dob = clean_date_of_birth(date_of_birth)
    sim = clean_simbrief_user(simbrief_user) if simbrief_user else ""
    metadata = {
        "display_name": name,
        "full_name": name,
        "date_of_birth": dob,
    }
    if sim:
        metadata["simbrief_user"] = sim
    if config.SUPABASE_SERVICE_ROLE_KEY:
        # Auto-confirmed open registration (no email round-trip) when the
        # backend has the service role key configured.
        response = _request(
            "POST", _auth_url("admin/users"),
            headers=_anon_headers(service=True),
            json={
                "email": email, "password": password, "email_confirm": True,
                "user_metadata": metadata,
            },
        )
        if response.status_code >= 400:
            detail = _error_detail(response)
            if "already" in detail.lower() or "exists" in detail.lower() or response.status_code == 422:
                raise CloudError("An account with this email already exists. Try signing in.", 400)
            raise CloudError(detail, 400)
        return sign_in(conn, email, password)
    response = _request(
        "POST", _auth_url("signup"),
        headers=_anon_headers(),
        json={"email": email, "password": password, "data": metadata},
    )
    if response.status_code >= 400:
        detail = _error_detail(response)
        if "already" in detail.lower() or "registered" in detail.lower():
            raise CloudError("An account with this email already exists. Try signing in.", 400)
        raise CloudError(detail, 400)
    try:
        data = response.json()
    except ValueError as exc:
        raise CloudError("Supabase returned an invalid sign-up response.", 502) from exc
    if data.get("access_token") and data.get("user"):
        return {"user": _finish_login(conn, data, name), "needs_confirmation": False}
    return {
        "user": None,
        "needs_confirmation": True,
        "email": email,
        "message": "Account created. Check your email to confirm it, then sign in.",
    }


def sign_in(conn: sqlite3.Connection, email: str, password: str) -> dict:
    if not configured():
        raise CloudError("Supabase is not configured.", 503)
    email = _clean(email).lower()
    if not email or not password:
        raise CloudError("Email and password are required.", 400)
    response = _request(
        "POST", _auth_url("token?grant_type=password"),
        headers=_anon_headers(),
        json={"email": email, "password": password},
    )
    if response.status_code >= 400:
        detail = _error_detail(response)
        low = detail.lower()
        if "confirm" in low or "verif" in low:
            raise CloudError("Email not confirmed yet. Check your inbox for the LX Dispatch verification email, then sign in.", 400)
        if response.status_code in (400, 401):
            raise CloudError("Incorrect email or password.", 401)
        raise CloudError(detail, 400)
    try:
        data = response.json()
    except ValueError as exc:
        raise CloudError("Supabase returned an invalid login response.", 502) from exc
    return {"user": _finish_login(conn, data), "needs_confirmation": False}


def resend_confirmation(email: str) -> dict:
    """Resend the Supabase sign-up verification email for an unconfirmed account."""
    if not configured():
        raise CloudError("Supabase is not configured.", 503)
    email = _clean(email).lower()
    if "@" not in email or "." not in email.split("@")[-1]:
        raise CloudError("Enter a valid email address.", 400)
    response = _request(
        "POST", _auth_url("resend"),
        headers=_anon_headers(),
        json={"type": "signup", "email": email},
    )
    if response.status_code >= 400:
        detail = _error_detail(response)
        low = detail.lower()
        if "already" in low and "confirm" in low:
            raise CloudError("This email is already confirmed - try signing in.", 400)
        if "rate" in low or response.status_code == 429:
            raise CloudError("Please wait a minute before requesting another verification email.", 429)
        raise CloudError(detail, 400)
    return {"ok": True, "message": "LX Dispatch verification email sent. Check your inbox and spam folder."}


def update_profile(
    conn: sqlite3.Connection,
    display_name: str | None = None,
    *,
    full_name: str | None = None,
    date_of_birth: str | None = None,
    simbrief_user: str | None = None,
    photo: str | None = None,
    signature: str | None = None,
) -> dict:
    """Update the pilot's profile: local settings + Supabase account metadata.

    Works in cloud mode (signed-in pilot) and local mode (single-pilot app);
    only the fields passed in are changed. ``photo`` is a resized image data URL
    and stays on this device. ``signature`` is the drawn signature for the back
    of the crew ID card (kept locally and relayed to the phone profile row).
    """
    new_display = ""
    if display_name is not None:
        new_display = " ".join(str(display_name).split())[:80]
        if not new_display:
            raise CloudError("Display name is required.", 400)
    if full_name is not None:
        new_display = clean_full_name(full_name)
    dob = clean_date_of_birth(date_of_birth) if date_of_birth is not None else None
    sim = clean_simbrief_user(simbrief_user) if simbrief_user is not None else None
    photo_clean = clean_profile_photo(photo) if photo is not None else None
    signature_clean = clean_profile_signature(signature) if signature is not None else None

    user = current_user(conn)
    if user:
        meta = {
            "display_name": _clean(user.get("display_name")),
            "full_name": _clean(user.get("full_name")) or _clean(user.get("display_name")),
            "date_of_birth": _clean(user.get("date_of_birth")),
            "simbrief_user": _clean(user.get("simbrief_user")),
            "photo": _clean(user.get("photo")) or _get(conn, PROFILE_PHOTO_KEY),
        }
        if new_display:
            meta["display_name"] = new_display
            if full_name is not None or not meta["full_name"]:
                meta["full_name"] = new_display
        if dob is not None:
            meta["date_of_birth"] = dob
        if sim is not None:
            meta["simbrief_user"] = sim
        if photo is not None:
            # Store the photo in the Cloudflare D1 edge store (no photo bytes in Supabase
            # metadata); fall back to account metadata only when the edge is unavailable.
            edge_ok = False
            if _edge_base():
                try:
                    edge_ok = (
                        _edge_avatar_put(conn, photo_clean)
                        if photo_clean else _edge_avatar_delete(conn)
                    )
                except CloudError:
                    edge_ok = False
            meta["photo"] = "" if edge_ok else (photo_clean or "")
        if new_display or dob is not None or sim is not None or full_name is not None or photo is not None:
            _push_user_metadata(conn, user["id"], meta)
        if new_display:
            rest(
                conn, "PATCH", "profiles",
                params={"id": f"eq.{user['id']}"},
                json={"display_name": new_display, "updated_at": iso(now_utc())},
                prefer="return=minimal",
            )
            set_setting(conn, "cloud_display_name", new_display)
            set_setting(conn, "pilot_name", new_display)
    elif new_display:
        set_setting(conn, "pilot_name", new_display)

    if new_display and full_name is not None:
        set_setting(conn, PROFILE_FULL_NAME_KEY, new_display)
    if dob is not None:
        set_setting(conn, PROFILE_DOB_KEY, dob)
    if sim is not None:
        if sim:
            set_setting(conn, "simbrief_user", sim)
        else:
            _del(conn, "simbrief_user")
    if photo is not None:
        if photo_clean:
            set_setting(conn, PROFILE_PHOTO_KEY, photo_clean)
        else:
            _del(conn, PROFILE_PHOTO_KEY)
    if signature_clean is not None:
        if signature_clean:
            set_setting(conn, PROFILE_SIGNATURE_KEY, signature_clean)
        else:
            _del(conn, PROFILE_SIGNATURE_KEY)
    return current_user(conn) or {}


def logout(conn: sqlite3.Connection) -> None:
    if configured() and authenticated(conn):
        try:
            _request("POST", _auth_url("logout"), headers=_anon_headers(_get(conn, "cloud_access_token")))
        except CloudError:
            pass
    _clear_session(conn)


# ---------------------------------------------------------------------------
# REST helpers
# ---------------------------------------------------------------------------


def rest(conn: sqlite3.Connection, method: str, path: str, *, params: dict | None = None,
         json: Any = None, prefer: str | None = None, service: bool = False,
         retry_auth: bool = True) -> httpx.Response:
    if not configured():
        raise CloudError("Supabase is not configured.", 503)
    if service and config.SUPABASE_SERVICE_ROLE_KEY:
        headers = _anon_headers(service=True)
    else:
        token = _ensure_token(conn)
        headers = _anon_headers(token)
    if prefer:
        headers["Prefer"] = prefer
    url = f"{_supabase_base()}/rest/v1/{path.lstrip('/')}"
    response = _request(method, url, headers=headers, json=json, params=params)
    if response.status_code == 401 and retry_auth and not service:
        _ensure_token(conn, force=True)
        return rest(
            conn, method, path, params=params, json=json, prefer=prefer,
            service=service, retry_auth=False,
        )
    if response.status_code >= 400:
        detail = _error_detail(response)
        lowered = detail.lower()
        if response.status_code == 404 or "does not exist" in lowered or "schema cache" in lowered:
            raise CloudError(
                "Supabase shared tables are not set up yet. Run supabase/schema.sql "
                "in the Supabase SQL editor, then try again.",
                503,
            )
        raise CloudError(detail, 502 if response.status_code >= 500 else 400)
    return response


def has_live_friend_flight(conn: sqlite3.Connection) -> bool:
    """True when a shared flight belonging to another pilot is live/near-live locally."""
    try:
        own_uid = str((current_user(conn) or {}).get("id") or "")
        floor = iso(now_utc() - timedelta(hours=12))
        owner_clause = "owner_id != ? AND " if own_uid else ""
        params: tuple = (own_uid, floor) if own_uid else (floor,)
        found = row(
            conn,
            "SELECT 1 AS ok FROM flight "
            "WHERE COALESCE(owner_id, '') != '' "
            f"AND {owner_clause}"
            "actual_in_utc IS NULL "
            "AND (LOWER(COALESCE(track_status, '')) IN ('boarding', 'taxi', 'airborne', 'landed') "
            "     OR (actual_out_utc IS NOT NULL AND actual_in_utc IS NULL)) "
            "AND eta_utc >= ? LIMIT 1",
            params,
        )
        return bool(found)
    except Exception:  # noqa: BLE001
        return False


def _select_all(conn: sqlite3.Connection, table: str, order: str) -> list[dict]:
    items: list[dict] = []
    offset = 0
    while True:
        response = rest(
            conn, "GET", table,
            params={"select": "*", "order": order, "limit": PAGE_SIZE, "offset": offset},
        )
        try:
            chunk = response.json()
        except ValueError as exc:
            raise CloudError("Supabase returned invalid data.", 502) from exc
        if not isinstance(chunk, list):
            raise CloudError("Supabase returned unexpected data.", 502)
        items.extend(chunk)
        if len(chunk) < PAGE_SIZE:
            return items
        offset += PAGE_SIZE


def _select_ids(conn: sqlite3.Connection, table: str) -> list[str]:
    """Tiny id-only listing used to detect deletions without downloading row bodies."""
    items: list[str] = []
    offset = 0
    while True:
        response = rest(
            conn, "GET", table,
            params={"select": "id", "limit": PAGE_SIZE, "offset": offset},
        )
        try:
            chunk = response.json()
        except ValueError as exc:
            raise CloudError("Supabase returned invalid data.", 502) from exc
        if not isinstance(chunk, list):
            raise CloudError("Supabase returned unexpected data.", 502)
        items.extend(str(r.get("id")) for r in chunk if isinstance(r, dict) and r.get("id"))
        if len(chunk) < PAGE_SIZE:
            return items
        offset += PAGE_SIZE


def _select_changed(
    conn: sqlite3.Connection, table: str, order: str, since_iso: str | None
) -> list[dict]:
    """Incremental select: only rows changed since the previous successful pull."""
    if not since_iso:
        return _select_all(conn, table, order)
    try:
        since = parse_iso(since_iso) - timedelta(seconds=30)
    except Exception:  # noqa: BLE001
        return _select_all(conn, table, order)
    cutoff = iso(since)
    items: list[dict] = []
    offset = 0
    while True:
        params = {
            "select": "*",
            "order": order,
            "limit": PAGE_SIZE,
            "offset": offset,
        }
        if table == "flights":
            # Tracker updates don't bump updated_at, so check both timestamps.
            params["or"] = f"(updated_at.gt.{cutoff},track_updated_at.gt.{cutoff})"
        else:
            params["updated_at"] = f"gt.{cutoff}"
        response = rest(conn, "GET", table, params=params)
        try:
            chunk = response.json()
        except ValueError as exc:
            raise CloudError("Supabase returned invalid data.", 502) from exc
        if not isinstance(chunk, list):
            raise CloudError("Supabase returned unexpected data.", 502)
        items.extend(chunk)
        if len(chunk) < PAGE_SIZE:
            return items
        offset += PAGE_SIZE


# ---------------------------------------------------------------------------
# Shared fleet + flights sync
# ---------------------------------------------------------------------------


def _apply_remote_aircraft(
    conn: sqlite3.Connection, items: list[dict], prune: bool = True
) -> None:
    # Incremental pulls only contain changed aircraft: never treat an empty incremental
    # batch as "all remote aircraft were deleted" (that would cascade-delete every flight!).
    if not items and not prune:
        return
    airline_ids = {
        r["icao"]: r["id"] for r in rows(conn, "SELECT id, icao FROM airline")
    }
    remote_regs: list[str] = []
    for item in items:
        reg = _clean(item.get("reg")).upper()
        if not reg:
            continue
        remote_regs.append(reg)
        airline_icao = _clean(item.get("airline_icao")).upper()
        airline_id = airline_ids.get(airline_icao) or airline_ids.get("SWR")
        if airline_id is None:
            continue
        conn.execute(
            """INSERT INTO aircraft
               (airline_id, reg, icao24, type_icao, type_name, livery, min_turn,
                category, active, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(reg) DO UPDATE SET
                 airline_id = excluded.airline_id,
                 icao24 = excluded.icao24,
                 type_icao = excluded.type_icao,
                 type_name = excluded.type_name,
                 livery = excluded.livery,
                 min_turn = excluded.min_turn,
                 category = excluded.category,
                 active = excluded.active,
                 notes = excluded.notes""",
            (
                airline_id, reg, _clean(item.get("icao24")).lower() or None,
                _clean(item.get("type_icao")).upper() or "ZZZZ",
                _clean(item.get("type_name")) or None,
                _clean(item.get("livery")) or None,
                item.get("min_turn"),
                _clean(item.get("category")).lower() or "medium",
                1 if item.get("active", True) else 0,
                _clean(item.get("notes")) or None,
            ),
        )
    if prune:
        if remote_regs:
            marks = ",".join("?" for _ in remote_regs)
            conn.execute(f"DELETE FROM aircraft WHERE reg NOT IN ({marks})", remote_regs)
        else:
            conn.execute("DELETE FROM aircraft")


def _record_remote_trail(conn: sqlite3.Connection, local_id: int, aircraft_id: int, item: dict) -> None:
    """Accumulate a trail for another pilot's live flight from its cloud position updates."""
    raw = _clean(item.get("position_json"))
    if not raw or local_id is None or aircraft_id is None:
        return
    try:
        pos = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return
    if not isinstance(pos, dict):
        return
    try:
        lat, lon = float(pos.get("lat")), float(pos.get("lon"))
    except (TypeError, ValueError):
        return
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return
    observed = _norm_ts(item.get("track_updated_at")) or _norm_ts(item.get("updated_at")) or iso(now_utc())
    alt = pos.get("alt_ft")
    try:
        alt = int(round(float(alt))) if alt not in (None, "") else None
    except (TypeError, ValueError):
        alt = None
    last = row(
        conn,
        "SELECT observed_at, lat, lon, alt_ft FROM track_snapshot WHERE flight_id = ? ORDER BY id DESC LIMIT 1",
        (local_id,),
    )
    if last:
        try:
            same_pos = abs(float(last.get("lat") or 0) - lat) < 0.00002 and abs(float(last.get("lon") or 0) - lon) < 0.00002
        except (TypeError, ValueError):
            same_pos = False
        if same_pos and last.get("alt_ft") == alt:
            return
    def _num(key):
        val = pos.get(key)
        try:
            num = float(val)
            return num if math.isfinite(num) else None
        except (TypeError, ValueError):
            return None
    on_ground = pos.get("on_ground")
    if on_ground is not None:
        try:
            on_ground = int(bool(on_ground)) if isinstance(on_ground, bool) else int(on_ground)
        except (TypeError, ValueError):
            on_ground = None
    conn.execute(
        """INSERT INTO track_snapshot
           (aircraft_id, flight_id, source, observed_at, status, out_utc, off_utc, on_utc, in_utc,
            lat, lon, alt_ft, on_ground, delay_min, speed_kt, vs_fpm, heading_deg, wind_dir_deg,
            wind_speed_kt, oat_c, raw_json)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)""",
        (
            aircraft_id, local_id, _clean(item.get("track_source")) or "cloud", observed,
            _clean(item.get("track_status")) or None,
            _norm_ts(item.get("actual_out_utc")), _norm_ts(item.get("actual_off_utc")),
            _norm_ts(item.get("actual_on_utc")), _norm_ts(item.get("actual_in_utc")),
            lat, lon, alt, on_ground, None,
            _num("gs_kt"), _num("vs_fpm"), _num("hdg"), _num("wind_dir"), _num("wind_kt"), _num("oat_c"),
        ),
    )


_DEBOARDING_SYNC_KEYS = (opsmeta.DEBOARDING_REQ_KEY, opsmeta.DEBOARDING_DONE_KEY)


def _strip_deboarding_params(raw) -> tuple[Any, bool, int, str | None]:
    """Split the deboarding sync keys out of remote ``simbrief_params_json``.

    Returns ``(cleaned_params_json, has_sync_key, deboarding_required, deboarding_done_utc)``.
    The keys ride inside the synced params because the shared flights table has no
    deboarding columns; they are never kept in the local params copy.
    """
    if not raw:
        return raw, False, 0, None
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return raw, False, 0, None
    if not isinstance(data, dict):
        return raw, False, 0, None
    has_key = any(key in data for key in _DEBOARDING_SYNC_KEYS)
    if not has_key:
        return raw, False, 0, None
    req = str(data.pop(opsmeta.DEBOARDING_REQ_KEY, "") or "").strip().lower() in (
        "1", "true", "yes", "on",
    )
    done = _norm_ts(data.pop(opsmeta.DEBOARDING_DONE_KEY, None))
    cleaned = json.dumps(data, sort_keys=True) if data else None
    return cleaned, True, (1 if req else 0), done


def _params_with_deboarding(raw, required: Any, done: Any) -> Any:
    """Return simbrief_params_json with this flight's deboarding state stamped in (push)."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
    except (TypeError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data[opsmeta.DEBOARDING_REQ_KEY] = "1" if required else "0"
    done_ts = _norm_ts(done)
    if done_ts:
        data[opsmeta.DEBOARDING_DONE_KEY] = done_ts
    else:
        data.pop(opsmeta.DEBOARDING_DONE_KEY, None)
    return json.dumps(data, sort_keys=True)


def _apply_remote_flights(
    conn: sqlite3.Connection, items: list[dict], prune_ids: list[str] | None = None
) -> None:
    aircraft_ids = {r["reg"]: r["id"] for r in rows(conn, "SELECT id, reg FROM aircraft")}
    airport_ids = {r["icao"]: r["id"] for r in rows(conn, "SELECT id, icao FROM airport")}
    local_uid = str((current_user(conn) or {}).get("id") or "")
    remote_ids: list[str] = []
    for item in items:
        cloud_id = _clean(item.get("id"))
        reg = _clean(item.get("aircraft_reg")).upper()
        origin_icao = _clean(item.get("origin_icao")).upper()
        dest_icao = _clean(item.get("dest_icao")).upper()
        aircraft_id = aircraft_ids.get(reg)
        origin_id = airport_ids.get(origin_icao)
        dest_id = airport_ids.get(dest_icao)
        if not cloud_id or aircraft_id is None or origin_id is None or dest_id is None:
            continue
        remote_ids.append(cloud_id)
        owner_id_val = _clean(item.get("owner_id")) or None
        is_own = bool(local_uid and owner_id_val == local_uid)
        clean_params_json, has_deb_sync, sync_deb_req, sync_deb_done = (
            _strip_deboarding_params(item.get("simbrief_params_json"))
        )
        if not has_deb_sync:
            # Legacy rows (older app versions) did not carry deboarding tracking: keep the
            # old behaviour and treat an actual in-block as finished.
            sync_deb_req = 0
            sync_deb_done = _norm_ts(item.get("actual_in_utc")) or None
        values = (
            aircraft_id,
            owner_id_val,
            _clean(item.get("owner_name")) or None,
            _clean(item.get("flight_number")) or "LX0000",
            _clean(item.get("callsign")) or None,
            origin_id,
            dest_id,
            int(item.get("block_min") or 0),
            _norm_ts(item.get("filed_etd_utc")),
            _norm_ts(item.get("etd_utc")),
            _norm_ts(item.get("eta_utc")),
            _clean(item.get("notes")) or None,
            _clean(item.get("route")) or None,
            _clean(item.get("alternate_icao")) or None,
            _clean(item.get("flight_level")) or None,
            _clean(item.get("cost_index")) or None,
            item.get("pax"),
            clean_params_json,
            _clean(item.get("recalc_note")) or None,
            _norm_ts(item.get("released_at_utc")),
            _clean(item.get("released_by")) or None,
            _norm_ts(item.get("actual_out_utc")),
            _norm_ts(item.get("actual_off_utc")),
            _norm_ts(item.get("actual_on_utc")),
            _norm_ts(item.get("actual_in_utc")),
            _clean(item.get("track_status")) or None,
            _clean(item.get("track_source")) or None,
            _norm_ts(item.get("track_updated_at")),
            item.get("position_json"),
            _norm_ts(item.get("created_at")) or iso(now_utc()),
            _norm_ts(item.get("updated_at")) or iso(now_utc()),
        )
        existing = row(
            conn,
            "SELECT id, released_at_utc, released_by, position_json, updated_at, "
            "track_status, track_source, track_updated_at, "
            "actual_out_utc, actual_off_utc, actual_on_utc, actual_in_utc, "
            "deboarding_required, deboarding_done_utc, "
            "dep_gate, arr_gate, gate_source, gate_ref FROM flight WHERE cloud_id = ?",
            (cloud_id,),
        )
        if existing:
            # A friend's deboarding state comes from the owner's pushed sync keys; for own
            # flights the local GSX columns stay authoritative.
            new_deb_req, new_deb_done = (
                (int(existing.get("deboarding_required") or 0), existing.get("deboarding_done_utc"))
                if is_own else (int(sync_deb_req or 0), sync_deb_done)
            )
            # Actual times only move EARLIER (earliest observed wins): a tracker reconnect
            # or a shared remote row with a later provisional time must not replace the real
            # departure/arrival. Track snapshots provide the earliest known observation.
            values_list = list(values)
            for idx, col, snap_col in ((21, "actual_out_utc", "out_utc"),
                                       (22, "actual_off_utc", "off_utc")):
                cands = [values_list[idx], existing.get(col)]
                try:
                    snap = row(
                        conn,
                        f"SELECT MIN({snap_col}) AS v FROM track_snapshot "
                        f"WHERE flight_id = ? AND {snap_col} IS NOT NULL",
                        (existing["id"],),
                    ) or {}
                    if snap.get("v"):
                        cands.append(snap["v"])
                except Exception:  # noqa: BLE001
                    pass
                best = None
                for cand in cands:
                    if not cand:
                        continue
                    try:
                        if best is None or parse_iso(str(cand)) < parse_iso(str(best)):
                            best = cand
                    except Exception:  # noqa: BLE001
                        continue
                values_list[idx] = best
            values = tuple(values_list)
            # Never let a stale cloud copy overwrite a newer local edit (e.g. a cancellation
            # made while another poll pulled the old remote state at the same time).
            try:
                local_ts = parse_iso(existing.get("updated_at")) if existing.get("updated_at") else None
                remote_ts = parse_iso(_norm_ts(item.get("updated_at"))) if item.get("updated_at") else None
                if local_ts is not None and remote_ts is not None and local_ts > remote_ts:
                    continue
            except Exception:  # noqa: BLE001
                local_ts = remote_ts = None
            # Polling every few seconds used to rewrite every shared flight row even when
            # nothing changed (and re-record its trail). Skip identical rows entirely.
            remote_updated = _norm_ts(item.get("updated_at"))
            if (
                remote_updated
                and existing.get("updated_at") == remote_updated
                and local_ts is not None and remote_ts is not None and local_ts == remote_ts
                and (existing.get("released_at_utc") or None) == (_norm_ts(item.get("released_at_utc")) or None)
                and (existing.get("released_by") or None) == (_clean(item.get("released_by")) or None)
                # Tracker updates do NOT bump the friend's flight.updated_at, so the fast
                # position/status columns must also be identical before skipping a row.
                and (existing.get("track_status") or None) == (_clean(item.get("track_status")) or None)
                and (existing.get("track_source") or None) == (_clean(item.get("track_source")) or None)
                and (existing.get("track_updated_at") or None) == (_norm_ts(item.get("track_updated_at")) or None)
                and (existing.get("position_json") or None) == (item.get("position_json") or None)
                # Compare against the healed departure values, not the raw remote ones: if
                # both local and remote hold the same late provisional time but an earlier
                # track_snapshot exists, the row must still be written to heal it.
                and (existing.get("actual_out_utc") or None) == (values[21] or None)
                and (existing.get("actual_off_utc") or None) == (values[22] or None)
                and (existing.get("actual_on_utc") or None) == (_norm_ts(item.get("actual_on_utc")) or None)
                and (existing.get("actual_in_utc") or None) == (_norm_ts(item.get("actual_in_utc")) or None)
                and int(existing.get("deboarding_required") or 0) == int(new_deb_req or 0)
                and (existing.get("deboarding_done_utc") or None) == (new_deb_done or None)
                and (existing.get("dep_gate") or None) == (_clean(item.get("dep_gate")) or None)
                and (existing.get("arr_gate") or None) == (_clean(item.get("arr_gate")) or None)
                and (existing.get("gate_source") or None) == (_clean(item.get("gate_source")) or None)
                and (existing.get("gate_ref") or None) == (_clean(item.get("gate_ref")) or None)
            ):
                continue
            conn.execute(
                """UPDATE flight SET
                     aircraft_id = ?, owner_id = ?, owner_name = ?, flight_number = ?,
                     callsign = ?, origin_id = ?, dest_id = ?, block_min = ?,
                     filed_etd_utc = ?, etd_utc = ?, eta_utc = ?, notes = ?,
                     route = ?, alternate_icao = ?, flight_level = ?, cost_index = ?,
                     pax = ?, simbrief_params_json = ?, recalc_note = ?,
                     released_at_utc = ?, released_by = ?,
                     actual_out_utc = ?, actual_off_utc = ?, actual_on_utc = ?,
                     actual_in_utc = ?, track_status = ?, track_source = ?,
                     track_updated_at = ?, position_json = ?, created_at = ?,
                     updated_at = ?, deboarding_required = ?, deboarding_done_utc = ?
                   WHERE id = ?""",
                (*values, new_deb_req or 0, new_deb_done or None, existing["id"]),
            )
            # The drawn signature image is local-only: if another pilot signed/voided the
            # release remotely, the local signature no longer belongs to this release.
            remote_released_at = _norm_ts(item.get("released_at_utc"))
            remote_released_by = _clean(item.get("released_by")) or None
            if (
                (existing.get("released_at_utc") or None) != remote_released_at
                or (existing.get("released_by") or None) != remote_released_by
            ):
                conn.execute(
                    "UPDATE flight SET release_signature = NULL WHERE id = ?",
                    (existing["id"],),
                )
            _record_remote_trail(conn, int(existing["id"]), aircraft_id, item)
        else:
            conn.execute(
                """INSERT INTO flight
                   (aircraft_id, owner_id, owner_name, flight_number, callsign,
                    origin_id, dest_id, block_min, filed_etd_utc, etd_utc, eta_utc,
                    notes, route, alternate_icao, flight_level, cost_index, pax,
                    simbrief_params_json, recalc_note, released_at_utc, released_by,
                    actual_out_utc, actual_off_utc, actual_on_utc, actual_in_utc,
                    track_status, track_source, track_updated_at, position_json,
                    created_at, updated_at, deboarding_required, deboarding_done_utc,
                    cloud_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                           ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    *values,
                    0 if is_own else int(sync_deb_req or 0),
                    None if is_own else (sync_deb_done or None),
                    cloud_id,
                ),
            )
            inserted = row(conn, "SELECT id FROM flight WHERE cloud_id = ?", (cloud_id,))
            if inserted:
                _record_remote_trail(conn, int(inserted["id"]), aircraft_id, item)
        # Gates sync only when the remote table has the optional gate columns; local
        # gates are kept either way (pulling never wipes them if the columns are absent).
        if any(name in item for name in _GATE_COLUMNS):
            _GATE_SYNC["supported"] = True
            gate_values = (
                _clean(item.get("dep_gate")) or None,
                _clean(item.get("arr_gate")) or None,
                _clean(item.get("gate_source")) or None,
                _clean(item.get("gate_ref")) or None,
            )
            if existing:
                conn.execute(
                    "UPDATE flight SET dep_gate = ?, arr_gate = ?, gate_source = ?, gate_ref = ? WHERE id = ?",
                    (*gate_values, existing["id"]),
                )
            else:
                conn.execute(
                    "UPDATE flight SET dep_gate = ?, arr_gate = ?, gate_source = ?, gate_ref = ? WHERE cloud_id = ?",
                    (*gate_values, cloud_id),
                )
    # Friend deboarding state is applied per row above from the owner's synced flags
    # (_deboarding_required / _deboarding_done_utc). Legacy rows without the flags fall
    # back to "actual in-block = finished". Never force-complete a friend's flight that
    # the owner still reports as deboarding.
    if prune_ids is not None:
        remote_ids = list(prune_ids)
    if remote_ids:
        marks = ",".join("?" for _ in remote_ids)
        conn.execute(
            f"DELETE FROM flight WHERE cloud_id IS NULL OR cloud_id NOT IN ({marks})",
            remote_ids,
        )
    else:
        conn.execute("DELETE FROM flight")


SHARED_PHOTO_KIND_PREFIX = "aircraft_photo_"
SHARED_PHOTO_SEEN_KEY = "aircraft_shared_photo_seen"
SHARED_PHOTO_ROW_KEY_PREFIX = "aircraft_shared_photo_row_"


def _shared_photo_headers() -> dict:
    service = bool(config.SUPABASE_SERVICE_ROLE_KEY)
    return {**_anon_headers(service=service), "Prefer": "return=representation"}


def _shared_photo_seen(conn: sqlite3.Connection) -> dict[str, str]:
    try:
        raw = _get(conn, SHARED_PHOTO_SEEN_KEY)
        data = json.loads(raw) if raw else {}
        return {str(k).upper(): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_shared_photo_seen(conn: sqlite3.Connection, seen: dict[str, str]) -> None:
    set_setting(conn, SHARED_PHOTO_SEEN_KEY, json.dumps(seen, sort_keys=True))


def push_shared_aircraft_photo(conn: sqlite3.Connection, reg: str, photo: str) -> bool:
    """Publish (or clear) the shared fleet photo for an airframe in the Worker relay store.

    Stored as a flight_events row kind ``aircraft_photo_<REG>`` so every pilot and the
    phone relay can use the same photo without a Supabase schema migration. Best effort:
    returns False when no Worker relay is configured / not signed in.
    """
    base = _edge_base()
    if not base or not configured() or not authenticated(conn):
        return False
    code = str(reg or "").strip().upper()
    if not code:
        return False
    kind = f"{SHARED_PHOTO_KIND_PREFIX}{code}"
    row_key = f"{SHARED_PHOTO_ROW_KEY_PREFIX}{code}"
    url = f"{base}/rest/v1/flight_events"
    headers = _shared_photo_headers()
    seen = _shared_photo_seen(conn)
    if not photo:
        # Clearing the custom photo removes the shared override for everyone; they fall
        # back to the normal airframe-database photo.
        res = _request("DELETE", f"{url}?kind=eq.{kind}", headers=_anon_headers(service=bool(config.SUPABASE_SERVICE_ROLE_KEY)))
        if res.status_code >= 400:
            raise CloudError(f"Aircraft photo sync failed: {_error_detail(res)}", 502)
        conn.execute("DELETE FROM settings WHERE key = ?", (row_key,))
        seen.pop(code, None)
        _save_shared_photo_seen(conn, seen)
        return True
    now_iso = iso(now_utc())
    user = current_user(conn) or {}
    detail = json.dumps({
        "reg": code,
        "photo": photo,
        "updated_at": now_iso,
        "updated_by": user.get("id"),
        "updated_by_name": user.get("display_name"),
    }, separators=(",", ":"), ensure_ascii=False)
    body = {"kind": kind, "detail": detail, "at_utc": now_iso}
    row_id = _get(conn, row_key).strip()
    done = False
    if row_id.isdigit():
        res = _request("PATCH", f"{url}?id=eq.{row_id}", headers=headers, json={"detail": detail, "at_utc": now_iso})
        if res.status_code >= 400:
            raise CloudError(f"Aircraft photo sync failed: {_error_detail(res)}", 502)
        try:
            done = bool(res.json())
        except ValueError:
            done = False
    if not done:
        res = _request("GET", f"{url}?kind=eq.{kind}&select=id&order=id.desc&limit=1", headers=headers)
        if res.status_code >= 400:
            raise CloudError(f"Aircraft photo sync failed: {_error_detail(res)}", 502)
        found = res.json() if res.status_code < 400 else []
        if isinstance(found, list) and found and isinstance(found[0], dict) and found[0].get("id") is not None:
            rid = found[0]["id"]
            res = _request("PATCH", f"{url}?id=eq.{rid}", headers=headers, json={"detail": detail, "at_utc": now_iso})
        else:
            res = _request("POST", url, headers=headers, json=body)
        if res.status_code >= 400:
            raise CloudError(f"Aircraft photo sync failed: {_error_detail(res)}", 502)
        try:
            created = res.json()
        except ValueError:
            created = None
        rid = None
        if isinstance(created, list) and created and isinstance(created[0], dict):
            rid = created[0].get("id")
        elif isinstance(created, dict):
            rid = created.get("id")
        if rid is not None:
            set_setting(conn, row_key, str(rid))
    seen[code] = now_iso
    _save_shared_photo_seen(conn, seen)
    return True


def _pull_shared_aircraft_photos(conn: sqlite3.Connection) -> list[str]:
    """Pull custom fleet photos from the Worker relay store; returns changed regs.

    Steady-state pulls fetch only tiny metadata rows (id, kind, at_utc); a photo's
    detail (base64 image) is downloaded only when that row is new or changed. This
    keeps the shared photo feature from adding meaningful CPU/egress on idle pulls.
    """
    base = _edge_base()
    if not base or not configured() or not authenticated(conn):
        return []
    headers = _anon_headers(service=bool(config.SUPABASE_SERVICE_ROLE_KEY))
    url = f"{base}/rest/v1/flight_events?kind=like.{SHARED_PHOTO_KIND_PREFIX}*&select=id,kind,at_utc&limit=1000"
    res = _request("GET", url, headers=headers)
    if res.status_code >= 400:
        raise CloudError(f"Aircraft photo pull failed: {_error_detail(res)}", 502)
    try:
        items = res.json()
    except ValueError:
        items = []
    if not isinstance(items, list):
        items = []
    seen = _shared_photo_seen(conn)
    remote_regs: set[str] = set()
    changed: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "")
        if not kind.startswith(SHARED_PHOTO_KIND_PREFIX):
            continue
        reg = kind[len(SHARED_PHOTO_KIND_PREFIX):].strip().upper()
        rid = item.get("id")
        at_utc = str(item.get("at_utc") or "")
        if not reg or rid is None:
            continue
        remote_regs.add(reg)
        stamp = f"{rid}|{at_utc}"
        prev = seen.get(reg) or ""
        prev_parts = prev.split("|", 2)
        prev_stamp = "|".join(prev_parts[:2]) if len(prev_parts) >= 2 else prev
        if prev_stamp == stamp and len(prev_parts) == 3:
            continue  # unchanged shared photo: no detail download
        dres = _request("GET", f"{base}/rest/v1/flight_events?id=eq.{rid}&select=detail", headers=headers)
        if dres.status_code >= 400:
            continue
        try:
            detail_rows = dres.json()
        except ValueError:
            detail_rows = []
        if not isinstance(detail_rows, list) or not detail_rows or not isinstance(detail_rows[0], dict):
            continue
        detail = detail_rows[0].get("detail")
        try:
            detail = json.loads(detail) if isinstance(detail, str) else detail
        except ValueError:
            detail = None
        if not isinstance(detail, dict):
            continue
        photo = str(detail.get("photo") or "")
        if not photo.startswith("data:image/") or "," not in photo:
            continue
        remote_updated = str(detail.get("updated_at") or at_utc or iso(now_utc()))
        seen[reg] = f"{stamp}|{remote_updated}"
        current = row(conn, "SELECT photo, updated_at FROM aircraft_photo WHERE UPPER(reg) = ?", (reg,))
        if current and str(current.get("photo") or "") == photo:
            continue
        # Keep a newer local upload that has not been pushed yet; otherwise remote wins.
        if current and current.get("updated_at") and str(current["updated_at"]) > remote_updated:
            continue
        conn.execute(
            """INSERT INTO aircraft_photo (reg, photo, updated_at) VALUES (?, ?, ?)
               ON CONFLICT(reg) DO UPDATE SET photo = excluded.photo, updated_at = excluded.updated_at""",
            (reg, photo, remote_updated),
        )
        changed.append(reg)
    # A previously shared photo that is no longer on the relay was cleared by a pilot:
    # remove it only if the local copy is still that shared version.
    for reg, value in list(seen.items()):
        if reg in remote_regs:
            continue
        parts = str(value).split("|", 2)
        remote_updated = parts[2] if len(parts) == 3 else parts[-1]
        current = row(conn, "SELECT photo, updated_at FROM aircraft_photo WHERE UPPER(reg) = ?", (reg,))
        if current and str(current.get("updated_at") or "") == str(remote_updated):
            conn.execute("DELETE FROM aircraft_photo WHERE UPPER(reg) = ?", (reg,))
            changed.append(reg)
        seen.pop(reg, None)
    _save_shared_photo_seen(conn, seen)
    if changed:
        try:
            from . import mobile as mobile_service
            for reg in changed:
                mobile_service.clear_airframe_media_cache(reg)
        except Exception:  # noqa: BLE001 - cache clear is best effort
            pass
    return changed


def pull(conn: sqlite3.Connection, include_flights: bool = True) -> dict:
    """Pull shared fleet/flights from Supabase incrementally into local SQLite."""
    if not authenticated(conn):
        return {"skipped": True}
    # Fetch everything first, then write: never hold a SQLite write transaction across
    # network calls (a slow Supabase response must not block the app's other requests).
    # Incremental sync keeps egress tiny: only rows changed since the previous pull are
    # downloaded in full; a tiny id-only query detects deleted shared flights.
    def _since(key: str) -> str | None:
        found = row(conn, "SELECT value FROM settings WHERE key = ?", (key,))
        return str(found["value"]) if found and found.get("value") else None

    pull_started = iso(now_utc())
    aircraft_since = _since("cloud_aircraft_since")
    remote_aircraft = _select_changed(
        conn, "aircraft", "reg.asc", aircraft_since
    )
    _apply_remote_aircraft(conn, remote_aircraft, prune=not aircraft_since)
    set_setting(conn, "cloud_aircraft_since", pull_started)
    counts: dict[str, Any] = {"aircraft": len(remote_aircraft)}
    if include_flights:
        try:
            photo_changed = _pull_shared_aircraft_photos(conn)
            if photo_changed:
                counts["aircraft_photos"] = photo_changed
        except CloudError:
            # Shared photos are best effort; never fail the whole cloud pull because the
            # photo relay is temporarily unreachable.
            pass
        remote_ids = _select_ids(conn, "flights")
        remote_flights = _select_changed(
            conn, "flights", "created_at.asc", _since("cloud_flights_since")
        )
        _apply_remote_flights(conn, remote_flights, prune_ids=remote_ids)
        set_setting(conn, "cloud_flights_since", pull_started)
        counts["flights"] = len(remote_flights)
    return counts


def push_aircraft(conn: sqlite3.Connection) -> None:
    if not authenticated(conn):
        return
    user = current_user(conn) or {}
    local = rows(
        conn,
        "SELECT ac.*, al.icao AS airline_icao FROM aircraft ac "
        "LEFT JOIN airline al ON al.id = ac.airline_id ORDER BY ac.reg",
    )
    if not local:
        return
    now = iso(now_utc())
    payload = [
        {
            "reg": ac["reg"],
            "airline_icao": ac.get("airline_icao") or "SWR",
            "icao24": ac.get("icao24"),
            "type_icao": ac.get("type_icao") or "ZZZZ",
            "type_name": ac.get("type_name"),
            "livery": ac.get("livery"),
            "min_turn": ac.get("min_turn"),
            "category": ac.get("category") or "medium",
            "active": bool(ac.get("active", 1)),
            "notes": ac.get("notes"),
            "updated_by": user.get("id"),
            "updated_at": now,
        }
        for ac in local
    ]
    rest(
        conn, "POST", "aircraft",
        params={"on_conflict": "reg"}, json=payload,
        prefer="resolution=merge-duplicates,return=minimal",
    )


def push_flights(conn: sqlite3.Connection, deleted_ids: list[str] | None = None) -> None:
    if not authenticated(conn):
        return
    user = current_user(conn) or {}
    uid = str(user.get("id") or "")
    local = rows(
        conn,
        """SELECT f.*, ac.reg AS aircraft_reg, o.icao AS origin_icao,
                  d.icao AS dest_icao
           FROM flight f
           JOIN aircraft ac ON ac.id = f.aircraft_id
           JOIN airport o ON o.id = f.origin_id
           JOIN airport d ON d.id = f.dest_id
           WHERE f.owner_id IS NULL OR f.owner_id = ? OR f.owner_id = ''
           ORDER BY f.created_at, f.id""",
        (uid,),
    )
    payload: list[dict] = []
    for f in local:
        cloud_id = _clean(f.get("cloud_id"))
        if not cloud_id:
            cloud_id = str(uuid.uuid4())
            conn.execute("UPDATE flight SET cloud_id = ? WHERE id = ?", (cloud_id, f["id"]))
        can_edit_owner = not f.get("owner_id")
        owner_id = f.get("owner_id") or user.get("id")
        owner_name = f.get("owner_name") or user.get("display_name") or "Pilot"
        if can_edit_owner:
            conn.execute(
                "UPDATE flight SET owner_id = ?, owner_name = ? WHERE id = ?",
                (owner_id, owner_name, f["id"]),
            )
        payload.append({
            "id": cloud_id,
            "aircraft_reg": f["aircraft_reg"],
            "owner_id": owner_id,
            "owner_name": owner_name,
            "flight_number": f.get("flight_number"),
            "callsign": f.get("callsign"),
            "origin_icao": f["origin_icao"],
            "dest_icao": f["dest_icao"],
            "block_min": f.get("block_min"),
            "filed_etd_utc": _norm_ts(f.get("filed_etd_utc")),
            "etd_utc": _norm_ts(f.get("etd_utc")),
            "eta_utc": _norm_ts(f.get("eta_utc")),
            "notes": f.get("notes"),
            "route": f.get("route"),
            "alternate_icao": f.get("alternate_icao"),
            "flight_level": f.get("flight_level"),
            "cost_index": f.get("cost_index"),
            "pax": f.get("pax"),
            "simbrief_params_json": _params_with_deboarding(
                f.get("simbrief_params_json"),
                f.get("deboarding_required"),
                f.get("deboarding_done_utc"),
            ),
            "recalc_note": f.get("recalc_note"),
            "released_at_utc": _norm_ts(f.get("released_at_utc")),
            "released_by": f.get("released_by"),
            "dep_gate": _clean(f.get("dep_gate")) or None,
            "arr_gate": _clean(f.get("arr_gate")) or None,
            "gate_source": _clean(f.get("gate_source")) or None,
            "gate_ref": _clean(f.get("gate_ref")) or None,
            "actual_out_utc": _norm_ts(f.get("actual_out_utc")),
            "actual_off_utc": _norm_ts(f.get("actual_off_utc")),
            "actual_on_utc": _norm_ts(f.get("actual_on_utc")),
            "actual_in_utc": _norm_ts(f.get("actual_in_utc")),
            "track_status": f.get("track_status"),
            "track_source": f.get("track_source"),
            "track_updated_at": _norm_ts(f.get("track_updated_at")),
            "position_json": f.get("position_json"),
            "created_at": _norm_ts(f.get("created_at")),
            "updated_at": _norm_ts(f.get("updated_at")) or iso(now_utc()),
        })
    if payload:
        if _GATE_SYNC["supported"] is False:
            # Remote flights table has no gate columns yet: push everything else.
            for item in payload:
                for name in _GATE_COLUMNS:
                    item.pop(name, None)
            rest(
                conn, "POST", "flights",
                params={"on_conflict": "id"}, json=payload,
                prefer="resolution=merge-duplicates,return=minimal",
            )
        else:
            _GATE_SYNC["supported"] = _post_flights_with_optional_gates(conn, payload)
    for cloud_id in deleted_ids or []:
        if _clean(cloud_id):
            rest(conn, "DELETE", "flights", params={"id": f"eq.{cloud_id}"}, prefer="return=minimal")


def _post_flights_with_optional_gates(conn: sqlite3.Connection, payload: list[dict]) -> bool:
    """Upsert flights including gate columns; retry without them when the remote table
    does not have dep_gate/arr_gate/gate_source yet (returns False in that case)."""
    try:
        rest(
            conn, "POST", "flights",
            params={"on_conflict": "id"}, json=payload,
            prefer="resolution=merge-duplicates,return=minimal",
        )
        return True
    except CloudError as exc:
        text = str(exc).lower()
        missing_columns = any(name in text for name in _GATE_COLUMNS) or (
            "shared tables are not set up" in text or "schema cache" in text
        )
        if not missing_columns:
            raise
        for item in payload:
            for name in _GATE_COLUMNS:
                item.pop(name, None)
        rest(
            conn, "POST", "flights",
            params={"on_conflict": "id"}, json=payload,
            prefer="resolution=merge-duplicates,return=minimal",
        )
        return False


def delete_remote_aircraft(conn: sqlite3.Connection, reg: str) -> None:
    if not authenticated(conn):
        return
    rest(conn, "DELETE", "aircraft", params={"reg": f"eq.{reg}"}, prefer="return=minimal")


def sync_after_mutation(conn: sqlite3.Connection, deleted_flight_ids: list[str] | None = None) -> None:
    if not authenticated(conn):
        return
    push_aircraft(conn)
    push_flights(conn, deleted_flight_ids)


def bootstrap(conn: sqlite3.Connection) -> None:
    """First sign-in: seed the shared fleet from local seed data if remote is empty."""
    if not authenticated(conn):
        return
    remote = _select_all(conn, "aircraft", "reg.asc")
    if not remote:
        push_aircraft(conn)
        remote = _select_all(conn, "aircraft", "reg.asc")
    _apply_remote_aircraft(conn, remote)
    flights = _select_all(conn, "flights", "created_at.asc")
    _apply_remote_flights(conn, flights)


def prepare_local_flight(conn: sqlite3.Connection, flight_id: int) -> None:
    """Assign a cloud UUID + pilot owner to a newly filed local flight."""
    f = row(conn, "SELECT id, cloud_id, owner_id, owner_name FROM flight WHERE id = ?", (flight_id,))
    if not f:
        return
    updates: list[str] = []
    params: list[Any] = []
    if not f.get("cloud_id"):
        updates.append("cloud_id = ?")
        params.append(str(uuid.uuid4()))
    user = current_user(conn)
    if user and not f.get("owner_id"):
        updates.append("owner_id = ?")
        params.append(user["id"])
        updates.append("owner_name = ?")
        params.append(user["display_name"])
    if updates:
        params.append(flight_id)
        conn.execute(f"UPDATE flight SET {', '.join(updates)} WHERE id = ?", params)

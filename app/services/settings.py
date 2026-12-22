"""Runtime settings with DB-over-env precedence.

Values entered in the Settings panel live in the `settings` table. When a
setting is empty/absent, the env/config fallback (from `.env` or the process
environment) is used. This is how the SimBrief user ID, tracker credentials
and API keys can be entered in the UI instead of editing `.env`.
"""
from __future__ import annotations

import sqlite3

from .. import config
from ..db import setting

DEFAULT_ELEVATEX_URL = "https://api.elevatex.app/live/elvtx-traffic.json"
DEFAULT_VOLANTA_API_URL = "https://api.volanta.app"
DEFAULT_NVIDIA_MODEL = "meta/llama-3.3-70b-instruct"
TRACKER_NAMES = ("elevatex", "volanta")


def _db(conn: sqlite3.Connection, key: str) -> str:
    return (setting(conn, key, "") or "").strip()


def tracker_name(conn: sqlite3.Connection) -> str:
    """The selected own-flight tracker: ``elevatex`` (default) or ``volanta``."""
    value = (_db(conn, "tracker") or config.TRACKER or "elevatex").strip().lower()
    return value if value in TRACKER_NAMES else "elevatex"


def simbrief_user(conn: sqlite3.Connection) -> str:
    return _db(conn, "simbrief_user") or config.SIMBRIEF_USER


def pilot_name(conn: sqlite3.Connection) -> str:
    return _db(conn, "pilot_name") or config.PILOT_NAME


def elevatex_user_id(conn: sqlite3.Connection) -> str:
    return _db(conn, "elevatex_user_id") or config.ELEVATEX_USER_ID


def elevatex_url(conn: sqlite3.Connection) -> str:
    return _db(conn, "elevatex_url") or config.ELEVATEX_URL or DEFAULT_ELEVATEX_URL


def elevatex_api_key(conn: sqlite3.Connection) -> str:
    return _db(conn, "elevatex_api_key") or config.ELEVATEX_API_KEY


def volanta_username(conn: sqlite3.Connection) -> str:
    raw = _db(conn, "volanta_username") or config.VOLANTA_USERNAME
    return raw.strip().lstrip("@").strip()


def volanta_api_token(conn: sqlite3.Connection) -> str:
    return _db(conn, "volanta_api_token") or config.VOLANTA_API_TOKEN


def volanta_api_url(conn: sqlite3.Connection) -> str:
    return config.VOLANTA_API_URL or DEFAULT_VOLANTA_API_URL


def nvidia_api_key(conn: sqlite3.Connection) -> str:
    return _db(conn, "nvidia_api_key") or config.NVIDIA_API_KEY


def nvidia_model(conn: sqlite3.Connection) -> str:
    return _db(conn, "nvidia_model") or config.NVIDIA_MODEL or DEFAULT_NVIDIA_MODEL


def discord_rpc_enabled(conn: sqlite3.Connection) -> bool:
    raw = _db(conn, "discord_rpc").lower()
    if raw:
        return raw not in ("0", "false", "no", "off", "disabled")
    return bool(config.DISCORD_RPC_ENABLED)


def effective(conn: sqlite3.Connection) -> dict:
    return {
        "pilot_name": pilot_name(conn),
        "simbrief_user": simbrief_user(conn),
        "elevatex_user_id": elevatex_user_id(conn),
        "elevatex_url": elevatex_url(conn),
        "volanta_username": volanta_username(conn),
        "nvidia_model": nvidia_model(conn),
    }


def env_defaults() -> dict:
    return {
        "pilot_name": config.PILOT_NAME,
        "simbrief_user": config.SIMBRIEF_USER,
        "elevatex_user_id": config.ELEVATEX_USER_ID,
        "elevatex_url": config.ELEVATEX_URL or DEFAULT_ELEVATEX_URL,
        "volanta_username": config.VOLANTA_USERNAME,
        "nvidia_model": config.NVIDIA_MODEL or DEFAULT_NVIDIA_MODEL,
    }

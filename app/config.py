from __future__ import annotations

import os
import sys
from pathlib import Path

# PyInstaller one-file builds unpack bundled resources into ``sys._MEIPASS``;
# writable user data (dispatch.db, .env) lives in %LOCALAPPDATA%\SWISSDispatch.
_FROZEN = bool(getattr(sys, "frozen", False) and getattr(sys, "_MEIPASS", None))

if _FROZEN:
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS")).resolve()
    EXE_DIR = Path(sys.executable).resolve().parent
    _local = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    RUNTIME_DIR = Path(_local) / "SWISSDispatch"
else:
    BUNDLE_DIR = Path(__file__).resolve().parent.parent
    EXE_DIR = BUNDLE_DIR
    RUNTIME_DIR = BUNDLE_DIR

# Kept for backwards compatibility with the source layout.
BASE_DIR = BUNDLE_DIR


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


_load_dotenv(RUNTIME_DIR / ".env")
if EXE_DIR != RUNTIME_DIR:
    _load_dotenv(EXE_DIR / ".env")

DB_PATH = Path(os.getenv("DISPATCH_DB", str(RUNTIME_DIR / "dispatch.db")))
HOME_AIRPORT = os.getenv("DISPATCH_HOME", "LSZH").strip().upper()
# SWISS has two home bases: Zurich (main hub) and Geneva (secondary hub).
SECONDARY_HOME_AIRPORT = os.getenv("DISPATCH_SECONDARY_HOME", "LSGG").strip().upper()
HOME_AIRPORTS = tuple(dict.fromkeys(b for b in (HOME_AIRPORT, SECONDARY_HOME_AIRPORT) if b))
DEFAULT_AIRLINE = os.getenv("DISPATCH_AIRLINE", "SWR").strip().upper()

# Own-flight tracker. Default is the ElevateX public live traffic feed; the
# Volanta tracker follows your Volanta logbook + live feed by username.
TRACKER = os.getenv("DISPATCH_TRACKER", "elevatex").strip().lower()
ELEVATEX_URL = os.getenv("ELEVATEX_URL", "https://api.elevatex.app/live/elvtx-traffic.json").strip()
ELEVATEX_API_KEY = os.getenv("ELEVATEX_API_KEY", "").strip()
ELEVATEX_USER_ID = os.getenv("ELEVATEX_USER_ID", "").strip()
VOLANTA_API_URL = os.getenv("VOLANTA_API_URL", "https://api.volanta.app").strip().rstrip("/")
VOLANTA_USERNAME = os.getenv("VOLANTA_USERNAME", "").strip()
VOLANTA_API_TOKEN = os.getenv("VOLANTA_API_TOKEN", "").strip()

SIMBRIEF_USER = os.getenv("SIMBRIEF_USER", "").strip()

# Supabase pilot profiles + shared fleet. URL + anon key are public client
# defaults for this project; the optional service_role key is only used by the
# local backend to auto-confirm new sign-ups when supplied via .env/env.
SUPABASE_URL = os.getenv(
    "SUPABASE_URL", "https://pzvdjaaayjvnwkmodrhf.supabase.co"
).strip().rstrip("/")
SUPABASE_ANON_KEY = os.getenv(
    "SUPABASE_ANON_KEY",
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InB6dmRqYWFheWp2bndrbW9kcmhmIiwicm9sZSI6ImFub24iLCJpYXQiOjE3OTc3NTU4NzcsImV4cCI6MjExMzMzMTg3N30."
    "kq6YA7Sepyp67qdqmHlTihLuqi39deVSvafCN6oZmN0",
).strip()
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()

# Dispatcher Assistant · NVIDIA NIM (OpenAI-compatible chat completions).
NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY", "").strip()
NVIDIA_MODEL = os.getenv("NVIDIA_MODEL", "meta/llama-3.3-70b-instruct").strip()
NVIDIA_BASE_URL = os.getenv("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1").strip()


def _default_pilot_name() -> str:
    # The base build carries no personal data: the pilot name stays empty until a pilot
    # signs in to their profile (or sets one in Settings / DISPATCH_PILOT_NAME).
    return (os.getenv("DISPATCH_PILOT_NAME") or os.getenv("PILOT_NAME") or "").strip()


PILOT_NAME = _default_pilot_name()

# Discord Rich Presence (desktop). Uses the local Discord client IPC - no bot token.
DISCORD_CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "1584984932093006016").strip()
DISCORD_RPC_ENABLED = os.getenv("DISCORD_RPC", "1").strip().lower() not in (
    "0", "false", "no", "off",
)

# Minimum seconds between tracker polls (unless an "at" sim clock is passed).
TRACKER_TTL_SEC = int(os.getenv("DISPATCH_TRACKER_TTL", "3"))

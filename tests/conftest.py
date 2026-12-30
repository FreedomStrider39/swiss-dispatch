import os
import tempfile

import pytest

# Must run before any `app.*` import.
_tmp = tempfile.mkdtemp(prefix="dispatch-test-")
os.environ["DISPATCH_DB"] = os.path.join(_tmp, "test.db")
os.environ["DISPATCH_PILOT_NAME"] = "Test Pilot"
for _key in (
    "DISPATCH_TRACKER",
    "ELEVATEX_URL",
    "ELEVATEX_USER_ID",
    "ELEVATEX_API_KEY",
    "VOLANTA_USERNAME",
    "VOLANTA_API_TOKEN",
    "SIMBRIEF_USER",
):
    os.environ.pop(_key, None)
# Tests run in local (non-cloud) mode; Supabase endpoints are tested with mocks.
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_ANON_KEY"] = ""
os.environ["SUPABASE_SERVICE_ROLE_KEY"] = ""
# Keep tests off the host PC's real GSX/Couatl files and Remote API socket.
os.environ["DISPATCH_GSX_DIR"] = os.path.join(_tmp, "no-gsx")
# Auto-update stays off in tests (no real release feed is contacted, even if a local
# release build left app/_build_info.py behind with a repo baked in).
os.environ["DISPATCH_UPDATE_REPO"] = ""
os.environ["DISPATCH_UPDATE_FEED"] = "off"
os.environ["DISPATCH_VOLANTA_PUBLIC"] = "0"
os.environ["DISPATCH_AIRFRAMES_BACKGROUND"] = "0"
os.environ["DISPATCH_CLOCK_SYNC"] = "0"
os.environ["DISPATCH_SIMCONNECT"] = "0"

_RUNTIME_OVERRIDE_KEYS = (
    "tracker",
    "pilot_name",
    "simbrief_user",
    "profile_full_name",
    "profile_dob",
    "profile_photo",
    "elevatex_user_id",
    "elevatex_url",
    "elevatex_api_key",
    "volanta_username",
    "volanta_api_token",
    "discord_rpc",
    "cloud_access_token",
    "cloud_refresh_token",
    "cloud_user_id",
    "cloud_email",
    "cloud_display_name",
    "cloud_token_expires_at",
    "app_close_behavior",
    "window_mode",
    "welcome_bg",
    "follow_flight_id",
    "mobile_news_seen",
)
_SEEDED_SETTINGS = {
    "ofp_offset_min": "-60",
    "gsx_offset_min": "-35",
    "boarding_offset_min": "-35",
    "close_offset_min": "-10",
    "push_offset_min": "0",
}


@pytest.fixture(autouse=True)
def _reset_runtime_state():
    """Each test starts and ends with seeded settings and no filed flights."""
    from app.tracking.base import reset_trackers

    reset_trackers()
    yield
    from app import main as main_module
    from app.db import session

    reset_trackers()
    main_module._last_track.clear()
    try:
        with session() as conn:
            placeholders = ",".join("?" for _ in _RUNTIME_OVERRIDE_KEYS)
            conn.execute(
                f"DELETE FROM settings WHERE key IN ({placeholders})",
                _RUNTIME_OVERRIDE_KEYS,
            )
            for key, value in _SEEDED_SETTINGS.items():
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, value),
                )
            conn.execute("DELETE FROM flight")
            conn.execute("DELETE FROM track_snapshot")
            from app.swiss_fleet import ALL_FLEET

            seeded_regs = {
                reg: (category, min_turn)
                for _airline, reg, _type_icao, _type_name, min_turn, category in ALL_FLEET
            }
            placeholders_regs = ",".join("?" for _ in seeded_regs)
            conn.execute(
                f"DELETE FROM aircraft WHERE reg NOT IN ({placeholders_regs})",
                tuple(seeded_regs),
            )
            for reg, (category, min_turn) in seeded_regs.items():
                conn.execute(
                    "UPDATE aircraft SET category = ?, min_turn = ?, active = 1, notes = NULL "
                    "WHERE reg = ?",
                    (category, min_turn, reg),
                )
    except Exception:  # schema not created yet (tests that never hit the DB)
        pass

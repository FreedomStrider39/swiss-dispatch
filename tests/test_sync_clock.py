from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.services import clock, times


def test_clock_offset_from_http_date_header():
    # 2026-12-28 19:35:00 UTC
    header = "Mon, 28 Dec 2026 19:35:00 GMT"
    server_epoch = datetime(2026, 12, 28, 19, 35, tzinfo=timezone.utc).timestamp()
    # PC clock is 38 minutes slow.
    local_epoch = server_epoch - 38 * 60
    off = clock.offset_from_date_header(local_epoch, header)
    assert off is not None and abs(off - 38 * 60) < 1
    assert clock.offset_from_date_header(local_epoch, "") is None
    assert clock.offset_from_date_header(local_epoch, "not a date") is None


def test_now_utc_uses_network_corrected_offset():
    raw = datetime.now(timezone.utc)
    try:
        clock.set_offset_for_tests(1800.0)  # PC clock 30 min slow
        corrected = times.now_utc()
        assert timedelta(seconds=1790) < (corrected - raw) < timedelta(seconds=1810)
        clock.set_offset_for_tests(-600.0)  # PC clock 10 min fast
        corrected = times.now_utc()
        assert timedelta(seconds=-610) < (corrected - raw) < timedelta(seconds=-590)
    finally:
        clock.set_offset_for_tests(0.0)
    assert abs((times.now_utc() - datetime.now(timezone.utc)).total_seconds()) < 5


def test_clock_apply_offset_ignores_tiny_and_absurd_skews():
    try:
        clock.set_offset_for_tests(0.0)
        clock._apply_offset(5.0)  # below 15 s -> treated as no skew
        assert clock.offset_seconds() == 0.0
        clock._apply_offset(2291.0)
        assert round(clock.offset_seconds()) == 2291
        clock._apply_offset(5 * 24 * 3600)  # absurd -> ignored
        assert clock.offset_seconds() == 0.0
    finally:
        clock.set_offset_for_tests(0.0)


def test_clock_describe_skew():
    assert clock.describe_skew(38) == "38 s"
    assert clock.describe_skew(2291) == "38 min"
    assert clock.describe_skew(-5400) == "1 h 30 min"


def test_meta_exposes_corrected_server_clock():
    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as client:
        meta = client.get("/api/meta").json()
        assert "server_now_utc" in meta and "clock_skew_seconds" in meta
        assert meta["server_now_utc"] == meta["now_utc"]


def test_clock_sync_wiring_backend_and_ui():
    main_py = Path("app/main.py").read_text(encoding="utf-8")
    times_py = Path("app/services/times.py").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    mob = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    conftest = Path("tests/conftest.py").read_text(encoding="utf-8")
    # Backend: network-corrected now_utc, startup sync, post-fix re-push, pull cursors reset.
    assert "from . import clock" in times_py
    assert "clock_service.sync" in main_py and "clock_service.start_background_sync(run_initial=False)" in main_py
    assert "def _resync_shared_after_clock_fix()" in main_py
    assert "UPDATE flight SET updated_at = ? WHERE COALESCE(owner_id, '') IN (?, '')" in main_py
    assert "DELETE FROM settings WHERE key IN ('cloud_flights_since', 'cloud_aircraft_since')" in main_py
    assert 'os.environ["DISPATCH_CLOCK_SYNC"] = "0"' in conftest
    # Desktop UI: corrected clock from /api/meta + warning toast.
    assert "window.applyServerClock = (serverNowIso) =>" in js
    assert "syncClockFromMeta(state.meta);" in js
    assert "Your PC clock is ${mins} min ${dir} real time" in js
    # Phone PWA: immediate poll on resume / network back.
    assert "state.resumeHooksBound" in mob
    assert "document.addEventListener('visibilitychange', () => { if (!document.hidden) wake(); });" in mob
    assert "window.addEventListener('online', wake);" in mob


def test_effective_status_never_promotes_upcoming_from_gsx_or_clock():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    seg = js.split("function effectiveFlightStatus(f) {")[1].split("function withEffectiveStatus(f) {")[0]
    # Only tracker evidence may promote; GSX ground phases / phases / next-flight guesses never do.
    assert "gsxGroundPhaseLabelFor" not in seg
    assert "flightPhaseFor" not in seg
    assert "myFlightsList" not in seg
    assert "if (t.out_utc || t.off_utc || t.on_utc || t.in_utc) return 'live';" in seg
    assert "if (['boarding', 'taxi', 'airborne', 'landed'].includes(trackStatus)) return 'live';" in seg
    assert "return f.status;" in seg
    # Backend stays the source of truth: status live only with tracker/actual evidence.
    flights_py = Path("app/services/flights.py").read_text(encoding="utf-8")
    assert 'if track_status in ("boarding", "taxi", "airborne", "landed"):' in flights_py
    assert 'return "upcoming"' in flights_py

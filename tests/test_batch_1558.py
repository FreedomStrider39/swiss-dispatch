from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app

PNG = (
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def test_close_behavior_and_welcome_background_settings():
    with TestClient(app) as client:
        initial = client.get("/api/settings").json()
        assert initial["values"].get("app_close_behavior", "exit") in ("exit", "tray")

        saved = client.patch("/api/settings", json={"app_close_behavior": "tray"})
        assert saved.status_code == 200
        assert saved.json()["values"]["app_close_behavior"] == "tray"

        bad = client.patch("/api/settings", json={"welcome_bg": "https://example.com/bg.jpg"})
        assert bad.status_code == 400

        good = client.patch("/api/settings", json={"welcome_bg": PNG})
        assert good.status_code == 200
        assert good.json()["values"]["welcome_bg"] == PNG

        cleared = client.patch("/api/settings", json={"welcome_bg": ""})
        assert cleared.status_code == 200
        assert "welcome_bg" not in cleared.json()["values"]

        reset = client.patch("/api/settings", json={"app_close_behavior": "exit"})
        assert reset.status_code == 200
        assert reset.json()["values"]["app_close_behavior"] == "exit"


def test_desktop_flight_prefix_no_longer_forced_red():
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    mobile_css = Path("docs/mobile/style.css").read_text(encoding="utf-8")
    assert ".flt-code { color: #e60005" not in css
    assert ".flt-code { color: #e60005" not in mobile_css
    assert "flt-code { color: #e60005" not in mobile_css


def test_desktop_watch_panel_restored_and_refresh_buttons_removed():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    assert 'id="watch-body"' in html and 'watch-panel' in html
    assert 'id="refresh"' not in html
    assert 'id="zrh-board-refresh"' not in html
    assert 'id="settings-check-update"' in html
    assert 'id="news-article-modal"' in html
    assert 'id="home-news-slider"' in html


def test_news_cards_without_images_use_full_width_and_no_literal_question_separators():
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    app_js = Path("app/static/app.js").read_text(encoding="utf-8")
    mobile_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert ".news-item.no-thumb" in css
    assert "no-thumb" in app_js
    assert "<span>? ${esc(newsDateText" not in app_js
    assert "<span>? ${esc(when)}" not in mobile_js
    assert "homeNewsSliderHtml" in mobile_js
    assert "data-open-news-tab" in mobile_js


def test_discord_bridge_helper_requires_port_and_token():
    from app.services.discord_rpc import DiscordIPC, run_bridge

    assert run_bridge(0, "") == 2
    client = DiscordIPC("123")
    assert client.allow_bridge is True
    assert DiscordIPC("123", allow_bridge=False).allow_bridge is False


def test_update_check_button_has_long_timeout_and_visible_feedback():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    assert "timeout: 240000" in js
    assert "waitForUpdateIdle" in js
    assert "Up to date (v${data.current" in js
    assert "toast(`SWISS Dispatch is up to date" in js
    assert "Checking..." in js


def test_stale_tracker_flight_does_not_stay_live_forever():
    from datetime import datetime, timedelta, timezone
    from app.services import flights

    now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
    stale = {
        "etd_utc": "2026-12-23T10:00:00Z",
        "eta_utc": "2026-12-23T12:00:00Z",
        "actual_out_utc": "2026-12-23T10:05:00Z",
        "actual_off_utc": "2026-12-23T10:15:00Z",
        "actual_on_utc": None,
        "actual_in_utc": None,
        "track_status": "airborne",
        "deboarding_required": 0,
        "deboarding_done_utc": None,
    }
    assert flights._flight_status(now, stale) == "completed"
    assert flights._is_live_flight(stale, now) is False
    fresh = {
        **stale,
        "etd_utc": (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "eta_utc": (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "actual_out_utc": (now - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "actual_off_utc": (now - timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    assert flights._is_live_flight(fresh, now) is True
    assert flights._flight_status(now, fresh) == "live"


def test_tracker_pill_watch_panel_myflight_button_zrh_search_and_cancelled_view_only():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert 'id="tracker-pill"' in html
    assert "tracker-alert-modal" not in html
    assert 'id="watch-body"' in html and 'class="grid"' in html
    assert 'id="nav-flightplan"' in html and 'class="nav-tab hidden"' in html
    assert 'data-mf-new>File a flight plan' in js
    assert 'id="zrh-flight-search"' in html
    assert "zrhBoardQuery" in js and ".tracker-pill" in css and ".zrh-board-search" in css
    assert "Cancelled flights cannot be modified, amended or restored." in Path("app/services/flights.py").read_text(encoding="utf-8")
    assert "Restore flight" not in js and "data-cancel=\"0\"" not in js


def test_myflight_amend_button_is_wired():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    assert "#myflight-page [data-edit-watch]" in js
    assert "data-mf-new>File a flight plan" in js


def test_live_flight_can_be_amended_without_blocking_on_its_own_floor():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        payload = {
            "aircraft": "HB-IJL", "flight_number": "LX1022", "origin": "LSZH", "dest": "EDDB",
            "date": "2027-06-15", "etd_local": "06:30", "block_min": 70,
        }
        created = client.post("/api/flights?at=2027-06-15T03:00:00Z", json=payload)
        assert created.status_code == 200, created.text
        fid = created.json()["flight"]["id"]
        # Mid-flight (past ETD, before ETA + 90min grace) the flight is live; changing its ETD
        # must not be rejected by its own live-floor record.
        r = client.patch(
            f"/api/flights/{fid}?at=2027-06-15T05:00:00Z",
            json={"date": "2027-06-15", "etd_local": "07:10", "block_min": 70, "notes": "Amended live"},
        )
        assert r.status_code == 200, r.text
        f = r.json()["flight"]
        assert f["notes"] == "Amended live"
        assert f["filed_etd_local"] == "07:10"


def test_mobile_map_reuses_plane_markers_between_polls():
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "state.mapMarkers.clearLayers();" not in js
    assert "mapMarkerCache" in js and "marker.setLatLng(pos)" in js


def test_close_behavior_has_its_own_save_button():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    assert 'id="settings-save-close-behavior"' in html
    assert "Close behavior saved: minimize to tray" in js


def test_simbrief_filing_time_can_be_entered_as_zulu():
    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as client:
        payload = {
            "aircraft": "HB-JBF",
            "flight_number": "LX1317",
            "origin": "LSZH",
            "dest": "EETN",
            "date": "2026-12-24",
            "etd_local": "14:47",
            "etd_is_zulu": True,
            "block_min": 150,
        }
        res = client.post("/api/flights?at=2026-12-24T10:00:00Z", json=payload)
        assert res.status_code == 200, res.text
        flight = res.json()["flight"]
        assert flight["filed_etd_utc"] == "2026-12-24T14:47:00Z"
        assert flight["etd_utc"] == "2026-12-24T14:47:00Z"
        assert flight["etd_local"] == "15:47"  # Zurich local in December (UTC+1)
        from urllib.parse import parse_qs, urlparse
        q = parse_qs(urlparse(flight["simbrief_url"]).query)
        assert q["deph"] == ["14"] and q["depm"] == ["47"]


def test_phone_snapshot_pulls_cloud_flights_and_shows_other_pilots_trails():
    mobile = Path("app/services/mobile.py").read_text(encoding="utf-8")
    cloud = Path("app/services/cloud.py").read_text(encoding="utf-8")
    app_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    desktop_js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert "cloud_service.pull(pull_conn, include_flights=True)" in mobile
    assert "_record_remote_trail" in cloud and "INSERT INTO track_snapshot" in cloud
    assert "if (trailPts.length > 1) {" in app_js
    assert "mapTipPair" in desktop_js and "fmapTipCycle" in css
    assert "etd_is_zulu: true" in desktop_js


def test_window_mode_setting_and_desktop_uses_it():
    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as client:
        saved = client.patch("/api/settings", json={"window_mode": "windowed"})
        assert saved.status_code == 200
        assert saved.json()["values"]["window_mode"] == "windowed"
        saved = client.patch("/api/settings", json={"window_mode": "fullscreen"})
        assert saved.status_code == 200
        assert saved.json()["values"]["window_mode"] == "fullscreen"
        saved = client.patch("/api/settings", json={"window_mode": "fullscreen_nobar"})
        assert saved.status_code == 200
        assert saved.json()["values"]["window_mode"] == "fullscreen_nobar"
        saved = client.patch("/api/settings", json={"window_mode": "fullscreen"})
        assert saved.status_code == 200
        assert client.patch("/api/settings", json={"window_mode": "bogus"}).status_code == 422
    desktop = Path("desktop.py").read_text(encoding="utf-8")
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    assert "_window_mode_setting" in desktop and "maximized=maximized" in desktop and "fullscreen=fullscreen" in desktop
    assert 'id="settings-window-mode"' in html and 'id="settings-save-window-mode"' in html
    assert "applyWindowModeLive" in js


def test_overnight_return_flight_does_not_inherit_previous_day_delay():
    from fastapi.testclient import TestClient
    from app.db import session
    from app.main import app

    with TestClient(app) as client:
        outbound = {
            "aircraft": "HB-JBA", "flight_number": "LX2100", "origin": "LSZH", "dest": "EDDB",
            "date": "2027-06-15", "etd_local": "06:30", "block_min": 70,
        }
        r = client.post("/api/flights?at=2027-06-15T03:00:00Z", json=outbound)
        assert r.status_code == 200, r.text
        out_id = r.json()["flight"]["id"]
        back = {
            "aircraft": "HB-JBA", "flight_number": "LX2101", "origin": "EDDB", "dest": "LSZH",
            "date": "2027-06-16", "etd_local": "08:45", "block_min": 70,
        }
        r = client.post("/api/flights?at=2027-06-15T03:00:00Z", json=back)
        assert r.status_code == 200, r.text
        back_id = r.json()["flight"]["id"]
        assert r.json()["flight"]["filed_etd_utc"] == "2027-06-16T06:45:00Z"
        # Previous day's outbound lands 45 minutes late -> must NOT delay tomorrow's return.
        with session() as conn:
            conn.execute(
                "UPDATE flight SET actual_out_utc = ?, actual_off_utc = ?, actual_on_utc = ?, "
                "actual_in_utc = ?, track_status = 'in_block' WHERE id = ?",
                ("2027-06-15T04:35:00Z", "2027-06-15T04:45:00Z",
                 "2027-06-15T06:15:00Z", "2027-06-15T06:25:00Z", out_id),
            )
            conn.commit()
        r = client.patch(f"/api/flights/{back_id}?at=2027-06-15T03:00:00Z", json={"notes": "overnight check"})
        assert r.status_code == 200, r.text
        f = r.json()["flight"]
        assert f["filed_etd_utc"] == "2027-06-16T06:45:00Z"
        assert f["etd_utc"] == "2027-06-16T06:45:00Z"
        assert f["recalc_note"] is None
        assert f["turn"]["auto_return_turn"] is False


def test_no_turnaround_anticipation_without_return_and_prompt_files_return():
    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as client:
        out = {
            "aircraft": "HB-JBA", "flight_number": "LX2100", "origin": "LSZH", "dest": "EDDB",
            "date": "2027-06-15", "etd_local": "04:30", "etd_is_zulu": True, "block_min": 70,
        }
        r = client.post("/api/flights?at=2027-06-15T03:00:00Z", json=out)
        assert r.status_code == 200, r.text
        outbound = r.json()["flight"]
        assert outbound["full_stop"] is False
        # Mark full stop, then file the real return leg on the same aircraft: it clears full stop.
        r = client.patch(f"/api/flights/{outbound['id']}?at=2027-06-15T03:00:00Z", json={"full_stop": True})
        assert r.status_code == 200 and r.json()["flight"]["full_stop"] is True
        back = {
            "aircraft": "HB-JBA", "flight_number": "LX2101", "origin": "EDDB", "dest": "LSZH",
            "date": "2027-06-15", "etd_local": "06:45", "etd_is_zulu": True, "block_min": 70,
        }
        r = client.post("/api/flights?at=2027-06-15T03:00:00Z", json=back)
        assert r.status_code == 200, r.text
        after = client.get(f"/api/flights/{outbound['id']}?at=2027-06-15T03:00:00Z").json()
        assert after["full_stop"] is False
        assert after["arrival_briefing"]["turnaround_plan"]["basis"]["next_flight_number"] == "LX2101"
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    assert 'data-turn-choice="file_return"' in html
    assert "No return / next flight filed" in js and "function startReturnFlight" in js
    assert "Will you do a turnaround and fly a return/next flight" not in js


def test_install_update_button_is_in_settings_not_topbar():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    assert 'id="settings-install-update"' in html
    assert 'id="update-pill"' not in html
    assert "$('#settings-install-update')?.addEventListener('click', installUpdate)" in js


def test_stale_cloud_pull_cannot_undo_a_local_cancellation():
    from fastapi.testclient import TestClient
    from app.db import row, session
    from app.main import app
    from app.services import cloud

    with TestClient(app) as client:
        payload = {
            "aircraft": "HB-JBA", "flight_number": "LX1022", "origin": "LSZH", "dest": "EDDB",
            "date": "2027-06-15", "etd_local": "04:30", "etd_is_zulu": True, "block_min": 70,
        }
        r = client.post("/api/flights?at=2027-06-15T03:00:00Z", json=payload)
        assert r.status_code == 200, r.text
        fid = r.json()["flight"]["id"]
        with session() as conn:
            cloud_id = row(conn, "SELECT cloud_id FROM flight WHERE id = ?", (fid,))["cloud_id"]
            conn.execute(
                "UPDATE flight SET simbrief_params_json = ?, updated_at = ? WHERE id = ?",
                ('{"_cancelled": "1"}', "2027-06-15T05:00:00Z", fid),
            )
            conn.commit()
            stale_remote = [{
                "id": cloud_id, "aircraft_reg": "HB-JBA", "owner_id": None, "owner_name": None,
                "flight_number": "LX1022", "callsign": "SWR1022",
                "origin_icao": "LSZH", "dest_icao": "EDDB", "block_min": 70,
                "filed_etd_utc": "2027-06-15T04:30:00Z", "etd_utc": "2027-06-15T04:30:00Z",
                "eta_utc": "2027-06-15T05:40:00Z", "simbrief_params_json": "{}",
                "created_at": "2027-06-15T03:00:00Z", "updated_at": "2027-06-15T04:00:00Z",
            }]
            cloud._apply_remote_flights(conn, stale_remote)
            conn.commit()
            after = row(conn, "SELECT simbrief_params_json, updated_at FROM flight WHERE id = ?", (fid,))
            assert "_cancelled" in (after["simbrief_params_json"] or "")
    cloud_src = Path("app/services/cloud.py").read_text(encoding="utf-8")
    assert "WHERE f.owner_id IS NULL OR f.owner_id = ?" in cloud_src


def test_filing_overlay_redirect_and_simbrief_reg_ignored():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    sb = Path("app/services/simbrief.py").read_text(encoding="utf-8")
    assert 'id="filing-overlay"' in html and "filingPlaneSpin" in css
    assert "showFilingOverlay" in js and "hideFilingOverlay" in js
    # Both manual filing and imported filing redirect to My flight.
    assert "state.myFlightId = flight.id;\n    const host = $('#myflight-page');" in js
    assert "setTab('myschedule');" not in js.split("async function submitFlight")[1].split("async function removeFlight")[0]
    assert "preferredPreviewAirframe" in js
    assert 'put_extra("fin"' not in sb and 'put_extra("hexcode"' not in sb


def test_off_blocks_movement_timestamp_is_pinned_and_not_repainted_every_second():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    assert "offBlockSeen" in js
    assert "Never use the live-updating tracker timestamp" in js


def test_no_early_state_and_forecast_climb_guard():
    flights = Path("app/services/flights.py").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    mobile_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert 'code, label = "early", "EARLY"' not in flights
    assert "EARLY only applies" not in flights
    assert "initialClimb" in js
    assert "initial_climb" in Path("app/services/mobile.py").read_text(encoding="utf-8")
    assert "'early'" not in js.split("function timingTone")[1].split("function timingCodeForDelay")[0]
    assert "early: " not in mobile_js.split("const TIMING_COLORS")[1].split("};")[0]


def test_phone_map_never_teleports_to_origin_when_trail_exists_and_fast_refresh():
    mobile_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "keep the plane at the" in mobile_js and "lastTrail" in mobile_js
    worker = Path("app/services/mobile.py").read_text(encoding="utf-8")
    assert "pull_every = CLOUD_PULL_SECONDS" in worker
    assert "cloud_service.LIVE_FRIEND_PULL_INTERVAL_SEC" in worker
    main = Path("app/main.py").read_text(encoding="utf-8")
    assert "LIVE_FRIEND_PULL_INTERVAL_SEC" in main and "has_live_friend_flight" in main
    cloud = Path("app/services/cloud.py").read_text(encoding="utf-8")
    assert "_strip_deboarding_params" in cloud and "_params_with_deboarding" in cloud
    assert "Never force-complete a friend's flight that" in cloud


def test_local_gsx_never_touches_friends_shared_flight_and_map_fallback():
    svc = Path("app/tracking/service.py").read_text(encoding="utf-8")
    assert "never let our local stand/deboarding state" in svc
    assert "owner_id = ?" in svc
    assert "cloud_user_id" in svc


def test_local_tracker_only_matches_own_flights():
    svc = Path("app/tracking/service.py").read_text(encoding="utf-8")
    assert "Friends' flights arrive through cloud sync, not our local tracker." in svc
    assert "SELECT * FROM flight WHERE aircraft_id = ? {owner_sql}" in svc


def test_completed_flights_sorted_newest_first_across_all_pilots():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    mobile_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "function compareRecentPast" in js and "function compareRecentPast" in mobile_js
    assert "t.in_utc, t.on_utc, f?.eta_utc" in js
    assert "t.in_utc, t.on_utc, f && f.eta_utc" in mobile_js
    # Past flights ignore the own-flight priority and sort purely by recency.
    assert "if (ra >= 2) return compareRecentPast(a, b);" in js


def test_fullscreen_no_bar_window_mode():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    desktop = Path("desktop.py").read_text(encoding="utf-8")
    assert 'value="fullscreen_nobar">Fullscreen no bar</option>' in html
    assert "normalizeWindowMode" in js and "set_window_mode" in js
    assert "def set_window_mode" in desktop and "toggle_fullscreen" in desktop
    assert 'fullscreen=fullscreen' in desktop


def test_desktop_follow_button_map_lock_and_phone_follow_sync():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    mobile_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    mobile_py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    main_py = Path("app/main.py").read_text(encoding="utf-8")
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    assert 'data-map-follow=' in js and 'toggleFollowFlight' in js
    assert 'Follow' in js and 'LOCK' not in js.split('function toggleFollowFlight')[1][:400].upper() or 'Following' in js
    assert 'LIVE_MAP.flights = [];' in js  # welcome map is static destination history, no live follow lock
    assert 'follow_flight_id' in mobile_py and 'follow_flight_id' in main_py
    assert 'followed_id' in mobile_py and 'Followed flights' in mobile_py
    assert 'syncDesktopFollow' in mobile_js and 'snap.follow_flight_id' in mobile_js


def test_descent_requires_stable_trend_and_map_status_pill_cycles():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    mobile_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "const sustainedDescent = trend === 'descent';" in js
    assert "const sustainedDescent = trend === 'descent';" in mobile_js
    assert "vs < -400" not in js and "vs < -400" not in mobile_js
    assert "TOD passed" in js and "descent in progress" not in js
    # Phone map card uses the same cycling ON TIME <-> white phase/status pill.
    seg = mobile_js.split("function mapCardHtml")[1].split("function updateMobileMap")[0]
    assert "statusTimingPill(f)" in seg
    assert '<span class="chip live">LIVE</span>' not in seg


def test_latest_news_push_notification_rule():
    py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    assert "def _collect_new_news" in py
    assert '"kind": "news"' in py and '"title": f"{source} news"' in py
    assert "fresh_news" in py and "news_service.refresh(client)" in py


def test_mobile_relay_works_with_signed_in_pilot_without_service_key(monkeypatch):
    from app import config
    from app.services import mobile

    monkeypatch.setattr(config, "SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setattr(config, "SUPABASE_ANON_KEY", "anon-key")
    monkeypatch.setattr(config, "SUPABASE_SERVICE_ROLE_KEY", "")
    assert mobile.enabled() is True
    assert mobile.relay_configured(conn=None) is True
    py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    assert "cloud_service._ensure_token(auth_conn)" in py
    assert "_set_relay_auth(config.SUPABASE_ANON_KEY, pilot_token)" in py


def test_welcome_map_has_no_all_active_filter():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    assert 'data-map-source="all"' not in html
    assert 'data-map-source="live"' not in html
    assert 'aria-label="Flight status"' not in html


def test_follow_live_notification_keeps_updating_with_progress_and_altitude():
    java = Path("android/app/src/main/java/com/swissdispatch/mobile/RelayService.java").read_text(encoding="utf-8")
    seg = java.split("static void updateFollowNotification")[1].split("// ---------- state processing")[0]
    assert "+ \"|\" + pct + \"|\" + altStep + \"|\" + gsStep" in seg
    assert "now - lastPost >= 15000L" in seg
    assert "NM left" in seg


def test_welcome_hero_rule_is_grey_white_and_longer():
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    seg = css.split(".hero-rule {")[1].split("}")[0]
    assert "width: 300px" in seg
    assert "rgba(225, 229, 235, 0.42)" in seg
    assert "height: 1.5px" in seg
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    assert "/static/style.css?v=1801" in html
    assert "var(--red)" not in seg


def test_question_mark_mojibake_and_faster_desktop_polling():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    mobile_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    main_py = Path("app/main.py").read_text(encoding="utf-8")
    assert "24-hour clock ? SimBrief" not in js and "24-hour clock ? SimBrief" not in html
    assert "CANCELLED ? VIEW ONLY" not in js
    assert "join(' ? ')" not in js and "join(' ? ')" not in mobile_js
    assert "HDG ${String(Math.round(hdg) % 360).padStart(3, '0')}\u00b0" in js
    assert ".join(' \u00b7 ')" in js
    assert "livePollingActive() ? 2000 : 60000" in js
    assert "Only poll the tracker for aircraft with a relevant live/near flight" in main_py


def test_follow_notification_uses_touchdown_remaining_like_desktop():
    java = Path("android/app/src/main/java/com/swissdispatch/mobile/RelayService.java").read_text(encoding="utf-8")
    seg = java.split("static void updateFollowNotification")[1].split("// ---------- state processing")[0]
    assert 'fc.optDouble("landingMs"' in seg
    assert "followRemaining(showMs, now)" in seg
    assert "hhmmLocal(showMs, destTz)" in seg
    assert "scheduleNextPoll(0L)" in java and "private long nextPollDelaySeconds()" in java


def test_hero_follow_removed_but_map_follow_and_sync_kept():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    main_py = Path("app/main.py").read_text(encoding="utf-8")
    mobile_py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    assert 'id="hero-follow-btn"' not in html
    assert "syncHeroFollowButton" not in js and ".hero-follow-btn" not in css
    assert "data-map-follow" in js and "toggleFollowFlight" in js
    assert '"follow_flight_id": followed_id' in main_py
    assert "if not current:" in mobile_py


def test_background_polling_and_cloud_push_while_minimized():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    assert "if (!state.appStarted || state.polling) return;" in js
    assert "livePollingActive() ? 2000 : 60000" in js
    assert "No desktop polling at all while the window is hidden/minimised" in js
    assert "return events" in py
    assert "Push own-flight position/actual changes to the shared cloud" in py
    assert "cloud_service.push_flights(push_conn)" in py


def test_pairing_code_uppercase_easy_and_case_insensitive_phone():
    py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    html = Path("docs/mobile/index.html").read_text(encoding="utf-8")
    assert "PAIR_ALPHABET = \"ABCDEFGHJKLMNPQRSTUVWXYZ23456789\"" in py
    assert "PAIR_CODE_LEN = 8" in py
    assert "def _new_pair_token" in py
    assert "pairCodeCandidates" in js and "raw.toUpperCase()" in js
    assert ".toUpperCase().replace(/[^A-Z0-9]/g, '')" in js
    assert "text-transform:uppercase" in html


def test_pairing_qr_has_white_background_and_quiet_zone():
    py = Path("app/main.py").read_text(encoding="utf-8")
    assert "ERROR_CORRECT_Q" in py and "border=4" in py
    assert 'rect width="100%" height="100%" fill="#ffffff"' in py
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "Relay configured" in js


def test_landing_fpm_volanta_time_gates_auto_complete_and_alerts_split():
    py_recap = Path("app/services/recap.py").read_text(encoding="utf-8")
    py_flights = Path("app/services/flights.py").read_text(encoding="utf-8")
    py_main = Path("app/main.py").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    mobile_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "_LANDING_METRICS_CACHE" in py_recap
    assert '"landing_fpm": landing_metrics.get("fpm")' in py_flights
    assert "f.landing_fpm != null" in js
    assert "actual_in_utc >= ?" in py_main and "recent_in" in py_main
    assert "auto_complete_due" in py_flights and "maybePromptAutoComplete" in js
    assert 'id="auto-complete-modal"' in html
    assert ".cd-gates" in css and "font-size: 19px" in css and ".fr-more-gates" in css
    assert "notifPushCard" not in mobile_js and "alarmPushCard" in mobile_js
    assert "Notifications and Alarm settings" in mobile_js


def test_phone_auto_retries_after_login():
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "for (let i = 0; i < 6; i += 1)" in js
    assert "Connecting to your desktop" in js
    assert "startPolling();" in js


def test_empty_supabase_env_falls_back_to_project_defaults():
    src = Path("app/config.py").read_text(encoding="utf-8")
    assert "Empty lines from a copied .env.example must not override built-in defaults" in src
    assert "if not value:" in src


def test_automatic_account_relay_pairing():
    py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    desktop_js = Path("app/static/app.js").read_text(encoding="utf-8")
    assert "def relay_token(conn)" in py
    assert "auto_account" in py
    assert "Using your signed-in pilot account" in js
    assert "const uid = ownUid ? String(ownUid() || '').trim() : '';" in js
    assert "mobile-fieldset" not in desktop_js
    assert "loadMobileInfo" not in desktop_js


def test_automatic_connect_no_qr_or_manual_code():
    desktop = Path("app/static/index.html").read_text(encoding="utf-8")
    phone = Path("docs/mobile/index.html").read_text(encoding="utf-8")
    mobile_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert 'id="mobile-pair-qr"' not in desktop
    assert 'id="mobile-pair-code"' not in desktop and 'id="mobile-pair-link"' not in desktop
    assert 'id="mobile-fieldset"' not in desktop and 'Mobile companion' not in desktop
    assert 'loadMobileInfo' not in mobile_js
    assert 'id="pair-scan-btn"' not in phone and 'id="pair-code"' not in phone
    assert "jsQR" not in phone
    assert "waiting for the desktop swiss dispatch app" in mobile_js.lower()
    assert "pair-retry-btn" in mobile_js


def test_anonymous_supabase_mobile_relay_fallback_and_policies():
    sql = Path("supabase/schema.sql").read_text(encoding="utf-8")
    py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    assert 'create policy "mobile relay anon read"' in sql
    assert "grant select, insert, update, delete on public.flight_events to anon;" in sql
    assert "Anonymous mobile relay fallback" in py
    assert "_set_relay_auth(config.SUPABASE_ANON_KEY, config.SUPABASE_ANON_KEY)" in py


def test_cycle_does_not_shadow_relay_token_helper():
    py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    cycle = py.split("async def _cycle")[1].split("async def _worker_loop")[0]
    assert "relay_token = " not in cycle
    assert "pilot_token" in cycle
    assert "token = relay_token(conn)" in cycle
    assert "token = relay_token(conn)" in py.split("async def send_test_push")[1]


def test_native_test_notification_via_snapshot():
    py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "TEST_PUSH_KEY" in py and '"test_push": test_push,' in py
    assert "(now - tp_at).total_seconds() > 600" in py
    assert "Test notification queued for the phone app" in py
    assert "function maybeFireTestPush" in js and "AndroidAlarm?.testNotification" in js


def test_phone_strict_account_isolation_and_device_presence():
    py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "CLIENT_KIND_PREFIX" in py and "_fetch_client_count" in py
    assert "mobile_client_" in js and "registerClientPresence" in js
    assert "ONLY the signed-in pilot's own account id" in js
    assert "Hard account isolation" in js and "owner !== mine" in js


def test_device_count_dedupes_same_phone_and_presence_has_inflight_guard():
    py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "active_devices: set[str]" in py and "count = len(active_devices)" in py
    assert "presenceBusy" in js


def test_phone_presence_cleans_duplicate_rows():
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    seg = js.split("async function registerClientPresence")[1].split("function snapshotRenderKey")[0]
    assert "select=id&limit=10" in seg
    assert "Remove duplicate presence rows" in seg
    assert "method: 'DELETE'" in seg


def test_profile_photo_row_rekeys_to_account_and_phone_retries_until_read():
    py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert 'marker = f"{kind}|{profile_hash}"' in py
    assert "set_setting(conn, PROFILE_HASH_KEY, marker)" in py
    assert "profileStale" in js and "if (profileStale) await fetchProfileDetail()" in js
    seg = js.split("async function fetchProfileDetail")[1].split("function ownFlights")[0]
    assert "Only remember the hash once the matching profile row was actually read" in seg
    assert "state.profileDetail = detail;\n            // Only remember" in seg


def test_phone_test_push_one_shot_and_old_signals_expire():
    py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "TEST_PUSH_KEY" in py and "> 600" in py
    seg = js.split("function maybeFireTestPush")[1].split("async function registerClientPresence")[0]
    assert "lx_mobile_test_push_seen_v1" in js
    assert "localStorage.getItem(LS.testPush)" in seg
    assert "localStorage.setItem(LS.testPush, tid)" in seg
    assert "First launch" in seg or "first launch" in seg


def test_notifications_tab_cleanup_and_alarm_tab_has_all_alarm_settings():
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "notifPushCard" not in js
    assert "alerts-overview" not in js
    assert "Send test notification" not in js
    assert "Allow Android notifications" not in js
    assert "notificationsPage = `" in js and "soundCard" in js
    alarm = js.split("const alarmPage = `")[1].split("const soundCard")[0]
    for needle in ["choose-alarm-sound", "snooze_min", "snooze_max", "puzzle_level",
                   "test-tod-alarm", "TOD wake-up alarm", "TOD heads-up", "Puzzle to stop alarm", "Vibration"]:
        assert needle in alarm, needle
    assert "Alarm permissions" in js


def test_android_notification_sounds_are_per_notification_only():
    relay = Path("android/app/src/main/java/com/swissdispatch/mobile/RelayService.java").read_text(encoding="utf-8")
    sounds = Path("android/app/src/main/java/com/swissdispatch/mobile/NotificationSettingsActivity.java").read_text(encoding="utf-8")
    main = Path("android/app/src/main/java/com/swissdispatch/mobile/MainActivity.java").read_text(encoding="utf-8")
    alarm = Path("android/app/src/main/java/com/swissdispatch/mobile/AlarmReceiver.java").read_text(encoding="utf-8")
    assert "SOUND_KEYS" in relay and "channelForType" in relay and "soundUriForType" in relay
    for t in ["gate", "landing", "departure", "tod10", "boarding", "takeoff", "delay", "aircraft", "idle", "digest"]:
        assert ('"' + t + '"') in relay
    assert "sendAlert(opKey, title, body, kind)" in relay
    assert 'channelForType(ctx, "departure")' in alarm
    # Native sounds screen must ONLY choose sounds: no alarm section/toggles/test buttons.
    assert '"sound_" + key + "_uri"' in sounds
    assert "TOD alarm ringtone" not in sounds
    assert "TOD wake-up alarm" not in sounds
    assert "Snooze duration" not in sounds
    assert "Puzzle to stop alarm" not in sounds
    assert "Send test flight notification" not in sounds
    assert "Show notification types" not in sounds
    # Web Alarm tab bridge support.
    assert "public void pickSound" in main and "getSoundLabels" in main and "testAlarm" in main
    assert '"puzzle_level"' in main and '"snooze_min"' in main and '"snooze_max"' in main


def test_phone_empty_welcome_messages_and_lx_dispatch_brand():
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    html = Path("docs/mobile/index.html").read_text(encoding="utf-8")
    css = Path("docs/mobile/style.css").read_text(encoding="utf-8")
    assert "EMPTY_WELCOME_MESSAGES" in js and "Ready to fly? Time to go!" in js
    assert "File or import a flight on the desktop Flight Plan tab" not in js
    # Phone top-left corner matches the PC top bar: official SWISS logo + Dispatch wordmark.
    assert 'class="brand-logo"' in html and '../assets/swiss-logo-official.svg' in html
    assert '<div class="brand-text"><h1>Dispatch</h1></div>' in html
    assert ".topbar .brand-text" in css and ".topbar .brand h1" in css
    assert "brand-dispatch" not in html


def test_live_timetable_includes_edelweiss_and_helvetic_with_carrier_filters():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    py = Path("app/services/zurich_board.py").read_text(encoding="utf-8")
    assert 'id="zrh-carrier-filters"' in html
    for needle in ["data-zrh-carrier", "carrierCounts", "'WK'", "'2L'", "zrhBoardCarrier"]:
        assert needle in js, needle
    assert ".zrh-carrier-filter" in css
    assert "CARRIER_ALIASES" in py and '"EDW": "WK"' in py and '"OAW": "2L"' in py
    assert 'CARRIER_DISPLAY' in py and '"2L": "Helvetic"' in py


def test_fleet_page_top_stats_bubbles_removed_and_profile_bubbles_removed():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert 'id="fleet-summary"' not in html
    assert "summaryEl" not in js and "fleetStats" not in js
    assert "airframe-quick" not in js
    assert "padding: 2px 0;" in css  # flat airframe spec grid, no bubble cards


def test_airframe_profile_fills_first_flight_and_missing_details():
    py = Path("app/services/airframes.py").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    assert "PLANELOGGER_URL" in py and "_fetch_planelogger" in py
    assert "_planelogger_date" in py
    assert '"first_flight", "msn", "model", "line_number"' in py
    assert "missing_first_flight" in py and "not _fresh_enough(local, now, 1)" in py
    assert "function airframeNeedsHydration" in js
    assert "airframeNeedsHydration(ac)" in js


def test_landing_g_integrated_in_desktop_and_phone_more_info():
    desktop = Path("app/static/app.js").read_text(encoding="utf-8")
    phone = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    assert "landingG = null" in desktop and "LANDING G" in desktop
    assert "mapMoreInfoHtml(f, ac, landingFpm, open.more === true, f.landing_g)" in desktop
    # The shared flight card builder takes the drop-down state as a parameter (Home map + Live map tab).
    assert "mapMoreInfoHtml(f, ac, landingFpm, dropOpen?.more === true, f.landing_g)" in desktop
    assert "const selectedHtml = liveMapCardHtml(a, LIVE_MAP.dropOpen);" in desktop
    assert "landing_g" in phone and "LANDING G" in phone and "landToFixed" not in phone
    assert 'heavy["landing_g"] = metrics["g"]' in py
    assert 'if metrics.get("fpm") is None:' in py


def test_recap_chart_uses_full_flight_window_for_friends_and_own_flights():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    seg = js.split("function recapChartSvg")[1].split("function renderRecapPage")[0]
    assert "domainStart" in seg and "domainEnd" in seg
    assert "Math.min(domainStart, pts[0].ms)" in seg
    assert "Math.max(domainEnd, pts[pts.length - 1].ms)" in seg
    assert "too zoomed" in seg


def test_next_update_welcome_cleanup_idle_animation_news_and_hero_panels():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert "hero-eyebrow" not in html
    assert 'data-goto="flightplan">Import / file flight' not in html
    assert 'data-goto="fleet">View fleet' not in html
    assert "TODAY_IDLE_LINES" in js and "todayIdleHtml" in js and "Ready to fly? Time to go!" in js
    assert "todayIdleCycle" in css and "today-idle-line" in css
    assert "data-home-news-dot" in js and "function selectHomeNews" in js
    assert "home-news-dot" in css and ".home-news { min-width: 0; max-width: none; width: auto;" in css
    assert "state.heroCycleIndex = 1" in js and "clearInterval(state.heroCycleTimer)" in js


def test_next_update_home_weather_section_clean_and_fades():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert 'id="home-weather-card"' in html and 'id="hw-city-tabs"' in html
    assert "homeWeatherLine" in js and "Cold weather today! Make sure to grab a cup of hot chocolate" in js
    assert "HOME_WEATHER_LINE_SETS" in js and "rain_cold" in js and "freezing" in js and "snow_mild" in js
    assert "HOME_WEATHER_CITIES" in js and "LSZH" in js and "LSGG" in js
    assert "setInterval" in js and "renderHomeWeather" in js
    assert "hwFadeIn" in css and ".home-weather {" in css
    seg = js.split("function renderHomeWeather")[1].split("\nfunction renderHome() {")[0]
    assert "weatherBoardHtml" not in seg and "METAR via" not in seg and "raw" not in seg.lower()


def test_next_update_welcome_destination_map_and_myflight_route_only():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert "Destination map" in html and "Where we have flown" in html
    assert 'id="map-gear-btn"' not in html and 'id="map-menu"' not in html
    for needle in ["welcomeRouteData", "WELCOME_BASES", "welcomeRouteArc", "#e60005", "drawWelcomeTimezoneGrid", "welcomeRouteTooltipHtml", "data-welcome-flight"]:
        assert needle in js, needle
    assert "drawWelcomeCityWeather" not in js and "ensureWelcomeCityWeather" not in js
    assert "#cfd4da" in js and "#E60005" in js and "airport-tip" in js
    assert "showTimezones: false" in js
    assert "welcome-map-side" not in html and "function renderWelcomeMapSide" not in js
    assert "airport-map-tip" in js and "airport-map-name" in js and "airport-map-codes" in js and "airport-map-icon" in js
    assert "mapAirportWeatherBody" not in js and "apt-wx-cycle" not in js
    assert ".leaflet-tooltip.airport-tip::after" in css and ".airport-map-name" in css and ".airport-map-icon" in css
    assert "openFlightRecap(fid, 'home')" in js
    assert "worldCopyJump: true" in js and "zoomAnimation: false" not in js.split("function ensureFlightMap")[1][:1200]
    assert "LIVE_MAP.flights = [];" in js
    seg = js.split("function updateMyFlightRouteMap")[1].split("function loadFlightRecap")[0]
    assert "drawMyFlightTrail(f)" not in seg
    assert "ensureFlightMapTrail" not in seg
    assert "MF_TRAIL_LAYER.clearLayers()" in seg


def test_next_update_mobile_time_mode_and_desktop_identical_profile_card():
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    css = Path("docs/mobile/style.css").read_text(encoding="utf-8")
    html = Path("docs/mobile/index.html").read_text(encoding="utf-8")
    assert "timeMode" in js and "timeModeToggleHtml" in js and 'data-time-mode="zulu"' in js
    assert "flightTimePair" in js and "Zulu (UTC)" in js
    assert ".time-mode-row" in css
    seg = js.split("function renderProfileModal")[1].split("function openProfileModal")[0]
    for needle in ["id-card", "idf-head", "id-face id-front", "id-face id-back", "idf-mrz", "idb-mag", "SWISS pilot identity card"]:
        assert needle in seg, needle
    assert ".id-card {" in css and ".idf-deco" in css and "idb-mag" in css
    assert "../assets/swiss-logo-official.svg" in seg and Path("docs/assets/swiss-logo-official.svg").exists()
    assert Path("docs/assets/id-card-pattern.svg").exists()


def test_next_update_video_fleet_profile_image_and_feature_idea_docs():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert 'id="hero-video"' in html and "welcome_video_url" in js and "welcome-hero.mp4" in Path("app/main.py").read_text(encoding="utf-8")
    assert "initWelcomeVideo" in js and "heroKenBurns" in css
    seg = js.split("function renderAirframeProfile")[1].split("function switchAirframeTab")[0]
    assert seg.index("${airframePhotoHtml(ac, { editable: true })}") < seg.index('<nav class="airframe-tabs"')
    # Clean sectioned profile: overview, maintenance checks and fleet settings panels.
    assert 'data-airframe-panel="overview"' in seg and 'data-airframe-panel="checks"' in seg and 'data-airframe-panel="settings"' in seg
    assert 'id="airframe-checks"' in seg and 'id="airframe-profile-form"' in seg
    assert "switchAirframeTab(" in js
    assert ".airframe-hero .airframe-photo img { object-fit: cover; object-position: center; }" in css
    assert "object-fit: cover" in css.split(".airframe-photo img {")[1].split("}")[0]
    assert "newsReadMinutes" in js
    assert Path("docs/FEATURE_IDEAS_BOARDING_PASS_FLIGHT_BIDS.md").exists()


def test_phone_mojibake_clean_and_review_page_layout():
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    css = Path("docs/mobile/style.css").read_text(encoding="utf-8")
    html = Path("docs/mobile/index.html").read_text(encoding="utf-8")
    # No corrupted interrogation-point separators in user-visible phone text.
    for bad in ["Pilot ? Flight Dispatch", "SWISS Dispatch ? Crew ID", "LT ? ", "ZRH ? ", "GVA ? ", " ? ${esc("]:
        assert bad not in js, bad
    assert "Pilot \\u00b7 Flight Dispatch" in js or ("Pilot " + chr(183) + " Flight Dispatch") in js
    # Flight rows + completed review + full-width photos.
    for needle in ["fr-row-route", "fr-row-line", "renderFlightReviewPage", "review-page", "rev-photo", "flightStatusChip(f)"]:
        assert needle in js, needle
    assert "f.status === 'completed'" in js and "renderFlightReviewPage(f)" in js
    assert ".review-page" in css and ".rev-photo { position: relative; margin: 0 -14px;" in css
    assert ".detail-photo-wide img" in css and "aspect-ratio: 16 / 9" in css
    assert ".rev-section { border-top: 1px solid var(--line);" in css
    assert ".fr-row-route { display: grid;" in css


def test_mobile_snapshot_has_completed_review_data_and_conn_stability():
    py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    for needle in ['"distance_nm": f.get("distance_nm")', '"fuel_burn_kg": f.get("fuel_burn_kg")', '"waypoints": [', 'if sf.get("status") == "live" or landed:']:
        assert needle in py, needle
    assert "await _publish_state(client, token, snapshot)" in py
    assert py.index("await _publish_state(client, token, snapshot)") < py.index("await _publish_profile(client, token, profile_full, profile_hash)")
    assert "let refreshPromise = null" in js and "if (refreshPromise) return refreshPromise;" in js
    assert "cache: 'no-store'" in js and "new AbortController()" in js and "if (retry && method === 'GET')" in js


def test_pc_flights_dropdown_tracker_pill_and_welcome_map_refinements():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert 'id="chain-status-select"' in js and 'chain-status-drop' in css
    assert 'data-chain-status="${key}"' not in js.split("function renderChain")[1][:4000]
    assert 'id="chain-status-select"' in js and "ev.target.id === 'chain-status-select'" in js
    assert "tracker-pill-logo" in js and "tracker-elevatex.png" in js and "tracker-volanta.png" in js
    assert Path("app/static/tracker-elevatex.png").exists() and Path("app/static/tracker-volanta.png").exists()
    assert ".welcome-route-card" in css and ".wrt-flight" in css
    assert "welcomeRouteTooltipHtml" in js and "bindTooltip(welcomeRouteTooltipHtml(r)" not in js
    assert 'id="welcome-route-modal"' in html and "openWelcomeRouteModal(r)" in js
    # Hovering a route shows the ElevateX-style route card and turns that line red.
    assert "function welcomeRouteHoverHtml" in js and "bindTooltip(welcomeRouteHoverHtml(r)" in js
    assert "welcome-route-hover-tip" in js and ".wrh {" in css and ".wrh-stats" in css
    assert "color: '#ff2d2d'" in js and "line.on('mouseover'" in js and "line.on('mouseout'" in js
    assert "Click to show these flights" in js and "toLocaleString('en-US')" in js
    assert "function welcomeRouteArc" in js and "welcomeRouteArc(r.base.lat, r.base.lon, r.dest.lat, r.dest.lon, 64)" in js
    assert "const ctrlLat = (lat1 + lat2) / 2 + py * lift;" in js
    assert "interactive: true" in js.split("function drawWelcomeRoutesMap")[1][:2000]


def test_phone_welcome_hero_uses_muted_video():
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    css = Path("docs/mobile/style.css").read_text(encoding="utf-8")
    assert 'class="hero-bg-video" autoplay muted loop playsinline' in js
    assert '../assets/welcome-hero.mp4' in js
    assert ".welcome-hero .hero-bg-video" in css and "object-fit: cover" in css
    assert Path("docs/assets/welcome-hero.mp4").exists()

def test_v0165_discord_weather_phone_deboarding_filing_and_review_batch():
    import time
    from app.services import discord_rpc

    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    mobile_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    mobile_css = Path("docs/mobile/style.css").read_text(encoding="utf-8")
    mobile_py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    java = Path("android/app/src/main/java/com/swissdispatch/mobile/RelayService.java").read_text(encoding="utf-8")

    # 1) Discord never shows idle lines while an active/airborne flight exists.
    flying = {
        "id": 7, "flight_number": "LX1165", "status": "upcoming",
        "etd_utc": "2026-12-22T11:30:00Z", "eta_utc": "2026-12-22T16:00:00Z",
        "origin": {"icao": "EDDS", "iata": "STR"}, "dest": {"icao": "LSZH", "iata": "ZRH"},
        "aircraft": {"reg": "HB-JCG"},
        "track": {"status": "airborne", "off_utc": "2026-12-22T11:34:00Z",
                  "position": {"on_ground": 0, "alt_ft": 30000}},
        "ofp_plan": {"fixes": []},
    }
    act = discord_rpc.build_activity([flying], time.time() * 1000)
    assert act["details"].startswith("LX1165")
    assert act["state"] not in discord_rpc.IDLE_LINES
    assert "At the terminal" not in act["details"]

    # 2) Desktop + phone weather simplified: big icon left, info right, no auto-fade/METAR copy.
    assert "arrival ${esc(destIata)}" not in js
    assert "wx-info" in js and ".wx-icon { flex: 0 0 auto; width: 156px; height: 156px;" in css
    assert "wx-mobile-body" in mobile_js and "Decoded METAR" not in mobile_js
    assert ".wx-mobile-icon { width: 112px; height: 112px;" in mobile_css
    # Phone welcome flight stats no longer duplicate the gates at the bottom.
    stats_seg = mobile_js.split("function flightStats")[1].split("function pilotName")[0]
    assert "stat-gate" not in stats_seg and "GATE" not in stats_seg

    # 3) Deboarding is picked up as its own live status from GSX.
    assert "function gsxDeboardingLabelFor" in js and "return 'DEBOARDING';" in js
    assert "phase === 'at_stand'" in js and "gsxDeboardingLabelFor(f) || 'AT STAND'" in js
    assert "if (mobileIsDeboarding(f)) return 'DEBOARDING';" in mobile_js

    # 4) Phase guard rails avoid CRUISE <-> DESCENT / CLIMBING flicker.
    assert "function stabilizeAirbornePhase" in js and "stabilizeAirbornePhase(f, phase, nowMs)" in js
    assert "function stabilizeMobileAirPhase" in mobile_js and "stabilizeMobileAirPhase(f, phase, nowMs)" in mobile_js

    # 5) Phone welcome video element survives polling re-renders (no restart).
    assert "keepHeroVideo" in mobile_js and "freshVideo.replaceWith(keepHeroVideo)" in mobile_js

    # 6) Phone settings desktop connection light; desktop Updates section detached from Windows.
    assert "Desktop connection" in mobile_js and "conn-status" in mobile_css
    assert "<legend>Updates</legend>" in html
    app_sec = html.split("<legend>Application</legend>")[1].split("</fieldset>")[0]
    assert "settings-check-update" not in app_sec and "settings-install-update" not in app_sec
    updates_sec = html.split("<legend>Updates</legend>")[1].split("</fieldset>")[0]
    assert "settings-check-update" in updates_sec and "settings-install-update" in updates_sec

    # 7) Notification wording + background reliability.
    assert "Pushback started" not in mobile_py and "Airborne - wheels up" not in mobile_py
    assert 'title = f"Gate closed - {flt}"' in mobile_py and '"title": "Flight departed"' in mobile_py
    assert '"Pushback started"' not in java and '"Airborne - wheels up"' not in java
    assert 'sendAlert(key, "Gate closed - " + flt' in java and 'sendAlert(key, "Flight departed"' in java
    assert "wakeLock" in java and "PARTIAL_WAKE_LOCK" in java
    assert "watchFlights" in java and "followId" in java  # followed flight gets native alerts too
    assert "!first && recent" not in java  # landing alert not swallowed after service restart
    assert "if (document.hidden && state.prefs.battery_saver !== false) return;" in mobile_js

    # 8) Manual airframe registration accessible from Fleet register modal.
    assert 'id="airframe-manual-btn"' in html
    assert "airframe-manual-btn" in js and "renderManualAirframeForm" in js

    # 9) Aircraft greyed out when booked or not at the departure airport; failure popup.
    assert "function aircraftUnavailableReason" in js and "already booked" in js and "not at ${origin}" in js
    assert "aircraftUnavailableReason(" in js.split("function renderSimbriefPreview")[1][:1500]
    assert 'id="filing-error-modal"' in html and "function showFilingError" in js
    assert "showFilingError(e.message)" in js
    sim = Path("app/services/simbrief.py").read_text(encoding="utf-8")
    assert "is not in your Dispatch fleet" not in sim

    # 10) Completed own flight closes from My flight and opens its review.
    assert "completedNow" in js and "openFlightRecap(completedNow.id, state.activeTab)" in js
    # My flight always renders the active (earliest open) own flight — no pinned myFlightId override.
    assert "const pickedFlight = pickMyFlight();" in js and "selectedMine" not in js
    assert "if (state.activeTab === 'myflight' && Number(pickMyFlight()?.id) === Number(key)) {" in js

def test_v0165_phone_brand_review_sections_pills_and_thin_bottom_bar():
    html = Path("docs/mobile/index.html").read_text(encoding="utf-8")
    css = Path("docs/mobile/style.css").read_text(encoding="utf-8")
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    mobile_py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    desk_css = Path("app/static/style.css").read_text(encoding="utf-8")
    desk_html = Path("app/static/index.html").read_text(encoding="utf-8")

    # Phone top-left brand copies the PC markup exactly.
    assert desk_html.count('<span class="brand-logo">') >= 1
    assert '<span class="brand-logo"><img src="../assets/swiss-logo-official.svg" alt="SWISS" /></span>' in html
    assert '<div class="brand-text"><h1>Dispatch</h1></div>' in html
    assert ".topbar .brand-logo img { display: block; height: 25px;" in css
    assert ".topbar .brand h1" in css and "font-family: var(--head);" in css

    # Review page reorganized into clear sections with fuel saved + leaf + fun facts.
    review = js.split("function renderFlightReviewPage")[1].split("const EMPTY_WELCOME_MESSAGES")[0]
    for heading in ["<h2>Flight</h2>", "<h2>Times</h2>", "<h2>Landing &amp; performance</h2>",
                    "<h2>Fuel &amp; efficiency</h2>", "<h2>Fun facts</h2>", "<h2>Route &amp; distance</h2>"]:
        assert heading in review, heading
    assert "Fuel used (est.)" in review and "Fuel saved" in review
    assert "rev-leaf" in review and ".rev-leaf" in css and ".rev-eco" in css
    assert "CO\\u2082 saved" in review and "Seat factor" in review and "Mont Blanc check" in review
    for needle in ['"plan": {', '"fuel_flow_kg_h": f.get("fuel_flow_kg_h")', '"route_distance_nm": briefing.get("route_distance_nm")']:
        assert needle in mobile_py, needle

    # Desktop rectangular labels/buttons are now oval pills.
    assert "/* ---------- v0.16.5: desktop controls and status icons are oval pills ---------- */" in desk_css
    tail = desk_css.split("desktop controls and status icons are oval pills")[1]
    assert ".chip, .badge, .timing-chip, .st-pill" in tail and "border-radius: 999px !important;" in tail

    # Phone bottom bar is thinner.
    nav_seg = css.split(".bottom-nav {")[1].split("}")[0]
    assert "padding: 3px 4px calc(3px + env(safe-area-inset-bottom))" in nav_seg
    btn_seg = css.split(".nav-btn { display: flex;")[1].split("}")[0]
    assert "padding: 4px 4px 3px" in btn_seg
    assert ".nav-btn svg { width: 19px; height: 19px;" in css

def test_v0165_fleet_photos_map_tone_and_weather_forecast_cycle():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    mobile_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    mobile_css = Path("docs/mobile/style.css").read_text(encoding="utf-8")
    py = Path("app/services/metar.py").read_text(encoding="utf-8")
    mobile_py = Path("app/services/mobile.py").read_text(encoding="utf-8")

    # Fleet strip AND airframe profile photos fill the whole area (cover, edge to edge).
    fleet_thumb = css.split(".fleet-row > .fleet-thumb img {")[1].split("}")[0]
    assert "object-fit: cover" in fleet_thumb and "object-fit: contain" not in fleet_thumb
    airframe_photo = css.split(".airframe-photo img {")[1].split("}")[0]
    assert "object-fit: cover" in airframe_photo and "object-fit: contain" not in airframe_photo

    # Welcome map uses neutral ElevateX-style arcs + SWISS red dots + matching map tone.
    map = js.split("function drawWelcomeRoutesMap")[1].split("function drawWelcomeTimezoneGrid")[0]
    assert "color: '#cfd4da'" in map and "fillColor: '#B40004'" in map
    assert "showTimezones: false" in js and "'#1e1e1e'" in js
    assert "#live-map { background: #1e1e1e !important; }" in css
    assert "#live-map canvas.leaflet-tile" in css and "filter: none !important" in css

    # Backend forecast: Open-Meteo daily forecast added to METAR + mobile snapshot.
    assert "FORECAST_URL" in py and "api.open-meteo.com" in py
    assert "async def fetch_daily_forecast" in py and '"daily": daily' in py
    assert "temperature_2m_max" in py and "weather_code" in py
    assert '"daily": data.get("daily")' in mobile_py

    # PC welcome weather: two tall columns (Zurich / Geneva), each with the phone logic:
    # one fading info line under temp, cozy sentence at bottom, current -> forecast cycling.
    pc_weather = js.split("function homeWeatherColumnHtml")[1].split("function renderHome() {")[0]
    assert "hw-info-line" in pc_weather and "hw-info-slot-" in pc_weather
    assert 'class="hw-line"' in pc_weather and "homeWeatherLine(w, city.code, state.homeWeatherLineVariant)" in pc_weather
    assert "hw-days" in pc_weather and "forecastDayLabel" in pc_weather
    assert "hw-columns" in pc_weather and "HOME_WEATHER_CITIES.map" in pc_weather
    assert "state.homeWeatherMode === 'now' ? 'forecast' : 'now'" in pc_weather
    assert "hwSlideUp" in css and "hwInfoUp" in css and ".hw-days {" in css
    assert ".hw-columns { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));" in css
    assert ".hw-col + .hw-col { border-left: 1px solid var(--line); }" in css
    # Weather title/section no longer sticks out at the left edge.
    assert ".home-weather { margin-left: 24px; margin-right: 24px;" in css
    assert ".home-news { width: auto; margin-left: 24px; margin-right: 24px; }" in css

    assert "?C" not in js and "?C" not in mobile_js  # no corrupted degree symbols
    # Phone weather: temperature kept, one fading info line, cozy sentence, forecast slide-up.
    mob_weather = mobile_js.split("function weatherPaneHtml(s, idx, mode = 'now') {")[1].split("function nextUpCardHtml")[0]
    assert "wx-info-line" in mob_weather and "wx-mobile-cozy" in mob_weather
    assert "wx-mobile-days" in mob_weather and "wxForecastDayLabel" in mob_weather
    assert "homeWeatherLine(" in mobile_js and "wx-slide-up" in mobile_js
    assert "state.weatherMode === 'now' && daily.length" in mobile_js
    assert ".wx-info-line" in mobile_css and ".wx-mobile-cozy" in mobile_css
    assert ".wx-mobile-days {" in mobile_css and "wxSlideUp" in mobile_css
    assert "wx-mobile-grid" not in mob_weather and "wx-mobile-clouds" not in mob_weather

def test_v0169_weather_strips_settings_sop_aircraft_and_preflight_ui():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    mob_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    mob_css = Path("docs/mobile/style.css").read_text(encoding="utf-8")
    mobile_py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    relay = Path("android/app/src/main/java/com/swissdispatch/mobile/RelayService.java").read_text(encoding="utf-8")
    receiver = Path("android/app/src/main/java/com/swissdispatch/mobile/AlarmReceiver.java").read_text(encoding="utf-8")
    # Home background option (v0.16.87): Video (default) / Photo / Custom file, one source only.
    assert 'id="settings-welcome-background"' in html and "Home background" in html
    assert 'id="settings-welcome-bg"' not in html and "Welcome page background" not in html
    assert "welcomeBgDraft" not in js and "applyWelcomeBg" not in js and "settings-welcome-bg" not in js
    assert "hero-mode-video" in js and "appliedMode !== 'video'" in js
    assert "settings-welcome-background" in js and "welcome_background: welcomeMode" in js
    # Zurich live board no longer prints the meaningless ATC SOP fallback.
    assert "ATC ${esc(row.callsign || 'SOP')}" not in js and "row.callsign || 'SOP'" not in js
    # Larger weather layout with a flat (non-bubble) forecast and bigger current icon.
    assert ".hw-col { display: flex; flex-direction: column; gap: 16px;" in css
    assert "min-height: clamp(360px, 26vw, 460px)" in css
    assert ".hw-icon svg { width: 180px; height: 180px; display: block; }" in css
    assert ".hw-day { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 14px;" in css
    assert "border: 0; border-radius: 0; background: transparent;" in css
    # Flights-page strips stay as they were; only Home airport-board strips + Fleet strips refreshed.
    assert "Flight strips: cleaner time rail" not in css and ".leg-time .arr-time::before" not in css
    assert ".today-flt {" in css and "Home airport-board strips" in css
    assert "Fleet strips: calmer spacing" in css and ".fleet-row-actions .btn { border-radius: 999px; }" in css
    # Weather sentence rotates and fades through weather-matched lines.
    assert "function homeWeatherLine(w, seed = '', variant = 0)" in js
    assert "function ensureHomeWeatherLineRotation()" in js and "hw-line-slot-" in js
    assert "homeWeatherLine(w || first, city.code, state.homeWeatherLineVariant)" in js
    assert "Fresh snow and freezing air" in js and ".hw-line.is-fading { opacity: 0; }" in css
    # Manual filing: an aircraft at another airport stays selectable and moves Depart there.
    assert "{ ignoreLocation: true }" in js
    assert "const atOther = Boolean(originIcao && loc" in js
    assert "const firstAvailable = available.find(" in js
    # Phone pre-flight reminders: multiple dropdowns, SWISS-style wording, multi select filter.
    assert "preflight_times: [60, 30, 10]" in mob_js and "PREFLIGHT_CHOICES" in mob_js
    assert "function preflightSlotsHtml()" in mob_js and "data-preflight-slot" in mob_js
    assert "Before your flight" in mob_js and ".preflight-slots {" in mob_css
    assert "def _preflight_notification" in mobile_py and "PREFLIGHT_ALLOWED" in mobile_py
    assert "Tap for more information on your upcoming flight." in mobile_py
    assert "Please keep an eye on the information screens for the Gate number." in mobile_py
    assert "buildPreflightNotification" in relay and "pref_preflight_times" in relay
    assert "buildPreflightNotification" in receiver
    # GSX boarding only applies to the single active flight at its airport/gate.
    assert "def _gsx_target_flight_id" in mobile_py and "flight_gsx = gsx if (gsx_target" in mobile_py
    assert "gsxTargetFlightId" in relay and "flightGsx" in relay
    # Cancel flight is press-and-hold 3 seconds: the button itself fills darker red.
    assert "function bindHoldCancelButtons()" in js and "holdCancelTimer = setTimeout" in js
    assert "holdCancelProgress 3s linear forwards" in css and "holdJustDone" in js
    assert "background: #990000;" in css and "[data-cancel-flight][data-cancel=\"1\"].is-holding::after" in css
    assert "transform: scaleX(0);" in css and "transform: scaleX(1);" in css
    assert "from { transform: scaleX(0); }" in css and "to { transform: scaleX(1); }" in css
    assert "animationend" in js and "holdCancelTimer = setTimeout(finish, 3300);" in js
    assert "if (id) cancelFlight(id, true);" in js
    # Cancel is applied optimistically immediately when the bar finishes; polling doesn't
    # replace the button mid-hold.
    assert "f.cancelled = true;\n  f.status = 'cancelled';" in js
    assert "if (activeTabNow === 'myschedule' && !holdCancelButton) renderMySchedulePage();" in js
    assert "Press and hold for 3 seconds to cancel" in js
    # Amend + "Edit in form" from SimBrief keeps the selected flight (never POSTs a new one).
    assert "const editingId = state.editingId;" in js and "if (fnEl) fnEl.dataset.editingId = String(editingId);" in js
    assert "const editingId = state.editingId || Number($('#flight-form')?.dataset.editingId) || null;" in js
    assert "editingId ? 'Saving your amendment...' : 'Filing your flight plan...'" in js
    # Zurich timetable autofill popup (LX / Edelweiss / Helvetic, aircraft excluded).
    assert 'id="autofill-suggest-modal"' in html and 'id="autofill-suggest-use"' in html
    assert "function applyAutofillSuggestion" in js and "function scheduleFilingAssist()" in js
    assert "/api/zurich-flight-suggestion" in js
    main_py = Path("app/main.py").read_text(encoding="utf-8")
    assert "def zurich_flight_suggestion" in main_py and "/api/zurich-flight-suggestion" in main_py
    board_py = Path("app/services/zurich_board.py").read_text(encoding="utf-8")
    assert "def flight_suggestion(" in board_py and "The aircraft is deliberately not part of the suggestion." in board_py
    assert "The aircraft is not autofilled." in js
    # Automatic update check on launch + update-ready prompt (install stays in Settings).
    assert "function autoCheckUpdatesOnLaunch" in js and "autoCheckUpdatesOnLaunch(); }, 2500" in js
    assert "async function autoCheckUpdatesOnLaunch()" in js and "refreshUpdateStatus(true, { timeout: 45000 })" in js
    assert 'id="update-pill"' not in html and 'id="update-ready-modal"' in html and 'id="update-ready-install"' in html
    assert "function showUpdateReadyModal" in js and "Restart &amp; update" in html
    # GSX "Services completed" before boarding is shown as pre-boarding, never raw.
    assert "function gsxDisplayPhase" in js
    assert "if (lower === 'services completed' || lower === 'gsx ready') return 'Pre-boarding';" in js
    assert "gsxLower === 'services completed' || gsxLower === 'gsx ready'" in mob_js
    # Upcoming-flight countdown wording is Departure (not Off-blocks) on desktop and phone.
    assert "'Departure overdue' : 'Departure in'" in js and "'Departure overdue' : 'Departure in'" in mob_js
    assert "labelEl.textContent = 'DEPARTURE IN';" in js and "DEPARTURE OVERDUE" in js
    assert "OFF-BLOCKS IN" not in js and "OFF-BLOCKS OVERDUE" not in js
    assert "Off-blocks in" not in js and "Off-blocks in" not in mob_js


def test_v01612_planless_forecast_null_safety_and_tod():
    mob_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    mobile_py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    # Phone: null JSON forecast fields must not coerce to 0 (1970 / 0 NM / 0m 01s).
    assert "function fcNum(value)" in mob_js
    assert "Number(fc.etaMs)" not in mob_js and "Number(fc.landingMs)" not in mob_js
    assert "Number(fc.remainingNm)" not in mob_js and "Number(fc.todMs)" not in mob_js
    assert "let targetMs = fcNum(fc.landingMs);" in mob_js
    # Planless friend flights: great-circle fallback for progress/ETA/TOD, no altitude timer.
    assert "def _gc_route_nm(f: dict)" in mobile_py
    assert "no simbrief navlog" in mobile_py.lower()
    assert "out[\"todMs\"] = now_ms + (dist / gs_live) * 3600000.0" not in mobile_py
    assert "function gcRouteNm()" in js or "const gcRouteNm = () =>" in js
    assert "out.todMs = nowMs + (dist / gsLive) * 3600000;" not in js
    # TOD alert requires a real route distance and a genuinely reached/passed TOD.
    assert "has_route = math.isfinite(total_nm) and total_nm > 0" in mobile_py
    assert "if has_route and math.isfinite(tod_ms) and (passed or" in mobile_py


def test_release_window_only_opens_when_flight_is_live_and_briefing_must_match():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    flights_py = Path("app/services/flights.py").read_text(encoding="utf-8")
    main_py = Path("app/main.py").read_text(encoding="utf-8")
    simbrief_py = Path("app/services/simbrief.py").read_text(encoding="utf-8")
    # UI: the release sign/popup is gated on the flight actually being active.
    assert "function releaseWindowAllowed(f)" in js
    assert "return aircraftOnStandLive(f) || previousFlightLandedHere(f);" in js
    assert "function previousFlightLandedHere(f)" in js
    assert "if (effectiveFlightStatus(f) !== 'live') return false;" in js
    assert "The flight release opens once the flight is live or boarding." in js
    assert "Opens when the aircraft is LIVE on stand" in js
    assert "function aircraftOnStandLive(f)" in js
    assert "renderDelayReasonCard(f)" in js
    assert "data-delay-reason" in js
    assert "Flight release can only be signed once the flight is LIVE in the sim" in Path("app/services/flights.py").read_text(encoding="utf-8")
    # Late releases are allowed while LIVE in flight: the old on-stand-only gate is gone.
    assert "_aircraft_on_stand(" not in Path("app/services/flights.py").read_text(encoding="utf-8")
    assert "if (f.status === 'live') return true;" in js
    # Refresh OFP reloads the whole matching OFP (route + navlog + briefing/PERF) via the
    # import endpoint; no need to open SimBrief.
    refresh_seg = js.split("async function refreshOfpPerf(fid)")[1].split("function renderOfpBriefingCard")[0]
    assert "/import-simbrief" in refresh_seg
    # Live-flight detection banner on the flight plan page + pushback-without-release warning.
    assert 'id="live-detect-banner"' in Path("app/static/index.html").read_text(encoding="utf-8")
    assert "function checkLiveFlightAutofill()" in js and "function applyLiveDetectionAutofill()" in js
    assert "/api/tracker/live-detect" in js
    assert "function maybeWarnPushbackWithoutRelease()" in js
    assert '@app.get("/api/tracker/live-detect")' in Path("app/main.py").read_text(encoding="utf-8")
    # Phone alerts: GSX boarding only for the live flight; rotation alert only from an airborne previous leg.
    mobile_py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    assert 'if status == "live" and not off_utc and gsx and gsx.get("available"):' in mobile_py
    assert "prev_live_airborne = (" in mobile_py
    assert '"delay_reason": f.get("delay_reason")' in mobile_py
    # The release popup is never auto-opened: the pilot opens it from the release card / OFP.
    assert "maybeAutoOpenReleaseOnGsx" not in js
    assert "f.status !== 'completed' && releaseWindowAllowed(f) ? `<button type=\"button\" class=\"btn primary\" data-release-from-ofp=" in js
    # Backend: manual flights (no directly filed OFP plan) need an exact-matching
    # SimBrief briefing before signing; mismatch/no briefing blocks the release.
    assert "def ofp_matches_flight(" in simbrief_py
    assert "async def ensure_release_briefing_matches(conn: sqlite3.Connection, base: dict)" in flights_py
    assert "Flight release blocked - no matching SimBrief briefing for this flight" in flights_py
    assert "await flights_service.ensure_release_briefing_matches(conn, base)" in main_py
    assert "validate_release_request(" in main_py and "def validate_release_request(" in flights_py


def test_idle_cpu_polling_and_mobile_worker_fixes():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    mobile_py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    main_py = Path("app/main.py").read_text(encoding="utf-8")
    cloud_py = Path("app/services/cloud.py").read_text(encoding="utf-8")
    gsx_py = Path("app/tracking/gsx.py").read_text(encoding="utf-8")
    # Desktop: hidden/minimised window polling is fully paused; idle cadence is 60 s and
    # only truly live/moving flights (or busy GSX) switch to 2 s; no time-based fast poll.
    assert "if (uiSuspended()) return;" in js
    assert "livePollingActive() ? 2000 : 60000" in js
    assert "if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }" in js
    live_poll = js.split("function livePollingActive()")[1].split("function schedulePoll")[0]
    assert "Math.abs(etd - now)" not in live_poll and "Date.parse(f.etd_utc" not in live_poll
    # Stale-live guard is cadence-only: fresh track -> 2 s, stale live -> idle cadence,
    # display status untouched, new tracker update restores fast cadence immediately.
    assert "const LIVE_TRACK_STALE_MS = 12 * 60 * 1000;" in js
    assert "function liveTrackIsFresh(f, nowMs = Date.now())" in js
    assert "return moving && liveTrackIsFresh(f);" in js
    assert "LIVE_TRACK_STALE_MS = 12 * 60 * 1000" in mobile_py
    assert "fresh_track = math.isfinite(updated_ms) and (now_ms - updated_ms) <= LIVE_TRACK_STALE_MS" in mobile_py
    assert "if not fresh_track:" in mobile_py
    # /api/flights list cache: hoisted settings, DB-write signature invalidation, 1.5 s TTL.
    flights_py = Path("app/services/flights.py").read_text(encoding="utf-8")
    assert "settings: dict | None = None," in flights_py
    assert "settings = settings if settings is not None else _all_settings(conn)" in flights_py
    assert "def _list_cache_signature(conn: sqlite3.Connection, now: datetime, reg: str | None)" in flights_py
    assert "_LIST_CACHE_TTL_SEC = 1.5" in flights_py
    assert "flight_payload(conn, item[\"id\"], now, settings=settings)" in flights_py
    # Phone worker: adaptive cadence (20 s idle, 5 s near ETD/landed, 2 s live/boarding/GSX).
    assert "WORKER_IDLE_SECONDS = 20.0" in mobile_py
    assert "WORKER_ACTIVE_SECONDS = 3.0" in mobile_py
    assert "WORKER_BUSY_SECONDS = 5.0" in mobile_py
    assert "CLOUD_PULL_SECONDS = 60.0" in mobile_py
    assert "def _worker_sleep_seconds(" in mobile_py
    assert "delay = _worker_sleep_seconds(snapshot, gsx_data, now.timestamp() * 1000.0)" in mobile_py
    assert "if mono - last_pull >= pull_every:" in mobile_py
    assert "cloud_service.LIVE_FRIEND_PULL_INTERVAL_SEC" in mobile_py
    assert "LIVE_FRIEND_PULL_INTERVAL_SEC = 10.0" in cloud_py
    assert "def has_live_friend_flight(conn: sqlite3.Connection) -> bool:" in cloud_py
    # Heavy track history is cached per flight + newest snapshot instead of re-read each cycle.
    assert "_heavy_cache" in mobile_py
    assert "SELECT flight_id, MAX(id) AS max_id FROM track_snapshot" in mobile_py
    assert "if cached and cached[0] == cache_key:" in mobile_py
    assert "_media_cache" in mobile_py
    # Tracker targets use a lightweight SQL query instead of building every flight payload first.
    poll_seg = mobile_py.split("async def _poll_live_trackers")[1].split("async def _home_weather")[0]
    assert "flights_service.list_flights" not in poll_seg
    assert "FROM aircraft ac" in poll_seg and "JOIN flight f" in poll_seg
    # Cloud sync pulls slower and skips rewriting identical shared rows; /health returns 200.
    assert "if at is not None or now_mono - _LAST_CLOUD_PULL >= pull_every:" in main_py
    assert "cloud_service.has_live_friend_flight(conn)" in main_py
    assert '@app.get("/health")' in main_py
    assert "Skip identical rows entirely" in cloud_py and "remote_updated" in cloud_py
    assert '_cache["ttl"] = 3.5 if active else 30.0' in gsx_py
    assert "def _collect_and_cache(now: datetime) -> dict:" in gsx_py
    assert "with _collect_lock:" in gsx_py
    # METAR: 10 min cache, stale-while-revalidate background refresh, bounded HTTP timeouts,
    # last-known report persisted across app restarts so a slow upstream never shows "unavailable".
    metar_py = Path("app/services/metar.py").read_text(encoding="utf-8")
    assert "CACHE_TTL_SEC = 600" in metar_py
    assert "HTTP_TIMEOUT_SEC = 8.0" in metar_py and "FORECAST_TIMEOUT_SEC = 3.5" in metar_py
    assert "async def _refresh_metar_background(station: str)" in metar_py
    assert "def _schedule_metar_refresh(station: str)" in metar_py
    assert "return cached[1]" in metar_py.split("async def fetch_metar")[1]
    assert "def _read_persisted(station: str)" in metar_py and "def _write_persisted(station: str, result: dict)" in metar_py
    assert "_read_persisted(station)" in metar_py.split("async def fetch_metar")[1]
    # Welcome-page weather: a failed load retries in 20 s instead of 10 minutes, and a good
    # report already on screen is never replaced by an error payload.
    assert "const wait = lastFail > lastOk ? 20000 : 10 * 60000;" in js
    assert "state.homeWeatherAtFail = Date.now();" in js and "state.homeWeatherLoading = true;" in js
    assert "if (state.metar && state.metar.weather) return; // keep the last good report on screen" in js
    # Update check endpoint returns immediately and downloads in a background thread.
    updater_py = Path("app/updater.py").read_text(encoding="utf-8")
    assert "def start_check_for_update(download: bool = True) -> dict:" in updater_py
    assert "return updater_service.start_check_for_update()" in main_py
    assert "SWISS Dispatch *.exe.part" in updater_py
    # SimBrief auto-import / OFP plan retries back off instead of hammering every 3 s.
    assert "Math.min(12000, 3000 + Math.min(st.tries, 8) * 1200)" in js
    assert "state.planTries[f.id]" in js
    assert "Math.min(600000, 25000 * (2 ** (tries - 1)))" in js
    # SQLite track/flight-event indexes + planner optimize; ElevateX non-JSON backoff.
    schema = Path("app/schema.sql").read_text(encoding="utf-8")
    assert "idx_track_flight_id ON track_snapshot (flight_id, id DESC)" in schema
    assert "idx_flight_event_flight_id ON flight_event (flight_id, id DESC)" in schema
    assert 'conn.execute("PRAGMA optimize")' in Path("app/db.py").read_text(encoding="utf-8")
    elevatex_py = Path("app/tracking/elevatex.py").read_text(encoding="utf-8")
    assert "_parse_backoff_until = time.monotonic() + 15.0" in elevatex_py


def test_volanta_public_friend_feed_fallback_is_bounded_and_strict():
    vp = Path("app/services/volanta_public.py").read_text(encoding="utf-8")
    main_py = Path("app/main.py").read_text(encoding="utf-8")
    mobile_py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    conftest = Path("tests/conftest.py").read_text(encoding="utf-8")
    assert 'PUBLIC_FEED_URL = "https://api.volanta.app/api/v1/Flights/Volanta/Slim"' in vp
    assert "FEED_TTL_SEC = 15.0" in vp
    assert "def feed_entries(force: bool = False) -> list[dict]:" in vp
    assert "with _feed_lock:" in vp
    assert "async def refresh_friend_flights(conn: sqlite3.Connection" in vp
    # Only friend/shared flights are candidates; own flights are left to the own tracker.
    assert "COALESCE(f.owner_id, '') != ''" in vp
    assert "f.owner_id != ?" in vp
    # Match the flight selected in Dispatch: exact route + flight/callsign digits. The
    # Volanta registration may differ from the Dispatch aircraft (only a tie-breaker).
    assert 'if not reg or entry.get("reg") != reg:' not in vp
    assert "if entry.get(\"origin\") != origin or entry.get(\"dest\") != dest:" in vp
    assert "if not flight_digits or not entry_digits or flight_digits != entry_digits:" in vp
    assert "reg_matches = [(e, dt) for e, dt in matches if reg and e.get(\"reg\") == reg]" in vp
    assert "pool = reg_matches or matches" in vp
    assert "if local_dt is not None and obs_dt <= local_dt:" in vp
    # Public fallback only activates when the friend's shared track stopped updating.
    assert "PUBLIC_FALLBACK_AFTER = timedelta(seconds=90)" in vp
    assert "AND (f.track_updated_at IS NULL OR f.track_updated_at < ?)" in vp
    # Tracker columns only; no actual times/completion/release/cloud writes.
    assert "\"UPDATE flight SET track_status = ?, track_source = ?, track_updated_at = ?, \"" in vp
    assert "actual_on_utc" not in vp.split("def _apply_entries")[1]
    assert "actual_in_utc" not in vp.split("def _apply_entries")[1]
    # Actual departure/take-off are healed to the earliest observed snapshot value.
    assert "actual_out_utc = ?, actual_off_utc = ? WHERE id = ?" in vp
    # Wired into both desktop /api/flights and the phone worker, disabled in tests by default.
    assert "await volanta_public.refresh_friend_flights(conn, clock)" in main_py
    assert "await volanta_public.refresh_friend_flights(conn, now)" in mobile_py
    assert 'os.environ["DISPATCH_VOLANTA_PUBLIC"] = "0"' in conftest


def test_scheduled_arrival_is_not_struck_out_by_live_estimates():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    seg = js.split("function countdownTimeChanges")[1].split("function countdownTimeCellHtml")[0]
    assert "else if (!fc.completed && Number.isFinite(fc.etaMs)" not in seg
    assert "never\n  // strikes out the scheduled arrival time" in seg
    assert "if (t.in_utc) onMs = Date.parse(t.in_utc);" in seg
    assert "else if (fc.completed && t.on_utc) onMs = Date.parse(t.on_utc);" in seg
    # Live ETA still appears as its own line under the unchanged scheduled time.
    assert "liveEtaActive" in js and "live ETA ${esc(_fcTime(forecast.etaMs, dTz))}" in js
    # Phone map card actual departure comes from off-blocks first (not take-off 'now').
    mob = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "const actualDepIso = track.out_utc || track.off_utc || '';" in mob
    # Regression guard: real departure/take-off are earliest-observed-wins in tracker + cloud.
    svc = Path("app/tracking/service.py").read_text(encoding="utf-8")
    cloud = Path("app/services/cloud.py").read_text(encoding="utf-8")
    assert 'if column in ("actual_out_utc", "actual_off_utc"):' in svc
    assert 'for idx, col, snap_col in ((21, "actual_out_utc", "out_utc"),' in cloud
    # Age label uses backend age_years / registered fallback and hydrates missing profiles.
    assert "function ensureAircraftAge(ac)" in js
    # Home hero current location uses only the signed-in pilot's own flights.
    assert "const ownFlights = flights.filter((f) => (typeof isMyFlight === 'function' ? isMyFlight(f) : true));" in js
    assert "const loc = locationSummary(ownFlights);" in js
    assert "mapAgeLabel(ac.built || ac.first_flight || ac.registered || '')" in js
    assert "const ageYears = ac.age_years != null" in js
    airframes_py = Path("app/services/airframes.py").read_text(encoding="utf-8")
    assert "async def _background_enrich_loop()" in airframes_py
    assert "def start_background_enrichment()" in airframes_py
    assert "airframes_service.start_background_enrichment()" in Path("app/main.py").read_text(encoding="utf-8")
    assert 'os.environ["DISPATCH_AIRFRAMES_BACKGROUND"] = "0"' in Path("tests/conftest.py").read_text(encoding="utf-8")
    # Supabase usage emergency reductions: incremental cloud pulls, throttled/deduped
    # state publish, metadata-first phone polling, slower poll cadence, kill switches.
    cloud_py = Path("app/services/cloud.py").read_text(encoding="utf-8")
    assert "def _select_changed(" in cloud_py and "def _select_ids(" in cloud_py
    assert "track_updated_at.gt.{cutoff}" in cloud_py and "cloud_flights_since" in cloud_py
    assert "DISPATCH_CLOUD_SYNC" in cloud_py
    mobile_py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    assert "def _state_publish_due(" in mobile_py and "DISPATCH_MOBILE_RELAY" in mobile_py
    assert "if due_state:" in mobile_py and "state_sig" in mobile_py
    mob_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "select=${select}&order=id.desc&limit=1" in mob_js and "state.snapAt === atUtc" in mob_js
    assert "const liveKnown = Boolean(state.snap && (state.snap.flights || []).some((f) => f && f.status === 'live'));" in mob_js
    assert "const select = liveKnown ? 'id,at_utc,detail' : 'id,at_utc';" in mob_js
    assert "}, 5000);" in mob_js
    java = Path("android/app/src/main/java/com/swissdispatch/mobile/RelayService.java").read_text(encoding="utf-8")
    assert "scheduleNextPoll(0L)" in java and "nextPollDelaySeconds()" in java
    # Cloudflare Worker edge relay: heavy flight_events traffic in D1, everything else proxied.
    cfg_py = Path("app/config.py").read_text(encoding="utf-8")
    assert "DISPATCH_EDGE_URL" in cfg_py and "swiss-dispatch-relay.swissdispatch.workers.dev" in cfg_py
    assert "supabaseUrl: 'https://swiss-dispatch-relay.swissdispatch.workers.dev'" in Path("docs/mobile/config.js").read_text(encoding="utf-8")
    relay_java = Path("android/app/src/main/java/com/swissdispatch/mobile/RelayApi.java").read_text(encoding="utf-8")
    assert "EDGE_RELAY = \"https://swiss-dispatch-relay.swissdispatch.workers.dev\"" in relay_java
    assert 'LEGACY_SUPABASE = "https://pzvdjaaayjvnwkmodrhf.supabase.co"' in relay_java
    worker_js = Path("cloudflare/worker.js").read_text(encoding="utf-8")
    assert 'if (url.pathname === "/rest/v1/flight_events")' in worker_js
    assert "CREATE TABLE IF NOT EXISTS flight_events" in worker_js
    assert "SUPABASE_ORIGIN = \"https://pzvdjaaayjvnwkmodrhf.supabase.co\"" in worker_js
    # Profile photos live in D1 on the Worker (/avatars), not in Supabase metadata.
    assert "CREATE TABLE IF NOT EXISTS profile_photos" in worker_js
    assert 'url.pathname === "/avatars" || url.pathname.startsWith("/avatars/")' in worker_js
    assert "async function handleAvatars(request, env, url)" in worker_js
    cloud_py_worker = Path("app/services/cloud.py").read_text(encoding="utf-8")
    assert "def _edge_avatar_get(" in cloud_py_worker and "def _edge_avatar_put(" in cloud_py_worker


def test_v0168_desktop_memory_tuning():
    desktop = Path("desktop.py").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    assert "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS" in desktop
    assert "--js-flags=--max-old-space-size=256" in desktop
    assert "--disk-cache-size=52428800" in desktop
    # Welcome video: full 1280x720 canvas, ~30 fps copies, paused then unloaded when not
    # visible/on another tab so the media buffers are reclaimed.
    assert "const unloadVideo" in js and "const scheduleUnload" in js
    assert "const cw = 1280, ch = 720;" in js and "nowMs - lastPaint >= 33" in js
    assert "video.removeAttribute('src')" in js and "dispatch:window-state" in js
    assert "heroVisible = Boolean(e && e.isIntersecting && e.intersectionRatio >= 0.08)" in js
    # Hidden heavy tab DOM is released and recap cache is capped.
    assert "Release heavy hidden-tab DOM" in js and "prevTab === 'fleet'" in js
    assert "recapKeys.slice(4)" in js
    # Maps are released on tab change, scroll-away, minimise/hide and rebuilt only for the active page.
    assert "function releaseAllMaps" in js and "function restoreActiveTabMaps" in js
    assert "if (tab !== 'home') destroyHomeFlightMap();" in js
    assert "if (tab !== 'myflight') destroyMyFlightRouteMap();" in js
    assert "if (tab !== 'fleet') destroyFleetMap();" in js
    assert "if (MF_ROUTE_MAP) destroyMyFlightRouteMap();" in js
    assert "if (view !== 'map' && FLEET_MAP_STATE) destroyFleetMap();" in js
    assert "LIVE_MAP.mapObserver = io" in js
    assert "if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }" in js
    assert "suspendAppIntervals();\n    releaseAllMaps();" in js
    # Hardware acceleration (GPU) is permanently on; no Settings toggle, never --disable-gpu.
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    main_py = Path("app/main.py").read_text(encoding="utf-8")
    desktop_py = Path("desktop.py").read_text(encoding="utf-8")
    assert 'id="settings-hardware-accel"' not in html and "Hardware acceleration (GPU)" not in html
    assert "hardware_acceleration" not in js and "hardware_acceleration" not in main_py
    assert "_hardware_acceleration_enabled" not in desktop_py and '"--disable-gpu"' not in desktop_py
    assert "def _webview_browser_args() -> list[str]:" in desktop_py


def test_v0166_no_first_flight_turnaround_early_confirm_and_no_premature_late():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    py_chain = Path("app/services/chain.py").read_text(encoding="utf-8")
    py_flights = Path("app/services/flights.py").read_text(encoding="utf-8")
    py_ops = Path("app/services/opsmeta.py").read_text(encoding="utf-8")

    # Timeline: every flight starts at the release / OFP review milestone; no turnaround step.
    seg = js.split("function timelineItems")[1].split("function renderTimelineCard")[0]
    assert "TURNAROUND" not in seg and "Turnaround starts" not in seg
    assert "const ofpItem = items.find((item) => item.code === 'OFP');" in seg
    assert "item.code === 'OFP' || item.atMs >= ofpItem.atMs" in seg
    # The next flight has no turnaround planned at all until the previous flight is live.
    assert "if basis not in PROPAGATION_BASES:\n        return None" in py_chain
    assert '"turn_pending_from": turn_pending_from' in py_flights
    assert "No turnaround planned yet for" in js and "turn_pending_from" in js

    # Early turnaround warning modal + confirmation flow (manual and imported filing).
    assert 'id="early-turn-modal"' in html and "Turnaround too short" in html
    assert "function earlyTurnaroundCheck" in js and "function showEarlyTurnaroundConfirm" in js
    assert "resolveEarlyTurnaround(true)" in js and "resolveEarlyTurnaround(false)" in js
    assert "earlyTurnaround = await showEarlyTurnaroundConfirm(earlyCheck)" in js
    assert "payload.early_turnaround = true" in js
    assert "early_turnaround: true" in js  # imported filing path
    assert ".early-turn-card" in css and ".early-turn-grid" in css
    assert 'id="early-turn-confirm"' in html and "Yes, file anyway" in html

    # Backend override flag + no planned-ETA coordination before previous flight is live.
    assert "EARLY_TURN_KEY" in py_ops and "is_early_turn_override" in py_ops
    assert "is_early_turn_override(flight.get(\"simbrief_params_json\"))" in py_chain
    assert "_basis in PROPAGATION_BASES" in py_chain
    assert "PROPAGATION_BASES = frozenset({\"projected_live\", \"projected_on\", \"projected_off\", \"actual_in\", \"actual_on\"})" in py_chain
    assert "early_turnaround" in Path("app/main.py").read_text(encoding="utf-8")
    assert '"early_turnaround": opsmeta.is_early_turn_override(simbrief_params)' in py_flights
    # Timing fallback: turnaround delay stays ON TIME while previous has only planned basis.
    assert 'basis == "turnaround" and delay > 0' in py_flights
    assert 'chain.in_block(conn, prev, now or now_utc())[1] == "planned"' in py_flights
    # Turnaround card shows the authorized fast departure.
    assert 'turn.early_turnaround' in js and 'Fast departure <b>authorized</b>' in js


def test_fleet_maintenance_tab_planning_ui():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert 'data-fleet-view="maintenance"' in html
    assert 'id="fleet-maintenance-view"' in html
    # INOP placeholder replaced by the live maintenance planning UI.
    assert 'id="maint-board"' in html
    assert 'id="maint-refresh"' in html
    assert 'data-maint-complete' in js
    assert '/api/maintenance' in js
    assert "if (view === 'maintenance')" in js
    assert "$('#fleet-maintenance-view')?.classList.toggle('hidden', view !== 'maintenance')" in js
    assert "['map', 'maintenance'].includes(wanted) ? wanted : 'list'" in js
    # Maintenance + Swap plan live in the same tab (no separate swap view/tab).
    assert 'data-fleet-view="swap"' not in html and 'id="fleet-swap-view"' not in html
    assert 'id="maint-swap-panel"' in html
    assert 'id="maint-swap-board"' in html and 'id="maint-swap-refresh"' in html
    assert 'function maintSwapRowFor(reg)' in js and 'refreshMaintDrawerSwap' in js
    assert 'id="maint-drawer-swap"' in js
    assert 'function swapCampaignEvents(chain, group)' in js
    assert '.swap-timeline' in css and '.swap-event' in css and '.maint-swap-panel' in css
    # One clearly separated section per maintenance airport, switched via airport tabs.
    assert 'swap-airport-tabs' in js and 'data-swap-airport' in js
    assert 'id="swap-group-${esc(g.base)}"' in js and '.swap-airport-tabs' in css and '.swap-group-body' in css
    # Aircraft type is mentioned on the swap plan (events, period header, drawer).
    assert 'const typeTxt = row.type_icao' in js
    assert "· ${esc(row.type_icao || '')} · ${esc(group.base)}" in js
    # Maintenance flights can be assigned to a pilot/user.
    assert 'function fetchMaintPilots()' in js and '/api/pilots' in js
    assert 'function swapAssignSelect(row, pilots)' in js and 'assignSwapFlight' in js
    assert '/api/maintenance/assignments' in js and 'data-swap-assign' in js
    assert '.swap-assign-select' in css
    # Refresh buttons use the circular-arrows refresh icon (proper viewBox, not the old clipped path).
    assert 'M3.51 9a9 9 0 0 1 14.85-3.36L23 10' in html
    assert 'M20 12h-7v-7l7 7zm-8 7V9l-7 7h7v7z' not in html
    assert 'class="icon" width="16" height="16" viewBox="0 0 24 24"' in html
    # Airline logo chip (SWISS / Edelweiss / Helvetic) on maintenance strips and drawer.
    assert 'function airlineLogoChip(ac)' in js
    assert '/static/airline-edelweiss.svg' in js and '/static/airline-helvetic.svg' in js
    assert '/static/swiss-logo-official.svg' in js
    assert 'maint-strip-idline' in js and '.airline-logo-chip' in css
    assert js.count('${airlineLogoChip(ac)}') >= 2
    assert Path("app/static/airline-edelweiss.svg").exists()
    assert Path("app/static/airline-helvetic.svg").exists()
    assert Path("app/static/swiss-logo-official.svg").exists()
    # Pilot dropdown label "SimBrief ID - Name"; chronological ordering helpers.
    assert "const label = sb ? `${sb} - ${name}` : name;" in js
    assert 'function maintCheckDueMs(c)' in js and 'function maintEarliestDueMs(entry)' in js
    assert 'orderedChecks' in js
    # Flight hours are spelled out (no "FH" abbreviation in user-facing maintenance text).
    assert 'toFixed(1)} flight hours`' in js
    assert ')} flight hours`' in js
    assert 'flight hours · ${c.landings_since' in js
    assert '} FH`' not in js and ' FH · ' not in js
    # Wording: maintenance period, not "campaign"; crew deadhead home.
    assert 'Maintenance period ${idx + 1}' in js
    assert 'Campaign ${' not in js and 'campaign complete' not in js
    assert 'crew deadhead home' in js and 'travel home as passengers' not in js
    assert 'crew deadhead home' in html and 'crew return as passengers' not in html
    # Maintenance tab lists aircraft with a check due soon (not ok) OR a check coming due
    # within the next 10 days, and hides idle aircraft; strips with photos.
    assert "(x.worst !== 'ok' || maintUpcomingSoon(x)) && x.activity.active" in js
    assert "const MAINT_UPCOMING_DAYS = 10;" in js
    assert "function maintCheckUpcomingSoon(c, nowMs = Date.now())" in js
    assert "return Number(rem) <= MAINT_UPCOMING_DAYS * 86400;" in js
    assert 'Upcoming maintenance (${items.length})' in js
    assert "upcomingCount} due within ${MAINT_UPCOMING_DAYS} days" in js
    assert 'function maintAircraftActivity(reg)' in js
    assert 'class="fleet-row maint-strip maint-strip--' in js
    assert '.maint-strip--expired' in css
    assert '.fleet-row > .fleet-thumb img' in css
    # Strips are minimal; the detail slides in via the drawer when clicked.
    assert 'id="maint-drawer"' in html and 'id="maint-drawer-body"' in html
    assert 'function openMaintDrawer(reg)' in js and 'function closeMaintDrawer()' in js
    assert 'maint-strip-body' in js and 'maint-strip-main' in css
    assert 'maint-strip-check-line' in js and 'maint-strip-now' in js
    assert 'maint-strip-needs' not in js and 'maint-strip-needs' not in css
    assert '.maint-drawer.open' in css and 'translateX(100%)' in css
    # Maintenance CSS styles present.
    assert ".mcheck" in css and ".mcheck-mode--ferry" in css
    assert ".chip.ok" in css and ".chip.expired" in css
    assert ".chip.ferry" in css and ".ferry-tag" in css
    # Drawer check cards + served-network / ferry logic.
    assert 'function maintCheckCard(c, acReg)' in js
    assert 'Ferry · empty flight' in js and 'Normal flight' in js
    assert 'maint-strip-loc' in js and 'maint-mode--ferry' in js
    # Hangar / stand entry in the maintenance drawer.
    assert 'id="maint-hangar-input"' in js and 'saveMaintHangar' in js
    assert 'maint-strip-now-sub' in js and '.maint-hangar-input' in css
    # Aviation wording on the maintenance status chips (no plain "CRITICAL").
    assert "ok: { label: 'AIRWORTHY'" in js
    assert "warning: { label: 'CHECK DUE'" in js
    assert "critical: { label: 'DUE NOW'" in js
    assert "expired: { label: 'OVERDUE'" in js
    assert "label: 'CRITICAL'" not in js


def test_fleet_strip_photo_fills_full_slot_height():
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    seg = css.split(".fleet-row > .fleet-thumb img {")[1].split("}", 1)[0]
    assert "object-fit: cover;" in seg and "object-fit: contain" not in seg
    assert "width: 100%;" in seg and "height: 100%;" in seg
    assert "grid-template-columns: 300px minmax(0, 1fr);" in css
    assert ".fleet-row > .fleet-thumb {" in css and "width: 300px;" in css
    # Never stretch the photo: cover preserves aspect ratio (centre crop), no scaling transform.
    assert "object-fit: cover;" in seg and "transform: none;" in seg and "scale(" not in seg
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    assert "const stripPhoto = ac.photo_url || ac.photo_thumb_url || '';" in js


def test_flights_strip_redesign_callsign_fade_and_side_column():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    # Status pill + pilot on the right side of the strip (not in the old sub row).
    assert 'class="leg-side"' in js and 'leg-side-pilot' in js
    assert '<span class="leg-pilot"><i>Pilot ·</i>' not in js
    # Big flight number that fades between flight number and callsign.
    assert 'function flightCallsignLabel(f)' in js and 'function flightCycleHtml(f)' in js
    assert 'function cycleFlightFaces()' in js and 'setInterval(cycleFlightFaces, 3600)' in js
    assert 'data-flt-cycle' in js and 'flt-face' in js and 'flt-ghost' in js
    assert '.flt-cycle' in css and '.flt-cycle.is-swapping .flt-face { opacity: 0; }' in css
    assert '.leg-side .st-pill' in css and 'minmax(132px, 168px)' in css


def test_github_pages_homepage_compact_and_clean():
    html = Path("docs/index.html").read_text(encoding="utf-8")
    css = Path("docs/style.css").read_text(encoding="utf-8")
    # Same SWISS web fonts as the app / mobile PWA.
    assert 'font-family: "SwissText"' in css and 'font-family: "SwissHead"' in css
    assert 'mobile/fonts/chsans-regular-webfont.woff' in css
    # The hero uses the gate photo on the left and copy on the right.
    assert "assets/home-0.jpg" in html and Path("docs/assets/home-0.jpg").exists()
    assert html.index('class="hero-photo"') < html.index('class="hero-copy"')
    assert "grid-template-columns: minmax(0, 46%) minmax(0, 54%)" in css
    # Main SWISS logo + Edelweiss + Helvetic logos.
    assert "assets/swiss-logo-official.svg" in html
    assert "assets/airline-edelweiss.svg" in html and "assets/airline-helvetic.svg" in html
    assert Path("docs/assets/airline-edelweiss.svg").exists()
    assert Path("docs/assets/airline-helvetic.svg").exists()
    # Download Windows client + phone client, with the companion requirement.
    assert "releases/latest/download/SWISS-Dispatch.exe" in html
    assert "releases/latest/download/LX-Dispatch-android.apk" in html
    assert "Download for Android" in html
    assert ">Download LX-Dispatch-android.apk<" not in html
    assert "Android APK" not in html
    assert "can't work unless the Windows app is running" in html
    assert "accounts are connected" in html
    # Features described once (8 cards); no long old install/steps sections.
    assert html.count('class="card"') == 8
    assert "photo-band" not in html
    # Phone layout tweaks: one-line top bar, taller hero crop, stacked full-width buttons, one-row logos.
    mobile = css[css.index("@media (max-width: 600px)"):]
    assert "flex-wrap: nowrap" in mobile and "aspect-ratio: 5 / 4" in mobile
    assert ".cta-row { flex-direction: column" in mobile and "justify-content: center; width: 100%" in mobile
    assert "footer .links" in mobile
    # No closing photo band after the download section.
    assert "closing-photo" not in html and "mountains.png" not in html
    assert not Path("docs/assets/mountains.png").exists()
    assert "SWISS VIRTUAL · OCC DISPATCH" not in html
    assert "object-position: 50% 32%" in css
    assert 'id="install"' not in html and 'class="steps"' not in html


def test_pc_live_map_tab_with_weather_overlay():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    # New nav tab + panel, between Flights and My flight.
    assert 'id="nav-livemap" data-tab="livemap" aria-controls="tab-livemap"' in html
    assert 'id="tab-livemap"' in html and 'id="lv-map"' in html
    assert html.index('data-tab="rotation"') < html.index('data-tab="livemap"') < html.index('data-tab="myflight"')
    assert "'livemap'" in js.split("const TAB_IDS = [", 1)[1].split("]", 1)[0]
    # Phone-style live map: live flights only, chips, zoom/fit, plane markers, trails, route, flight card, follow.
    for needle in (
        "function updateLiveTab", "function liveTabDraw", "function fitLiveTabMap", "function liveMapCardHtml",
        "data-lv-select", "data-lv-zoom", "data-lv-layer", "function toggleLiveTabRadar",
        "api.rainviewer.com/public/weather-maps.json", "function destroyLiveTabMap",
        "if (tab === 'livemap') renderLiveMapTab()", "if (tab !== 'livemap') destroyLiveTabMap()",
        "if (activeTabNow === 'livemap') updateLiveTab()", "if (tab === 'livemap') renderLiveMapTab();",
    ):
        assert needle in js, needle
    # Live map shows live flights only.
    assert "filter((f) => f && f.status === 'live')" in js
    # Weather radar overlay: radar button, legend timestamp, radar pane above the base map & below routes.
    assert 'id="lv-radar-btn"' in html and 'id="lv-wx-time"' in html and 'data-lv-layer="radar"' in html
    assert "map.createPane('lvRadar')" in js and "pane: 'lvRadar'" in js
    assert "map.getPane('lvRadar').style.zIndex = 420" in js and "map.getPane('lvRoutes').style.zIndex = 430" in js
    # Satellite-only live map (Esri World Imagery raster tiles, no Protomaps vector map on this tab).
    lv_init = js.split("function ensureLiveTabMap()", 1)[1].split("function destroyLiveTabMap()", 1)[0]
    assert "World_Imagery/MapServer/tile/{z}/{y}/{x}" in lv_init and "protomapsL" not in lv_init
    assert "LIVE_TAB.baseLayer = L.tileLayer(" in lv_init
    # No "no live flights" overlay on top of the map; empty message lives in the side card only.
    assert 'id="lv-empty"' not in html and ".lv-empty " not in css and "lv-empty " not in html
    assert "lv-empty-card" in js
    # Zoom / fit / weather live in the gear dropdown (no +/-/Fit/Weather buttons on the map).
    assert 'id="lv-gear-btn"' in html and 'id="lv-menu"' in html and 'data-lv-zoom="in"' in html
    assert "data-lv-zoom=\"fit\"" in html and 'class="lv-ctl' not in html and "lv-controls" not in html
    assert "function closeLiveTabMenu()" in js and "closeLiveTabMenu()" in js
    # CSS for the new tab.
    for sel in (".lv-page", ".lv-stage", ".lv-legend", ".lv-card", ".lv-chip", ".lv-gear-btn", ".lv-menu"):
        assert sel in css, sel
    # Zoom-in flight labels: ride inside the plane icon (follow the aircraft), hidden below zoom 6,
    # callsign / flight level + climb-descend arrow (none when cruising) + speed / squawk.
    for needle in (
        "const LIVE_LABEL_MIN_ZOOM = 6", "function updateLiveTabLabels", "function liveTabLabelHtml", "function liveTabTipHtml",
        "function liveTabSquawk", "lv-labels-on", "map.on('zoomend', updateLiveTabLabels)",
        "vs > 100 ? '\\u2191' : (vs < -100 ? '\\u2193' : '')", "FL${String(Math.max(0, Math.round(alt / 100))).padStart(3, '0')}",
        "label: labelHtml", "marker._lvLabelHtml !== labelHtml",
    ):
        assert needle in js, needle
    assert 'class="fmap-label"' in js and 'class="lvt"' in js and 'Click for details' in js
    # Flightradar-style hover card: logo chip, type, timing + nm to go, ALT / GS / XPDR.
    for needle in ("lvt-logo", "lvt-type", "lvt-status", "nm to go", "lvt-stats", "XPDR", "airlineLogoChip(ac)"):
        assert needle in js, needle
    assert "marker.bindTooltip(() => liveTabTipHtml(marker._record || a)" in js
    for sel in (".lv-map .fmap-label", ".lv-map.lv-labels-on .fmap-label", ".fmap-label-txt", ".fmap-label-arr",
                ".leaflet-tooltip.lv-plane-tip", ".lvt-top", ".lvt-route", ".lvt-stats", ".lvt-foot"):
        assert sel in css, sel
    # Unloads and stays light: the map, trails, markers, card and radar timer are freed when leaving
    # the tab, losing focus, hiding / minimising the window or closing the app.
    destroy = js.split("function destroyLiveTabMap()", 1)[1].split("function liveTabFrameLabel", 1)[0]
    for needle in (
        "closeLiveTabMenu()", "clearInterval(LIVE_TAB.radarTimer)", "resizeObserver.disconnect()",
        "LIVE_TAB.map.remove()", "LIVE_TAB.trailsLayer = null", "LIVE_TAB.routesLayer = null",
        "LIVE_TAB.markerCache = null", "LIVE_TAB.trailLayers = null", "LIVE_TAB.radarLayer = null",
        "LIVE_TAB.flights = []", "LIVE_TAB.builtAt = 0",
    ):
        assert needle in destroy, needle
    assert "if (tab !== 'livemap') destroyLiveTabMap();" in js
    assert "destroyHomeFlightMap();\n  destroyLiveTabMap();" in js  # releaseAllMaps + disposeDesktopMaps
    # No map work while hidden / minimised / on another tab.
    assert "if (state.activeTab !== 'livemap' || document.hidden || uiSuspended()) return;" in js
    assert "if (state.activeTab !== 'livemap' || document.hidden || uiSuspended() || !window.L) return null;" in js
    assert "if (state.activeTab !== 'livemap' || document.hidden || uiSuspended()) return;\n  const map = ensureLiveTabMap();" in js
    # Trails are rebuilt only when the trail snapshot, point count or selected weight changes
    # (no per-poll polyline churn while the plane moves between tracker snapshots).
    assert "if (prev && prev.sig === sig) continue;" in js
    assert "LIVE_TAB.trailLayers[key] = { sig, layer };" in js
    assert "const sig = `${trailEntry?.at || 0}:${trailPts.length}:${isSel ? 1 : 0}`;" in js


def test_my_flight_always_shows_the_earliest_open_own_flight():
    # Running late for ZRH->BEG with the return BEG->ZRH already filed: the earlier flight
    # (not yet completed/cancelled) must stay the active My flight. A later flight flagged
    # live, or the last filed/clicked flight, must never take over.
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    phone = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    pick = js.split("function pickMyFlight()", 1)[1].split("function myFlightWeatherCard", 1)[0]
    assert "const open = myFlightsList()" in pick
    assert "f.status === 'live' || f.status === 'upcoming'" in pick
    assert ".sort((a, b) => flightDepartureMs(a) - flightDepartureMs(b) || Number(a.id) - Number(b.id));" in pick
    assert "return open[0] || null;" in pick
    assert "if (live.length) return live[0];" not in pick
    # The My flight page always renders pickMyFlight() — no pinned myFlightId override.
    page = js.split("function renderMyFlightPage()", 1)[1].split("const orig = f.origin.iata", 1)[0]
    assert "const pickedFlight = pickMyFlight();" in page
    assert "selectedMine" not in page
    # Route map + trail refresh follow the same active flight.
    assert "const picked = pickMyFlight();\n    if (picked) updateMyFlightRouteMap(withEffectiveStatus(picked));" in js
    assert "if (state.activeTab === 'myflight' && Number(pickMyFlight()?.id) === Number(key)) {" in js
    # Phone Home / detail pick the same earliest open own flight (no live-first shortcut).
    ph = phone.split("function pickOpenOwnFlight(mine)", 1)[1].split("function pickLiveFlight()", 1)[0]
    assert "sortByEtd(mine.filter((f) => f.status === 'live' || f.status === 'upcoming'))[0] || null" in ph
    assert "mine.find((f) => f.status === 'live')\n      || sortByEtd(mine.filter((f) => f.status === 'upcoming'))[0]" not in phone
    assert "return mine.find((f) => f.status === 'live') || sortByEtd(mine.filter((f) => f.status === 'upcoming'))[0] || null;" not in phone
    for name in ("heroFlight", "pickHomeFlight"):
        body = phone.split(f"function {name}()", 1)[1].split("}", 1)[0]
        assert "return pickOpenOwnFlight(ownFlights());" in body, name


def test_ground_progress_gates_maps_and_release_popup_rules():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    mobile_py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    flights_py = Path("app/services/flights.py").read_text(encoding="utf-8")
    # Flights-page forecast: on the ground the progress never advances with the clock; only an
    # airborne flight moves along the route (same rule as the phone forecast).
    fc = js.split("function flightForecast(f, nowMs = Date.now())", 1)[1]
    assert "if (!airborne) {\n      // On the ground (on stand / boarding / pushback / taxi / landed at the gate) the route" in fc
    assert "planElapsedS = 0;" in fc.split("if (!Number.isFinite(alongNm)) {", 1)[1][:700]
    assert "if not airborne:\n            # On the ground the route has not started" in mobile_py
    # Gates are per flight: no carry-over from the previous flight; GSX stand auto-fill only
    # for the LIVE flight (never an upcoming flight at the same airport).
    assert "carried_from" not in js and "Carried from" not in js
    assert "if (!finished && f.status !== 'live') return null;" in js
    assert "// Only the LIVE flight (the one the pilot is flying right now) gets its stand from GSX;" in js
    assert ".filter((f) => f.status === 'live')\n    .map((f) => ({ f, info: gsxGateForFlight(f) }))" in js
    assert "def _carried_departure_gate" not in flights_py
    # The release / OFP popup is never opened automatically.
    assert "maybeAutoOpenReleaseOnGsx" not in js
    # Fleet map is airport-only (never the live tracker position); My flight map is route-only.
    fleet_seg = js.split("// Fleet map is airport-only", 1)[1].split("const mapStatusText", 1)[0]
    assert "if (liveAir) ap = liveAir.origin;" in fleet_seg
    assert "live.track" not in fleet_seg and "posLat" not in fleet_seg
    assert "drawMyFlightTrail" not in js
    # Release window: a previous flight landed at the same airport and still deboarding lets
    # the pilot sign this flight's release; the flight itself only goes live after deboarding.
    assert "return aircraftOnStandLive(f) || previousFlightLandedHere(f);" in js
    assert "function previousFlightLandedHere(f)" in js
    assert "def previous_flight_landed_here(" in flights_py
    assert "prev_landed_here = previous_flight_landed_here(conn, base, now)" in flights_py


def test_aircraft_profile_lists_all_checks_with_d_check_at_the_bottom():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    # Checks are always listed Weekly -> A -> C -> D (D check at the bottom of the list).
    assert "const MAINT_CHECK_ORDER = { weekly: 0, a: 1, c: 2, d: 3 };" in js
    assert "function orderMaintChecks(checks)" in js
    drawer = js.split("function renderMaintDrawer(item)", 1)[1].split("function openMaintDrawer", 1)[0]
    assert "const orderedChecks = orderMaintChecks(item.checks || []);" in drawer
    # The aircraft (airframe) profile page shows all four checks for that aircraft.
    profile = js.split("function renderAirframeProfile(ac)", 1)[1].split("function closeAirframeProfile", 1)[0]
    assert 'id="airframe-checks"' in profile and "loadAirframeChecks(reg)" in profile
    loader = js.split("async function loadAirframeChecks(reg)", 1)[1].split("function closeAirframeProfile", 1)[0]
    assert "orderMaintChecks(entry.checks || []).map((c) => maintCheckCard(c, reg)).join('')" in loader
    assert "if (btn) { ev.preventDefault(); maintCompleteCheck(btn); }" in js
    assert ".airframe-checks" in css


def test_forecast_during_climb_uses_live_distance_and_speed_not_stale_tracker_eta():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    mobile_py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    fc = js.split("function flightForecast(f, nowMs = Date.now())", 1)[1]
    # Tracker ETA is only a fallback: live position + GS is used in the climb too, and a
    # tracker ETA implying >700 kt over the remaining distance is rejected.
    assert "if (hasPos) {" in fc and "if (Number.isFinite(gsLive) && gsLive >= 80) liveEteS = (dNm / gsLive) * 3600;" in fc
    assert "if (!Number.isFinite(liveEteS) && Number.isFinite(trackerEtaMs) && trackerEtaMs > nowMs + 30000" in fc
    assert "trackerEtaMs >= minTrackerEtaMs" in fc
    assert "if (Number.isFinite(remNm) && remNm >= 0 && Number.isFinite(gsLive) && gsLive > 80) {\n        const remS = (remNm / gsLive) * 3600;" in fc
    assert "trackerEta >= minEta" in fc
    assert "not (math.isfinite(live_ete_s) and live_ete_s > 0)" in mobile_py
    assert "if (not initial_climb) and has_pos and math.isfinite(gs_live) and gs_live >= 1:" not in mobile_py
    assert "not initial_climb and math.isfinite(rem_nm) and rem_nm >= 0" not in mobile_py


def test_qa_guards_for_maintenance_fetch_profile_checks_and_release_window():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    # Concurrent maintenance loads share the in-flight request (never a null/stale cache).
    assert "let MAINTENANCE_FETCHING = null;" in js
    assert "if (MAINTENANCE_FETCHING) return MAINTENANCE_FETCHING;" in js
    assert "MAINTENANCE_FETCHING = api('/api/maintenance').then((data) => {" in js
    # Aircraft-profile checks never get overwritten by a stale response after switching aircraft.
    assert 'id="airframe-checks" class="maint-drawer-checks" data-reg="${esc(reg)}"' in js
    assert "const stillSame = () => {" in js
    assert "String(state.profileReg || '').toUpperCase() === want" in js
    # Release window uses the IMMEDIATELY preceding active flight in chain order, like backend.
    prev_fn = js.split("function previousFlightLandedHere(f)", 1)[1].split("function releaseWindowAllowed(f)", 1)[0]
    assert "const prev = legs[idx - 1];" in prev_fn
    assert "if (idx <= 0) return false;" in prev_fn
    assert "String(prev.dest?.icao || '').toUpperCase() !== orig" in prev_fn


def test_mobile_pause_profile_and_time_strike_fixes():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    mob_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    mob_css = Path("docs/mobile/style.css").read_text(encoding="utf-8")
    mob_py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    cloud_py = Path("app/services/cloud.py").read_text(encoding="utf-8")
    # PC scheduled times are struck through when an actual / estimated time differs.
    assert "function timesDiffer(aIso, bIso)" in js
    assert "const depSchedOld = Boolean(actualDepIso) && timesDiffer(depIso, actualDepIso);" in js
    assert "const arrSchedOld = Boolean(arrTimeIso) && timesDiffer(schedArrIso, arrTimeIso);" in js
    assert "b${depSchedOld ? ' class=\"time-old\"' : ''}" in js
    assert ".fr-times b.time-old { text-decoration: line-through;" in css
    # Mobile detail + map card: new actual/estimated time green, old scheduled struck in grey.
    assert "const depTargetIso = actualDepIso || f.etd_utc || schedDepIso;" in mob_js
    assert "class=\"time-old-line\"><s>" in mob_js
    assert "b${depSchedOld ? ' class=\"old-time\"' : ''}" in mob_js
    assert ".fr-times b.old-time { text-decoration: line-through;" in mob_css
    # Sim paused: phone alert suppressed and pause flag relayed in the snapshot.
    assert '"sim_paused": _setting(conn, "sim_paused").strip() == "1" and _simconnect_detected(),' in mob_py
    assert 'set_setting(pause_conn, "sim_paused", "1" if action == "pause" else "0")' in mob_py
    assert "if (state.simPaused || (state.snap && state.snap.sim_paused)) return null;" in mob_js
    assert "if (typeof snap.sim_paused === 'boolean') {" in mob_js
    # Profile photo/signature row: verify the remote row exists and recreate when purged.
    assert "flight_events?id=eq.{raw_id}&select=id,kind&limit=1" in mob_py
    assert 'set_setting(conn, PROFILE_ROW_KEY, "")' in mob_py
    assert "profile_checked_at" in mob_py
    assert 'profile_public = {k: v for k, v in profile.items() if k not in ("photo", "signature")}' in mob_py
    # ID card: drawn signature saved in the profile; fallback is the pilot ID (not the name).
    assert 'id="profile-sign-canvas"' in js and "function profileSignPadInit()" in js
    assert "if (profileSignatureDraft != null) payload.signature = profileSignatureDraft;" in js
    assert 'class="idb-sign-img"' in js and "simbrief || 'N/A'" in js
    assert "profile_signature" in cloud_py and "clean_profile_signature" in cloud_py
    assert 'signature: p.signature || \'\'' in js and "signature: d.signature || p.signature || ''" in mob_js
    assert 'class="idb-sign-img"' in mob_js
    # Release OFP signature pad: no baseline line across the box.
    assert "linear-gradient(transparent calc(100% - 32px)" not in css
    # Top-bar weather bubble removed; home news slider taller.
    weather = css.split(".weather-tab {", 1)[1].split("}", 1)[0]
    assert "border: 0;" in weather and "background: transparent;" in weather and "box-shadow: none;" in weather
    assert ".home-news-track { position: relative; width: 100%; height: 380px;" in css


def test_cloudflare_worker_request_budget_reductions():
    cfg = Path("app/config.py").read_text(encoding="utf-8")
    cloud = Path("app/services/cloud.py").read_text(encoding="utf-8")
    mob_py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    mob_js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    # Desktop cloud sync / auth / shared fleet go straight to Supabase, not through the
    # Cloudflare Worker relay (keeps Worker requests for the phone relay only).
    assert "SUPABASE_ORIGIN = _SUPABASE_ORIGIN" in cfg
    assert "def _supabase_base()" in cloud
    assert 'return f"{_supabase_base()}/auth/v1/{path.lstrip(\'/\')}"' in cloud
    assert 'url = f"{_supabase_base()}/rest/v1/{path.lstrip(\'/\')}"' in cloud
    # Worker-facing loops have slow independent timers.
    assert "COMMANDS_POLL_SECONDS = 10.0" in mob_py
    assert "CLIENTS_POLL_SECONDS = 60.0" in mob_py
    assert "PROFILE_RECHECK_SECONDS = 300.0" in mob_py
    assert "SUBS_REFRESH_SECONDS = 120.0" in mob_py
    # Round 2 budget cuts: slow IDLE timers when no flight is live or near departure.
    assert "COMMANDS_POLL_IDLE_SECONDS = 30.0" in mob_py
    assert "CLIENTS_POLL_IDLE_SECONDS = 300.0" in mob_py
    assert "PROFILE_RECHECK_IDLE_SECONDS = 1800.0" in mob_py
    assert "SUBS_REFRESH_IDLE_SECONDS = 900.0" in mob_py
    assert "STATE_IDLE_MIN_INTERVAL_SECONDS = 30.0" in mob_py
    assert "STATE_IDLE_HEARTBEAT_SECONDS = 900.0" in mob_py
    assert "def _relay_is_hot(snapshot: dict) -> bool:" in mob_py
    assert "min_interval = 10.0 if hot else STATE_IDLE_MIN_INTERVAL_SECONDS" in mob_py
    assert "heartbeat = 120.0 if hot else STATE_IDLE_HEARTBEAT_SECONDS" in mob_py
    assert "commands_every = COMMANDS_POLL_SECONDS if hot else COMMANDS_POLL_IDLE_SECONDS" in mob_py
    assert "clients_every = CLIENTS_POLL_SECONDS if hot else CLIENTS_POLL_IDLE_SECONDS" in mob_py
    assert "subs_every = SUBS_REFRESH_SECONDS if hot else SUBS_REFRESH_IDLE_SECONDS" in mob_py
    assert 'if time.monotonic() - float(_runtime.get("commands_at") or 0.0) >= commands_every:' in mob_py
    assert 'order=id.desc&limit=25' in mob_py and "out.reverse()" in mob_py
    # Phone adaptive cadence: 10 s live / 15 s within 20 min of departure / 60 s idle, ticked
    # every 5 s; live polls fetch the snapshot detail in one request; presence every 5 min;
    # push subscription re-saved at most every 6 h (was every 30 s while open).
    assert "}, 5000);" in mob_js
    assert "if (flights.some((f) => f && f.status === 'live')) minGap = 10000;" in mob_js
    assert "else if (flights.some((f) => {" in mob_js and "minGap = 15000;" in mob_js
    assert "<= 20 * 60000;" in mob_js
    assert "let minGap = 60000;" in mob_js
    assert "const select = liveKnown ? 'id,at_utc,detail' : 'id,at_utc';" in mob_js
    assert "< 300000) return;" in mob_js
    assert "Date.now() - state.pushSavedAt > 6 * 3600000" in mob_js
    assert "> 30000) {" not in mob_js.split("async function syncPushRegistration()")[1].split("// ---------- Live map")[0]
    assert "lx_mobile_presence_row_" in mob_js
    assert "const patched = await rest(`flight_events?id=eq.${cached}`, { method: 'PATCH', body });" in mob_js
    # Worker CORS preflight caching + Android native adaptive poll cadence.
    worker = Path("cloudflare/worker.js").read_text(encoding="utf-8")
    assert '"Access-Control-Max-Age": "86400"' in worker
    java = Path("android/app/src/main/java/com/swissdispatch/mobile/RelayService.java").read_text(encoding="utf-8")
    assert "if (following || lastOwnHasLive) return 15L;" in java
    assert "if (lastOwnOnlyUpcoming) return 30L;" in java
    assert "return 60L;" in java
    assert "scheduleWithFixedDelay(this::pollOnce" not in java


def test_aircraft_photo_api_override_and_clear():
    from fastapi.testclient import TestClient
    from app.main import app
    png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
    with TestClient(app) as client:
        meta = client.get("/api/meta").json()
        fleet = [ac for al in meta["airlines"] for ac in al["aircraft"]]
        assert fleet
        reg = fleet[0]["reg"]
        # Invalid payloads are rejected; unknown registrations are 404.
        r = client.put(f"/api/aircraft/{reg}/photo", json={"data": "not-an-image"})
        assert r.status_code == 400, r.text
        r = client.put(f"/api/aircraft/{reg}/photo", json={"data": "data:image/png;base64," + "A" * 1_300_000})
        assert r.status_code == 400, r.text
        r = client.put("/api/aircraft/ZZZZ/photo", json={"data": png})
        assert r.status_code == 404, r.text
        # Saving a manual photo overrides the database / Planespotters photo in the fleet.
        r = client.put(f"/api/aircraft/{reg}/photo", json={"data": png})
        assert r.status_code == 200, r.text
        ac = r.json()["aircraft"]
        assert ac["photo_custom"] is True and ac["photo_url"] == png
        assert ac["photo_credit"] == "Custom photo" and ac["photo_page_url"] is None
        meta = client.get("/api/meta").json()
        found = [x for al in meta["airlines"] for x in al["aircraft"] if x["reg"] == reg][0]
        assert found["photo_custom"] is True and found["photo_url"] == png
        # Clearing it restores the normal database photo.
        r = client.put(f"/api/aircraft/{reg}/photo", json={"data": ""})
        assert r.status_code == 200, r.text
        assert r.json()["custom_photo"] is False
        ac = r.json()["aircraft"]
        assert ac["photo_custom"] is False and ac["photo_url"] != png


def test_aircraft_manual_photo_upload_and_crop_modal():
    schema = Path("app/schema.sql").read_text(encoding="utf-8")
    svc = Path("app/services/airframes.py").read_text(encoding="utf-8")
    main_py = Path("app/main.py").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS aircraft_photo" in schema
    assert "LEFT JOIN aircraft_photo ap ON ap.reg = ac.reg" in svc
    assert "def set_aircraft_photo(" in svc and "def clean_aircraft_photo(" in svc
    assert 'profile["photo_credit"] = "Custom photo"' in svc
    assert "DELETE FROM aircraft_photo WHERE reg = ?" in svc
    assert '@app.put("/api/aircraft/{reg}/photo")' in main_py
    assert "class AircraftPhotoIn(BaseModel):" in main_py
    # Crop / resize modal present with drag + zoom + fixed 1280x512 JPEG export.
    assert 'id="airframe-photo-modal"' in html and 'id="photo-crop-stage"' in html and 'id="photo-crop-zoom"' in html
    assert "data-airframe-photo-edit" in js and "data-airframe-photo-clear" in js
    assert "const AIRFRAME_PHOTO_OUT = { w: 1280, h: 512 };" in js
    assert "function photoCropExportDataUrl()" in js and "ctx.drawImage(img, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);" in js
    assert "function initAirframePhotoCrop()" in js and "initAirframePhotoCrop();" in js
    assert "/api/aircraft/${encodeURIComponent(reg)}/photo" in js
    assert "photoCropClamp();" in js and "setPointerCapture" in js
    assert ".photo-crop-stage" in css and "aspect-ratio: 2.5 / 1;" in css


def test_live_tab_radar_overlay_double_buffered_no_blink():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    seg = js.split("function liveTabAttachRadar()")[1].split("async function liveTabEnsureRadar()")[0]
    assert "LIVE_TAB.radarLayers = [front, back];" in seg
    assert "back.setUrl(liveTabRadarTileUrl(frame), false);" in js
    assert "back.on('load', finish);" in js and "back.setOpacity(LIVE_RADAR_OPACITY);" in js
    assert "front.setOpacity(0);" in js
    assert "LIVE_TAB.radarFront = 1 - LIVE_TAB.radarFront;" in js
    # The old layer is only touched after the next frame finished loading (never removed up-front).
    render = js.split("function liveTabRenderRadarFrame()")[1].split("function liveTabUpdateWxLabel()")[0]
    assert render.index("back.on('load', finish);") < render.index("back.setUrl(")
    assert "removeLayer" not in render
    # Instant swap (no opacity cross-fade, which caused a brightness pulse every frame).
    assert ".leaflet-lvRadar-pane .leaflet-layer { transition: none !important; }" in css
    assert "back.setZIndex(6);" in render and "front.setZIndex(5);" in render

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.services import simpause

PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


def test_release_pill_and_no_forgotten_release_toast():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    rel = js.split("function releaseWindowAllowed(f) {")[1].split("function dropChev()")[0]
    assert "if (f.status === 'live') return true;" in rel
    # Sign & Release pill on My flight (top actions + flight card) and on the Flights live card.
    assert js.count('release-pill" data-release-open="${f.id}"') >= 3
    assert "Sign &amp; Release</button>" in js
    assert ".release-pill" in css and "border-radius: 999px !important;" in css.split(".release-pill {")[1].split("}")[0]
    # The forgotten-release warning is a no-op / not called anymore.
    warn = js.split("function maybeWarnPushbackWithoutRelease() {")[1].split("function renderEvents(f)")[0]
    assert warn.strip().startswith("return;")
    assert "  maybeWarnPushbackWithoutRelease();" not in js


def test_fleet_dropdown_lists_every_aircraft():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    seg = js.split("function refreshFleetSelects()")[1].split("function findFleetAircraft(reg)")[0]
    assert "const shownAircraft = airlines.flatMap((al) => al.aircraft || []);" in seg
    assert "const list = chosenAirline.length ? chosenAirline : airlines;" not in seg
    assert "chosenAirline[0].aircraft[0].reg" in seg


def test_autofill_not_asked_again_after_import():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    assert "autofillImportedFlight: ''" in js
    assert "function autofillFlightKey(value) {" in js
    reset = js.split("function resetForm(prefill = null) {")[1].split("function ", 1)[0]
    assert "state.autofillImportedFlight = '';" in reset
    check = js.split("async function checkAutofillSuggestion()")[1].split("function scheduleAutofillSuggestion()")[0]
    assert "if (state.autofillImportedFlight && autofillFlightKey(fnForQuery) === state.autofillImportedFlight) return;" in check
    apply = js.split("async function applyAutofillSuggestion(data)")[1].split("async function checkAutofillSuggestion()")[0]
    assert "state.autofillImportedFlight = autofillFlightKey(data.flight_number" in apply


def test_pc_flights_page_strikes_scheduled_times_when_actuals_live():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    row = js.split("function renderRow(f) {")[1].split("/* ---------- flight following ---------- */")[0]
    assert "const actualDepIso = trk.out_utc || trk.off_utc || '';" in row
    assert "const depChanged = Boolean(actualDepIso) && timesDiffer(schedDepIso, actualDepIso);" in row
    assert "const arrChanged = Boolean(arrEstIso) && timesDiffer(schedArrIso, arrEstIso);" in row
    assert "const bigEtd = depChanged ? showTime(actualDepIso, oTz) : schedBigEtd;" in row
    assert "const bigEta = arrChanged ? showTime(arrEstIso, dTz) : schedBigEta;" in row
    assert 'class="leg-old-etd mono" title="Scheduled off-blocks' in row
    assert 'class="leg-old-eta mono" title="Scheduled on-blocks' in row
    assert "time-actual" in row
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert ".leg-old-etd, .leg-old-eta" in css


def test_sim_paused_detected_via_simconnect_not_tracker_lost():
    src = Path("app/services/simpause.py").read_text(encoding="utf-8")
    assert "probe.dll.SubscribeToSystemEvent(probe.hSimConnect, probe._pause_event_id, b\"Pause\")" in src
    assert "self._pause_state = int(event.dwData)" in src and "is_paused = probe._pause_state != 0" in src
    assert "def handle_id_event(self, event):" in src
    assert 'set_setting(conn, "sim_paused", wanted)' in src
    assert "start_background()" in src and "stop_background()" in src
    main_py = Path("app/main.py").read_text(encoding="utf-8")
    assert "simpause_service.start_background()" in main_py and "simpause_service.stop_background()" in main_py
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    missing = js.split("function liveTrackerMissing()")[1].split("function renderTrackerPill()")[0]
    assert "if (state.simPaused && state.simDetected) return null;" in missing
    pill = js.split("function renderTrackerPill() {")[1].split("function syncTrackerAlert()")[0]
    assert "SIM PAUSED" in pill and "SIM NOT DETECTED" in pill and "undetected" in pill
    assert "const simDetected = state.simDetected !== false;" in pill
    assert "if (Object.prototype.hasOwnProperty.call(data, 'sim_detected')) state.simDetected = Boolean(data.sim_detected);" in js
    assert "if (Object.prototype.hasOwnProperty.call(data, 'sim_paused')) state.simPaused = Boolean(data.sim_paused) && state.simDetected !== false;" in js
    assert "sim_detected = bool(simpause_service.connected())" in main_py
    # Phone already hides its tracker-lost overlay when sim_paused comes from the snapshot.
    mob = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "if (state.simPaused || (state.snap && state.snap.sim_paused)) return null;" in mob


def test_sim_paused_setting_exposed_and_written_by_probe():
    with TestClient(app) as client:
        try:
            # Connected SimConnect + pause event -> real SIM PAUSED.
            simpause._state["connected"] = True
            simpause._set_paused(True)
            meta = client.get("/api/meta").json()
            assert meta["sim_paused"] is True and meta["sim_detected"] is True
            flights = client.get("/api/flights").json()
            assert flights["sim_paused"] is True and flights["sim_detected"] is True
            simpause._set_paused(False)
            assert client.get("/api/meta").json()["sim_paused"] is False
            assert client.get("/api/flights").json()["sim_paused"] is False
            # No SimConnect session: a stale sim_paused=1 setting must never show as paused;
            # the UI gets SIM NOT DETECTED instead (sim_paused False + sim_detected False).
            simpause._state["connected"] = False
            simpause._set_paused(True)
            meta = client.get("/api/meta").json()
            assert meta["sim_detected"] is False and meta["sim_paused"] is False
            flights = client.get("/api/flights").json()
            assert flights["sim_detected"] is False and flights["sim_paused"] is False
        finally:
            simpause.set_paused_for_tests(False)
            simpause._state["connected"] = False
            with __import__("app.db", fromlist=["session"]).session() as conn:
                conn.execute("UPDATE settings SET value = '0' WHERE key = 'sim_paused'")
                conn.execute("UPDATE settings SET value = '0' WHERE key = 'sim_detected'")
                conn.commit()


def test_home_background_setting_video_photo_custom_single_source():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert 'poster="/static/welcome-hero.jpg"' not in html
    assert 'id="settings-welcome-background"' in html
    for value in ('value="video"', 'value="photo"', 'value="custom"'):
        assert value in html
    assert ".hero.hero-mode-video::before { background-image: none !important; animation: none !important; }" in css
    init = js.split("function initWelcomeVideo() {")[1].split("function initLiveMap()")[0]
    assert "if (bgMode === 'custom' && hasCustomBg) appliedMode = 'custom';" in init
    assert "if (appliedMode !== 'video') {" in init
    assert "video.removeAttribute('src'); video.load();" in init
    assert "heroEl.style.setProperty('--welcome-bg'," in init
    assert "welcome_background: welcomeMode" in js
    # Backend API: mode validation, custom upload, image endpoint.
    with TestClient(app) as client:
        try:
            r = client.patch("/api/settings", json={"welcome_background": "photo"})
            assert r.status_code == 200, r.text
            meta = client.get("/api/meta").json()
            assert meta["welcome_background"] == "photo"
            # Custom without an uploaded image is rejected.
            r = client.patch("/api/settings", json={"welcome_background": "custom"})
            assert r.status_code == 400
            # Upload + choose custom in one request (welcome_bg is processed before the mode).
            r = client.patch("/api/settings", json={"welcome_bg": PNG, "welcome_background": "custom"})
            assert r.status_code == 200, r.text
            meta = client.get("/api/meta").json()
            assert meta["welcome_background"] == "custom" and meta["welcome_has_custom"] is True
            img = client.get("/api/welcome-bg")
            assert img.status_code == 200 and img.headers["content-type"].startswith("image/png")
            assert img.content[:8] == b"\x89PNG\r\n\x1a\n"
            # Back to default video; custom image is still stored but not loaded by the hero.
            r = client.patch("/api/settings", json={"welcome_background": "video"})
            assert r.status_code == 200, r.text
            assert client.get("/api/meta").json()["welcome_background"] == "video"
            # Invalid custom payload rejected.
            r = client.patch("/api/settings", json={"welcome_bg": "not-an-image"})
            assert r.status_code == 400
        finally:
            client.patch("/api/settings", json={"welcome_background": "video", "welcome_bg": ""})

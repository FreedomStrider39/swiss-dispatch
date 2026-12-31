import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from app.db import row, session
from app.main import app
from app.services import cloud

PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
REG = "HB-JZQ"


class _Resp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def _fake_worker_store():
    store = {}
    calls = []
    seq = {"id": 0}

    def fake_request(method, url, headers=None, json=None, params=None):
        calls.append((method, url))
        parsed = urlparse(url)
        q = parse_qs(parsed.query)
        if not parsed.path.endswith("/rest/v1/flight_events"):
            return _Resp(404, {"message": "not found"})
        if method == "GET":
            kind = (q.get("kind") or [""])[0]
            items = list(store.values())
            rid_filter = (q.get("id") or [""])[0]
            if rid_filter.startswith("eq."):
                rid = int(rid_filter.split(".", 1)[1])
                items = [r for r in items if r["id"] == rid]
            if kind.startswith("eq."):
                items = [r for r in items if r["kind"] == kind[3:]]
            elif kind.startswith("like."):
                prefix = kind[5:].rstrip("*%")
                items = [r for r in items if r["kind"].startswith(prefix)]
            items.sort(key=lambda r: r["id"], reverse=True)
            sel = (q.get("select") or ["*"])[0]
            if sel != "*":
                cols = [c.strip() for c in sel.split(",")]
                items = [{c: r.get(c) for c in cols} for r in items]
            return _Resp(200, items)
        if method == "POST":
            body = json[0] if isinstance(json, list) else (json or {})
            seq["id"] += 1
            item = {"id": seq["id"], "kind": body.get("kind"), "detail": body.get("detail"), "at_utc": body.get("at_utc")}
            store[seq["id"]] = item
            return _Resp(201, [item])
        if method == "PATCH":
            rid = int((q.get("id") or ["eq.0"])[0].split(".", 1)[1])
            if rid in store:
                store[rid].update(json or {})
                return _Resp(200, [store[rid]])
            return _Resp(200, [])
        if method == "DELETE":
            if "kind" in q and q["kind"][0].startswith("eq."):
                kind = q["kind"][0][3:]
                for rid in [k for k, v in store.items() if v["kind"] == kind]:
                    store.pop(rid, None)
            elif "id" in q:
                store.pop(int(q["id"][0].split(".", 1)[1]), None)
            return _Resp(204, None)
        return _Resp(405, {})

    return store, calls, fake_request


def _cleanup_shared_photo():
    with session() as conn:
        conn.execute("DELETE FROM aircraft_photo WHERE UPPER(reg) = ?", (REG,))
        conn.execute("DELETE FROM settings WHERE key LIKE 'aircraft_shared_photo%' OR key LIKE 'aircraft_photo_relay%'")
        conn.commit()


def test_shared_aircraft_photo_publishes_pulls_and_clears_for_everyone(monkeypatch):
    store, calls, fake_request = _fake_worker_store()
    monkeypatch.setattr(cloud.config, "SUPABASE_URL", "https://relay.example.workers.dev")
    monkeypatch.setattr(cloud.config, "SUPABASE_ANON_KEY", "anon")
    monkeypatch.setattr(cloud, "configured", lambda: True)
    monkeypatch.setattr(cloud, "authenticated", lambda conn: True)
    monkeypatch.setattr(cloud, "current_user", lambda conn: {"id": "u1", "display_name": "Pilot One"})
    monkeypatch.setattr(cloud, "_request", fake_request)

    with TestClient(app) as client:  # ensures schema exists
        _cleanup_shared_photo()
        try:
            with session() as conn:
                assert cloud.push_shared_aircraft_photo(conn, REG, PNG) is True
                conn.commit()
            assert len(store) == 1 and next(iter(store.values()))["kind"] == f"aircraft_photo_{REG}"
            detail = json.loads(next(iter(store.values()))["detail"])
            assert detail["photo"] == PNG and detail["updated_by"] == "u1" and detail["updated_at"]

            # Another pilot's PC pulls the shared photo -> it becomes the local override.
            with session() as conn:
                conn.execute("DELETE FROM aircraft_photo WHERE UPPER(reg) = ?", (REG,))
                conn.execute("DELETE FROM settings WHERE key LIKE 'aircraft_shared_photo%'")
                conn.commit()
                changed = cloud._pull_shared_aircraft_photos(conn)
                conn.commit()
                assert changed == [REG]
                saved = row(conn, "SELECT photo FROM aircraft_photo WHERE UPPER(reg) = ?", (REG,))
                assert saved and saved["photo"] == PNG
                # A second pull with the same remote photo is a no-op.
                assert cloud._pull_shared_aircraft_photos(conn) == []
            assert any("like.aircraft_photo_*" in url for _, url in calls)

            # Updating the photo overrides it for everyone (same row, new detail).
            png2 = PNG[:-4] + "AAAA"
            with session() as conn:
                assert cloud.push_shared_aircraft_photo(conn, REG, png2) is True
                conn.commit()
            assert len(store) == 1
            assert json.loads(next(iter(store.values()))["detail"])["photo"] == png2
            with session() as conn:
                changed = cloud._pull_shared_aircraft_photos(conn)
                conn.commit()
                assert changed == [REG]
                assert row(conn, "SELECT photo FROM aircraft_photo WHERE UPPER(reg) = ?", (REG,))["photo"] == png2

            # Clearing on one PC removes the shared override and the other PC reverts to
            # the default airframe-database photo (the other PC still remembers the photo
            # it had pulled from the relay).
            with session() as conn:
                other_seen = cloud._shared_photo_seen(conn)
                assert cloud.push_shared_aircraft_photo(conn, REG, "") is True
                conn.commit()
            assert store == {}
            with session() as conn:
                cloud._save_shared_photo_seen(conn, other_seen)
                changed = cloud._pull_shared_aircraft_photos(conn)
                conn.commit()
                assert REG in changed
                assert row(conn, "SELECT photo FROM aircraft_photo WHERE UPPER(reg) = ?", (REG,)) is None

            # No relay configured -> best-effort no-op.
            monkeypatch.setattr(cloud.config, "SUPABASE_URL", "")
            with session() as conn:
                assert cloud.push_shared_aircraft_photo(conn, REG, PNG) is False
                assert cloud._pull_shared_aircraft_photos(conn) == []
        finally:
            _cleanup_shared_photo()


def test_put_aircraft_photo_endpoint_pushes_and_returns_cloud_state(monkeypatch):
    calls = []
    with TestClient(app) as client:
        _cleanup_shared_photo()
        try:
            created = client.post("/api/aircraft", json={"reg": REG, "type_icao": "A320", "skip_lookup": True})
            assert created.status_code == 201, created.text
            monkeypatch.setattr(cloud, "push_shared_aircraft_photo", lambda conn, reg, photo: calls.append((reg, bool(photo))) or True)
            saved = client.put(f"/api/aircraft/{REG}/photo", json={"data": PNG})
            assert saved.status_code == 200, saved.text
            assert calls == [(REG, True)] and "cloud_error" in saved.json()
            cleared = client.put(f"/api/aircraft/{REG}/photo", json={"data": ""})
            assert cleared.status_code == 200 and calls[-1] == (REG, False)
            # A failing shared sync is reported, never breaks the local save.
            def fail(conn, reg, photo):
                raise cloud.CloudError("relay down", 502)
            monkeypatch.setattr(cloud, "push_shared_aircraft_photo", fail)
            failed = client.put(f"/api/aircraft/{REG}/photo", json={"data": PNG})
            assert failed.status_code == 200 and "relay down" in failed.json()["cloud_error"]
            with session() as conn:
                assert row(conn, "SELECT photo FROM aircraft_photo WHERE UPPER(reg) = ?", (REG,))["photo"] == PNG
        finally:
            _cleanup_shared_photo()
            with session() as conn:
                conn.execute("DELETE FROM aircraft WHERE reg = ?", (REG,))
                conn.execute("DELETE FROM airframe_db WHERE reg = ?", (REG,))
                conn.commit()


def test_video_is_never_loaded_when_photo_or_custom_is_selected(monkeypatch):
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    assert 'id="hero-video" autoplay muted loop playsinline preload="none"' in html
    assert "function closeHeroVideo({ remove = false } = {})" in js
    assert "closeHeroVideo({ remove: true });\n    return;\n  }\n  video.preload = 'auto';" in js
    assert "if (welcomeMode !== 'video') closeHeroVideo({ remove: true });" in js
    assert "video.srcObject = null; video.load();" in js
    with TestClient(app) as client:
        try:
            assert client.patch("/api/settings", json={"welcome_background": "photo"}).status_code == 200
            assert client.get("/api/meta").json()["welcome_video_url"] == ""
            assert client.patch("/api/settings", json={"welcome_bg": PNG, "welcome_background": "custom"}).status_code == 200
            assert client.get("/api/meta").json()["welcome_video_url"] == ""
            assert client.patch("/api/settings", json={"welcome_background": "video"}).status_code == 200
            assert client.get("/api/meta").json()["welcome_video_url"].endswith("/static/welcome-hero.mp4")
        finally:
            client.patch("/api/settings", json={"welcome_background": "video", "welcome_bg": ""})


def test_my_flight_reorganized_cleanly_with_weather_boxes_and_ofp_categories():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    page = js.split("function renderMyFlightPage() {", 1)[1].split("function updateMyFlightRouteMap", 1)[0]
    assert "renderAirportWeatherBox(f, 'departure')" in page and "renderAirportWeatherBox(f, 'arrival')" in page
    assert "myFlightWeatherCard(f" not in page
    assert "renderOfpBriefingCard(f)" in page and "renderReleaseCard(f)" in page and "renderGatesSection(f, true)" in page
    assert "renderArrivalBriefing(f)" not in page and "renderDepartureBriefing(f)" not in page
    ofp = js.split("function renderOfpBriefingCard(f) {", 1)[1].split("function renderAirportWeatherBox(f, side) {", 1)[0]
    for group in ("'Flight'", "'Fuel'", "'Weights'", "'Route & times'"):
        assert group in ofp
    for label in ("'Cruise'", "'Cost index'", "'Endurance'", "'Ramp'", "'Trip'", "'Contingency'", "'Reserve'", "'ZFW'", "'TOW'", "'LDW'", "'Avg wind'", "'Enroute'", "'Block time'"):
        assert label in ofp, label
    ap = js.split("function renderAirportWeatherBox(f, side) {", 1)[1].split("function renderMyFlightPage() {", 1)[0]
    assert "weatherSlotHtml(icao" in ap and "briefingDropdownsHtml(f, briefing, side)" in ap
    assert "data-card=\"${side}-airport\"" in ap
    assert ".mf-airport-grid" in css and ".mf-ofp-groups" in css and ".mf-ofp-row" in css
    # No question-mark placeholders in the new My flight copy/templates.
    for chunk in (ofp, ap):
        assert ">??<" not in chunk and "\ufffd" not in chunk
    assert "<p class=\"page-sub\">Every flight" not in page


def test_turnaround_leg_filing_does_not_open_simbrief_or_replace_active_ofp():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    assert "function previousOpenLegFor(f)" in js
    submit = js.split("async function submitFlight(", 1)[1].split("function showFilingOverlay", 1)[0]
    assert "const prevOpenLeg = !editingId ? previousOpenLegFor(flight) : null;" in submit
    assert "if (prevOpenLeg) {" in submit and "startSimbriefAutoImport(flight.id);" in submit
    guarded = submit.split("if (prevOpenLeg) {", 1)[1].split("} else {", 1)[0]
    assert "sendFlightPlanToSimbrief(flight)" not in guarded and "startSimbriefAutoImport" not in guarded
    assert "SimBrief OFP not replaced" in guarded
    # The early unconditional SimBrief open after filing is gone.
    before_settab = submit.split("setTab('myflight');", 1)[0]
    assert "sendFlightPlanToSimbrief(flight);" not in before_settab


def test_my_flight_route_moved_from_top_to_detailed_navlog_card():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    page = js.split("function renderMyFlightPage() {", 1)[1].split("function updateMyFlightRouteMap", 1)[0]
    # The plain full-route strip is gone from the top of My flight.
    assert "renderFullRouteStrip(f)" not in page
    assert "${renderRouteBriefingCard(f)}" in page
    ops = page.split("const opsCol = `", 1)[1].split("const sideCol = `", 1)[0]
    assert ops.index("renderOfpBriefingCard(f)") < ops.index("renderRouteBriefingCard(f)") < ops.index("renderTimelineCard(f, forecast)")
    fn = js.split("function renderRouteBriefingCard(f) {", 1)[1].split("// One box per airport side", 1)[0]
    assert "const fixes = (Array.isArray(plan.fixes) ? plan.fixes : [])" in fn
    for col in ("Waypoint", "Via", "Dist", "Plan alt", "Plan GS", "Wind", "OAT"):
        assert col in fn, col
    assert "fmtAlt(x.alt)" in fn and "x.gs" in fn and "fmtWind(x.wd, x.ws)" in fn and "fmtOat(x.oat)" in fn
    assert "FL${Math.round(n / 100)}" in fn and "${Math.round(gs)} kt" in fn
    assert "b?.route || b?.route_ifps || f?.route" in fn
    assert "No SimBrief navlog fixes on file yet" in fn
    for cls in (".mf-route-line", ".mf-route-table-wrap", ".mf-route-table", ".mf-route-table th", ".mf-route-wp"):
        assert cls in css, cls
    assert "position: sticky;" in css and "max-height: 272px;" in css
    # The route card is a flat table/rows (no bubble/pill classes).
    assert "chip" not in fn and "badge" not in fn and "btn" not in fn


def test_reduced_mode_stops_ui_timers_and_slows_background_worker():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    mobile_py = Path("app/services/mobile.py").read_text(encoding="utf-8")
    main_py = Path("app/main.py").read_text(encoding="utf-8")
    # UI: long-lived intervals are cleared while minimised/hidden and restarted on return.
    assert "const appIntervals = [];" in js
    assert "function suspendAppIntervals()" in js and "function resumeAppIntervals()" in js
    assert "function reportWindowReduced(minimized)" in js
    assert "suspendAppIntervals();\n    releaseAllMaps();" in js
    assert "resumeAppIntervals();\n    resumeUiWork();" in js
    assert "fetch('/api/window-state', {" in js and "keepalive: true" in js
    for line in ("appInterval(updateClocks, 1000);", "appInterval(tickCountdowns, 1000);", "appInterval(cycleHomeNews, 5500);", "appInterval(() => refreshUpdateStatus(), 15000);"):
        assert line in js, line
    assert "setInterval(updateClocks, 1000);" not in js and "setInterval(tickCountdowns, 1000);" not in js
    for fn in ("cycleStatusPills", "cycleFlightFaces", "cycleDesktopHero"):
        body = js.split(f"function {fn}() {{", 1)[1].splitlines()[1]
        assert "if (uiSuspended()) return;" in body
    # Backend endpoint + reduced worker cadence / less cloud pulling.
    assert '@app.post("/api/window-state")' in main_py
    assert 'set_setting(conn, "window_minimized", "0")' in main_py
    assert "REDUCED_IDLE_SECONDS = 60.0" in mobile_py and "REDUCED_LIVE_SECONDS = 5.0" in mobile_py
    assert 'if _setting(conn, "window_minimized").strip() == "1":' in mobile_py
    assert 'if _setting(live_conn, "window_minimized").strip() == "1":' in mobile_py
    assert "pull_every = CLOUD_PULL_SECONDS * 2" in mobile_py
    with TestClient(app) as client:
        try:
            r = client.post("/api/window-state", json={"minimized": True})
            assert r.status_code == 200 and r.json()["minimized"] is True
            with session() as conn:
                assert row(conn, "SELECT value FROM settings WHERE key = 'window_minimized'")["value"] == "1"
            r = client.post("/api/window-state", json={"minimized": False})
            assert r.status_code == 200 and r.json()["minimized"] is False
            with session() as conn:
                assert row(conn, "SELECT value FROM settings WHERE key = 'window_minimized'")["value"] == "0"
        finally:
            with session() as conn:
                conn.execute("UPDATE settings SET value = '0' WHERE key = 'window_minimized'")
                conn.commit()


def test_phone_accepts_custom_shared_aircraft_photo_data_urls():
    mob = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "function safeAircraftPhotoUrl(value)" in mob
    assert "data:image\\/(?:png|jpe?g|webp);base64" in mob
    assert "s.length <= 1600000" in mob
    # All three phone aircraft-photo spots use the aircraft-photo validator, not the
    # plain http-only news/photo helper (which rejected custom data:image photos).
    assert mob.count("safeAircraftPhotoUrl(ac.photo_url || ac.photo_thumb_url)") == 2
    assert "safeAircraftPhotoUrl(ac && (ac.photo_url || ac.photo_thumb_url))" in mob
    assert "safeHttpUrl(ac.photo_url" not in mob and "safeHttpUrl(ac && (ac.photo_url" not in mob
    # javascript:/data:text/html URLs are still rejected by the helper.
    helper = mob.split("function safeAircraftPhotoUrl(value) {", 1)[1].split("\n  }", 1)[0]
    assert "/^https?:\\/\\//i.test(s)" in helper
    assert "return '';" in helper

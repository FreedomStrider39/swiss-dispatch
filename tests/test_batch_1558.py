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


def test_desktop_watch_panel_and_refresh_buttons_removed():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    assert "watch-panel" not in html
    assert 'id="refresh"' not in html
    assert 'id="zrh-board-refresh"' not in html
    assert 'id="settings-check-update"' in html
    assert 'id="news-article-modal"' in html
    assert 'id="home-news-slider"' in html

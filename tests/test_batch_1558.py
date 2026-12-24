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

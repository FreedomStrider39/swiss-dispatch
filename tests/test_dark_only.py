from pathlib import Path


def test_pc_is_dark_only_with_no_light_mode_toggle():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    # Dark theme is baked into the document before first paint; no saved-theme boot script.
    assert '<html lang="en" data-theme="dark">' in html
    assert 'id="theme-toggle"' not in html
    assert "dispatch_theme" not in html
    assert "theme-ico" not in html
    # The old toggle logic is gone; applyTheme always enforces dark and clears legacy prefs.
    theme_fn = js.split("function applyTheme() {", 1)[1].split("}", 1)[0]
    assert "document.documentElement.dataset.theme = 'dark';" in theme_fn
    assert "removeItem('dispatch_theme')" in theme_fn
    for gone in ("function toggleTheme", "function currentTheme", "toggleTheme", "#theme-toggle"):
        assert gone not in js, gone
    assert "#theme-toggle" not in css


def test_phone_is_dark_only_with_no_light_mode_toggle():
    js = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    css = Path("docs/mobile/style.css").read_text(encoding="utf-8")
    # No theme state, storage key, settings card or light-mode toggle on the phone.
    assert "state.theme" not in js and "setTheme" not in js
    assert "theme-light-toggle" not in js and "theme-card" not in js
    assert "Light mode" not in js and "Appearance" not in js
    assert "'lx_mobile_theme_v1'" in js  # only used to clear the legacy preference
    apply_fn = js.split("function applyTheme() {", 1)[1].split("}", 1)[0]
    assert "document.documentElement.dataset.theme = 'dark';" in apply_fn
    assert "#0b0e14" in apply_fn
    assert 'data-theme="light"' not in css and "theme-card" not in css
    assert "Light mode" not in css

from pathlib import Path


def test_maintenance_glossary_popup_tips_cover_terms_and_statuses():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert 'id="maint-tip-pop"' in html and 'class="maint-tip-pop hidden"' in html
    glossary = js.split("const MAINT_GLOSSARY = {", 1)[1].split("function maintTip(", 1)[0]
    for key in ("upcoming", "status_ok", "status_warning", "status_critical", "status_expired",
                "weekly", "a", "c", "d", "flight_hours", "landings", "remaining", "due_within",
                "check_location", "ferry", "current_location", "base", "line", "hangar",
                "action_complete", "swap", "activity", "guide"):
        assert f"{key}: {{ group:" in glossary, key
    # Definitions are real explanations, not placeholders.
    for phrase in ("No maintenance check is due", "heavy maintenance check", "empty ferry flight",
                   "most extensive heavy check", "Press after the check has been carried out",
                   "Plans C/D check deliveries", "follows the aircraft last flight"):
        assert phrase in glossary, phrase
    # Popup helpers and triggers.
    assert "function maintTip(key, text, cls = '')" in js
    assert "function maintTipBtn(key, label = '?')" in js
    assert "function openMaintTip(key, anchor)" in js and "function closeMaintTip()" in js
    assert "const groups = [];" in js and "Maintenance guide" in js
    assert "pop.dataset.tipKey === key && !pop.classList.contains('hidden')" in js
    # Status chips all open the right definition.
    chip = js.split("function checkStatusChip(status) {", 1)[1].split("function fmtRemaining", 1)[0]
    assert "const tipKey = `status_${status in map ? status : 'ok'}`;" in chip
    assert 'data-maint-tip="${tipKey}"' in chip
    # Strip, drawer and check cards expose tips.
    assert "maintTip(top.check_type, `${checkName} check`)" in js
    assert "maintTip('check_location', 'Check location')" in js
    assert "maintTip('current_location', 'Current location')" in js
    assert "maintTip('hangar', 'Hangar / stand')" in js
    assert "maintTipBtn('guide')" in js and "maintTipBtn('action_complete')" in js
    assert "maintTipBtn('weekly')" in js and "maintTipBtn('swap')" in js
    # Clicking a tip inside a strip must not open the drawer at the same time.
    board = js.split("$('#maint-board')?.addEventListener('click'", 1)[1].split("$('#maint-drawer-close')", 1)[0]
    assert "if (ev.target.closest('[data-maint-tip]')) return;" in board
    # Outside click / Escape closes; keyboard activation works.
    assert "trigger.closest('#maint-tip-pop')" in js
    assert "if (ev.key === 'Escape') closeMaintTip();" in js
    for rule in (".maint-tip-term", ".maint-tip-btn", ".maint-tip-pop", ".maint-tip-head", ".maint-tip-body", ".maint-tip-item"):
        assert rule in css, rule

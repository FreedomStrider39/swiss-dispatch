from pathlib import Path


def test_flight_plan_aircraft_picker_airline_filter_and_search():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    assert 'id="aircraft-picker"' in html and 'id="aircraft-picker-btn"' in html
    assert 'id="f-aircraft-airline"' in html and 'aria-label="Filter aircraft by airline"' in html
    assert 'id="f-aircraft-search"' in html and 'type="search"' in html
    assert 'id="aircraft-picker-list"' in html and 'role="listbox"' in html
    assert 'class="aircraft-native-select"' in html and 'name="aircraft" id="f-aircraft"' in html
    assert ".aircraft-picker-btn" in css and ".aircraft-picker-panel" in css and ".aircraft-picker-item" in css
    assert ".aircraft-native-select" in css
    # JS: airline + search filtering over every fleet aircraft.
    assert "function syncAircraftPickerDisplay()" in js and "function renderAircraftPickerList()" in js
    assert "function openAircraftPicker()" in js and "function closeAircraftPicker()" in js
    assert "function pickAircraftFromPicker(reg)" in js and "function initAircraftPicker()" in js
    seg = js.split("function renderAircraftPickerList()")[1].split("function openAircraftPicker()")[0]
    assert "airlineFilter !== 'all'" in seg and "fillAircraftPickerAirlines();" in seg
    assert "const tokens = String(state.aircraftPickerQuery || '').trim().toLowerCase().split(/\\s+/).filter(Boolean);" in seg
    assert "tokens.every((tok) => hay.includes(tok))" in seg
    assert "fillAircraftPickerAirlines();" in seg and 'data-aircraft-pick="${esc(ac.reg)}"' in seg
    assert "All airlines (${all.length})" in js.split("function fillAircraftPickerAirlines()")[1].split("function renderAircraftPickerList()")[0]
    # Availability metadata + picker sync wired into the existing aircraft selection flow.
    avail = js.split("function updateAircraftAvailability()")[1].split("/* ---------- aircraft picker")[0]
    assert "opt.dataset.reason = reason;" in avail and "opt.dataset.atOther = atOther ? loc : '';" in avail
    assert "syncAircraftPickerDisplay();" in avail
    assert "if (!options.length) { syncAircraftPickerDisplay(); return; }" in avail
    assert "if (el.id === 'f-aircraft' && typeof syncAircraftPickerDisplay === 'function') syncAircraftPickerDisplay();" in js
    assert "initAircraftPicker();" in js and "pickAircraftFromPicker(item.dataset.aircraftPick);" in js
    assert "document.addEventListener('click', (ev) => {\n    if (!state.aircraftPickerOpen) return;" in js

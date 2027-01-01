import contextlib
import json
import struct
import threading
import time

from fastapi.testclient import TestClient

from app.main import app
from app.services import discord_rpc
from app.services.discord_rpc import DiscordIPC, IDLE_LINES, build_activity, idle_activity, music_activity


def _frame(opcode: int, payload: dict) -> bytes:
    body = json.dumps(payload).encode("utf-8")
    return struct.pack("<II", opcode, len(body)) + body


class FakePipe:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.pending = bytearray()
        self.writes = bytearray()

    def write(self, data):
        self.writes.extend(data)
        return len(data)

    def flush(self):
        pass

    def read(self, size):
        while len(self.pending) < size and self.chunks:
            self.pending.extend(self.chunks.pop(0))
        out = bytes(self.pending[:size])
        del self.pending[:size]
        return out


def _live_flight():
    return {
        "id": 7,
        "flight_number": "LX1165",
        "status": "live",
        "etd_utc": "2026-12-22T11:30:00Z",
        "eta_utc": "2026-12-22T16:00:00Z",
        "origin": {"icao": "EDDS", "iata": "STR"},
        "dest": {"icao": "LSZH", "iata": "ZRH"},
        "aircraft": {"reg": "HB-JCG"},
        "gates": {"departure": "14", "arrival": "A9"},
        "timing": {"code": "on_time", "label": "ON TIME"},
        "track": {
            "status": "airborne",
            "off_utc": "2026-12-22T11:34:00Z",
            "position": {"on_ground": 0},
        },
        "ofp_plan": {
            "taxi_in_s": 600,
            "fixes": [
                {"id": "STR", "d": 0, "t": 0, "lat": 48.69, "lon": 9.22, "st": "CLB"},
                {"id": "MID", "d": 75, "t": 900, "lat": 49.5, "lon": 6.0, "st": "CRZ"},
                {"id": "ZRH", "d": 150, "t": 1800, "lat": 47.46, "lon": 8.55, "st": "DSC"},
            ],
        },
    }


def test_discord_live_activity_elevatex_style():
    now = time.time() * 1000
    act = build_activity([_live_flight()], now)
    assert act["details"].startswith("LX1165")
    assert "STR-ZRH" in act["details"]
    assert "HB-JCG" in act["details"]
    assert act["assets"]["large_image"] == "mweb-swiss_1_"
    assert act["timestamps"]["start"] > 0
    states = {build_activity([_live_flight()], now + off)["state"] for off in (0, 10000, 20000)}
    assert any("NM remaining" in s for s in states)
    assert any(s.startswith("Overhead ") for s in states)
    assert any(s.startswith("Estimated time en-route:") for s in states)


def test_discord_idle_lines_rotate_when_no_live_flight():
    a = idle_activity(0)
    b = idle_activity(45000)
    assert a["details"].startswith("At the terminal \u00b7 LSZH \u00b7")
    assert a["state"] == IDLE_LINES[0]
    assert b["state"] == IDLE_LINES[1]
    upcoming = {**_live_flight(), "status": "upcoming", "track": {"status": "scheduled", "source": "volanta"}}
    no_live = build_activity([upcoming], 0)
    assert no_live["details"].startswith("Next: LX1165 \u00b7 STR-ZRH")
    assert no_live["state"]  # useful next-flight line instead of the app name
    assert "tracker-volanta.png" in no_live["assets"]["small_image"]
    assert "Volanta" in no_live["assets"]["small_text"]


def test_discord_live_activity_uses_tracker_small_image():
    f = _live_flight()
    f["track"]["source"] = "volanta"
    vol = build_activity([f], time.time() * 1000)
    assert "tracker-volanta.png" in vol["assets"]["small_image"]
    assert "Volanta" in vol["assets"]["small_text"]
    f["track"]["source"] = "elevatex"
    ex = build_activity([f], time.time() * 1000)
    assert "tracker-elevatex.png" in ex["assets"]["small_image"]
    assert "ElevateX" in ex["assets"]["small_text"]


def test_discord_ipc_handshake_and_set_activity_framing():
    ready = _frame(1, {"cmd": "DISPATCH", "evt": "READY", "data": {}})
    reply = _frame(1, {"cmd": "SET_ACTIVITY", "evt": None, "data": {}})
    fake = FakePipe([ready, reply, reply])
    client = DiscordIPC("1584984932093006016")
    client._open_pipe = lambda: (setattr(client, "_fh", fake) or True)
    client.connect()
    activity = {"details": "Operating LX1165", "state": "CRUISE · GATE 14"}
    client.set_activity(activity)
    client.set_activity(None)

    frames = []
    data = bytes(fake.writes)
    offset = 0
    while offset < len(data):
        opcode, length = struct.unpack_from("<II", data, offset)
        offset += 8
        payload = json.loads(data[offset:offset + length].decode("utf-8"))
        offset += length
        frames.append((opcode, payload))
    assert frames[0][0] == 0
    assert frames[0][1] == {"v": 1, "client_id": "1584984932093006016"}
    assert frames[1][0] == 1 and frames[1][1]["cmd"] == "SET_ACTIVITY"
    assert frames[1][1]["args"]["activity"] == activity
    assert frames[2][1]["cmd"] == "SET_ACTIVITY"
    assert frames[2][1]["args"].get("activity") is None


def test_discord_rpc_settings_toggle():
    with TestClient(app) as client:
        data = client.get("/api/settings").json()
        assert data["discord_rpc"] is True
        assert data["discord_rpc_status"]["client_id"] == "1584984932093006016"
        off = client.patch("/api/settings", json={"discord_rpc": False})
        assert off.status_code == 200
        assert off.json()["discord_rpc"] is False
        on = client.patch("/api/settings", json={"discord_rpc": True})
        assert on.status_code == 200
        assert on.json()["discord_rpc"] is True


def test_discord_worker_uses_tracker_name_and_clean_separators():
    from pathlib import Path
    from app.services import discord_rpc

    src = Path("app/services/discord_rpc.py").read_text(encoding="utf-8")
    assert "runtime_settings.tracker_name(conn)" in src
    assert "runtime_settings.tracker(conn)" not in src
    act = discord_rpc.idle_activity(0, [])
    assert "?" not in act["details"]
    assert "\u00b7" in act["details"]


def test_discord_presence_only_shows_signed_in_pilots_flights():
    from app.services.discord_rpc import _own_flights_for_presence

    mine = {**_live_flight(), "id": 1, "flight_number": "LX100", "pilot": {"id": "me-uuid", "name": "Me"}}
    theirs = {**_live_flight(), "id": 2, "flight_number": "LX200", "pilot": {"id": "other-uuid", "name": "Other"}}
    legacy = {**_live_flight(), "id": 3, "flight_number": "LX300", "pilot": {"id": None, "name": None}}
    own = _own_flights_for_presence([theirs, mine, legacy], "me-uuid")
    assert [f["id"] for f in own] == [1, 3]
    act = build_activity(own, time.time() * 1000)
    assert "LX100" in act["details"] and "LX200" not in act["details"]
    # Signed out / local mode: another owner's cloud flight must still never appear.
    assert [f["id"] for f in _own_flights_for_presence([theirs, legacy], "")] == [3]


def _ground_live_flight(**overrides):
    base = _live_flight()
    base["etd_utc"] = "2026-12-22T11:30:00Z"
    base["eta_utc"] = "2026-12-22T12:40:00Z"
    base["gates"] = {"departure": "A48", "arrival": "B12"}
    base["track"] = {
        "status": "scheduled",
        "position": {"on_ground": 1, "lat": 47.46, "lon": 8.55, "gs_kt": 0},
    }
    base.update(overrides)
    return base


def _states_over_window(flight, base_ms, step=10000, count=4):
    return {build_activity([flight], base_ms + i * step)["state"] for i in range(count)}


def test_discord_ground_live_flight_shows_ground_status_never_overhead():
    now = 1766400000000.0  # fixed clock
    f = _ground_live_flight()
    act = build_activity([f], now)
    assert act["details"].startswith("LX1165 \u00b7 STR-ZRH")
    assert "timestamps" not in act
    states = _states_over_window(f, now)
    assert all("Overhead" not in s and "NM remaining" not in s and "Estimated time" not in s for s in states)
    assert any(s.startswith("ON STAND") and "Gate A48" in s for s in states)
    assert any("Departs 11:30Z" in s for s in states)

    boarding = _ground_live_flight(track={"status": "boarding", "position": {"on_ground": 1}})
    assert any("BOARDING" in s for s in _states_over_window(boarding, now))
    taxi = _ground_live_flight(track={"status": "taxi", "position": {"on_ground": 1}})
    assert any(s.startswith("TAXI") for s in _states_over_window(taxi, now))
    push = _ground_live_flight(track={
        "status": "taxi", "out_utc": "2026-12-22T11:20:00Z", "position": {"on_ground": 1},
    })
    assert any(s.startswith("TAXI") for s in _states_over_window(push, now))
    push2 = _ground_live_flight(track={"status": "scheduled", "out_utc": "2026-12-22T11:20:00Z"})
    assert any(s.startswith("PUSHBACK") for s in _states_over_window(push2, now))
    landed = _ground_live_flight(track={
        "status": "landed", "off_utc": "2026-12-22T11:34:00Z", "on_utc": "2026-12-22T12:35:00Z",
        "position": {"on_ground": 1},
    })
    landed_states = _states_over_window(landed, now)
    assert any(s.startswith("LANDED") for s in landed_states)
    assert any("Arrived 12:35Z" in s and "Gate B12" in s for s in landed_states)
    at_stand = _ground_live_flight(track={
        "status": "in_block", "off_utc": "2026-12-22T11:34:00Z", "on_utc": "2026-12-22T12:35:00Z",
        "in_utc": "2026-12-22T12:40:00Z", "position": {"on_ground": 1},
    })
    assert any(s.startswith("AT STAND") for s in _states_over_window(at_stand, now))


def test_discord_airborne_flight_wins_over_live_on_ground_and_idle_keeps_lines():
    now = 1766400000000.0
    ground = _ground_live_flight(etd_utc="2026-12-22T09:00:00Z")
    airborne = _live_flight()
    act = build_activity([ground, airborne], now)
    assert act["details"].startswith("LX1165 \u00b7 STR-ZRH")
    states = _states_over_window(airborne, now)
    assert any("NM remaining" in s for s in states)
    # No live flight at all -> idle (next-flight block when one is upcoming, else idle lines).
    upcoming = _ground_live_flight(status="upcoming", track={"status": "scheduled"})
    idle_next = build_activity([upcoming], now)
    assert idle_next["details"].startswith("Next: LX1165")
    assert idle_next["state"] not in IDLE_LINES
    none = build_activity([], now)
    assert none["details"].startswith("At the terminal \u00b7 LSZH \u00b7")
    assert none["state"] in IDLE_LINES


def test_discord_ground_presence_uses_gsx_phase_while_on_stand():
    now = 1766400000000.0
    f = _ground_live_flight()
    for phase, want in (
        ("Boarding", "BOARDING"), ("Pushback", "PUSHBACK"), ("Deboarding", "DEBOARDING"),
        ("Refueling", "REFUELING"), ("Catering", "CATERING"), ("Services completed", "PRE-BOARDING"),
        ("On stand", "ON STAND"),
    ):
        gsx = {"available": True, "running": True, "phase": phase}
        states = {build_activity([f], now + i * 10000, gsx=gsx)["state"] for i in range(2)}
        assert any(s.startswith(want) for s in states), (phase, states)
    # GSX idle / unavailable -> tracker-only wording (never the GSX phase).
    for gsx in ({"available": True, "running": False, "phase": "Boarding"}, {"available": False}, {}):
        states = {build_activity([f], now + i * 10000, gsx=gsx)["state"] for i in range(2)}
        assert any(s.startswith("ON STAND") for s in states), (gsx, states)
    # Tracker movement wins over GSX's stand phase.
    taxi = _ground_live_flight(track={"status": "taxi", "out_utc": "2026-12-22T11:20:00Z"})
    states = {build_activity([taxi], now + i * 10000, gsx={"available": True, "running": True, "phase": "Boarding"})["state"] for i in range(2)}
    assert any(s.startswith("TAXI") for s in states), states


def test_discord_at_stand_shows_deboarding_when_gsx_is_deboarding():
    now = 1766400000000.0
    landed_at_gate = {
        **_ground_live_flight(),
        "track": {
            "status": "in_block", "off_utc": "2026-12-22T11:34:00Z",
            "on_utc": "2026-12-22T12:35:00Z", "in_utc": "2026-12-22T12:40:00Z",
            "position": {"on_ground": 1},
        },
    }
    states = {build_activity([landed_at_gate], now + i * 10000)["state"] for i in range(2)}
    assert any(s.startswith("AT STAND") for s in states), states
    gsx_phase = {"available": True, "running": True, "phase": "Deboarding"}
    states = {build_activity([landed_at_gate], now + i * 10000, gsx=gsx_phase)["state"] for i in range(2)}
    assert any(s.startswith("DEBOARDING") for s in states), states
    gsx_svc = {
        "available": True, "running": True, "phase": "On stand",
        "services": [{"id": "Deboarding", "active": True, "state": "In progress"}],
    }
    states = {build_activity([landed_at_gate], now + i * 10000, gsx=gsx_svc)["state"] for i in range(2)}
    assert any(s.startswith("DEBOARDING") for s in states), states
    # Deboarding service only requested/inactive does not count.
    idle_svc = {
        "available": True, "running": True, "phase": "On stand",
        "services": [{"id": "Deboarding", "active": False, "state": "Completed"}],
    }
    states = {build_activity([landed_at_gate], now + i * 10000, gsx=idle_svc)["state"] for i in range(2)}
    assert any(s.startswith("AT STAND") for s in states), states


def test_music_activity_is_listening_card_with_title_and_artist():
    song = {"playing": True, "title": "Famous Dex - Annoyed (Remix)", "artist": "Famous Dex", "provider": "audiomack"}
    act = music_activity(song)
    assert act["type"] == 2  # Discord ActivityType.Listening -> "Listening to <details>"
    assert act["details"] == "Famous Dex - Annoyed (Remix)"
    assert act["state"] == "Famous Dex"
    assert act["assets"]["large_image"] == "mweb-swiss_1_"
    assert "SWISS Dispatch" in act["assets"]["large_text"]
    assert music_activity({**song, "playing": False}) is None
    assert music_activity({"playing": True, "title": "   ", "artist": "X"}) is None
    long = music_activity({"playing": True, "title": "A" * 300, "artist": "B" * 300})
    assert len(long["details"]) <= 128 and len(long["state"]) <= 128


def test_idle_presence_alternates_between_listening_and_default_idle_messages(monkeypatch):
    monkeypatch.setattr(discord_rpc, "_MUSIC_PRESENCE", None)
    song = {"playing": True, "title": "Yellow", "artist": "Coldplay", "provider": "youtube"}
    upcoming = {**_live_flight(), "status": "upcoming", "track": {"status": "scheduled"}}
    # Listening phase uses the Listening card, over both idle lines and a next-flight card.
    listen_lines = idle_activity(0, music=song, music_phase=True)
    listen_next = build_activity([upcoming], 0, music=song, music_phase=True)
    for act in (listen_lines, listen_next):
        assert act["type"] == 2 and act["details"] == "Yellow" and act["state"] == "Coldplay"
    # Default phase falls back to the normal idle/next-flight presence.
    base_lines = idle_activity(0, music=song, music_phase=False)
    base_next = build_activity([upcoming], 0, music=song, music_phase=False)
    assert base_lines["details"].startswith("At the terminal \u00b7 LSZH \u00b7") and base_lines["state"] in IDLE_LINES
    assert "type" not in base_lines
    assert base_next["details"].startswith("Next: LX1165") and "type" not in base_next
    # A live flight always wins over music, even in the music phase.
    live = build_activity([_live_flight()], time.time() * 1000, music=song, music_phase=True)
    assert live["details"].startswith("LX1165") and "type" not in live
    # No music -> music phase flag is ignored.
    assert idle_activity(0, music=None, music_phase=True)["state"] in IDLE_LINES


def test_set_music_presence_stores_only_playing_tracks_and_wakes_worker(monkeypatch):
    monkeypatch.setattr(discord_rpc, "_MUSIC_PRESENCE", None)
    discord_rpc._WAKE.clear()
    discord_rpc.set_music_presence({"playing": True, "title": "  Yellow  ", "artist": " Coldplay ", "provider": "YOUTUBE"})
    assert discord_rpc._WAKE.is_set()
    assert discord_rpc.music_presence() == {"playing": True, "title": "Yellow", "artist": "Coldplay", "provider": "youtube"}
    discord_rpc._WAKE.clear()
    discord_rpc.set_music_presence({"playing": False, "title": "Yellow", "artist": "Coldplay"})
    assert discord_rpc.music_presence() is None and discord_rpc._WAKE.is_set()
    discord_rpc._WAKE.clear()
    discord_rpc.set_music_presence({"playing": True, "title": "  "})
    assert discord_rpc.music_presence() is None
    discord_rpc._WAKE.clear()


def test_music_presence_endpoint(monkeypatch):
    monkeypatch.setattr(discord_rpc, "_MUSIC_PRESENCE", None)
    discord_rpc._WAKE.clear()
    with TestClient(app) as client:
        res = client.post("/api/music/presence", json={"playing": True, "title": "Annoyed", "artist": "Famous Dex", "provider": "audiomack"})
        assert res.status_code == 200 and res.json()["ok"] is True
        assert discord_rpc.music_presence() == {"playing": True, "title": "Annoyed", "artist": "Famous Dex", "provider": "audiomack"}
        res = client.post("/api/music/presence", json={"playing": False})
        assert res.status_code == 200 and discord_rpc.music_presence() is None
    discord_rpc._WAKE.clear()


def test_discord_worker_alternates_listening_and_idle_while_music_plays(monkeypatch):
    """Idle + music: Listening first, then default idle lines, alternating every MUSIC_ALTERNATION_SEC."""
    monkeypatch.setattr(discord_rpc, "_MUSIC_PRESENCE", None)
    song = {"playing": True, "title": "Yellow", "artist": "Coldplay", "provider": "youtube"}
    state = {"calls": 0, "activities": []}

    class FakeClient:
        connected = False
        pipe = "pipe"

        def connect(self):
            self.connected = True

        def close(self):
            self.connected = False

        def set_activity(self, activity):
            state["activities"].append(activity)

    @contextlib.contextmanager
    def fake_session():
        yield object()

    def fake_list_flights(conn, now):
        state["calls"] += 1
        return []

    monkeypatch.setattr(discord_rpc, "DiscordIPC", lambda client_id: FakeClient())
    monkeypatch.setattr(discord_rpc, "session", fake_session)
    monkeypatch.setattr(discord_rpc, "setting", lambda conn, key, default="": default)
    monkeypatch.setattr(discord_rpc.runtime_settings, "discord_rpc_enabled", lambda conn: True)
    monkeypatch.setattr(discord_rpc.runtime_settings, "tracker_name", lambda conn: "elevatex")
    monkeypatch.setattr(discord_rpc, "MUSIC_ALTERNATION_SEC", 0.12)
    monkeypatch.setattr(discord_rpc, "IDLE_HEARTBEAT_SEC", 5.0)
    from app.services import flights as flights_service
    monkeypatch.setattr(flights_service, "list_flights", fake_list_flights)

    def wait_for(cond, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.01)
        return False

    discord_rpc._STOP.clear()
    discord_rpc._WAKE.clear()
    thread = threading.Thread(target=discord_rpc._run, name="test-discord-music-worker", daemon=True)
    try:
        thread.start()
        assert wait_for(lambda: len(state["activities"]) == 1)
        assert state["activities"][-1]["details"].startswith("At the terminal")  # no music yet: default idle
        calls_before = state["calls"]
        time.sleep(0.2)
        assert state["calls"] == calls_before, "idle without music must not poll flights"

        # Song starts -> Listening appears immediately and wakes the worker.
        discord_rpc.set_music_presence(song)
        assert wait_for(lambda: len(state["activities"]) >= 2 and state["activities"][-1].get("type") == 2)
        assert state["activities"][-1]["details"] == "Yellow"
        # Then it alternates to the default idle messages and back to Listening.
        assert wait_for(lambda: len(state["activities"]) >= 3 and "type" not in state["activities"][-1])
        assert state["activities"][-1]["details"].startswith("At the terminal")
        assert wait_for(lambda: len(state["activities"]) >= 4 and state["activities"][-1].get("type") == 2)
        # Music pauses -> back to plain idle and no more alternation polling.
        discord_rpc.set_music_presence({"playing": False})
        assert wait_for(lambda: "type" not in state["activities"][-1] and state["activities"][-1]["details"].startswith("At the terminal"))
        time.sleep(0.15)
        settled = state["calls"]
        time.sleep(0.25)
        assert state["calls"] == settled, "alternation polling must stop when music stops"
    finally:
        discord_rpc._STOP.set()
        discord_rpc._WAKE.set()
        thread.join(timeout=2.0)
        discord_rpc._STOP.clear()
        discord_rpc._WAKE.clear()

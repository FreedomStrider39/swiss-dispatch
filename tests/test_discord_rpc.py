import json
import struct
import time

from fastapi.testclient import TestClient

from app.main import app
from app.services.discord_rpc import DiscordIPC, IDLE_LINES, build_activity, idle_activity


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

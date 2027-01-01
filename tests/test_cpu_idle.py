import contextlib
import threading
import time
from pathlib import Path


def test_cloud_reuses_keepalive_http_client():
    from app.services import cloud

    cloud._HTTP_CLIENT = None
    try:
        first = cloud._http_client()
        second = cloud._http_client()
        assert first is second
        assert first.follow_redirects is True
        assert not first.is_closed
        # _request uses the shared client instead of building a new SSL context per call.
        src = Path("app/services/cloud.py").read_text(encoding="utf-8")
        assert "return _http_client().request(method, url, headers=headers, json=json, params=params)" in src
        assert "with httpx.Client(timeout=HTTP_TIMEOUT, follow_redirects=True) as client:" not in src
        assert "max_keepalive_connections=6" in src and "keepalive_expiry=30.0" in src
    finally:
        if cloud._HTTP_CLIENT is not None:
            cloud._HTTP_CLIENT.close()
            cloud._HTTP_CLIENT = None


def test_discord_notify_wakes_worker_and_worker_is_event_driven(monkeypatch):
    from app.services import discord_rpc

    # notify() is a cheap event flag; the worker itself is tested below.
    discord_rpc._WAKE.clear()
    discord_rpc.notify()
    assert discord_rpc._WAKE.is_set()
    discord_rpc._WAKE.clear()

    src = Path("app/services/discord_rpc.py").read_text(encoding="utf-8")
    assert "IDLE_HEARTBEAT_SEC = 60.0" in src
    assert "IDLE_UPDATE_INTERVAL_SEC" not in src and "NEAR_DEPARTURE_MIN" not in src
    assert "if not refresh and not live_mode:" in src
    assert "woke = _WAKE.wait(delay)" in src and "refresh = bool(woke)" in src
    assert "MUSIC_ALTERNATION_SEC = 20.0" in src
    assert "if live_mode:\n                        delay = UPDATE_INTERVAL_SEC" in src
    assert "elif music_alternation:\n                        delay = max(0.25, min(IDLE_HEARTBEAT_SEC, music_due - time.monotonic()))" in src
    assert "delay = IDLE_HEARTBEAT_SEC" in src
    main_src = Path("app/main.py").read_text(encoding="utf-8")
    assert "discord_rpc_service.notify()" in main_src
    assert main_src.count("discord_rpc_service.notify()") >= 3  # _cloud_post + /api/flights + settings

    state = {"flights": [], "calls": 0, "activities": []}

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
        return list(state["flights"])

    def fake_build_activity(flights, now_ms, tracker_name="elevatex", **kwargs):
        live = any(f.get("status") == "live" for f in flights)
        return {"details": "LIVE" if live else "IDLE", "state": tracker_name}

    monkeypatch.setattr(discord_rpc, "DiscordIPC", lambda client_id: FakeClient())
    monkeypatch.setattr(discord_rpc, "session", fake_session)
    monkeypatch.setattr(discord_rpc, "setting", lambda conn, key, default="": default)
    monkeypatch.setattr(discord_rpc.runtime_settings, "discord_rpc_enabled", lambda conn: True)
    monkeypatch.setattr(discord_rpc.runtime_settings, "tracker_name", lambda conn: "elevatex")
    monkeypatch.setattr(discord_rpc, "build_activity", fake_build_activity)
    monkeypatch.setattr(discord_rpc, "UPDATE_INTERVAL_SEC", 0.05)
    monkeypatch.setattr(discord_rpc, "IDLE_HEARTBEAT_SEC", 5.0)
    from app.services import flights as flights_service
    monkeypatch.setattr(flights_service, "list_flights", fake_list_flights)

    def wait_for(cond, timeout=2.0):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.01)
        return False

    discord_rpc._STOP.clear()
    discord_rpc._WAKE.clear()
    thread = threading.Thread(target=discord_rpc._run, name="test-discord-worker", daemon=True)
    try:
        thread.start()
        assert wait_for(lambda: state["calls"] == 1 and len(state["activities"]) == 1)
        assert state["activities"][-1]["details"] == "IDLE"
        # Idle: no flight polling at all while the worker sleeps on the wake event.
        time.sleep(0.25)
        assert state["calls"] == 1, "idle worker must not poll flights"
        assert len(state["activities"]) == 1

        # UI/server sees the flight go LIVE and calls notify(): the worker starts polling.
        state["flights"] = [{"id": 1, "status": "live"}]
        discord_rpc.notify()
        assert wait_for(lambda: state["calls"] >= 4 and state["activities"][-1]["details"] == "LIVE")
        assert thread.is_alive()

        # Flight lands/completes: worker posts the idle/ground presence once and goes back to sleep.
        state["flights"] = []
        assert wait_for(lambda: state["activities"][-1]["details"] == "IDLE")
        time.sleep(0.12)
        settled = state["calls"]
        time.sleep(0.25)
        assert state["calls"] == settled, "worker should stop polling once no flight is LIVE"
    finally:
        discord_rpc._STOP.set()
        discord_rpc._WAKE.set()
        thread.join(timeout=2.0)
        discord_rpc._STOP.clear()
        discord_rpc._WAKE.clear()

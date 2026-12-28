from datetime import timedelta

from app.services import mobile, times


def _flight(status, etd_offset_min):
    return {
        "status": status,
        "etd_utc": times.iso(times.now_utc() + timedelta(minutes=etd_offset_min)),
    }


def test_relay_is_hot_only_live_or_near_departure_or_active_gsx():
    assert mobile._relay_is_hot({"flights": []}) is False
    assert mobile._relay_is_hot({"flights": [{"status": "completed"}]}) is False
    assert mobile._relay_is_hot({"flights": [{"status": "live"}]}) is True
    # Upcoming within +/- 60 minutes = hot (fast phone pause/commands + quick snapshot).
    assert mobile._relay_is_hot({"flights": [_flight("upcoming", 30)]}) is True
    assert mobile._relay_is_hot({"flights": [_flight("upcoming", 59)]}) is True
    assert mobile._relay_is_hot({"flights": [_flight("upcoming", -30)]}) is True
    # Far-future or long-overdue upcoming flights = idle timers.
    assert mobile._relay_is_hot({"flights": [_flight("upcoming", 180)]}) is False
    assert mobile._relay_is_hot({"flights": [_flight("upcoming", -120)]}) is False
    # Active GSX keeps the relay hot too.
    assert mobile._relay_is_hot({"flights": [], "gsx": {"available": True, "running": True}}) is True
    assert mobile._relay_is_hot({"flights": [], "gsx": {"available": False, "running": True}}) is False


def test_state_publish_idle_uses_slow_throttle_and_long_heartbeat(monkeypatch):
    # Isolate the state-publish runtime markers.
    monkeypatch.setitem(mobile._runtime, "state_sent_at", 100.0)
    monkeypatch.setitem(mobile._runtime, "state_sig", "")
    idle_snap = {"flights": [_flight("upcoming", 300)], "updated_at": "x"}
    # Inside the idle 30 s throttle: no publish and no signature work.
    assert mobile._state_publish_due(idle_snap, 125.0) == (False, "")
    due, sig = mobile._state_publish_due(idle_snap, 131.0)
    assert due is True and len(sig) == 40
    # Unchanged idle snapshot publishes only at the 15-minute heartbeat, not 2-3 min.
    monkeypatch.setitem(mobile._runtime, "state_sig", sig)
    assert mobile._state_publish_due(idle_snap, 131.0 + 300.0) == (False, sig)
    due2, sig2 = mobile._state_publish_due(idle_snap, 131.0 + 901.0)
    assert due2 is True and sig2 == sig
    # A live flight keeps the fast 10 s cadence.
    monkeypatch.setitem(mobile._runtime, "state_sent_at", 100.0)
    monkeypatch.setitem(mobile._runtime, "state_sig", "")
    live_snap = {"flights": [{"status": "live"}]}
    due3, _ = mobile._state_publish_due(live_snap, 105.0)
    assert due3 is False
    due4, _ = mobile._state_publish_due(live_snap, 111.0)
    assert due4 is True

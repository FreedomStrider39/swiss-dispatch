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


def test_discord_presence_worker_slows_down_when_idle_and_wakes_near_departure():
    from app.services import discord_rpc

    assert discord_rpc.UPDATE_INTERVAL_SEC == 8.0
    assert discord_rpc.IDLE_UPDATE_INTERVAL_SEC == 30.0
    assert discord_rpc.NEAR_DEPARTURE_MIN == 45.0
    src = Path("app/services/discord_rpc.py").read_text(encoding="utf-8")
    assert "delay = UPDATE_INTERVAL_SEC" in src
    assert "delay = IDLE_UPDATE_INTERVAL_SEC" in src
    assert 'in ("live", "airborne")' in src
    assert "etd_ms - now_ms <= NEAR_DEPARTURE_MIN * 60000" in src
    assert "_STOP.wait(delay)" in src

import pytest

from app.services import cloud


class _Resp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def test_unconfirmed_login_reports_confirmation_message(monkeypatch):
    monkeypatch.setattr(cloud.config, "SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setattr(cloud.config, "SUPABASE_ANON_KEY", "anon")
    monkeypatch.setattr(cloud, "_request", lambda *a, **k: _Resp(400, {"error_description": "Email not confirmed"}))
    with pytest.raises(cloud.CloudError) as exc:
        cloud.sign_in(None, "pilot@example.com", "secret1")
    assert exc.value.status_code == 400
    assert "not confirmed" in str(exc.value).lower()
    assert "verification email" in str(exc.value).lower()


def test_resend_confirmation_calls_supabase(monkeypatch):
    monkeypatch.setattr(cloud.config, "SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setattr(cloud.config, "SUPABASE_ANON_KEY", "anon")
    seen = {}

    def fake_request(method, url, **kwargs):
        seen.update({"method": method, "url": url, "json": kwargs.get("json")})
        return _Resp(200, {})

    monkeypatch.setattr(cloud, "_request", fake_request)
    result = cloud.resend_confirmation("Pilot@Example.com")
    assert result["ok"] is True
    assert "verification email sent" in result["message"].lower()
    assert seen["method"] == "POST" and seen["url"].endswith("/auth/v1/resend")
    assert seen["json"] == {"type": "signup", "email": "pilot@example.com"}

    monkeypatch.setattr(cloud, "_request", lambda *a, **k: _Resp(429, {"msg": "over_email_send_rate_limit"}))
    with pytest.raises(cloud.CloudError) as exc:
        cloud.resend_confirmation("pilot@example.com")
    assert exc.value.status_code == 429

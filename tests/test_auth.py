"""Google login, token verification (mocked), session tokens and 401 behaviour."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import pytest

import app.main as main_module
from app import google_auth
from app.security import make_session_token, read_session_token

from .conftest import TEST_CLIENT_ID


def _login(client, id_token="a-valid-google-id-token"):
    return client.post("/api/auth/google", json={"id_token": id_token})


def _patch_token(monkeypatch, claims=None, error=None):
    def fake(_token, _audiences):
        if error is not None:
            raise error
        return claims

    monkeypatch.setattr(main_module.google_auth, "verify_id_token", fake)


def test_google_login_issues_24h_session_and_feed_accepts_it(
    client, monkeypatch, google_claims
):
    _patch_token(monkeypatch, google_claims)

    response = _login(client)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["email"] == "wonyong1376@gmail.com"
    assert body["expires_in"] == 24 * 3600
    assert body["expires_at"] - int(time.time()) == pytest.approx(24 * 3600, abs=5)

    feed = client.get(
        "/api/agent-chat/feed", headers={"Authorization": f"Bearer {body['token']}"}
    )
    assert feed.status_code == 200
    assert feed.json()["read_only"] is True


def test_session_token_roundtrip_and_tamper_detection():
    token, expires_at = make_session_token("a@b.c", b"secret")
    payload = read_session_token(token, b"secret")
    assert payload["sub"] == "a@b.c"
    assert payload["exp"] == expires_at

    with pytest.raises(ValueError):
        read_session_token(token, b"other-secret")
    with pytest.raises(ValueError):
        read_session_token(token[:-2] + "xx", b"secret")


def _craft(email: str, secret: bytes, exp: int) -> str:
    body = (
        base64.urlsafe_b64encode(
            json.dumps({"sub": email, "iat": exp - 10, "exp": exp}).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    signature = (
        base64.urlsafe_b64encode(
            hmac.new(secret, body.encode(), hashlib.sha256).digest()
        )
        .rstrip(b"=")
        .decode()
    )
    return f"{body}.{signature}"


def test_expired_session_is_rejected(client, settings):
    expired = _craft("wonyong1376@gmail.com", settings.session_secret, int(time.time()) - 60)
    response = client.get("/api/agent-chat/feed", headers={"Authorization": f"Bearer {expired}"})
    assert response.status_code == 401


def test_forged_session_is_rejected(client):
    forged = _craft("intruder@example.com", b"guessed-secret", int(time.time()) + 3600)
    response = client.get("/api/agent-chat/feed", headers={"Authorization": f"Bearer {forged}"})
    assert response.status_code == 401


def test_login_rejects_email_outside_allow_list(client, monkeypatch, google_claims):
    _patch_token(monkeypatch, dict(google_claims, email="someone@example.com"))
    response = _login(client)
    assert response.status_code == 403
    assert "not allowed" in response.json()["detail"]


def test_login_rejects_unverified_email(client, monkeypatch, google_claims):
    _patch_token(monkeypatch, dict(google_claims, email_verified=False))
    response = _login(client)
    assert response.status_code == 403


def test_login_rejects_invalid_token(client, monkeypatch):
    _patch_token(monkeypatch, error=google_auth.GoogleTokenError("bad signature"))
    response = _login(client)
    assert response.status_code == 401
    assert response.json()["detail"] == "invalid Google ID token"


@pytest.mark.parametrize(
    "override",
    [
        {"aud": "someone-else.apps.googleusercontent.com"},
        {"iss": "https://evil.example.com"},
    ],
)
def test_login_rejects_wrong_audience_or_issuer(client, monkeypatch, google_claims, override):
    _patch_token(monkeypatch, dict(google_claims, **override))
    assert _login(client).status_code == 401


def test_login_reports_missing_configuration(make_client):
    with make_client(google_client_ids=[], allowed_emails={"a@b.c"}) as configured_none:
        response = configured_none.post(
            "/api/auth/google", json={"id_token": "a-valid-google-id-token"}
        )
        assert response.status_code == 503
        assert "GOOGLE_CLIENT_ID" in response.json()["detail"]

    with make_client(allowed_emails=set()) as no_emails:
        response = no_emails.post(
            "/api/auth/google", json={"id_token": "a-valid-google-id-token"}
        )
        assert response.status_code == 503
        assert "ALLOWED_EMAILS" in response.json()["detail"]


def test_login_requires_substantial_token(client):
    assert client.post("/api/auth/google", json={"id_token": "short"}).status_code == 422


def test_health_is_public(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["ok"] is True

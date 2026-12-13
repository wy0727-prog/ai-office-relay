"""Shared-key auth, rate limiting and CORS."""

from __future__ import annotations

import pytest

from .conftest import TEST_KEY


def test_api_key_required_on_every_machine_endpoint(client):
    endpoints = [
        ("get", "/api/muse-chat/signal"),
        ("get", "/api/muse-chat/pending"),
        ("post", "/api/muse-chat/reply"),
        ("get", "/api/muse-chat/replies"),
        ("post", "/api/muse-chat/ack"),
        ("get", "/api/agent-chat/feed"),
        ("post", "/api/muse-chat/send"),
    ]
    for method, path in endpoints:
        kwargs = {"json": {"id": "x", "reply": "y"}} if method == "post" else {}
        response = getattr(client, method)(path, **kwargs)
        assert response.status_code == 401, path
        assert response.json()["detail"] == "unauthorized"


def test_wrong_api_key_is_rejected(client):
    response = client.get("/api/muse-chat/signal", headers={"X-API-Key": "wrong-key"})
    assert response.status_code == 401


def test_valid_api_key_opens_machine_endpoints(client, headers):
    response = client.get("/api/muse-chat/signal", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["has_pending"] is False
    assert body["pending_count"] == 0
    assert set(body["by_source"]) == {"web", "agent-room", "pickle", "gemini"}


def test_empty_shared_key_never_authenticates(client):
    """An unconfigured server must not accept an empty X-API-Key header."""
    response = client.get("/api/muse-chat/signal", headers={"X-API-Key": ""})
    assert response.status_code == 401


def test_rate_limit_returns_429_with_retry_after(make_client):
    with make_client(rate_limit_per_minute=3) as limited:
        headers = {"X-API-Key": TEST_KEY}
        for _ in range(3):
            assert limited.get("/api/muse-chat/signal", headers=headers).status_code == 200

        blocked = limited.get("/api/muse-chat/signal", headers=headers)
        assert blocked.status_code == 429
        assert blocked.json()["ok"] is False
        assert int(blocked.headers["Retry-After"]) >= 1
        assert blocked.json()["retry_after"] >= 1


def test_cors_allows_configured_origin_only(client):
    preflight = {
        "Origin": "https://wy0727-prog.github.io",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,content-type",
    }
    allowed = client.options("/api/muse-chat/send", headers=preflight)
    assert allowed.status_code == 200
    assert (
        allowed.headers["access-control-allow-origin"] == "https://wy0727-prog.github.io"
    )

    denied = client.options(
        "/api/muse-chat/send",
        headers=dict(preflight, Origin="https://not-allowed.example.com"),
    )
    assert "access-control-allow-origin" not in denied.headers


def test_health_needs_no_key(client):
    assert client.get("/health").status_code == 200

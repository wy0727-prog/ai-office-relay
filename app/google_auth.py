"""Google ID token verification.

Uses `google-auth` when it is installed and falls back to Google's
`tokeninfo` endpoint otherwise. Both paths only *return* the claims; the
caller checks issuer, audience, verified e-mail and the allow-list.
"""

from __future__ import annotations

import httpx

TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"


class GoogleTokenError(Exception):
    """The ID token could not be verified."""


def verify_id_token(id_token: str, audiences: list[str]) -> dict:
    try:
        return _verify_with_google_auth(id_token, audiences)
    except GoogleTokenError:
        raise
    except Exception:  # noqa: BLE001 - library missing or network failure
        return _verify_with_tokeninfo(id_token)


def _verify_with_google_auth(id_token: str, audiences: list[str]) -> dict:
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token as google_id_token

    audience: str | list[str] = audiences[0] if len(audiences) == 1 else audiences
    try:
        claims = google_id_token.verify_oauth2_token(
            id_token, google_requests.Request(), audience=audience
        )
    except Exception as exc:  # noqa: BLE001
        raise GoogleTokenError(str(exc)) from exc
    if not isinstance(claims, dict):
        raise GoogleTokenError("unexpected claims")
    return claims


def _verify_with_tokeninfo(id_token: str) -> dict:
    try:
        response = httpx.get(TOKENINFO_URL, params={"id_token": id_token}, timeout=5.0)
        response.raise_for_status()
        claims = response.json()
    except Exception as exc:  # noqa: BLE001
        raise GoogleTokenError("tokeninfo request failed") from exc
    if not isinstance(claims, dict):
        raise GoogleTokenError("unexpected claims")
    return claims

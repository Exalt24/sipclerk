"""A current Google access token from an authorized-user token file (refresh token, client id and secret), as Google's auth libraries write it.
Calendar and Sheets both use it."""
from __future__ import annotations

import json
import time
from pathlib import Path

import httpx


class GoogleSignInError(RuntimeError):
    pass


class GoogleToken:
    def __init__(self, credentials: dict, client: httpx.AsyncClient | None = None):
        self.credentials = credentials  # refresh_token, client_id, client_secret, token_uri
        self._own = client is None
        self.http = client or httpx.AsyncClient(timeout=20)
        self._token, self._expires = "", 0.0

    @classmethod
    def from_file(cls, path: Path | str, client: httpx.AsyncClient | None = None) -> "GoogleToken":
        return cls(json.loads(Path(path).read_text(encoding="utf-8")), client)

    async def __call__(self) -> str:
        if self._token and time.monotonic() < self._expires:
            return self._token
        r = await self.http.post(self.credentials["token_uri"], data={
            "grant_type": "refresh_token", "refresh_token": self.credentials["refresh_token"],
            "client_id": self.credentials["client_id"], "client_secret": self.credentials["client_secret"]})
        if r.status_code != 200:
            raise GoogleSignInError(f"Google sign-in refused: HTTP {r.status_code}")
        body = r.json()
        self._token, self._expires = body["access_token"], time.monotonic() + int(body.get("expires_in", 3600)) - 120
        return self._token

    async def close(self) -> None:
        if self._own:
            await self.http.aclose()

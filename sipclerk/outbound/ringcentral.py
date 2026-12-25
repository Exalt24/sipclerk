"""The carrier adapter: placing a call through RingCentral's RingOut API.

Written from RingCentral's developer guide (JWT authentication flow, RingOut, rate limits). RingOut rings the `from` line first (here the voice
agent's own line) and then the `to` number, and reports each leg's status. Tested against the stand-in in `standin/carrier.py`; it has not been run
against a live RingCentral account.

Limits it keeps (the guide's defaults): ring-out creation is in the "Heavy" group (10 a minute), status reads are "Light" (50 a minute) and
authentication is 5 a minute. After a 429 nothing more is sent in that group until Retry-After has passed, because a request during the penalty
restarts it. The access token is reused until shortly before it expires.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass

import httpx

log = logging.getLogger("sipclerk.ringcentral")

TOKEN_PATH = "/restapi/oauth/token"
RINGOUT_PATH = "/restapi/v1.0/account/~/extension/~/ring-out"
JWT_GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"
GIVE_UP_WAITING_S = 90.0


class CarrierError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code = status, code


@dataclass(frozen=True)
class RingOutStatus:
    id: str
    call: str  # InProgress, Success, CannotReach, NoAnsweringMachine
    caller: str  # per leg: InProgress, Busy, NoAnswer, Rejected, Success, Finished, GenericError ...
    callee: str


def _status(body: dict) -> RingOutStatus:
    s = body.get("status") or {}
    return RingOutStatus(str(body["id"]), s.get("callStatus", ""), s.get("callerStatus", ""), s.get("calleeStatus", ""))


class RingCentral:
    def __init__(self, base_url: str, client_id: str, client_secret: str, jwt: str, *, client: httpx.AsyncClient | None = None,
                 sleep=asyncio.sleep, clock=time.monotonic):
        self._id, self._secret, self._jwt = client_id, client_secret, jwt
        self.http = client or httpx.AsyncClient(base_url=base_url, timeout=10)
        self.sleep, self.clock = sleep, clock
        self._token = ""
        self._expires = 0.0
        self._blocked_until: dict[str, float] = {}
        self._auth_lock = asyncio.Lock()
        self.log: deque[dict] = deque(maxlen=200)  # what was asked of the carrier, for the dashboard: never a secret or a token

    async def close(self) -> None:
        await self.http.aclose()

    def _note(self, method: str, path: str, status: int, detail: str = "") -> None:
        self.log.append({"at": time.time(), "method": method, "path": path, "status": status, "detail": detail})

    async def _access_token(self) -> str:
        async with self._auth_lock:
            if self._token and self.clock() < self._expires:
                return self._token
            r = await self._send("auth", "POST", TOKEN_PATH, auth=(self._id, self._secret),
                                 data={"grant_type": JWT_GRANT, "assertion": self._jwt})
            body = r.json()
            self._token = body["access_token"]
            self._expires = self.clock() + max(0, int(body.get("expires_in", 0)) - 120)
            return self._token

    async def _send(self, group: str, method: str, path: str, **kw) -> httpx.Response:
        """One request, waiting out any penalty on its rate group first and after a 429."""
        waited = 0.0
        while True:
            hold = self._blocked_until.get(group, 0.0) - self.clock()
            if hold > 0:
                if waited + hold > GIVE_UP_WAITING_S:
                    raise CarrierError(429, "CMN-301", f"rate limited for another {hold:.0f} s")
                await self.sleep(hold)
                waited += hold
            r = await self.http.request(method, path, **kw)
            self._note(method, path, r.status_code)
            if r.status_code not in (429, 503):
                break
            after = r.headers.get("retry-after", "")
            pause = float(after) if after.isdigit() else 30.0  # the guide: without the header, 30 seconds or later
            self._blocked_until[group] = self.clock() + pause
        if r.status_code >= 300:
            code, message = "", r.text[:200]
            try:
                first = r.json()["errors"][0]
                code, message = first.get("errorCode", ""), first.get("message", "")
            except (ValueError, KeyError, IndexError, TypeError):
                try:
                    code, message = r.json().get("errorCode", ""), r.json().get("message", message)
                except ValueError:
                    pass
            raise CarrierError(r.status_code, code, message)
        return r

    async def _api(self, group: str, method: str, path: str, **kw) -> httpx.Response:
        for attempt in (1, 2):
            headers = {"authorization": f"Bearer {await self._access_token()}"}
            try:
                return await self._send(group, method, path, headers=headers, **kw)
            except CarrierError as e:
                if e.status != 401 or attempt == 2:
                    raise
                self._token = ""  # expired or revoked under us: one fresh token, once
        raise AssertionError("unreachable")

    async def ring_out(self, from_number: str, to_number: str, caller_id: str | None = None) -> RingOutStatus:
        body = {"from": {"phoneNumber": from_number}, "to": {"phoneNumber": to_number}, "playPrompt": False}
        if caller_id:
            body["callerId"] = {"phoneNumber": caller_id}
        return _status((await self._api("heavy", "POST", RINGOUT_PATH, json=body)).json())

    async def status(self, ringout_id: str) -> RingOutStatus:
        return _status((await self._api("light", "GET", f"{RINGOUT_PATH}/{ringout_id}")).json())

    async def cancel(self, ringout_id: str) -> bool:
        """Only useful while the called party is still ringing. True when the carrier accepted it (204)."""
        try:
            r = await self._api("heavy", "DELETE", f"{RINGOUT_PATH}/{ringout_id}")
        except CarrierError as e:
            log.info("cancel of %s refused: %s", ringout_id, e)
            return False
        return r.status_code == 204

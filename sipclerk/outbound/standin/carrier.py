"""SIMULATED CARRIER. A local stand-in for RingCentral, written from the developer guide: the JWT token call, RingOut create, status and cancel, the
default rate limits, and a small SIP switch behind them that places the two legs and bridges their RTP.

It only ever sends SIP and RTP to this machine (`SipSwitch` refuses any other address), so no call can reach a telephone network.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import secrets
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
from aiohttp import web

from sipclerk import audio
from sipclerk.sip import message as sm
from sipclerk.sip.rtp import RtpSession
from sipclerk.sip.stack import SipStack

log = logging.getLogger("sipclerk.standin.carrier")
BASE = "/restapi/v1.0/account/~/extension/~/ring-out"
LIMITS = {"auth": 5, "heavy": 10, "light": 50}  # requests a minute, the guide's defaults
PENALTY_S = 60
LIVE = ("InProgress", "Success")
LOOPBACK = ("127.0.0.1", "localhost")


@dataclass
class RingOut:
    id: str
    from_number: str
    to_number: str
    caller_id: str
    caller: str = "InProgress"
    callee: str = "InProgress"
    call: str = "InProgress"
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    done: asyncio.Event = field(default_factory=asyncio.Event)

    def body(self, base_url: str) -> dict:
        return {"id": self.id, "uri": f"{base_url}{BASE}/{self.id}",
                "status": {"callStatus": self.call, "callerStatus": self.caller, "calleeStatus": self.callee}}


def error(status: int, code: str, message: str, headers: dict | None = None) -> web.Response:
    return web.json_response({"errorCode": code, "message": message, "errors": [{"errorCode": code, "message": message}]},
                             status=status, headers=headers)


class CarrierStandIn:
    def __init__(self, *, client_id: str, client_secret: str, jwt: str, switch, clock=time.monotonic, token_ttl: int = 3600):
        self.client_id, self.client_secret, self.jwt = client_id, client_secret, jwt
        self.switch = switch
        self.clock = clock
        self.token_ttl = token_ttl
        self.tokens: dict[str, float] = {}
        self.calls: dict[str, RingOut] = {}
        self._hits: dict[str, deque] = {k: deque() for k in LIMITS}
        self._penalty: dict[str, float] = {}
        self._tasks: set[asyncio.Task] = set()

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/restapi/oauth/token", self.token)
        app.router.add_post(BASE, self.create)
        app.router.add_get(BASE + "/{id}", self.read)
        app.router.add_delete(BASE + "/{id}", self.delete)
        return app

    async def close(self) -> None:
        for ro in self.calls.values():
            ro.cancel.set()
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=5)

    def _limited(self, group: str) -> web.Response | None:
        now = self.clock()
        hits = self._hits[group]
        while hits and hits[0] <= now - 60:
            hits.popleft()
        if now < self._penalty.get(group, 0) or len(hits) >= LIMITS[group]:
            self._penalty[group] = now + PENALTY_S  # a request during the penalty restarts it
            return error(429, "CMN-301", "Request rate exceeded", {"Retry-After": str(PENALTY_S)})
        hits.append(now)
        return None

    async def token(self, request: web.Request) -> web.Response:
        if limited := self._limited("auth"):
            return limited
        expected = "Basic " + base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        if request.headers.get("authorization") != expected:
            return error(401, "OAU-146", "Invalid client credentials")
        form = await request.post()
        if form.get("grant_type") != "urn:ietf:params:oauth:grant-type:jwt-bearer" or form.get("assertion") != self.jwt:
            return error(400, "OAU-106", "Invalid assertion")
        token = secrets.token_urlsafe(24)
        self.tokens[token] = self.clock() + self.token_ttl
        return web.json_response({"access_token": token, "token_type": "bearer", "expires_in": self.token_ttl, "scope": "RingOut"})

    def _authorised(self, request: web.Request) -> web.Response | None:
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        if token not in self.tokens:
            return error(401, "OAU-149", "Unparsable access token")
        if self.tokens[token] <= self.clock():
            return error(401, "OAU-128", "Access token expired")
        return None

    async def create(self, request: web.Request) -> web.Response:
        if refused := self._authorised(request) or self._limited("heavy"):
            return refused
        try:
            body = await request.json()
            source = body["from"]["phoneNumber"]
        except (ValueError, KeyError, TypeError):
            return error(400, "TEL-108", "phoneNumber specified in the from field is empty or invalid")
        target = (body.get("to") or {}).get("phoneNumber", "")
        if not sm.caller_number(source):
            return error(400, "TEL-108", "phoneNumber specified in the from field is empty or invalid")
        if not target or not target.startswith("+") or sm.caller_number(target) != target:
            return error(400, "TEL-109", "phoneNumber specified in the to field is empty or invalid")
        if source == target:
            return error(400, "RNG-104", "'from' and 'to' phone numbers are same")
        ro = RingOut(secrets.token_urlsafe(12), source, target, (body.get("callerId") or {}).get("phoneNumber", source))
        self.calls[ro.id] = ro
        task = asyncio.get_running_loop().create_task(self.switch.run(ro))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return web.json_response(ro.body(f"{request.scheme}://{request.host}"))

    async def read(self, request: web.Request) -> web.Response:
        if refused := self._authorised(request) or self._limited("light"):
            return refused
        ro = self.calls.get(request.match_info["id"])
        if ro is None:
            return error(404, "CMN-102", "Resource for parameter [ringoutId] is not found")
        return web.json_response(ro.body(f"{request.scheme}://{request.host}"))

    async def delete(self, request: web.Request) -> web.Response:
        if refused := self._authorised(request) or self._limited("heavy"):
            return refused
        ro = self.calls.get(request.match_info["id"])
        if ro is None:
            return error(404, "CMN-102", "Resource for parameter [ringoutId] is not found")
        if ro.callee == "InProgress":  # the guide: cancel only works before the two parties are connected
            ro.cancel.set()
        return web.Response(status=204)


def ringback_frames(seconds: float) -> bytes:
    t = np.arange(int(audio.TELEPHONE_RATE * seconds)) / audio.TELEPHONE_RATE
    return (1800 * (np.sin(2 * np.pi * 440 * t) + np.sin(2 * np.pi * 480 * t))).astype(np.int16).tobytes()


class SipSwitch:
    """The two legs of a RingOut as real SIP calls with bridged RTP: first the `from` line, then the called number."""

    def __init__(self, stack: SipStack, *, lines: dict[str, str], gateway: Callable[[str], str], ring_timeout_s: float = 14.0):
        self.stack = stack
        self.lines = lines  # number -> SIP URI of the line that owns it (the voice agent)
        self.gateway = gateway  # number -> SIP URI where calls to the outside go (the simulated prospects)
        self.ring_timeout_s = ring_timeout_s

    async def _leg(self, uri: str, from_number: str, timeout: float) -> tuple[object, RtpSession]:
        host, port = sm.uri_hostport(uri)
        if host not in LOOPBACK:
            raise ValueError(f"the stand-in carrier only calls this machine, not {host}")
        rtp = await RtpSession.open("127.0.0.1", 0, audio.PCMU, 101)
        try:
            res = await self.stack.invite(uri, f"sip:{from_number}@127.0.0.1", sm.build_sdp("127.0.0.1", rtp.local_port, [audio.PCMU], 101),
                                          timeout=timeout)
        except BaseException:
            await rtp.close()
            raise
        if res.dialog is None:
            await rtp.close()
            return res, None
        answer = sm.parse_sdp(res.answer_sdp)
        rtp.set_remote(answer.host, answer.port)
        rtp.start()
        return res, rtp

    async def run(self, ro: RingOut) -> None:
        legs: list[tuple[object, RtpSession]] = []
        ringing = None
        try:
            if ro.from_number not in self.lines:
                ro.caller, ro.call = "GenericError", "CannotReach"
                return
            res_a, rtp_a = await self._leg(self.lines[ro.from_number], ro.to_number, 10)
            if res_a.dialog is None:
                ro.caller, ro.callee, ro.call = "NoAnswer", "NoAnswer", "CannotReach"
                return
            a = res_a.dialog
            legs.append((a, rtp_a))
            ro.caller = "Success"
            ringing = asyncio.get_running_loop().create_task(self._ringback(rtp_a))
            dial = asyncio.get_running_loop().create_task(self._leg(self.gateway(ro.to_number), ro.caller_id, self.ring_timeout_s))
            stop = [asyncio.ensure_future(ro.cancel.wait()), asyncio.ensure_future(a.terminated.wait())]
            done, _ = await asyncio.wait([dial, *stop], return_when=asyncio.FIRST_COMPLETED)
            for s in stop:
                s.cancel()
            if dial not in done:  # cancelled, or the calling line hung up, while the other side was still ringing
                dial.cancel()
                await asyncio.gather(dial, return_exceptions=True)
                ro.callee, ro.call = "Rejected", "CannotReach"
                return
            res_b, rtp_b = dial.result()
            ringing.cancel()
            rtp_a.clear_tx()
            if res_b.dialog is None:
                ro.callee = {486: "Busy", 600: "Busy", 408: "NoAnswer", 480: "NoAnswer", 487: "NoAnswer", 603: "Rejected"}.get(res_b.status, "GenericError")
                ro.call = "CannotReach"
                return
            b = res_b.dialog
            legs.append((b, rtp_b))
            ro.callee, ro.call = "Success", "Success"
            rtp_a.bridge_to, rtp_b.bridge_to = rtp_b, rtp_a
            ends = [asyncio.ensure_future(a.terminated.wait()), asyncio.ensure_future(b.terminated.wait()),
                    asyncio.ensure_future(ro.done.wait())]
            _, pending = await asyncio.wait(ends, return_when=asyncio.FIRST_COMPLETED)
            for p in pending:
                p.cancel()
            ro.caller = ro.callee = "Finished"
        except Exception:
            log.exception("ring-out %s failed", ro.id)
            ro.callee, ro.call = "GenericError", "CannotReach"
        finally:
            if ringing:
                ringing.cancel()
            for dialog, rtp in legs:
                rtp.bridge_to = None
                if not dialog.terminated.is_set():
                    await dialog.bye(timeout=1.0)
                await rtp.close()
            ro.done.set()

    async def _ringback(self, rtp: RtpSession) -> None:
        while True:
            rtp.send_linear(ringback_frames(2.0))
            await asyncio.sleep(6.0)  # fixed-wait-ok: the North American ring cadence, 2 s of tone and 4 s of quiet

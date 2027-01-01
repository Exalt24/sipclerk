"""Twilio, or SignalWire through its Twilio-compatible API, as the phone carrier: a voice webhook and a bidirectional Media Streams socket in front of
the agent's SIP line, and the calls API for dialling out.

Written from Twilio's documentation (`<Connect><Stream>`, the Media Streams messages, request signing and the Calls resource) and tested against the
stand-in in `standin/twilio.py`. The live runs were on a SignalWire trial account (`scripts/setter_carrier_loop.py`); no Twilio account has run it.

A phone call reaches the agent as a SIP call of this machine: when Twilio opens the media socket, the bridge places a call to the agent's line and
relays audio both ways, G.711 u-law at 8 kHz on both sides, so the conversation, the voice and the transfer are the ones every other call uses.

Only the bridge's own two routes are meant to be reachable from outside. The webhook answers a request signed with the account's auth token, and the
socket accepts a stream that carries a one time token from a webhook answer or from a call this process placed.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import quoteattr

import httpx
from aiohttp import WSMsgType, web

from sipclerk import audio
from sipclerk.outbound.ringcentral import CarrierError, RingOutStatus
from sipclerk.sip.phone import PhoneCall, SoftPhone
from sipclerk.sip.stack import SipStack

log = logging.getLogger("sipclerk.twilio")

API_URL = "https://api.twilio.com"
VOICE_PATH, MEDIA_PATH = "/twilio/voice", "/twilio/media"
TOKEN_TTL_S = 600.0
START_WAIT_S = 10.0
RING_TIMEOUT_S = 25
SIGNATURE_HEADER, SIGNALWIRE_HEADER = "X-Twilio-Signature", "X-SignalWire-Signature"


def signalwire_api(space: str) -> str:
    """The Twilio-compatible REST API of one SignalWire space (`name.signalwire.com`)."""
    return f"https://{space.removeprefix('https://').strip('/')}/api/laml"


def signature(auth_token: str, url: str, params: Mapping[str, str]) -> str:
    """Twilio's request signature: HMAC-SHA1 over the full URL followed by each POST field's name and value, the fields sorted by name."""
    data = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    return base64.b64encode(hmac.new(auth_token.encode(), data.encode("utf-8"), hashlib.sha1).digest()).decode()


def socket_url(public_url: str) -> str:
    """The media socket's address under a public http(s) address."""
    scheme, _, rest = public_url.rstrip("/").partition("://")
    return f"{'wss' if scheme == 'https' else 'ws'}://{rest}{MEDIA_PATH}"


def stream_twiml(public_url: str, token: str) -> str:
    return ('<?xml version="1.0" encoding="UTF-8"?><Response><Connect>'
            f'<Stream url={quoteattr(socket_url(public_url))}><Parameter name="token" value={quoteattr(token)}/></Stream>'
            "</Connect></Response>")


def tap(call: PhoneCall) -> asyncio.Queue:
    """Every frame the SIP side sends from now on, ready for `relay`."""
    frames: asyncio.Queue = asyncio.Queue()
    call.rtp.on_frame = frames.put_nowait
    return frames


async def relay(ws, call: PhoneCall, stream_sid: str, frames: asyncio.Queue) -> str:
    """Audio both ways between a media socket (either end of it) and a SIP call, until one of them ends. Returns "socket" or "sip"."""

    async def to_socket() -> None:
        while True:
            payload = base64.b64encode(audio.encode(await frames.get(), audio.PCMU)).decode()
            await ws.send_str(json.dumps({"event": "media", "streamSid": stream_sid, "media": {"payload": payload}}))

    async def from_socket() -> None:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                return
            try:
                data = json.loads(msg.data)
                event = data.get("event")
                if event == "media":
                    call.rtp.send_linear(audio.decode(base64.b64decode(data["media"]["payload"], validate=True), audio.PCMU))
                elif event == "stop":
                    return
            except (ValueError, KeyError, TypeError, AttributeError):
                log.warning("a media message could not be read")

    sides = {asyncio.ensure_future(from_socket()): "socket", asyncio.ensure_future(to_socket()): "socket",
             asyncio.ensure_future(call.dialog.terminated.wait()): "sip"}
    done, pending = await asyncio.wait(sides, return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        task.cancel()
    await asyncio.gather(*sides, return_exceptions=True)
    return "sip" if any(sides[t] == "sip" for t in done) else "socket"


@dataclass
class Ticket:
    """One expected media stream: which line of the agent it is for, and who is on the phone."""
    line: str
    caller: str
    issued: float
    used: bool = False
    bridged: bool = False


class TwilioBridge:
    """The two public routes, and the SIP leg to the agent behind them."""

    def __init__(self, *, stack: SipStack, agent_port: int, auth_token: str, public_url: str, inbound_number: str, clock=time.monotonic,
                 signature_header: str = SIGNATURE_HEADER, recorder: "Recorder | None" = None):
        """`auth_token` is the secret the carrier signs its webhooks with: Twilio's auth token, or SignalWire's signing key."""
        if not auth_token:
            raise ValueError("the bridge needs the account's auth token to check who is calling it")
        self.signature_header, self.recorder = signature_header, recorder
        self.stack, self.agent_port, self.inbound_number, self.clock = stack, agent_port, inbound_number, clock
        self.public_url = public_url.rstrip("/")
        self._auth_token = auth_token
        self.tickets: dict[str, Ticket] = {}
        self.refused = 0

    def app(self) -> web.Application:
        app = web.Application(client_max_size=64 * 1024)
        app.router.add_post(VOICE_PATH, self.voice)
        app.router.add_get(MEDIA_PATH, self.media)
        return app

    def issue(self, line: str, caller: str) -> str:
        now = self.clock()
        for old in [t for t, x in self.tickets.items() if now - x.issued > TOKEN_TTL_S and not x.bridged]:
            del self.tickets[old]
        token = secrets.token_urlsafe(24)
        self.tickets[token] = Ticket(line, caller, now)
        return token

    def _redeem(self, token: str) -> Ticket | None:
        ticket = self.tickets.get(token)
        if ticket is None or ticket.used or self.clock() - ticket.issued > TOKEN_TTL_S:
            return None
        ticket.used = True
        return ticket

    async def voice(self, request: web.Request) -> web.Response:
        """Someone rang the Twilio number: answer with the instruction to open a media stream here."""
        form = {k: str(v) for k, v in (await request.post()).items()}
        expected = signature(self._auth_token, self.public_url + request.path_qs, form)
        if not hmac.compare_digest(expected, request.headers.get(self.signature_header, "")):
            self.refused += 1
            log.warning("voice webhook refused: the signature does not match")
            return web.Response(status=403, text="bad signature")
        token = self.issue(self.inbound_number, form.get("From", ""))
        return web.Response(text=stream_twiml(self.public_url, token), content_type="text/xml")

    async def media(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(max_msg_size=64 * 1024)
        await ws.prepare(request)
        start = await self._start_message(ws)
        ticket = self._redeem(str((start.get("customParameters") or {}).get("token", ""))) if start else None
        if ticket is None:
            self.refused += 1
            log.warning("media stream refused: no valid token in its start message")
            await ws.close(code=1008, message=b"not expected")
            return ws
        user = ticket.caller if ticket.caller.lstrip("+").isdigit() else "anonymous"
        call, status = await SoftPhone(self.stack).call(f"sip:{ticket.line}@127.0.0.1:{self.agent_port}", from_user=user)
        if call is None:
            log.warning("the agent's line refused a Twilio call with %s", status)
            await ws.close()
            return ws
        ticket.bridged = True
        call_sid = str(start.get("callSid", "")) if self.recorder else ""
        try:
            if call_sid:
                self.recorder.start(call_sid)
            await relay(ws, call, str(start.get("streamSid", "")), tap(call))
        finally:
            if call_sid:
                self.recorder.finish(call_sid)
            if not call.ended:
                await call.hangup()
            else:
                await call.rtp.close()
            await ws.close()  # ends <Connect>, and with nothing after it Twilio ends the phone call
        return ws

    async def _start_message(self, ws) -> dict | None:
        """The `start` object of the stream (with its streamSid), or None when none arrives in time."""
        try:
            async with asyncio.timeout(START_WAIT_S):
                async for msg in ws:
                    if msg.type != WSMsgType.TEXT:
                        return None
                    data = json.loads(msg.data)
                    if data.get("event") == "start":
                        start = data["start"]
                        start.setdefault("streamSid", data.get("streamSid", ""))
                        return start
        except (TimeoutError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return None


class TwilioCarrier:
    """The dialer's carrier (`ring_out`, `status`, `cancel`) on Twilio's Calls resource. The person dialled is the "callee"; the agent's side of the
    call is the media stream, so a call counts as connected only once that stream is bridged to the agent's line."""

    def __init__(self, account_sid: str, auth_token: str, number: str, bridge: TwilioBridge, *, base_url: str = API_URL,
                 client: httpx.AsyncClient | None = None):
        self.sid, self.number, self.bridge = account_sid, number, bridge
        self.http = client or httpx.AsyncClient(base_url=base_url, timeout=10, auth=(account_sid, auth_token))
        self._tickets: dict[str, str] = {}  # call sid -> stream token

    async def close(self) -> None:
        await self.http.aclose()

    async def _api(self, method: str, path: str, **kw) -> dict:
        r = await self.http.request(method, f"/2010-04-01/Accounts/{self.sid}{path}", **kw)
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 300:
            raise CarrierError(r.status_code, str(body.get("code", "")), str(body.get("message", ""))[:200])
        return body

    async def ring_out(self, from_number: str, to_number: str, caller_id: str | None = None) -> RingOutStatus:
        """Dial `to_number` from the account's Twilio number. `from_number` is the agent's line the stream will be handed to; `caller_id` is not used,
        because Twilio only shows a number the account owns or has verified."""
        token = self.bridge.issue(from_number, to_number)
        body = await self._api("POST", "/Calls.json", data={"To": to_number, "From": self.number, "Timeout": str(RING_TIMEOUT_S),
                                                            "Twiml": stream_twiml(self.bridge.public_url, token)})
        self._tickets[body["sid"]] = token
        return RingOutStatus(body["sid"], "InProgress", "Success", "InProgress")

    async def status(self, call_sid: str) -> RingOutStatus:
        state = (await self._api("GET", f"/Calls/{call_sid}.json")).get("status", "")
        ticket = self.bridge.tickets.get(self._tickets.get(call_sid, ""))
        bridged = bool(ticket and ticket.bridged)
        callee = {"busy": "Busy", "no-answer": "NoAnswer", "canceled": "Rejected", "failed": "GenericError"}.get(state, "InProgress")
        if state == "in-progress" and bridged:
            callee = "Success"
        elif state == "completed":
            callee = "Finished" if bridged else "NoAnswer"
        call = "Success" if callee in ("Success", "Finished") else "InProgress" if callee == "InProgress" else "CannotReach"
        return RingOutStatus(call_sid, call, "Success", callee)

    async def cancel(self, call_sid: str) -> bool:
        """Hang the call up, whether it is still ringing or already answered."""
        try:
            await self._api("POST", f"/Calls/{call_sid}.json", data={"Status": "completed"})
        except CarrierError as e:
            log.info("cancel of %s refused: %s", call_sid, e)
            return False
        return True


class Recorder:
    """Has the carrier record each bridged call, and fetches its WAV into `folder` once the carrier has it ready. The files are named by the
    carrier's ids, never by a phone number. Whether the person must be told they are recorded depends on where they are."""

    def __init__(self, account_sid: str, auth_token: str, folder: Path, *, base_url: str = API_URL, client: httpx.AsyncClient | None = None,
                 poll_s: float = 3.0, wait_s: float = 90.0):
        self.sid, self.folder, self.poll_s, self.wait_s = account_sid, Path(folder), poll_s, wait_s
        self.http = client or httpx.AsyncClient(base_url=base_url, timeout=30, auth=(account_sid, auth_token))
        self.saved: list[Path] = []
        self._starting: dict[str, asyncio.Task] = {}
        self._fetching: set[asyncio.Task] = set()

    def start(self, call_sid: str) -> None:
        self._starting[call_sid] = asyncio.ensure_future(self._start(call_sid))

    def finish(self, call_sid: str) -> None:
        task = asyncio.ensure_future(self._fetch(call_sid))
        self._fetching.add(task)
        task.add_done_callback(self._fetching.discard)

    async def settle(self) -> None:
        """Returns once the recordings of the calls that have ended are fetched or given up on."""
        if self._fetching:
            await asyncio.wait(set(self._fetching), timeout=self.wait_s)

    async def close(self) -> None:
        await self.settle()
        await self.http.aclose()

    def _calls(self, call_sid: str) -> str:
        return f"/2010-04-01/Accounts/{self.sid}/Calls/{call_sid}/Recordings.json"

    async def _start(self, call_sid: str) -> None:
        try:
            r = await self.http.post(self._calls(call_sid))
            r.raise_for_status()
        except httpx.HTTPError as e:
            log.warning("a call is not being recorded by the carrier: %s", type(e).__name__)

    async def _fetch(self, call_sid: str) -> None:
        if starting := self._starting.pop(call_sid, None):
            await starting
        deadline = asyncio.get_running_loop().time() + self.wait_s
        try:
            while True:
                r = await self.http.get(self._calls(call_sid))
                r.raise_for_status()
                rows = r.json().get("recordings", [])
                if rows and all(x.get("status", "completed") in ("completed", "absent", "failed") for x in rows):
                    break
                if asyncio.get_running_loop().time() >= deadline:
                    log.warning("the carrier's recording of a call was not ready in %.0f seconds", self.wait_s)
                    return
                await asyncio.sleep(self.poll_s)
            self.folder.mkdir(parents=True, exist_ok=True)
            for row in rows:
                if row.get("status", "completed") != "completed":
                    continue
                audio_file = await self.http.get(f"/2010-04-01/Accounts/{self.sid}/Recordings/{row['sid']}.wav", follow_redirects=True)
                audio_file.raise_for_status()
                path = self.folder / f"{call_sid}-{row['sid']}.wav"
                path.write_bytes(audio_file.content)
                self.saved.append(path)
                log.info("the carrier's recording is saved as %s", path.name)
        except (httpx.HTTPError, ValueError, KeyError, OSError) as e:
            log.warning("the carrier's recording of a call could not be fetched: %s", type(e).__name__)

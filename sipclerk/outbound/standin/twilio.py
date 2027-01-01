"""SIMULATED CARRIER. A local stand-in for Twilio, written from its documentation: the Calls resource, call recordings, the signed voice webhook and
the Media Streams socket. A person is a SIP endpoint of this machine; the stand-in answers or places that SIP call and relays its audio over the socket the TwiML
names, which is what Twilio does with a telephone.

It dials only the SIP addresses its `gateway` gives for a number, so no call can reach a telephone network.
"""
from __future__ import annotations

import asyncio
import base64
import hmac
import io
import json
import logging
import secrets
import wave
from collections.abc import Callable
from dataclasses import dataclass
from xml.etree import ElementTree

import aiohttp
from aiohttp import web

from sipclerk import audio
from sipclerk.outbound.twilio import SIGNATURE_HEADER, VOICE_PATH, relay, signature, tap
from sipclerk.sip import message as sm
from sipclerk.sip.phone import PhoneCall, SoftPhone
from sipclerk.sip.rtp import RtpSession
from sipclerk.sip.stack import IncomingInvite, SipStack

log = logging.getLogger("sipclerk.standin.twilio")


@dataclass
class Call:
    sid: str
    to: str
    source: str
    status: str = "queued"
    phone: PhoneCall | None = None


class TwilioStandIn:
    def __init__(self, stack: SipStack, *, account_sid: str, auth_token: str, number: str, gateway: Callable[[str], str] | None = None,
                 public_url: str = "", ring_timeout_s: float = 14.0, signature_header: str = SIGNATURE_HEADER, signing_key: str = ""):
        self.stack, self.account_sid, self.auth_token, self.number = stack, account_sid, auth_token, number
        self.signature_header, self.signing_key = signature_header, signing_key or auth_token  # SignalWire signs with its own key
        self.recordings: dict[str, str] = {}  # recording sid -> call sid, for the calls asked to be recorded
        self.heard: dict[str, bytearray] = {}  # call sid -> the u-law audio received over its socket
        self.gateway, self.public_url, self.ring_timeout_s = gateway, public_url.rstrip("/"), ring_timeout_s
        self.calls: dict[str, Call] = {}
        self.media_in = 0  # media messages received from the other end of a socket
        self.messages: list[dict] = []  # text messages accepted
        self._tasks: set[asyncio.Task] = set()
        self._dialling: dict[str, asyncio.Task] = {}
        stack.on_invite = self._on_invite

    def uri(self, number: str) -> str:
        """What a person dials to ring `number`."""
        return f"sip:{number}@127.0.0.1:{self.stack.port}"

    def app(self) -> web.Application:
        app = web.Application()
        base = f"/2010-04-01/Accounts/{self.account_sid}/Calls"
        app.router.add_post(base + ".json", self.create)
        app.router.add_get(base + "/{sid}.json", self.read)
        app.router.add_post(base + "/{sid}.json", self.update)
        app.router.add_post(base.removesuffix("/Calls") + "/Messages.json", self.message)
        app.router.add_post(base + "/{sid}/Recordings.json", self.record)
        app.router.add_get(base + "/{sid}/Recordings.json", self.list_recordings)
        app.router.add_get(base.removesuffix("/Calls") + "/Recordings/{rid}.wav", self.download)
        return app

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=5)

    # ---- the Calls resource

    def _refused(self, request: web.Request) -> web.Response | None:
        expected = "Basic " + base64.b64encode(f"{self.account_sid}:{self.auth_token}".encode()).decode()
        if not hmac.compare_digest(request.headers.get("authorization", ""), expected):
            return web.json_response({"code": 20003, "message": "Authentication Error"}, status=401)
        return None

    def _body(self, call: Call) -> dict:
        return {"sid": call.sid, "status": call.status, "to": call.to, "from": call.source}

    async def create(self, request: web.Request) -> web.Response:
        if refused := self._refused(request):
            return refused
        form = await request.post()
        to, source = str(form.get("To", "")), str(form.get("From", ""))
        if source != self.number:
            return web.json_response({"code": 21210, "message": "'From' phone number not verified"}, status=400)
        if not to.startswith("+") or sm.caller_number(to) != to:
            return web.json_response({"code": 21211, "message": "Invalid 'To' Phone Number"}, status=400)
        call = Call("CA" + secrets.token_hex(16), to, source)
        self.calls[call.sid] = call
        task = asyncio.get_running_loop().create_task(self._dial(call, str(form.get("Twiml", ""))))
        self._tasks.add(task)
        self._dialling[call.sid] = task
        task.add_done_callback(self._tasks.discard)
        return web.json_response(self._body(call), status=201)

    async def record(self, request: web.Request) -> web.Response:
        if refused := self._refused(request):
            return refused
        call = self.calls.get(request.match_info["sid"])
        if call is None or call.status != "in-progress":
            return web.json_response({"code": 21220, "message": "Call is not in-progress"}, status=400)
        sid = "RE" + secrets.token_hex(16)
        self.recordings[sid] = call.sid
        return web.json_response({"sid": sid, "status": "in-progress"}, status=201)

    async def list_recordings(self, request: web.Request) -> web.Response:
        if refused := self._refused(request):
            return refused
        call = self.calls.get(request.match_info["sid"])
        state = "completed" if call is not None and call.status == "completed" else "in-progress"
        return web.json_response({"recordings": [{"sid": r, "status": state} for r, c in self.recordings.items()
                                                 if c == request.match_info["sid"]]})

    async def download(self, request: web.Request) -> web.Response:
        """The recording as a WAV: here, only the side that came over the socket."""
        if refused := self._refused(request):
            return refused
        call_sid = self.recordings.get(request.match_info["rid"])
        if call_sid is None:
            return web.json_response({"code": 20404, "message": "The requested resource was not found"}, status=404)
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(audio.TELEPHONE_RATE)
            w.writeframes(audio.decode(bytes(self.heard.get(call_sid, b"")), audio.PCMU))
        return web.Response(body=out.getvalue(), content_type="audio/x-wav")

    async def message(self, request: web.Request) -> web.Response:
        if refused := self._refused(request):
            return refused
        form = await request.post()
        to, source, body = (str(form.get(k, "")) for k in ("To", "From", "Body"))
        if source != self.number:
            return web.json_response({"code": 21606, "message": "'From' is not a number of this account"}, status=400)
        if not to.startswith("+") or not body:
            return web.json_response({"code": 21211, "message": "Invalid 'To' Phone Number"}, status=400)
        self.messages.append({"sid": "SM" + secrets.token_hex(16), "to": to, "from": source, "body": body})
        return web.json_response({"sid": self.messages[-1]["sid"], "status": "queued"}, status=201)

    async def read(self, request: web.Request) -> web.Response:
        if refused := self._refused(request):
            return refused
        call = self.calls.get(request.match_info["sid"])
        if call is None:
            return web.json_response({"code": 20404, "message": "The requested resource was not found"}, status=404)
        return web.json_response(self._body(call))

    async def update(self, request: web.Request) -> web.Response:
        if refused := self._refused(request):
            return refused
        call = self.calls.get(request.match_info["sid"])
        if call is None:
            return web.json_response({"code": 20404, "message": "The requested resource was not found"}, status=404)
        if str((await request.post()).get("Status", "")) == "completed":
            if call.phone is not None and not call.phone.ended:
                await call.phone.hangup()
            elif call.status in ("queued", "ringing"):
                self._dialling[call.sid].cancel()
                call.status = "completed"
        return web.json_response(self._body(call))

    async def _dial(self, call: Call, twiml: str) -> None:
        call.status = "ringing"
        phone, status = await SoftPhone(self.stack).call(self.gateway(call.to), from_user=call.source, codecs=[audio.PCMU],
                                                         timeout=self.ring_timeout_s)
        if phone is None:
            call.status = {486: "busy", 600: "busy", 408: "no-answer", 480: "no-answer", 487: "no-answer"}.get(status, "failed")
            return
        call.status, call.phone = "in-progress", phone
        try:
            await self._stream(call, phone, twiml, tap(phone))
        finally:
            call.status = "completed"

    # ---- the phone number

    async def _on_invite(self, inv: IncomingInvite) -> None:
        """Someone rang the number: ask its voice webhook what to do, then do it."""
        call = Call("CA" + secrets.token_hex(16), sm.number_in_uri(inv.req.request_uri), inv.caller, "ringing")
        self.calls[call.sid] = call
        params = {"CallSid": call.sid, "AccountSid": self.account_sid, "From": call.source, "To": call.to, "CallStatus": "ringing"}
        url = self.public_url + VOICE_PATH
        async with aiohttp.ClientSession() as http:
            async with http.post(url, data=params, headers={self.signature_header: signature(self.signing_key, url, params)}) as r:
                twiml, answered = await r.text(), r.status == 200
        if not answered:
            call.status = "failed"
            inv.reject(503, "Service Unavailable")
            return
        offer = sm.parse_sdp(inv.offer)
        rtp = await RtpSession.open("127.0.0.1", 0, audio.PCMU, offer.dtmf_pt)
        rtp.set_remote(offer.host, offer.port)
        dialog = await inv.answer(sm.build_sdp("127.0.0.1", rtp.local_port, [audio.PCMU], offer.dtmf_pt), local_host="127.0.0.1")
        rtp.start()
        call.status, call.phone = "in-progress", PhoneCall(dialog, rtp, audio.PCMU, inv.offer)
        task = asyncio.get_running_loop().create_task(self._stream(call, call.phone, twiml, tap(call.phone)))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ---- <Connect><Stream>

    async def _stream(self, call: Call, phone: PhoneCall, twiml: str, frames: asyncio.Queue) -> None:
        stream = ElementTree.fromstring(twiml).find("Connect/Stream")
        parameters = {p.get("name"): p.get("value") for p in stream.findall("Parameter")}
        stream_sid = "MZ" + secrets.token_hex(16)
        try:
            async with aiohttp.ClientSession() as http:
                async with http.ws_connect(stream.get("url"), max_msg_size=64 * 1024) as ws:
                    await ws.send_str(json.dumps({"event": "connected", "protocol": "Call", "version": "1.0.0"}))
                    await ws.send_str(json.dumps({"event": "start", "sequenceNumber": "1", "streamSid": stream_sid, "start": {
                        "accountSid": self.account_sid, "streamSid": stream_sid, "callSid": call.sid, "tracks": ["inbound"],
                        "mediaFormat": {"encoding": "audio/x-mulaw", "sampleRate": 8000, "channels": 1}, "customParameters": parameters}}))
                    await relay(_Counted(ws, self, call.sid), phone, stream_sid, frames)
        finally:
            if not phone.ended:
                await phone.hangup()
            else:
                await phone.rtp.close()
            call.status = "completed"


class _Counted:
    """The socket, counting the media messages that arrive on it and keeping their audio."""

    def __init__(self, ws, owner: TwilioStandIn, call_sid: str):
        self.ws, self.owner, self.call_sid = ws, owner, call_sid

    async def send_str(self, text: str) -> None:
        await self.ws.send_str(text)

    async def __aiter__(self):
        async for msg in self.ws:
            if msg.type == aiohttp.WSMsgType.TEXT and '"media"' in msg.data:
                self.owner.media_in += 1
                self.owner.heard.setdefault(self.call_sid, bytearray()).extend(base64.b64decode(json.loads(msg.data)["media"]["payload"]))
            yield msg

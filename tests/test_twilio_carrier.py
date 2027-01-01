"""Twilio as the carrier, against the stand-in: the request signature, who may open a media stream, and whole calls both ways over Media Streams with
real SIP, RTP and voice activity detection (the speech models replaced)."""
from __future__ import annotations

import asyncio
import contextlib
import json
import socket
from datetime import datetime
from zoneinfo import ZoneInfo

import aiohttp
import pytest
from aiohttp import web
from test_setter_calls import MONDAY, PORTS, pair, start_listening

from sipclerk.outbound.ringcentral import CarrierError
from sipclerk.outbound.standin.twilio import TwilioStandIn
from sipclerk.outbound.twilio import MEDIA_PATH, VOICE_PATH, TwilioBridge, TwilioCarrier, signature, socket_url, stream_twiml
from sipclerk.setter import app
from sipclerk.setter.confirm import Texter, text_confirmation
from sipclerk.setter.standin import callers
from sipclerk.sip.stack import SipStack

SID, TOKEN, NUMBER = "AC" + "0" * 32, "not-a-real-auth-token", "+13125550299"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def serve(application: web.Application, port: int = 0) -> tuple[web.AppRunner, str]:
    runner = web.AppRunner(application, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    return runner, f"http://127.0.0.1:{runner.addresses[0][1]}"


def test_the_signature_is_the_one_in_twilios_own_example():
    params = {"CallSid": "CA1234567890ABCDE", "Caller": "+14158675309", "Digits": "1234", "From": "+14158675309", "To": "+18005551212"}
    assert signature("12345", "https://mycompany.com/myapp.php?foo=1&bar=2", params) == "RSOYDt4T1cUTdK1PDd93/VVr8B8="


async def test_a_booking_is_confirmed_by_text_to_the_allowed_number_only(monkeypatch):
    stack = SipStack("127.0.0.1", 0)
    await stack.start()
    standin = TwilioStandIn(stack, account_sid=SID, auth_token=TOKEN, number=NUMBER)
    runner, base = await serve(standin.app())
    for name, value in (("TWILIO_ACCOUNT_SID", SID), ("TWILIO_AUTH_TOKEN", TOKEN), ("TWILIO_NUMBER", NUMBER)):
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("SIPCLERK_SMS", raising=False)
    assert Texter.from_env(base) is None, "an account alone does not turn texts on"
    monkeypatch.setenv("SIPCLERK_SMS", "on")
    monkeypatch.setenv("SIPCLERK_SMS_ONLY_TO", "+13125550211")
    texter = Texter.from_env(base)
    body = text_confirmation("Fernway Growth", datetime(2027, 1, 4, 12, 30, tzinfo=ZoneInfo("America/Chicago")), 30)
    wrong = Texter(SID, "another token", NUMBER, base_url=base)
    try:
        assert await texter.send("+13125550211", body) is True
        assert await texter.send("+13125550212", body) is False, "outside the allowed number"
        assert await wrong.send("+13125550211", body) is False, "the account refused"
        (sent,) = standin.messages
        assert (sent["to"], sent["from"]) == ("+13125550211", NUMBER)
        assert sent["body"].startswith("Fernway Growth: your 30 minute call is booked for Monday, January 4 at 12:30 PM CST.")
    finally:
        await texter.close()
        await wrong.close()
        await runner.cleanup()
        await stack.stop()


def test_the_twiml_streams_to_a_secure_socket_with_the_token():
    assert socket_url("https://abc.example.net/") == "wss://abc.example.net/twilio/media"
    twiml = stream_twiml("https://abc.example.net", 'a"<b')
    assert '<Connect><Stream url="wss://abc.example.net/twilio/media">' in twiml and "<Parameter name=\"token\" value='a\"&lt;b'/>" in twiml


@contextlib.asynccontextmanager
async def bridge_only():
    stack = SipStack("127.0.0.1", 0)
    await stack.start()
    bridge = TwilioBridge(stack=stack, agent_port=9, auth_token=TOKEN, public_url="https://abc.example.net", inbound_number="+13125550202")
    runner, base = await serve(bridge.app())
    try:
        async with aiohttp.ClientSession() as http:
            yield bridge, base, http
    finally:
        await runner.cleanup()
        await stack.stop()


async def test_the_webhook_answers_only_a_request_twilio_signed():
    form = {"CallSid": "CA1", "From": "+13125550231", "To": NUMBER}
    async with bridge_only() as (bridge, base, http):
        for headers in ({}, {"X-Twilio-Signature": signature("another token", "https://abc.example.net" + VOICE_PATH, form)}):
            async with http.post(base + VOICE_PATH, data=form, headers=headers) as r:
                assert r.status == 403
        assert bridge.tickets == {} and bridge.refused == 2
        good = {"X-Twilio-Signature": signature(TOKEN, "https://abc.example.net" + VOICE_PATH, form)}  # the public address, not the local one
        async with http.post(base + VOICE_PATH, data=form, headers=good) as r:
            body = await r.text()
        assert r.status == 200 and r.content_type == "text/xml"
        (token, ticket), = bridge.tickets.items()
        assert body == stream_twiml("https://abc.example.net", token) and (ticket.line, ticket.caller) == ("+13125550202", "+13125550231")


async def test_a_media_stream_without_a_token_of_ours_is_closed_and_a_token_works_once():
    async def open_with(http, base, token) -> int:
        async with http.ws_connect(base + MEDIA_PATH) as ws:
            await ws.send_str(json.dumps({"event": "start", "streamSid": "MZ1", "start": {"customParameters": {"token": token}}}))
            await ws.receive(timeout=20)
            return ws.close_code

    async with bridge_only() as (bridge, base, http):
        assert await open_with(http, base, "made up") == 1008
        token = bridge.issue("+13125550202", "")
        bridge.tickets[token].used = True
        assert await open_with(http, base, token) == 1008
        assert bridge.refused == 2 and not any(t.bridged for t in bridge.tickets.values())
        bridge.clock = lambda: 10_000_000.0
        late = TwilioBridge(stack=bridge.stack, agent_port=9, auth_token=TOKEN, public_url="https://abc.example.net", inbound_number="1",
                            clock=lambda: 0.0)
        old = late.issue("1", "")
        late.clock = lambda: 601.0
        assert late._redeem(old) is None


@contextlib.asynccontextmanager
async def twilio_line(tmp_path, monkeypatch):
    """The setter with `--carrier twilio`, its calls API and its phone number played by the stand-in."""
    for name, value in (("TWILIO_ACCOUNT_SID", SID), ("TWILIO_AUTH_TOKEN", TOKEN), ("TWILIO_NUMBER", NUMBER)):
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("SIPCLERK_SMTP_HOST", raising=False)
    stack = SipStack("127.0.0.1", 0)
    await stack.start()
    standin = TwilioStandIn(stack, account_sid=SID, auth_token=TOKEN, number=NUMBER)
    api, api_url = await serve(standin.app())
    port = free_port()
    standin.public_url = f"http://127.0.0.1:{port}"
    agent, people = pair()
    try:
        async with app.running(data_dir=tmp_path, clock=MONDAY, models=agent, people_models=people, ports={**PORTS, "twilio": port},
                               dashboard=False, carrier="twilio", public_url=standin.public_url, twilio_api=api_url) as line:
            standin.gateway = line.people.uri
            start_listening(agent, people)
            yield line, standin
            await standin.close()
    finally:
        await api.cleanup()
        await stack.stop()


async def test_a_lead_is_dialled_through_the_calls_api_and_books_over_the_media_stream(tmp_path, monkeypatch):
    async with twilio_line(tmp_path, monkeypatch) as (line, standin):
        await line.dialer.upload("name,company,phone,email,consent\nMaria Lopez,Harbor Dental,+13125550211,maria.lopez@example.com,yes\n")
        line.dialer.start()
        end = asyncio.get_running_loop().time() + 150
        while not line.setter.records and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.2)
        call = line.setter.records[-1]
        assert call["direction"] == "outbound" and call["disposition"] == "booked", call["transcript"]
        assert call["appointment"]["read_back"]["status"] == "confirmed"
        (placed,) = standin.calls.values()
        assert (placed.to, placed.source) == ("+13125550211", NUMBER) and standin.media_in > 100


async def test_a_call_to_the_number_reaches_the_setter_through_the_signed_webhook(tmp_path, monkeypatch):
    async with twilio_line(tmp_path, monkeypatch) as (line, standin):
        number = "+13125550231"
        before = len(line.setter.records)
        await asyncio.wait_for(callers.ring_in(line.people, line.stacks["people"], standin.uri(NUMBER), number, callers.CALLERS[number]), 150)
        end = asyncio.get_running_loop().time() + 60
        while len(line.setter.records) == before and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.1)
        call = line.setter.records[-1]
        assert call["direction"] == "inbound" and call["disposition"] == "booked", call["transcript"]
        assert call["phone"] == number and call["fields"]["budget_usd_month"] == 3000
        assert line.extra["twilio"].refused == 0 and standin.media_in > 100


async def test_what_the_calls_api_says_becomes_what_the_dialer_understands():
    states = iter(["ringing", "busy", "no-answer", "failed", "in-progress", "completed"])

    async def read(request):
        return web.json_response({"sid": "CA1", "status": next(states)})

    async def create(request):
        return web.json_response({"code": 21219, "message": "The number is unverified"}, status=400)

    application = web.Application()
    application.router.add_get("/2010-04-01/Accounts/{a}/Calls/{c}.json", read)
    application.router.add_post("/2010-04-01/Accounts/{a}/Calls.json", create)
    runner, url = await serve(application)
    bridge = TwilioBridge(stack=None, agent_port=9, auth_token=TOKEN, public_url="https://abc.example.net", inbound_number="1")
    carrier = TwilioCarrier(SID, TOKEN, NUMBER, bridge, base_url=url)
    try:
        seen = [(await carrier.status("CA1")).callee for _ in range(6)]
        assert seen == ["InProgress", "Busy", "NoAnswer", "GenericError", "InProgress", "NoAnswer"], "no stream: never connected"
        with pytest.raises(CarrierError, match="unverified"):
            await carrier.ring_out("+13125550201", "+13125550211")
    finally:
        await carrier.close()
        await runner.cleanup()

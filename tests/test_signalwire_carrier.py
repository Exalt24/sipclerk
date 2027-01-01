"""SignalWire as the carrier, and the carrier's own recording of a call: the signing key and header of SignalWire's webhooks, a whole call through the
stand-in set up the SignalWire way, and what the recorder does with a recording that is late, failed or never comes."""
from __future__ import annotations

import asyncio
import contextlib
import wave

import httpx
from test_setter_calls import MONDAY, PORTS, pair, start_listening
from test_twilio_carrier import NUMBER, SID, free_port, serve

from sipclerk.outbound.standin.twilio import TwilioStandIn
from sipclerk.outbound.twilio import SIGNALWIRE_HEADER, VOICE_PATH, Recorder, TwilioBridge, signalwire_api, signature, stream_twiml
from sipclerk.setter import app
from sipclerk.setter.confirm import Texter
from sipclerk.setter.standin import callers
from sipclerk.sip.stack import SipStack

API_TOKEN, SIGNING_KEY = "not-a-real-api-token", "not-a-real-signing-key"
SETTINGS = (("SIGNALWIRE_PROJECT", SID), ("SIGNALWIRE_TOKEN", API_TOKEN), ("SIGNALWIRE_SIGNING_KEY", SIGNING_KEY), ("SIGNALWIRE_NUMBER", NUMBER),
            ("SIGNALWIRE_SPACE", "example.signalwire.com"))


def test_a_space_name_becomes_its_compatibility_api():
    for written in ("example.signalwire.com", "https://example.signalwire.com/"):
        assert signalwire_api(written) == "https://example.signalwire.com/api/laml"
    request = httpx.Client(base_url=signalwire_api("example.signalwire.com")).build_request("GET", "/2010-04-01/Accounts/a/Calls.json")
    assert str(request.url) == "https://example.signalwire.com/api/laml/2010-04-01/Accounts/a/Calls.json", "the path under the space is kept"


async def test_a_signalwire_webhook_is_checked_by_its_own_header_and_signing_key():
    form = {"CallSid": "c1", "From": "+13125550231", "To": NUMBER}
    public = "https://abc.example.net"
    bridge = TwilioBridge(stack=None, agent_port=9, auth_token=SIGNING_KEY, public_url=public, inbound_number="+13125550202",
                          signature_header=SIGNALWIRE_HEADER)
    runner, base = await serve(bridge.app())
    try:
        async with httpx.AsyncClient() as http:
            wrong = ({"X-Twilio-Signature": signature(SIGNING_KEY, public + VOICE_PATH, form)},
                     {SIGNALWIRE_HEADER: signature(API_TOKEN, public + VOICE_PATH, form)})
            for headers in wrong:
                assert (await http.post(base + VOICE_PATH, data=form, headers=headers)).status_code == 403
            good = {SIGNALWIRE_HEADER: signature(SIGNING_KEY, public + VOICE_PATH, form)}
            r = await http.post(base + VOICE_PATH, data=form, headers=good)
            (token,) = bridge.tickets
            assert r.status_code == 200 and r.text == stream_twiml(public, token) and bridge.refused == 2
    finally:
        await runner.cleanup()


@contextlib.asynccontextmanager
async def signalwire_line(tmp_path, monkeypatch):
    for name, value in SETTINGS:
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("SIPCLERK_CARRIER_RECORDING", "on")
    for name in ("GROQ_API_KEY", "SIPCLERK_SMTP_HOST", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_NUMBER", "SIPCLERK_SHEET_ID"):
        monkeypatch.delenv(name, raising=False)
    stack = SipStack("127.0.0.1", 0)
    await stack.start()
    standin = TwilioStandIn(stack, account_sid=SID, auth_token=API_TOKEN, number=NUMBER, signature_header=SIGNALWIRE_HEADER, signing_key=SIGNING_KEY)
    api, api_url = await serve(standin.app())
    port = free_port()
    standin.public_url = f"http://127.0.0.1:{port}"
    agent, people = pair()
    try:
        async with app.running(data_dir=tmp_path, clock=MONDAY, models=agent, people_models=people, ports={**PORTS, "twilio": port},
                               dashboard=False, carrier="signalwire", public_url=standin.public_url, twilio_api=api_url) as line:
            standin.gateway = line.people.uri
            start_listening(agent, people)
            yield line, standin
            await standin.close()
    finally:
        await api.cleanup()
        await stack.stop()


async def test_a_call_on_the_signalwire_setting_is_answered_recorded_and_the_recording_kept(tmp_path, monkeypatch):
    async with signalwire_line(tmp_path, monkeypatch) as (line, standin):
        number = "+13125550231"
        before = len(line.setter.records)
        await asyncio.wait_for(callers.ring_in(line.people, line.stacks["people"], standin.uri(NUMBER), number, callers.CALLERS[number]), 150)
        end = asyncio.get_running_loop().time() + 60
        while len(line.setter.records) == before and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.1)
        assert line.setter.records[-1]["disposition"] == "booked" and line.extra["twilio"].refused == 0
        recorder = line.extra["recorder"]
        end = asyncio.get_running_loop().time() + 30
        while not recorder.saved and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.2)
        (saved,) = recorder.saved
        (call_sid,) = set(standin.recordings.values())
        assert saved.parent == tmp_path / "carrier-recordings" and saved.name.startswith(call_sid) and number not in saved.name
        with wave.open(str(saved), "rb") as w:
            assert w.getnframes() > 3 * w.getframerate(), "the setter's speech is in it"


def carrier_api(states: list[list[str]]) -> tuple[httpx.AsyncClient, list[str]]:
    """A recordings API that answers each listing with the next set of states (the last one repeats)."""
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path}")
        if request.url.path.endswith(".wav"):
            return httpx.Response(200, content=b"RIFF")
        if request.method == "POST":
            return httpx.Response(201, json={"sid": "r0"})
        now = states.pop(0) if len(states) > 1 else states[0]
        return httpx.Response(200, json={"recordings": [{"sid": f"r{i}", "status": s} for i, s in enumerate(now)]})

    return httpx.AsyncClient(base_url="https://carrier.test", transport=httpx.MockTransport(answer)), seen


async def fetched(tmp_path, states, **timing) -> tuple[list[str], list[str]]:
    client, seen = carrier_api(states)
    recorder = Recorder("acct", "token", tmp_path / "kept", client=client, **timing)
    recorder.start("call1")
    recorder.finish("call1")
    await recorder.close()
    return [p.name for p in recorder.saved], seen


async def test_the_recorder_waits_for_the_recording_and_keeps_only_the_finished_ones(tmp_path):
    saved, seen = await fetched(tmp_path, [[], ["processing"], ["completed", "failed"]], poll_s=0.01, wait_s=5)
    assert saved == ["call1-r0.wav"]
    assert seen[0] == "POST /2010-04-01/Accounts/acct/Calls/call1/Recordings.json" and sum(x.startswith("GET") for x in seen) == 4
    assert (tmp_path / "kept" / "call1-r0.wav").read_bytes() == b"RIFF"


async def test_the_recorder_gives_up_on_a_recording_that_never_finishes(tmp_path):
    saved, _ = await fetched(tmp_path, [["processing"]], poll_s=0.01, wait_s=0.1)
    assert saved == [] and not (tmp_path / "kept").exists()


async def test_texts_go_from_the_chosen_carriers_account(monkeypatch):
    monkeypatch.setenv("SIPCLERK_SMS", "on")
    for name in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_NUMBER", "SIPCLERK_SMS_ONLY_TO"):
        monkeypatch.delenv(name, raising=False)
    assert Texter.from_env("https://carrier.test") is None
    texter = Texter.from_env("https://carrier.test", ("project", "token", NUMBER))
    assert (texter.sid, texter.number) == ("project", NUMBER)
    await texter.close()

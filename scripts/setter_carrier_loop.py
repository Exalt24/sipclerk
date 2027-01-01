"""Run the setter on a real phone carrier (SignalWire), in either direction, without ringing anyone: the only number dialled is the account's own.

    python scripts/setter_carrier_loop.py outbound                        # the setter dials, and a scripted lead answers the number
    python scripts/setter_carrier_loop.py questions --llm groq            # a scripted caller dials the number, and the setter answers
    python scripts/setter_carrier_loop.py handoff                         # the same, ending in a warm transfer to a desk phone
    python scripts/setter_carrier_loop.py handoff --desk-pbx              # the desk is an Asterisk in Docker (scripts/desk_pbx.py)

The call leaves on one leg and comes back on another, both carried by SignalWire, each with its own media socket through a Cloudflare tunnel: one to
the setter, one to the scripted person. `--agent-url` and `--person-url` name tunnels already open to ports 8803 and 8804 instead. The number's voice webhook is pointed at one of them for the run and put back afterwards. The carrier records
the setter's leg. One markdown file per run is written to --out.

Needs SIGNALWIRE_SPACE, SIGNALWIRE_PROJECT, SIGNALWIRE_TOKEN, SIGNALWIRE_SIGNING_KEY, SIGNALWIRE_NUMBER and `cloudflared` on the path.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import shutil
import sys
import time
import wave
from dataclasses import replace
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx
from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / "scripts"))

import desk_pbx  # noqa: E402
import setter_run  # noqa: E402
from sipclerk import audio  # noqa: E402
from sipclerk.outbound.groq import Groq  # noqa: E402
from sipclerk.outbound.standin.prospects import ProspectPhones  # noqa: E402
from sipclerk.outbound.twilio import SIGNALWIRE_HEADER, VOICE_PATH, TwilioBridge, signalwire_api, stream_twiml  # noqa: E402
from sipclerk.setter import app  # noqa: E402
from sipclerk.setter.standin import callers  # noqa: E402
from sipclerk.sip.stack import SipStack  # noqa: E402
from sipclerk.voice import elevenlabs  # noqa: E402
from sipclerk.voice.llm import Llm  # noqa: E402

AGENT_PORT, PERSON_PORT = 8803, 8804
# the scripted person of each run, by the name the rest of the repo's runs give the call
PEOPLE = {"outbound": setter_run.MARIA, "objections": setter_run.DEVON, "handoff": setter_run.PERSON, "questions": setter_run.NORA}
EXPECTED = {"outbound": "booked", "objections": "booked", "handoff": "handed_off", "questions": "booked"}
ACCOUNT_NUMBER = "<the account's own number>"


class Tunnel:
    """A Cloudflare quick tunnel to one local port, for as long as the block runs, or a public address that already reaches the port."""

    def __init__(self, port: int, url: str = ""):
        self.port, self.url, self.given, self.proc = port, url.rstrip("/"), bool(url), None

    async def __aenter__(self) -> "Tunnel":
        if self.given:
            return self
        exe = shutil.which("cloudflared")
        if not exe:
            raise SystemExit("cloudflared is not on the path")
        for _ in range(3):  # a quick tunnel is sometimes not handed out at the first ask
            self.proc = await asyncio.create_subprocess_exec(exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{self.port}",
                                                             stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            if await self._up():
                self.drain = asyncio.create_task(self.proc.stderr.read())
                return self
            await self._stop()
        raise SystemExit("cloudflared gave no tunnel in three tries")

    async def _up(self) -> bool:
        try:
            async with asyncio.timeout(45):
                while line := (await self.proc.stderr.readline()).decode(errors="replace"):
                    if found := re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line):
                        self.url = found.group(0)
                    if self.url and "Registered tunnel connection" in line:
                        return True
        except TimeoutError:
            pass
        return False

    async def _stop(self) -> None:
        if self.proc.returncode is None:
            self.proc.terminate()
        await self.proc.wait()

    async def __aexit__(self, *exc) -> None:
        if self.proc is not None:
            await self._stop()
            self.drain.cancel()

    async def reachable(self) -> None:
        """Returns once a request through the public address reaches this machine (the voice route answers a GET with 405)."""
        async with httpx.AsyncClient(timeout=10) as c, asyncio.timeout(120):
            while True:
                try:
                    if (await c.get(self.url + VOICE_PATH)).status_code == 405:
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(2)


async def carrier_calls(api: httpx.AsyncClient, project: str, since: float) -> list[dict]:
    """What SignalWire itself says about the call legs of this run."""
    r = await api.get(f"/2010-04-01/Accounts/{project}/Calls.json", params={"PageSize": 20})
    r.raise_for_status()
    rows = [c for c in r.json().get("calls", []) if parsedate_to_datetime(c["date_created"]).timestamp() >= since - 5]
    return sorted(rows, key=lambda c: parsedate_to_datetime(c["date_created"]))


def recording_lines(paths: list[Path]) -> list[str]:
    out = []
    for path in paths:
        with wave.open(str(path), "rb") as w:
            out.append(f"- `{path.name}`: {w.getnframes() / w.getframerate():.0f} seconds, {w.getnchannels()} channel, {w.getframerate()} Hz")
    return out


async def main(a: argparse.Namespace) -> int:
    need = ("SIGNALWIRE_SPACE", "SIGNALWIRE_PROJECT", "SIGNALWIRE_TOKEN", "SIGNALWIRE_SIGNING_KEY", "SIGNALWIRE_NUMBER")
    if missing := [n for n in need if not os.environ.get(n)]:
        print("set " + ", ".join(missing))
        return 2
    space, project, token, signing_key, own = (os.environ[n] for n in need)
    real_mail = bool(os.environ.get("SIPCLERK_SMTP_HOST"))
    if real_mail and not (a.email_to and a.run == "outbound"):
        print("with a real mail server only the outbound run sends, to the address in --email-to")
        return 2
    if a.email_to:
        os.environ["SIPCLERK_MAIL_ONLY_TO"] = a.email_to
    if a.desk_pbx:
        os.environ["SIPCLERK_DESK_URI"] = desk_pbx.URI
    os.environ.update(SIPCLERK_CARRIER_RECORDING="on", SIPCLERK_SMS="on", SIPCLERK_SMS_ONLY_TO=own)
    clock = setter_run.datetime.fromisoformat(a.clock) if a.clock else setter_run.next_weekday_morning()
    data = Path(a.data_dir)
    ports = {"carrier": 0, "sheets": 0, "dashboard": 8800 if a.n8n_url else 0, "twilio": AGENT_PORT}
    number = PEOPLE[a.run]
    person = callers.LEADS[number] if a.run == "outbound" else callers.CALLERS[number]

    api = httpx.AsyncClient(base_url=signalwire_api(space), auth=(project, token), timeout=30)
    async with api, Tunnel(AGENT_PORT, a.agent_url) as agent_side, Tunnel(PERSON_PORT, a.person_url) as person_side, app.running(
            data_dir=data, calendar=a.calendar, clock=clock, ports=ports, dashboard=bool(a.n8n_url), voice=a.voice, n8n_url=a.n8n_url,
            reader={"local": Llm, "groq": Groq, "": lambda: None}[a.llm](), carrier="signalwire", public_url=agent_side.url) as line:
        stacks = [SipStack("127.0.0.1", 0), SipStack("127.0.0.1", 0)]
        for s in stacks:
            await s.start()
        phone_stack, switch_stack = stacks
        phones = ProspectPhones(phone_stack, line.models, {number: replace(person, ring_s=0.2)}, cues=callers.CUES)
        await phones.warm()
        far_end = TwilioBridge(stack=switch_stack, agent_port=phone_stack.port, auth_token=signing_key, public_url=person_side.url,
                               inbound_number=number, signature_header=SIGNALWIRE_HEADER)
        runner = web.AppRunner(far_end.app(), access_log=None)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", PERSON_PORT).start()
        account = f"/2010-04-01/Accounts/{project}"
        numbers = (await api.get(f"{account}/IncomingPhoneNumbers.json")).json()["incoming_phone_numbers"]
        entry = next(n for n in numbers if n["phone_number"] == own)
        webhook = f"{account}/IncomingPhoneNumbers/{entry['sid']}.json"
        try:
            if a.desk_pbx:
                desk_pbx.down()
                await desk_pbx.up(data / "desk", line.models, app.DESK_HELLO, app.DESK_VOICE)
            await agent_side.reachable()
            await person_side.reachable()
            answers = person_side if a.run == "outbound" else agent_side  # who picks up when the number rings
            (await api.post(webhook, data={"VoiceUrl": answers.url + VOICE_PATH, "VoiceMethod": "POST"})).raise_for_status()
            before, mails, desk_calls, started = len(line.setter.records), len(line.mail.messages if line.mail else []), len(line.desk.calls), time.time()
            if a.run == "outbound":
                address = a.email_to or "maria.lopez@example.com"
                await line.dialer.upload(f"name,company,phone,email,consent\nMaria Lopez,Harbor Dental,{own},{address},yes\n")
                line.dialer.start()
            else:
                ticket = far_end.issue(number, own)
                r = await api.post(f"{account}/Calls.json", data={"To": own, "From": own, "Twiml": stream_twiml(person_side.url, ticket)})
                if r.status_code >= 300:
                    print("SignalWire refused the call:", r.status_code, r.text[:300].replace(own, ACCOUNT_NUMBER))
                    return 1
            end = asyncio.get_running_loop().time() + 300
            while len(line.setter.records) == before and asyncio.get_running_loop().time() < end:
                await asyncio.sleep(0.5)
            line.dialer.pause()
            if len(line.setter.records) == before:
                print(f"no call was filed in time; refused requests: setter {line.extra['twilio'].refused}, far end {far_end.refused}")
                for c in await carrier_calls(api, project, started):
                    print(f"  carrier: {c['direction']} {c['status']} {c.get('duration')}s")
                return 1
            if line.setter.outbox is not None:
                await line.setter.outbox.deliver_due()
            call = line.setter.records[-1]
            desk_heard = ""
            for desk_call in line.desk.calls[desk_calls:]:
                if pcm := desk_call.heard_pcm(desk_call.started):
                    desk_heard = (await line.models.transcribe(audio.resample(pcm, audio.TELEPHONE_RATE, audio.STT_RATE))).text
            await line.extra["recorder"].settle()
            legs = await carrier_calls(api, project, started)
            note = ("The call went through SignalWire (a trial account) and came back to the account's own number, so nobody's phone rang: one leg "
                    "to the setter and one to the scripted person, each over its own media stream through a public tunnel. ")
            path = setter_run.write_up(
                a.run, call, Path(a.out), a.calendar, line.mail.messages[mails:] if line.mail else [], desk_heard, clock,
                setter_run.voice_note(line.models, a.voice) + note + setter_run.reader_note(line.setter.reader)
                + setter_run.outside_note(a, real_mail),
                (", with an ElevenLabs voice" if elevenlabs.is_voice(a.voice) else "") + ", on SignalWire's phone network",
                script="setter_carrier_loop.py")
            carrier = ["", "## What SignalWire reports", ""] + [
                f"- {c['direction']}: {c['status']}, {c.get('duration')} seconds, call `{c['sid']}`" for c in legs]
            carrier += ["", "## The carrier's recording of the setter's leg", ""] + (recording_lines(line.extra["recorder"].saved) or ["none"])
            text = path.read_text(encoding="utf-8") + "\n".join(carrier) + "\n"
            for secret, shown in ((own, ACCOUNT_NUMBER), (own.lstrip("+"), ACCOUNT_NUMBER), (a.email_to, "<my own address>")):
                if secret:
                    text = text.replace(secret, shown)
            if a.desk_pbx and call["disposition"] == "handed_off":
                heard, seconds = await desk_pbx.heard(data / "desk", line.models)
                text += "\n".join(["", "## What the desk phone heard", "",
                                   f"The desk was Asterisk 22 in Docker on this machine (`pbx/desk`). It answered the transfer and recorded {seconds:.0f} "
                                   "seconds of what reached it. Whisper `small.en` on that recording:", "", f"> {heard}", ""])
            path.write_text(text, encoding="utf-8")
            print(f"{call['disposition']} -> {path}")
            for t in call["transcript"]:
                print(f"  {t['speaker']:8} {t['text']}")
            for action in call["actions"]:
                print(f"  * {action}".replace(own, ACCOUNT_NUMBER))
            print("\n".join(carrier).replace(own, ACCOUNT_NUMBER))
            return 0 if call["disposition"] == EXPECTED[a.run] else 1
        finally:
            await api.post(webhook, data={"VoiceUrl": entry.get("voice_url") or "", "VoiceMethod": entry.get("voice_method") or "POST"})
            if a.desk_pbx:
                desk_pbx.down()
            await runner.cleanup()
            for s in stacks:
                await s.stop()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run", choices=sorted(PEOPLE))
    p.add_argument("--calendar", default="standin", choices=sorted(setter_run.CALENDARS))
    p.add_argument("--voice", default="", help="the agent's voice, e.g. elevenlabs")
    p.add_argument("--llm", nargs="?", const="local", default="", choices=["local", "groq"])
    p.add_argument("--agent-url", default="", help="a public address that already reaches port 8803")
    p.add_argument("--person-url", default="", help="a public address that already reaches port 8804")
    p.add_argument("--desk-pbx", action="store_true", help="transfer to an Asterisk in Docker and read its recording")
    p.add_argument("--email-to", default="", help="the outbound lead's address, and the only one mail may go to")
    p.add_argument("--n8n-url", default="")
    p.add_argument("--out", default=str(ROOT / "scratch" / "setter-carrier" / "calls"))
    p.add_argument("--data-dir", default=str(ROOT / "scratch" / "setter-carrier"))
    p.add_argument("--clock", default="")
    logging.basicConfig(level=logging.WARNING, format="%(name)s %(message)s")
    logging.getLogger("sipclerk.twilio").setLevel(logging.INFO)
    sys.exit(asyncio.run(main(p.parse_args())))

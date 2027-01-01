"""Place whole appointment setter calls with the real speech models and write down what happened.

    python scripts/setter_run.py                              # four calls against the local HighLevel stand-in
    python scripts/setter_run.py --calendar highlevel         # the same, on a real HighLevel sub-account (SIPCLERK_GHL_TOKEN, SIPCLERK_GHL_LOCATION)
    python scripts/setter_run.py --calendar google --only objections --out scratch/google
    python scripts/setter_run.py --only outbound,handoff      # a subset: outbound, objections, reschedule, handoff
    python scripts/setter_run.py --calendar highlevel --only outbound --email-to you@yours.example   # the confirmation to your own address
    python scripts/setter_run.py --only outbound --n8n-url http://127.0.0.1:5678/webhook/call-outcome   # after scripts/n8n_local.py
    python scripts/setter_run.py --only handoff --desk-pbx                # the warm transfer rings an Asterisk in Docker (scripts/desk_pbx.py)
    python scripts/setter_run.py --only plain --llm       # a caller the rules cannot follow, read with a local model (Ollama)
    python scripts/setter_run.py --only outbound --voice elevenlabs     # the agent speaks with ElevenLabs (ELEVENLABS_API_KEY)
    python scripts/setter_run.py --only outbound,objections --twilio-standin     # the calls go through the Twilio stand-in's Media Streams
    python scripts/setter_run.py --only outbound --twilio-standin --public-url https://<tunnel to port 8803>     # the socket through a tunnel

Every call is real SIP and RTP audio through voice activity detection, Whisper and Kokoro (or ElevenLabs for the agent) on the CPU. The people on the other end are scripted, in
synthetic voices. Confirmations go to a mail catcher on this machine. One markdown file per call is written to --out.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import secrets
import sys
import wave
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from aiohttp import web

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / "scripts"))  # desk_pbx, also when this file is run by another script

from sipclerk import audio  # noqa: E402
import desk_pbx  # noqa: E402
from sipclerk.outbound.groq import Groq  # noqa: E402
from sipclerk.outbound.standin.twilio import TwilioStandIn  # noqa: E402
from sipclerk.setter import app  # noqa: E402
from sipclerk.setter.standin import callers  # noqa: E402
from sipclerk.sip.stack import SipStack  # noqa: E402
from sipclerk.voice import elevenlabs  # noqa: E402
from sipclerk.voice.llm import Llm  # noqa: E402

MARIA, DEVON, PERSON, PRIYA, NORA = "+13125550211", "+13125550231", "+13125550232", "+13125550233", "+13125550234"
TWILIO_NUMBER = "+13125550299"  # the stand-in account's number
LEADS = "name,company,phone,email,consent\nMaria Lopez,Harbor Dental,+13125550211,maria.lopez@example.com,yes\n"
TITLES = {
    "outbound": "Outbound call to an uploaded lead: a price objection, then booked",
    "objections": "Inbound call: two objections, information by email, then booked",
    "reschedule": "Inbound call from someone already booked: moved to another time",
    "handoff": "Inbound call: handed to a person with a warm transfer",
    "plain": "Inbound call from someone who answers in their own words",
    "questions": "Inbound call from someone who asks her own questions and pushes back",
}
CALENDARS = {"standin": "a local stand-in for HighLevel, which is also the CRM", "highlevel": "a real HighLevel developer sandbox, which is also the CRM",
             "google": "a real Google Calendar (the CRM is HighLevel when its token is set)", "calendly": "Calendly"}


def next_weekday_morning() -> datetime:
    """10:00 Chicago time on the next working day, so the campaign is inside its calling hours and every offered time is still ahead."""
    day = datetime.now(ZoneInfo("America/Chicago")).date() + timedelta(days=1)
    while day.weekday() > 4:
        day += timedelta(days=1)
    return datetime.combine(day, time(10, 0), tzinfo=ZoneInfo("America/Chicago"))


def seconds_of(path: str) -> float:
    with wave.open(path, "rb") as w:
        return w.getnframes() / w.getframerate()


def write_up(name: str, call: dict, out: Path, calendar: str, mail: list, desk_heard: str, clock: datetime, notes: str = "",
             title_end: str = "", script: str = "setter_run.py") -> Path:
    crm, appointment = call.get("crm") or {}, call.get("appointment") or {}
    lines = [f"# {TITLES[name]}{title_end}", "",
             f"Run {datetime.now():%Y-%m-%d} with `scripts/{script}`, campaign clock starting {clock:%A %Y-%m-%d %H:%M %Z}. "
             f"Calendar: {CALENDARS[calendar]}. Audio: real SIP and RTP, Silero VAD, Whisper `small.en` and "
             f"{'Kokoro for the other side' if 'ElevenLabs' in notes else 'Kokoro on the CPU'}. {notes}"
             "The person on the other end is scripted and speaks in a synthetic voice, so their lines below are what Whisper heard.", "",
             f"Outcome: **{call['disposition'].replace('_', ' ')}**. {call['summary']}", "", "## Transcript", ""]
    lines += [f"    {int(t['t']) // 60:02d}:{int(t['t']) % 60:02d}  {'Agent ' if t['speaker'] == 'AGENT' else 'Caller'}  {t['text']}"
              for t in call["transcript"]]
    lines += ["", "## What the setter did", ""] + [f"- {a}" for a in call["actions"]]
    if call.get("recording"):
        lines += ["", f"Recording of both sides: {seconds_of(call['recording']):.0f} seconds of WAV."]
    if desk_heard:
        lines += ["", "## What the desk phone heard", "", f"Transcribed from the audio received on the desk phone: \"{desk_heard}\""]
    if appointment.get("read_back"):
        r = appointment["read_back"]
        lines += ["", f"## The appointment, read back from {appointment['provider']}", "",
                  f"- id: `{r['id']}`", f"- start: {r['start']}", f"- end: {r['end']}", f"- status: {r['status']}"]
    if crm:
        lines += ["", "## Filed in the CRM and read back", "",
                  f"- contact `{crm['contact_id']}`, note `{crm['note_id']}`",
                  f"- note read back with the outcome and the recording link: {'yes' if crm['note_read_back'] else 'NO'}",
                  f"- the three custom fields read back with the values written: {'yes' if crm['fields_read_back'] else 'NO'}",
                  f"- recording link stored on the contact: {'yes' if crm['recording_url'] else 'no recording'}"]
    for m in mail:
        body = next(p for p in m.walk() if p.get_content_type() == "text/plain").get_content()
        files = [p.get_filename() for p in m.iter_attachments()]
        lines += ["", f"## Email caught on this machine: {m['Subject']}", "", f"To: {m['To']}" + (f" (attached: {', '.join(files)})" if files else ""),
                  ""] + [f"    {x}" for x in body.strip().splitlines()]
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{name}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def voice_note(models, voice: str) -> str:
    """What the write-up says about a hosted voice: which one, and what this run has sent to it so far."""
    if not elevenlabs.is_voice(voice) or models.eleven is None:
        return ""
    used = models.eleven.usage()
    return (f"The agent speaks with ElevenLabs (model `{models.eleven.model}`, voice `{elevenlabs.voice_id(voice)}`, 8 kHz PCM): "
            f"{used['requests']} sentences rendered ({used['characters']} characters, billed as {used['cost']}), "
            f"{used['disk_hits']} played from the disk cache, {models.stood_in} said by the local voice instead. ")


@contextlib.asynccontextmanager
async def twilio_standin(a: argparse.Namespace):
    """The stand-in Twilio account for this run: its calls API, its number and the media socket it opens. Yields (stand-in, the setter's options)."""
    if not a.twilio_standin:
        yield None, {}
        return
    account, token = "AC" + secrets.token_hex(16), secrets.token_hex(16)  # made up per run
    os.environ.update(TWILIO_ACCOUNT_SID=account, TWILIO_AUTH_TOKEN=token, TWILIO_NUMBER=TWILIO_NUMBER, SIPCLERK_SMS="on")
    public = a.public_url or f"http://127.0.0.1:{a.twilio_port}"
    stack = SipStack("127.0.0.1", 0)
    await stack.start()
    standin = TwilioStandIn(stack, account_sid=account, auth_token=token, number=TWILIO_NUMBER, public_url=public)
    runner = web.AppRunner(standin.app(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    try:
        yield standin, {"carrier": "twilio", "public_url": public, "twilio_api": f"http://127.0.0.1:{runner.addresses[0][1]}"}
    finally:
        await standin.close()
        await runner.cleanup()
        await stack.stop()


def carrier_note(standin, public_url: str) -> str:
    """What the write-up says about the carrier of a run that went through the Twilio stand-in."""
    if standin is None:
        return ""
    route = "a public tunnel" if public_url else "a socket on this machine"
    return (f"The phone carrier is the repo's Twilio stand-in: audio went both ways as Media Streams messages over {route} "
            f"({standin.media_in} media messages received from the setter so far). No Twilio account and no telephone network was used. ")


def reader_note(reader) -> str:
    """What the write-up says about the local model, when one was asked about replies the rules cannot read."""
    if reader is None:
        return ""
    where = "by Groq" if isinstance(reader, Groq) else "under Ollama on this machine"
    return f"Replies the rules cannot read were labelled by `{reader.model}` {where}; the code decided what each label does. "


def outside_note(a: argparse.Namespace, real_mail: bool) -> str:
    """What the write-up says about the mail server, the spreadsheet and n8n when they were real ones."""
    out = ""
    if real_mail:
        out += f"The confirmation went through {os.environ['SIPCLERK_SMTP_HOST']} to my own address, masked below. "
    if os.environ.get("SIPCLERK_SHEET_ID"):
        out += "The lead table is a real Google Sheet. "
    if a.n8n_url:
        out += "The finished call was sent to n8n running on this machine. "
    return out


async def main(a: argparse.Namespace) -> int:
    wanted = a.only.split(",") if a.only else [name for name in TITLES if name not in ("plain", "questions") or a.llm]
    unknown = [w for w in wanted if w not in TITLES]
    if unknown:
        print(f"no such call: {', '.join(unknown)}; choose from {', '.join(TITLES)}")
        return 2
    clock = datetime.fromisoformat(a.clock) if a.clock else next_weekday_morning()
    data = Path(a.data_dir)
    real_mail = bool(os.environ.get("SIPCLERK_SMTP_HOST"))
    if real_mail and not (a.email_to and wanted == ["outbound"]):
        print("with a real mail server (SIPCLERK_SMTP_HOST) only the outbound call runs, to the address in --email-to")
        return 2
    if a.email_to:
        os.environ["SIPCLERK_MAIL_ONLY_TO"] = a.email_to
    failed = []
    if a.desk_pbx:
        os.environ["SIPCLERK_DESK_URI"] = desk_pbx.URI
    ports = {"carrier": 0, "sheets": 0, "dashboard": 0}
    ports["twilio"] = a.twilio_port
    if a.n8n_url:
        ports["dashboard"] = 8800  # the workflow files its follow-up tasks there
    async with twilio_standin(a) as (standin, carrier), app.running(data_dir=data, calendar=a.calendar, clock=clock, ports=ports,
                                                                   dashboard=bool(a.n8n_url), voice=a.voice, n8n_url=a.n8n_url,
                                                                   reader={"local": Llm, "groq": Groq, "": lambda: None}[a.llm](), **carrier) as line:
        if standin is not None:
            standin.gateway = line.people.uri
        if a.desk_pbx:
            desk_pbx.down()
            await desk_pbx.up(data / "desk", line.models, app.DESK_HELLO, app.DESK_VOICE)
        for name in wanted:
            calls, mails, desk_calls = len(line.setter.records), len(line.mail.messages if line.mail else []), len(line.desk.calls)
            print(f"--- {name}", flush=True)
            if name == "outbound":
                if not any(x.phone == MARIA for x in line.extra["crm"].leads()):
                    await line.dialer.upload(LEADS.replace("maria.lopez@example.com", a.email_to or "maria.lopez@example.com"))
                line.dialer.start()
                end = asyncio.get_running_loop().time() + 240
                while len(line.setter.records) == calls and asyncio.get_running_loop().time() < end:
                    await asyncio.sleep(0.2)
                line.dialer.pause()
            else:
                number = {"objections": DEVON, "reschedule": MARIA, "handoff": PERSON, "plain": PRIYA, "questions": NORA}[name]
                if standin is None:
                    await asyncio.wait_for(line.ring_in(number, callers.CALLERS[number]), 240)
                else:  # the caller rings the Twilio number, and the setter hears them over the media socket
                    await asyncio.wait_for(callers.ring_in(line.people, line.stacks["people"], standin.uri(TWILIO_NUMBER), number,
                                                           callers.CALLERS[number]), 240)
                    end = asyncio.get_running_loop().time() + 90
                    while len(line.setter.records) == calls and asyncio.get_running_loop().time() < end:
                        await asyncio.sleep(0.2)
            if len(line.setter.records) == calls:
                failed.append(name)
                continue
            if line.setter.outbox is not None:
                await line.setter.outbox.deliver_due()
            call = line.setter.records[-1]
            desk_heard = ""
            for desk_call in line.desk.calls[desk_calls:]:
                pcm = desk_call.heard_pcm(desk_call.started)
                if pcm:
                    desk_heard = (await line.models.transcribe(audio.resample(pcm, audio.TELEPHONE_RATE, audio.STT_RATE))).text
            path = write_up(name, call, Path(a.out), a.calendar, line.mail.messages[mails:] if line.mail else [], desk_heard, clock,
                            voice_note(line.models, a.voice) + carrier_note(standin, a.public_url) + reader_note(line.setter.reader)
                            + outside_note(a, real_mail),
                            (", with an ElevenLabs voice" if elevenlabs.is_voice(a.voice) else "")
                            + ({"local": ", read with a local language model", "groq": ", read with a hosted language model"}.get(a.llm, ""))
                            + (", carried over Media Streams by the Twilio stand-in" if standin else ""))
            if standin is not None and standin.messages:
                path.write_text(path.read_text(encoding="utf-8") + "\n".join(
                    ["", "## Text message the stand-in accepted", ""] + [f"    to {m['to']}: {m['body']}" for m in standin.messages] + [""]),
                    encoding="utf-8")
                standin.messages.clear()
            if a.desk_pbx and call["disposition"] == "handed_off":
                text, seconds = await desk_pbx.heard(data / "desk", line.models)
                path.write_text(path.read_text(encoding="utf-8") + "\n".join([
                    "", "## What the desk phone heard", "",
                    f"The desk was Asterisk 22 in Docker (`pbx/desk`), not this repo's own SIP code. It answered the transfer and recorded {seconds:.0f} "
                    "seconds of what reached it. Whisper `small.en` on that recording:", "", f"> {text}", ""]), encoding="utf-8")
                print(f"  desk heard ({seconds:.0f} s): {text}", flush=True)
            if a.email_to:  # the saved record does not carry the address the mail went to
                path.write_text(path.read_text(encoding="utf-8").replace(a.email_to, "<my own address>"), encoding="utf-8")
            expected = {"outbound": "booked", "objections": "booked", "reschedule": "rescheduled", "handoff": "handed_off", "plain": "booked", "questions": "booked"}[name]
            print(f"{call['disposition']} -> {path}", flush=True)
            for t in call["transcript"]:
                print(f"  {t['speaker']:8} {t['text']}")
            for action in call["actions"]:
                print(f"  * {action}")
            if call["disposition"] != expected:
                failed.append(name)
    print("failed: " + ", ".join(failed) if failed else "all calls ended as expected")
    return 1 if failed else 0


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--calendar", default="standin", choices=sorted(CALENDARS))
    p.add_argument("--only", default="")
    p.add_argument("--voice", default="", help="the agent's voice, e.g. elevenlabs")
    p.add_argument("--desk-pbx", action="store_true", help="transfer to an Asterisk in Docker (image sipclerk-pbx-asterisk) and read its recording")
    p.add_argument("--email-to", default="", help="the outbound lead's address, and the only one mail may go to")
    p.add_argument("--n8n-url", default="", help="send each finished call to this n8n webhook (scripts/n8n_local.py)")
    p.add_argument("--llm", nargs="?", const="local", default="", choices=["local", "groq"],
                   help="a language model for replies the rules cannot read: local (Ollama) or groq (GROQ_API_KEY)")
    p.add_argument("--twilio-standin", action="store_true", help="carry the calls through the Twilio stand-in instead of the direct SIP leg")
    p.add_argument("--public-url", default="", help="with --twilio-standin: a public address that reaches --twilio-port, for the media socket")
    p.add_argument("--twilio-port", type=int, default=8803)
    p.add_argument("--out", default=str(ROOT / "scratch" / "setter-run" / "calls"))
    p.add_argument("--data-dir", default=str(ROOT / "scratch" / "setter-run"))
    p.add_argument("--clock", default="")
    logging.basicConfig(level=logging.WARNING, format="%(name)s %(message)s")
    args = p.parse_args()
    try:
        sys.exit(asyncio.run(main(args)))
    finally:
        if args.desk_pbx:
            desk_pbx.down()

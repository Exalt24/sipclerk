"""Place whole appointment setter calls with the real speech models and write down what happened.

    python scripts/setter_run.py                              # four calls against the local HighLevel stand-in
    python scripts/setter_run.py --calendar highlevel         # the same, on a real HighLevel sub-account (SIPCLERK_GHL_TOKEN, SIPCLERK_GHL_LOCATION)
    python scripts/setter_run.py --calendar google --only objections --out scratch/google
    python scripts/setter_run.py --only outbound,handoff      # a subset: outbound, objections, reschedule, handoff
    python scripts/setter_run.py --only outbound --voice elevenlabs     # the agent speaks with ElevenLabs (ELEVENLABS_API_KEY)

Every call is real SIP and RTP audio through voice activity detection, Whisper and Kokoro (or ElevenLabs for the agent) on the CPU. The people on the other end are scripted, in
synthetic voices. Confirmations go to a mail catcher on this machine. One markdown file per call is written to --out.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import wave
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sipclerk import audio  # noqa: E402
from sipclerk.setter import app  # noqa: E402
from sipclerk.setter.standin import callers  # noqa: E402
from sipclerk.voice import elevenlabs  # noqa: E402

MARIA, DEVON, PERSON = "+13125550211", "+13125550231", "+13125550232"
LEADS = "name,company,phone,email,consent\nMaria Lopez,Harbor Dental,+13125550211,maria.lopez@example.com,yes\n"
TITLES = {
    "outbound": "Outbound call to an uploaded lead: a price objection, then booked",
    "objections": "Inbound call: two objections, information by email, then booked",
    "reschedule": "Inbound call from someone already booked: moved to another time",
    "handoff": "Inbound call: handed to a person with a warm transfer",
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


def write_up(name: str, call: dict, out: Path, calendar: str, mail: list, desk_heard: str, clock: datetime, voice_note: str = "") -> Path:
    crm, appointment = call.get("crm") or {}, call.get("appointment") or {}
    lines = [f"# {TITLES[name]}" + (", with an ElevenLabs voice" if voice_note else ""), "",
             f"Run {datetime.now():%Y-%m-%d} with `scripts/setter_run.py`, campaign clock starting {clock:%A %Y-%m-%d %H:%M %Z}. "
             f"Calendar: {CALENDARS[calendar]}. Audio: real SIP and RTP, Silero VAD, Whisper `small.en` and "
             f"{'Kokoro on the CPU' if not voice_note else 'Kokoro for the other side'}. {voice_note}"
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


async def main(a: argparse.Namespace) -> int:
    wanted = a.only.split(",") if a.only else list(TITLES)
    unknown = [w for w in wanted if w not in TITLES]
    if unknown:
        print(f"no such call: {', '.join(unknown)}; choose from {', '.join(TITLES)}")
        return 2
    clock = datetime.fromisoformat(a.clock) if a.clock else next_weekday_morning()
    data = Path(a.data_dir)
    failed = []
    ports = {"carrier": 0, "sheets": 0, "dashboard": 0}
    async with app.running(data_dir=data, calendar=a.calendar, clock=clock, ports=ports, dashboard=False, voice=a.voice) as line:
        for name in wanted:
            calls, mails, desk_calls = len(line.setter.records), len(line.mail.messages if line.mail else []), len(line.desk.calls)
            print(f"--- {name}", flush=True)
            if name == "outbound":
                if not any(x.phone == MARIA for x in line.extra["crm"].leads()):
                    await line.dialer.upload(LEADS)
                line.dialer.start()
                end = asyncio.get_running_loop().time() + 240
                while len(line.setter.records) == calls and asyncio.get_running_loop().time() < end:
                    await asyncio.sleep(0.2)
                line.dialer.pause()
            else:
                number = {"objections": DEVON, "reschedule": MARIA, "handoff": PERSON}[name]
                await asyncio.wait_for(line.ring_in(number, callers.CALLERS[number]), 240)
            if len(line.setter.records) == calls:
                failed.append(name)
                continue
            call = line.setter.records[-1]
            desk_heard = ""
            for desk_call in line.desk.calls[desk_calls:]:
                pcm = desk_call.heard_pcm(desk_call.started)
                if pcm:
                    desk_heard = (await line.models.transcribe(audio.resample(pcm, audio.TELEPHONE_RATE, audio.STT_RATE))).text
            path = write_up(name, call, Path(a.out), a.calendar, line.mail.messages[mails:] if line.mail else [], desk_heard, clock,
                            voice_note(line.models, a.voice))
            expected = {"outbound": "booked", "objections": "booked", "reschedule": "rescheduled", "handoff": "handed_off"}[name]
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
    p.add_argument("--out", default=str(ROOT / "scratch" / "setter-run" / "calls"))
    p.add_argument("--data-dir", default=str(ROOT / "scratch" / "setter-run"))
    p.add_argument("--clock", default="")
    logging.basicConfig(level=logging.WARNING, format="%(name)s %(message)s")
    sys.exit(asyncio.run(main(p.parse_args())))

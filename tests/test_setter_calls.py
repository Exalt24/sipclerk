"""Whole setter calls: real SIP, RTP, voice activity detection, conversation, calendar and mail adapters, warm transfer and CRM filing, with the two
speech models replaced. Each side's fake ears return what the other side's fake voice said since they last listened.
"""
from __future__ import annotations

import asyncio
from datetime import datetime

import pytest
from fake_models import FakeModels, speech_tone

from sipclerk.harness import WAV_DIR, read_wav_8k, wav_name
from sipclerk.setter import app
from sipclerk.setter.standin import callers
from sipclerk.voice.models import Transcript

MONDAY = datetime(2027, 1, 4, 10, 0)
PORTS = {"carrier": 0, "sheets": 0, "dashboard": 0}
CLIP = read_wav_8k(WAV_DIR / wav_name("am_adam", "Yes, that is fine.")) + bytes(800)


class Agent(FakeModels):
    """The agent's ears and voice. `said` is what went out on a call; lines only rendered ahead of time go to `rendered`."""

    def __init__(self):
        super().__init__()
        self.other: FakeModels | None = None
        self.mark = 0
        self.rendered: list[str] = []

    async def stream_synthesis(self, text: str, voice: str):
        """Short tones: nobody has to follow them, and the calls run three times faster."""
        self.said.append(text)
        yield speech_tone("mm"), True

    async def transcribe(self, pcm16_16k: bytes, language: str = "en") -> Transcript:
        heard, self.mark = " ".join(self.other.said[self.mark:]), len(self.other.said)
        return Transcript(heard, 0.0 if heard else 1.0, len(pcm16_16k) / 32000, 0.0)

    async def synthesize(self, text: str, voice: str):
        self.rendered.append(text)
        return speech_tone("mm"), True


class Person(Agent):
    """A caller's ears and voice. The voice is a committed recording of speech, so the real voice activity detector hears someone talking."""

    async def synthesize(self, text: str, voice: str):
        self.said.append(text)
        return CLIP, True


def pair() -> tuple[Agent, Person]:
    agent, people = Agent(), Person()
    agent.other, people.other = people, agent
    return agent, people


def start_listening(agent: Agent, people: Person) -> None:
    """Forget what was said while the line was being set up."""
    agent.mark, people.mark = len(people.said), len(agent.said)

async def test_an_inbound_call_is_qualified_booked_confirmed_and_filed_then_the_caller_rings_back_for_a_person(tmp_path, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("SIPCLERK_SMTP_HOST", raising=False)
    agent, people = pair()
    async with app.running(data_dir=tmp_path, clock=MONDAY, models=agent, people_models=people, ports=PORTS, dashboard=False) as line:
        number = "+13125550231"
        start_listening(agent, people)
        await asyncio.wait_for(line.ring_in(number, callers.CALLERS[number]), 150)

        call = line.setter.records[-1]
        assert call["disposition"] == "booked", call["transcript"]
        assert call["fields"]["budget_usd_month"] == 3000 and call["fields"]["objections"] == ["have_someone", "send_info"]
        assert call["appointment"]["read_back"]["status"] == "confirmed"
        assert call["email"] == "jordan@example.com"
        subjects = [m["Subject"] for m in line.mail.messages]
        assert any(s.startswith("What Fernway Growth does") for s in subjects) and any(s.startswith("Confirmed: ") for s in subjects)
        assert call["crm"]["note_read_back"] and call["crm"]["fields_read_back"]
        assert (tmp_path / "recordings" / f"{call['call_id']}.wav").stat().st_size > 10_000
        assert line.extra["crm"].leads()[-1].status == "booked"

        number = "+13125550232"
        start_listening(agent, people)
        people_said_before = len(people.said)
        greet = line.desk._greet_after_whisper

        async def greet_and_be_heard(call):  # the stand-in ears hear words, so tell them what the desk's tone says
            while "connect you" not in " ".join(agent.said[:people.mark]):  # after they have heard the line before it
                await asyncio.sleep(0.05)
            agent.said.append(app.DESK_HELLO)
            await greet(call)

        line.desk._greet_after_whisper = greet_and_be_heard
        await asyncio.wait_for(line.ring_in(number, callers.CALLERS[number]), 90)
        second = line.setter.records[-1]
        assert second["disposition"] == "handed_off", second["transcript"]
        assert any("warm transfer (asked for a person): connected" in a for a in second["actions"]), second["actions"]
        assert any("Handing you a caller" in s for s in agent.rendered)
        assert "Thanks. I have a question about my invoice." in people.said[people_said_before:]  # said only after hearing the desk over the bridge


async def test_an_uploaded_lead_is_dialled_through_the_carrier_and_books(tmp_path, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("SIPCLERK_SMTP_HOST", raising=False)
    agent, people = pair()
    async with app.running(data_dir=tmp_path, clock=MONDAY, models=agent, people_models=people, ports=PORTS, dashboard=False) as line:
        start_listening(agent, people)
        await line.dialer.upload("name,company,phone,email,consent\nMaria Lopez,Harbor Dental,+13125550211,maria.lopez@example.com,yes\n")
        line.dialer.start()
        end = asyncio.get_running_loop().time() + 150
        while not line.setter.records and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.2)
        call = line.setter.records[-1]
        assert call["direction"] == "outbound" and call["disposition"] == "booked", call["transcript"]
        assert call["fields"]["objections"] == ["price"] and call["email"] == "maria.lopez@example.com"
        assert call["appointment"]["read_back"]["status"] == "confirmed" and call["crm"]["note_read_back"]
        assert [m["To"] for m in line.mail.messages] == ["maria.lopez@example.com"]

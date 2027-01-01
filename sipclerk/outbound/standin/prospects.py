"""SIMULATED PEOPLE. A local SIP endpoint that plays the prospects on the sample list: it answers, is busy, lets the phone ring or lets voicemail
pick up, and talks with a text to speech voice. To know which question it was asked it listens to the agent's audio and transcribes it, then picks
that person's scripted reply. Every name and number is invented.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import Counter
from dataclasses import dataclass, field

from sipclerk import audio
from sipclerk.sip import message as sm
from sipclerk.sip.phone import PhoneCall, tone
from sipclerk.sip.rtp import RtpSession
from sipclerk.sip.stack import IncomingInvite, SipStack

log = logging.getLogger("sipclerk.standin.prospects")
HANG_UP = "<hang up>"  # a scripted reply that ends the call instead of saying anything

# which question was asked, read from what the prospect heard; the first that matches wins
CUES = [
    ("again", r"still there|catch that"),
    ("bye", r"good day|goodbye|talk to you then|will not call|try again another time"),
    ("callback", r"better time|call you back"),
    ("referral", r"who should"),
    ("when", r"what day|time suits"),
    ("walkthrough", r"walk ?through|written quote"),
    ("size", r"how many"),
    ("provider", r"cleaning service"),
    ("decides", r"decides|the person who"),
    ("minute", r"have a minute|quick questions"),
]


def cue_in(heard: str, cues: list[tuple[str, str]] = CUES) -> str:
    t = heard.lower()
    return next((name for name, pattern in cues if re.search(pattern, t)), "")


@dataclass
class Persona:
    voice: str
    greeting: str = "Hello?"
    attempts: tuple[str, ...] = ("talk",)  # per call to this number: talk, busy, no_answer, voicemail; the last repeats
    replies: dict[str, list[str]] = field(default_factory=dict)  # per question, in the order given; the last repeats
    voicemail: str = ""
    ring_s: float = 3.0
    later: dict[str, list[str]] = field(default_factory=dict)  # replies from the second call on, when they differ

    def lines(self) -> list[str]:
        said = [x for r in (*self.replies.values(), *self.later.values()) for x in r]
        return [x for x in (self.greeting, *said, self.voicemail) if x and x != HANG_UP]


PERSONAS: dict[str, Persona] = {
    "+13125550111": Persona("af_bella", "Harbor Dental, this is Maria.", replies={
        "minute": ["Sure, go ahead."], "decides": ["Yes, that's me."], "provider": ["Yes, we do."], "size": ["About twelve people."],
        "walkthrough": ["Yes, that would be great."], "when": ["Thursday at ten in the morning works for me."]}),
    "+13125550112": Persona("am_adam", "Hello, Devon speaking.", replies={
        "minute": ["I am in a meeting right now. Can you call me back in three minutes?"]}, later={
        "minute": ["Yes, I can talk now."], "decides": ["Yes, I do."], "provider": ["Yes, we do."], "size": ["There are nine of us."],
        "walkthrough": ["Yes, please."], "when": ["Monday at nine in the morning."]}),
    "+13125550113": Persona("af_sarah", "Nair Physiotherapy, hello.", attempts=("busy", "talk"), replies={
        "minute": ["Okay, sure."], "decides": ["Yes, I do."], "provider": ["No, we don't."], "size": ["There are six of us."],
        "walkthrough": ["How much does it cost?", "Yes, let's do that."], "when": ["Friday afternoon is good."]}),
    "+13125550114": Persona("am_michael", "Becker Print.", replies={
        "minute": ["No. Please take me off your list and do not call again."]}),
    "+13125550115": Persona("bm_fable", "Carter Realty, Sam here.", attempts=("voicemail", "talk"),
                            voicemail="You have reached Sam Carter at Carter Realty. Please leave a message after the tone.", replies={
                                "minute": ["Sure."], "decides": ["Yes."], "provider": ["Yes we do."], "size": ["Four people."],
                                "walkthrough": ["No thank you, we are all set."]}),
    "+13125550116": Persona("bf_emma", attempts=("no_answer",)),
    "+13125550117": Persona("bm_lewis", "Patel Imports, Raj speaking.", replies={
        "minute": ["No thanks, we are not interested."]}),
}


class ProspectPhones:
    def __init__(self, stack: SipStack, models, personas: dict[str, Persona] | None = None, cues: list[tuple[str, str]] = CUES):
        self.cues = cues
        self.stack = stack
        self.models = models
        self.personas = PERSONAS if personas is None else personas
        self.calls_to: Counter = Counter()
        stack.on_invite = self.handle

    def uri(self, number: str) -> str:
        return f"sip:{number}@127.0.0.1:{self.stack.port}"

    async def warm(self) -> None:
        for p in self.personas.values():
            for line in p.lines():
                await self.models.synthesize(line, p.voice)

    async def handle(self, inv: IncomingInvite) -> None:
        number = sm.number_in_uri(inv.req.request_uri)
        person = self.personas.get(number)
        if person is None:
            inv.reject(404, "Not Found")
            return
        behaviour = person.attempts[min(self.calls_to[number], len(person.attempts) - 1)]
        replies = person.later if self.calls_to[number] and person.later else person.replies
        self.calls_to[number] += 1
        if behaviour == "busy":
            inv.reject(486, "Busy Here")
            return
        inv.provisional(180, "Ringing")
        ring = 40.0 if behaviour == "no_answer" else person.ring_s + (3.0 if behaviour == "voicemail" else 0)
        try:
            await asyncio.wait_for(inv.cancelled.wait(), ring)
            return
        except asyncio.TimeoutError:
            pass
        if behaviour == "no_answer":
            inv.reject(480, "Temporarily Unavailable")
            return
        offer = sm.parse_sdp(inv.offer)
        rtp = await RtpSession.open("127.0.0.1", 0, audio.PCMU, offer.dtmf_pt)
        rtp.set_remote(offer.host, offer.port)
        dialog = await inv.answer(sm.build_sdp("127.0.0.1", rtp.local_port, [audio.PCMU], offer.dtmf_pt), local_host="127.0.0.1")
        rtp.start()
        call = PhoneCall(dialog, rtp, audio.PCMU, inv.offer)
        try:
            await asyncio.sleep(0.6)
            if behaviour == "voicemail":
                await self._say(call, person, person.voicemail)
                await call.say_and_wait(tone(1000, 0.5, amp=6000))
                await asyncio.wait_for(dialog.terminated.wait(), 45)
            else:
                await self.converse(call, person, replies)
        except asyncio.TimeoutError:
            pass
        finally:
            if not call.ended:
                await call.hangup()
            else:
                await call.rtp.close()

    async def _say(self, call: PhoneCall, person: Persona, text: str) -> None:
        pcm, _ = await self.models.synthesize(text, person.voice)
        await call.say_and_wait(pcm)

    async def converse(self, call: PhoneCall, person: Persona, replies: dict[str, list[str]]) -> None:
        """Hold up one side of a call that is already open, whoever placed it."""
        if person.greeting:  # someone who was rung speaks first; someone who rang waits for the greeting
            await self._say(call, person, person.greeting)
        used: Counter = Counter()
        last, heard, mark = person.greeting, "", time.monotonic()
        while not call.ended:
            onset = await call.wait_for_speech(1.0, since=mark)
            if onset is None:
                if time.monotonic() - mark > 30:
                    return
                continue
            await call.wait_for_quiet(1.3, 30.0)
            end = time.monotonic()
            pcm = call.heard_pcm(onset - 0.2)
            text = (await self.models.transcribe(audio.resample(pcm, audio.TELEPHONE_RATE, audio.STT_RATE))).text
            mark = end
            heard = f"{heard} {text}".strip()
            cue = cue_in(heard, self.cues)
            log.info("prospect heard a line of %d characters, cue %r", len(text), cue)
            if not cue:
                continue
            heard = ""
            if cue == "bye":
                continue  # the agent hangs up
            if cue == "again":
                reply = last
            else:
                options = replies.get(cue)
                if not options:
                    continue
                reply = options[min(used[cue], len(options) - 1)]
                used[cue] += 1
            if reply == HANG_UP:
                return
            last = reply
            await asyncio.sleep(0.3)
            await self._say(call, person, reply)
            mark = time.monotonic()

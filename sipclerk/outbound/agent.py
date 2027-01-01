"""The voice agent's own line: it answers the carrier's INVITE and runs the call on the same Pipecat pipeline as the inbound intake line, with the
qualification conversation where the intake brain sits:

    RtpInput -> Vad -> Stt -> Qualifier -> Tts -> RtpOutput
"""
from __future__ import annotations

import asyncio
import logging
import time
import wave
from collections.abc import Callable
from pathlib import Path

import numpy as np
from pipecat.frames.frames import (
    CancelFrame,
    EndFrame,
    Frame,
    StartFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from sipclerk import audio
from sipclerk.outbound import conversation as cv
from sipclerk.outbound import intents
from sipclerk.outbound.groq import Groq
from sipclerk.sip import message as sm
from sipclerk.sip.rtp import RtpSession
from sipclerk.sip.stack import IncomingInvite, SipStack
from sipclerk.voice import processors as vp
from sipclerk.voice.models import Models

log = logging.getLogger("sipclerk.outbound.agent")

HELLO_WAIT_S = 2.5  # how long after the pick-up the agent waits for "hello" before it starts
AFTER_SPEECH_S = 2.5  # and after someone stops talking, for the words to come back from the recogniser
SILENCE_S = 9.0
YES_NO_STATES = (cv.OPEN, cv.DECIDER, cv.PROVIDER, cv.WALKTHROUGH)


class CallAudio:
    """What went over the agent's line during a whole run, both directions, on one clock, so it can be laid under a screen recording."""

    def __init__(self) -> None:
        self.frames: list[tuple[float, int, bytes]] = []  # (wall time, 0 the far end and 1 the agent, 8 kHz pcm)

    def tap(self, rtp: RtpSession, also: "CallAudio | None" = None) -> None:
        """Record this leg here, and in `also` too (one call's own recording beside the recording of the whole run)."""
        sinks = [self.frames, *([also.frames] if also else [])]

        def add(side: int, pcm: bytes) -> None:
            for frames in sinks:
                frames.append((time.time(), side, pcm))

        rtp.on_frame = lambda pcm: add(0, pcm)
        rtp.on_tx = lambda payload: add(1, audio.decode(payload, rtp.codec))

    def write(self, path: Path) -> float:
        """A mono WAV. Returns the wall time of its first sample (0.0 when nothing was recorded)."""
        if not self.frames:
            return 0.0
        start = min(t for t, _, _ in self.frames)
        rate = audio.TELEPHONE_RATE
        total = int((max(t for t, _, _ in self.frames) - start + 1.0) * rate)
        mix = np.zeros(total + rate, dtype=np.int32)
        cursor = {0: 0, 1: 0}
        for at, side, pcm in self.frames:
            x = np.frombuffer(pcm, dtype=np.int16)
            pos = int((at - start) * rate)
            if abs(pos - cursor[side]) < rate // 5:  # packets arrive unevenly: keep a stream continuous unless it really paused
                pos = cursor[side]
            if pos + len(x) <= len(mix):
                mix[pos:pos + len(x)] += x
            cursor[side] = pos + len(x)
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(np.clip(mix[:total], -32768, 32767).astype(np.int16).tobytes())
        return start


class _Language:
    language = "en"


class Qualifier(FrameProcessor):
    """Where the conversation meets the pipeline: heard text goes in, the actions that come back are spoken or performed."""

    def __init__(self, call: "AgentCall"):
        super().__init__(name="qualifier")
        self.call = call
        self.ctx = call.ctx
        self.conv = call.conversation
        self._watch: asyncio.Task | None = None
        self._ending: asyncio.Task | None = None
        self._quiet_since: float | None = None
        self._speech_ended = 0.0

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, StartFrame):
            await self.push_frame(frame, direction)
            self._watch = self.create_task(self._silence_watch())
            return
        if isinstance(frame, TranscriptionFrame):
            await self._on_text(frame.text.strip())
            return
        if isinstance(frame, UserStartedSpeakingFrame):
            self._quiet_since = None
            if self.ctx.bot_speaking and self.conv.state not in (cv.HELLO, cv.VOICEMAIL, cv.DONE):
                self.ctx.barge_ins += 1
                self.ctx.outstanding.clear()
                await self.broadcast_interruption()
        elif isinstance(frame, UserStoppedSpeakingFrame):
            self._speech_ended = time.monotonic()
        elif isinstance(frame, (EndFrame, CancelFrame)) and self._watch:
            await self.cancel_task(self._watch)
            self._watch = None
        await self.push_frame(frame, direction)

    async def _on_text(self, text: str) -> None:
        if not text or self.conv.done:
            return
        self.ctx.turn_busy = True
        try:
            self.call.connected()  # words from the far end: someone, or something, picked up
            self.call.heard(text)
            intent = intents.read(text)
            if intent.kind == "unclear" and self.conv.state in YES_NO_STATES and self.call.groq.enabled:
                intent = await self.call.groq.classify(self.conv._question(), text) or intent
            await self.perform(self.conv.on_text(text, intent))
        finally:
            self.ctx.turn_busy = False

    async def perform(self, actions: list) -> None:
        for a in actions:
            if isinstance(a, cv.Say):
                frame = TTSSpeakFrame(text=a.text)
                self.ctx.outstanding.add(frame.id)
                self.call.said(a.text)
                await self.push_frame(frame)
            elif isinstance(a, cv.MarkDoNotCall):
                self.call.do_not_call()
            elif isinstance(a, cv.Hangup):  # detached, so speech from the far end cannot cancel the goodbye half way
                self._ending = asyncio.get_running_loop().create_task(self._hang_up_when_quiet())

    async def _hang_up_when_quiet(self) -> None:
        end = time.monotonic() + 40
        await asyncio.sleep(0.2)
        while self.ctx.bot_speaking and time.monotonic() < end:
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.4)
        await self.call.hang_up()

    async def _silence_watch(self) -> None:
        while True:
            await asyncio.sleep(0.05)
            connected_at = self.call.connected_at
            if connected_at is None or self.conv.done or self.ctx.user_speaking or self.ctx.turn_busy:
                self._quiet_since = None
                continue
            now = time.monotonic()
            if self.conv.state == cv.HELLO:
                if now - max(connected_at, self._speech_ended) >= (AFTER_SPEECH_S if self._speech_ended else HELLO_WAIT_S):
                    await self.perform(self.conv.opening())
            elif self.conv.state == cv.VOICEMAIL:
                if now - self._speech_ended >= AFTER_SPEECH_S + 0.5:  # the greeting and its tone are over
                    await self.perform(self.conv.on_voicemail_greeting_over())
            elif self.ctx.bot_speaking:
                self._quiet_since = None
            elif self._quiet_since is None:
                self._quiet_since = now
            elif now - self._quiet_since >= SILENCE_S:
                self._quiet_since = None
                await self.perform(self.conv.on_silence())


class AgentCall:
    """One call on the agent's line, from the carrier's INVITE to the hang up."""

    def __init__(self, line: "AgentLine", conversation: cv.Conversation, on_line: Callable[[str, str], None],
                 on_do_not_call: Callable[[], None]):
        self.line = line
        self.conversation = conversation
        self.on_line = on_line
        self.on_do_not_call = on_do_not_call
        self.groq = line.groq
        self.answered = asyncio.Event()
        self.ended = asyncio.Event()
        self.connected_at: float | None = None
        self.ctx: vp.CallContext | None = None
        self.dialog = None
        self.transcript: list[dict] = []
        self.started = time.monotonic()
        self._task: asyncio.Task | None = None
        self.task: PipelineTask | None = None
        self.rtp: RtpSession | None = None
        self.recording = CallAudio()  # this call alone

    def connected(self) -> None:
        """The far end picked up (the carrier says so, or words arrived)."""
        if self.connected_at is None:
            self.connected_at = time.monotonic()

    def heard(self, text: str) -> None:
        self._log("PROSPECT", text)

    def said(self, text: str) -> None:
        self._log("AGENT", text)

    def _log(self, speaker: str, text: str) -> None:
        self.transcript.append({"speaker": speaker, "text": text, "t": round(time.monotonic() - self.started, 1)})
        self.on_line(speaker, text)

    def do_not_call(self) -> None:
        self.on_do_not_call()

    async def hang_up(self) -> None:
        if self.dialog is not None and not self.dialog.terminated.is_set():
            await self.dialog.bye()

    async def answer(self, inv: IncomingInvite) -> None:
        offer = sm.parse_sdp(inv.offer)
        pick = sm.negotiate(offer, [audio.PCMU, audio.PCMA])
        if pick is None:
            inv.reject(488, "Not Acceptable Here")
            self.ended.set()
            return
        codec, _ = pick
        rtp = await RtpSession.open("127.0.0.1", 0, codec, offer.dtmf_pt)
        rtp.set_remote(offer.host, offer.port)
        self.rtp = rtp
        self.line.audio.tap(rtp, also=self.recording)
        self.dialog = await inv.answer(sm.build_sdp("127.0.0.1", rtp.local_port, [codec], offer.dtmf_pt), local_host="127.0.0.1")
        if await inv.wait_for_ack() != "acked":
            await rtp.close()
            self.ended.set()
            return
        rtp.start()
        now = self.conversation.now
        self.ctx = vp.CallContext(inv.req.call_id, _Language(), self.conversation, self.line.models, None, rtp, self.line.voice, now.date())
        self.answered.set()
        self._task = asyncio.get_running_loop().create_task(self._run(rtp))

    def make_processor(self) -> "Qualifier":
        """Where this call's words are decided. The appointment setter gives its own."""
        return Qualifier(self)

    async def release(self) -> None:
        """Anything else the call holds (the setter's desk leg), ended before the line's own media."""

    async def _run(self, rtp: RtpSession) -> None:
        qualifier = self.make_processor()
        pipeline = Pipeline([vp.RtpInput(self.ctx), vp.Vad(self.ctx), vp.Stt(self.ctx), qualifier, vp.Tts(self.ctx), vp.RtpOutput(self.ctx)])
        task = PipelineTask(pipeline, params=PipelineParams(audio_in_sample_rate=audio.STT_RATE, audio_out_sample_rate=audio.TELEPHONE_RATE),
                            idle_timeout_secs=None, cancel_on_idle_timeout=False, enable_rtvi=False, check_dangling_tasks=False)
        self.task = task
        runner = PipelineRunner(handle_sigint=False, check_dangling_tasks=False)
        run = asyncio.get_running_loop().create_task(runner.run(task))
        try:
            await self.dialog.terminated.wait()
        finally:
            self.conversation.on_hangup()
            await self.release()
            await task.cancel()
            try:
                await asyncio.wait_for(run, 5)
            except Exception:
                run.cancel()
            await rtp.close()
            self.ended.set()


class AgentLine:
    def __init__(self, stack: SipStack, models: Models, groq: Groq, voice: str):
        self.stack = stack
        self.models = models
        self.groq = groq
        self.voice = voice
        self.audio = CallAudio()
        self._next: AgentCall | None = None
        self.inbound_number = ""  # a call that dials this number is someone calling in
        self.inbound: Callable[[IncomingInvite], AgentCall] | None = None
        self.make_call = AgentCall  # what an outbound call is made of
        stack.on_invite = self._on_invite

    @property
    def uri(self) -> str:
        return f"sip:agent@127.0.0.1:{self.stack.port}"

    def expect(self, conversation: cv.Conversation, on_line, on_do_not_call) -> AgentCall:
        """The dialer places one call at a time, so the next INVITE on this line belongs to the lead being dialled."""
        self._next = self.make_call(self, conversation, on_line, on_do_not_call)
        return self._next

    def forget(self, call: AgentCall) -> None:
        if self._next is call:
            self._next = None

    async def _on_invite(self, inv: IncomingInvite) -> None:
        if self.inbound and sm.number_in_uri(inv.req.request_uri) == self.inbound_number:
            await self.inbound(inv).answer(inv)
            return
        call, self._next = self._next, None
        if call is None:  # nobody is being dialled and nobody dialled the inbound number
            inv.reject(486, "Busy Here")
            return
        await call.answer(inv)

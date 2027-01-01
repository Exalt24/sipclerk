"""The setter's calls on the dialer's voice line: the same SIP, RTP, voice activity, speech to text and speech out, with the setter conversation
deciding and this module doing what it asks: reading the calendar, booking, sending mail and handing the call to a person.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from types import SimpleNamespace

from pipecat.frames.frames import StartFrame
from pipecat.processors.frame_processor import FrameDirection

from sipclerk.call import WarmTransfer
from sipclerk.outbound.agent import AgentCall, AgentLine, Qualifier
from sipclerk.setter import calendars, confirm, intents
from sipclerk.setter import conversation as sc

log = logging.getLogger("sipclerk.setter.agent")


class Tools:
    """What one call may do outside the conversation. `log` is the call's own account of it, for the record and the transcript."""

    def __init__(self, *, calendar, mailer: confirm.Mailer, information: list[str], business: str, booking: dict, call_key: str,
                 conversation: sc.SetterConversation, reader=None, texter: confirm.Texter | None = None):
        self.reader = reader  # the model asked about a sentence the rules cannot read, or None
        self.texter = texter  # confirms a booking by text message too, or None
        self.calendar, self.mailer, self.information = calendar, mailer, information
        self.business, self.booking, self.key = business, booking, call_key
        self.conv = conversation
        self.log: list[str] = []
        self.cancelled: list[str] = []

    async def read(self, asked: sc.ReadReply) -> str | None:
        meanings = {label: intents.MEANINGS[label] for label in asked.labels if label != "unclear"}
        meanings.update({label: f"they are asking: {ask}" for label, ask in asked.asks})
        meanings["unclear"] = intents.MEANINGS["unclear"]  # last, as the way out
        label = await self.reader.classify_reply(asked.question, asked.reply, meanings) if self.reader is not None else None
        self.log.append(f"language model, on a reply the rules could not read: {label or 'no answer'}")
        return label

    async def find(self, preferred: datetime | None, exact: bool) -> list[datetime]:
        now = self.conv.now
        free = await self.calendar.free_slots(now + timedelta(minutes=self.booking["notice_minutes"]),
                                              now + timedelta(days=self.booking["days_ahead"]))
        picked = calendars.pick_slots(free, now, preferred, self.booking["notice_minutes"], exact)
        self.log.append(f"{self.calendar.provider}: {len(free)} free times read, offering {', '.join(s.isoformat() for s in picked) or 'none'}")
        return picked

    async def book(self, start: datetime) -> calendars.Booking:
        c = self.conv
        who = calendars.Attendee(c.name or "Caller", c.phone, c.company, c.email)
        try:
            booking = await self.calendar.book(start, who, self.booking["title"], self.key)
        except calendars.CalendarError as e:
            self.log.append(f"{self.calendar.provider}: booking at {start.isoformat()} failed ({type(e).__name__})")
            raise
        self.log.append(f"{self.calendar.provider}: booked {booking.id} at {booking.start.isoformat()}")
        return booking

    async def confirm(self, booking: calendars.Booking, moved: bool) -> bool:
        c = self.conv
        if self.texter is not None and c.phone:
            body = confirm.text_confirmation(self.business, booking.start.astimezone(c.now.tzinfo), self.booking["minutes"], moved)
            self.log.append(f"confirmation text to {c.phone}: {'sent' if await self.texter.send(c.phone, body) else 'not sent'}")
        if not c.email:
            return False
        sent = await self.mailer.send(confirm.confirmation(
            to=c.email, name=c.name, business=self.business, title=self.booking["title"], start=booking.start.astimezone(c.now.tzinfo),
            minutes=self.booking["minutes"], uid=booking.id, now=c.now, moved=moved))
        self.log.append(f"confirmation email to {c.email}: {'sent' if sent else 'not sent'}")
        return sent

    async def cancel(self, booking_id: str) -> bool:
        try:
            await self.calendar.cancel(booking_id)
        except calendars.CalendarError as e:
            self.log.append(f"{self.calendar.provider}: cancel of {booking_id} failed ({type(e).__name__})")
            return False
        self.cancelled.append(booking_id)
        self.log.append(f"{self.calendar.provider}: cancelled {booking_id}")
        return True

    async def send_info(self, email: str) -> bool:
        sent = await self.mailer.send(confirm.information(to=email, name=self.conv.name, business=self.business, answers=self.information))
        self.log.append(f"information email to {email}: {'sent' if sent else 'not sent'}")
        return sent


class SetterQualifier(Qualifier):
    def __init__(self, call: "SetterCall"):
        super().__init__(call)
        self._handing: asyncio.Task | None = None

    async def process_frame(self, frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, StartFrame) and self.conv.direction == "inbound":  # we were rung: greet at once
            self.call.connected()
            await self.perform(self.conv.opening())

    async def _on_text(self, text: str) -> None:
        if not text or self.conv.done:
            return
        self.ctx.turn_busy = True
        try:
            self.call.connected()
            self.call.heard(text)
            await self.perform(self.conv.on_text(text))
        finally:
            self.ctx.turn_busy = False

    async def perform(self, actions: list) -> None:
        tools = self.call.tools
        for a in actions:
            if isinstance(a, sc.FindSlots):
                try:
                    slots = await tools.find(a.preferred, a.exact)
                except calendars.CalendarError as e:
                    tools.log.append(f"{tools.calendar.provider}: free times not read ({type(e).__name__})")
                    await self.perform(self.conv.on_calendar_error())
                else:
                    await self.perform(self.conv.on_slots(slots, a.preferred))
            elif isinstance(a, sc.BookSlot):
                try:
                    booking = await tools.book(a.start)
                except calendars.SlotTaken:
                    await self.perform(self.conv.on_book_failed(taken=True))
                except calendars.CalendarError:
                    await self.perform(self.conv.on_book_failed(taken=False))
                else:
                    self.call.appointment = booking
                    emailed = await tools.confirm(booking, moved=bool(self.conv.rescheduling))
                    await self.perform(self.conv.on_booked(booking.id, booking.start, emailed))
            elif isinstance(a, sc.ReadReply):
                await self.perform(self.conv.on_reading(await tools.read(a)))
            elif isinstance(a, sc.CancelBooking):
                await self.perform(self.conv.on_cancelled(await tools.cancel(a.booking_id)))
            elif isinstance(a, sc.SendInfo):
                await self.perform(self.conv.on_info_sent(await tools.send_info(a.email)))
            elif isinstance(a, sc.Handoff):  # detached: the transfer stops this pipeline, and must not be stopped with it
                self._handing = asyncio.get_running_loop().create_task(self._hand_over(a.reason))
            else:
                await super().perform([a])

    async def _hand_over(self, reason: str) -> None:
        end = asyncio.get_running_loop().time() + 30
        await asyncio.sleep(0.2)
        while self.ctx.bot_speaking and asyncio.get_running_loop().time() < end:  # "one moment" is heard first
            await asyncio.sleep(0.02)
        try:
            ok = await self.call.hand_over(reason)
        except Exception:
            log.exception("transfer failed")
            ok = False
        await self.perform(self.conv.on_handoff(ok))


class SetterCall(AgentCall, WarmTransfer):
    def __init__(self, line: AgentLine, conversation: sc.SetterConversation, on_line, on_do_not_call, *, tools: Tools, transfer: dict, did: str):
        super().__init__(line, conversation, on_line, on_do_not_call)
        self.begin_transfer_state()
        self.tools = tools
        self.cfg = SimpleNamespace(transfer=SimpleNamespace(**transfer), did=did, tenant_id="setter", voice=line.voice)
        self.stack, self.models = line.stack, line.models
        self.finished = asyncio.Event()
        self.ended_by = ""
        self.appointment: calendars.Booking | None = None

    def make_processor(self) -> SetterQualifier:
        return SetterQualifier(self)

    async def release(self) -> None:
        await self._end_transfer()  # a desk phone still ringing stops ringing

    async def hand_over(self, reason: str) -> bool:
        ok, detail = await self._transfer(reason)
        self.tools.log.append(f"warm transfer ({reason}): {'connected to the desk' if ok else 'failed, ' + detail}")
        return ok

    def _whisper_summary(self, reason: str) -> str:
        c = self.conversation
        who = f"{c.name or 'Name not given'}" + (f" from {c.company}" if c.company else "")
        need = c.fields.get("need")
        return f"{who}." + (f" {intents.need_sentence(need)}" if need and need not in ("none", "unsure") else "") + f" Reason: {reason}."

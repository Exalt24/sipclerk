"""The auto dialer: pick the next lead the rules allow, place the call through the carrier, run the conversation, record what happened, and tell the
sheet and n8n.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections import deque
from datetime import datetime, timedelta, timezone

import httpx

from sipclerk.outbound import conversation as cv
from sipclerk.outbound import leads as leadfile
from sipclerk.outbound.crm import Crm
from sipclerk.outbound.policy import Lead, decide, lead_zones, next_wake, pick_next, started, why_not
from sipclerk.outbound.ringcentral import CarrierError, RingCentral
from sipclerk.outbound.settings import Campaign
from sipclerk.outbound.when import spoken
from sipclerk.voice import elevenlabs

log = logging.getLogger("sipclerk.outbound.dialer")

POLL_S = 1.5  # ring-out status reads are limited to 50 a minute
PAUSE_S = 3.0
RING_LIMIT_S = 30.0
CALL_LIMIT_S = 240.0
CALLEE_FAILED = {"Busy": "busy", "NoAnswer": "no_answer", "Rejected": "no_answer", "GenericError": "failed",
                 "InternationalDisabled": "failed", "Invalid": "failed", "NoSessionFound": "failed"}


class Clock:
    """The campaign's time. A run can be started at a chosen moment (shown on the dashboard), from which it moves at the normal rate."""

    def __init__(self, start: datetime | None = None, monotonic=time.monotonic):
        self.start = start.astimezone(timezone.utc) if start else None
        self.monotonic = monotonic
        self._t0 = monotonic()

    def now(self) -> datetime:
        if self.start is None:
            return datetime.now(timezone.utc)
        return self.start + timedelta(seconds=self.monotonic() - self._t0)


def fallback_note(name: str, disposition: str, fields: dict, when: str) -> str:
    text = f"{name}: {disposition.replace('_', ' ')}."
    if fields.get("people"):
        text += f" {fields['people']} people."
    if when:
        text += f" Time asked for: {when}."
    return text


class Dialer:
    def __init__(self, *, campaign: Campaign, crm: Crm, carrier: RingCentral, agent, clock: Clock, sheet=None, outbox=None, groq=None,
                 poll_s: float = POLL_S, pause_s: float = PAUSE_S, ring_limit_s: float = RING_LIMIT_S, conversation=None, on_lead=None,
                 on_finished=None, fallback=None):
        self.campaign, self.crm, self.carrier, self.agent, self.clock = campaign, crm, carrier, agent, clock
        self.sheet, self.outbox, self.groq = sheet, outbox, groq
        # another campaign type (the appointment setter) supplies its own conversation, and hears about each accepted lead and finished call
        self.conversation, self.on_lead, self.on_finished = conversation, on_lead, on_finished
        self.fallback = fallback or fallback_note
        self.poll_s, self.pause_s, self.ring_limit_s = poll_s, pause_s, ring_limit_s
        self.running = False
        self.state = "idle"  # idle, calling, waiting, finished, paused
        self.wake: datetime | None = None
        self.current: dict | None = None
        self.events: deque[dict] = deque(maxlen=300)
        self.last_upload: dict | None = None
        self.sheet_errors = 0

    @property
    def policy(self):
        return self.campaign.policy

    def event(self, kind: str, text: str) -> None:
        self.events.append({"at": time.time(), "kind": kind, "text": text})
        log.info("event: %s", kind)  # the words carry names and numbers, so they stay in the dashboard and out of the log

    def local(self, at: datetime | None, zone=None) -> str:
        """In words, on the campaign's clock unless `zone` says whose."""
        if at is None:
            return ""
        zone = zone or self.policy.zone
        return spoken(at.astimezone(zone), self.clock.now().astimezone(zone))

    async def sync_sheet(self, lead_id: int) -> None:
        if self.sheet is None:
            return
        lead = self.crm.lead(lead_id)
        try:
            await self.sheet.sync(lead, self.local(lead.next_attempt_at), self.clock.now().astimezone(self.policy.zone).strftime("%Y-%m-%d %H:%M"))
        except Exception as e:  # a sheet that is down never stops a campaign: the CRM table is the record
            self.sheet_errors += 1
            self.event("sheet", f"row for {lead.name} not written ({type(e).__name__})")

    async def upload(self, text: str) -> dict:
        result = leadfile.parse_csv(text, dnc=self.crm.dnc(), known=self.crm.phones())
        ids = self.crm.add_upload(result, self.clock.now())
        if self.on_lead:
            for x in result.accepted:
                self.on_lead(x)
        for phone in result.withdrawn:  # already on the list, so refusing the row alone would leave it to be called
            self.crm.add_dnc(phone, "consent is no in an uploaded list", self.clock.now())
        ids_withdrawn = [x.id for x in self.crm.leads() if x.phone in result.withdrawn]
        suppressed = sum(x.suppressed for x in result.accepted)
        self.last_upload = {"added": len(ids) - suppressed, "suppressed": suppressed, "rejected": result.rejected}
        self.event("upload", f"{len(ids)} leads added, {suppressed} of them on the do-not-call list, {len(result.rejected)} rows refused")
        for lead_id in ids + ids_withdrawn:
            await self.sync_sheet(lead_id)
        return self.last_upload

    def start(self) -> None:
        self.running = True
        self.event("campaign", "started")

    def pause(self) -> None:
        self.running = False
        self.state = "paused"
        self.event("campaign", "paused: the call in progress finishes, no new call is placed")

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            if not self.running:
                await asyncio.sleep(0.2)
                continue
            now = self.clock.now()
            lead = pick_next(self.policy, self.crm.leads(), self.crm.dnc(), now)
            if lead is None:
                self.wake = next_wake(self.policy, self.crm.leads(), self.crm.dnc(), now)
                self.state = "finished" if self.wake is None else "waiting"
                await asyncio.sleep(0.5)
                continue
            try:
                await self.call(lead)
            except Exception:
                log.exception("the call to lead %s failed", lead.id)
                self.current = None
                self.crm.apply(lead.id, decide(self.policy, self.crm.lead(lead.id), "failed", self.clock.now()), "failed", self.clock.now())
            await asyncio.sleep(self.pause_s)

    async def call(self, lead: Lead) -> str:
        now = self.clock.now()
        if reason := why_not(self.policy, lead, self.crm.dnc(), now):
            self.event("guard", f"{lead.name} not dialled: {reason}")
            return reason
        lead = started(lead)
        self.crm.save_started(lead, now)
        self.state = "calling"
        call_id = secrets.token_hex(6)
        self.crm.start_call(call_id, lead, now)
        theirs = now.astimezone(lead_zones(self.policy, lead)[0])  # "at ten" is their ten
        conv = self.conversation(lead, theirs) if self.conversation else cv.Conversation(self.campaign.script, lead.name, lead.company, theirs)
        self.current = {"call_id": call_id, "lead_id": lead.id, "name": lead.name, "company": lead.company, "phone": lead.phone,
                        "attempt": lead.attempts, "stage": "preparing", "transcript": [], "started": time.time(), "ringout": None}
        await self.sync_sheet(lead.id)
        await self._prewarm(conv)

        def on_line(speaker: str, text: str) -> None:
            self.current["transcript"].append({"speaker": speaker, "text": text})

        def on_do_not_call() -> None:  # written the moment it is heard
            self.crm.add_dnc(lead.phone, "asked not to be called", self.clock.now())
            self.event("dnc", f"{lead.phone} added to the do-not-call list")

        handle = self.agent.expect(conv, on_line, on_do_not_call)
        t0 = time.monotonic()
        ringout_id, disposition = "", ""
        if lead.phone in self.crm.dnc():  # the last check before the line rings
            self.agent.forget(handle)
            disposition = "do_not_call"
        else:
            self.event("call", f"calling {lead.name} at {lead.company}, attempt {lead.attempts}")
            try:
                ringout_id, disposition = await self._place(lead, handle)
            except (CarrierError, httpx.HTTPError) as e:
                self.event("carrier", f"the call could not be placed: {e}")
                disposition = "failed"
            finally:
                self.agent.forget(handle)
        if disposition == "connected":
            try:
                await asyncio.wait_for(handle.ended.wait(), CALL_LIMIT_S)
            except asyncio.TimeoutError:
                await handle.hang_up()
                await asyncio.wait_for(handle.ended.wait(), 10)
            disposition = conv.outcome().disposition
        elif handle.dialog is not None:
            await handle.hang_up()
        return await self._finish(call_id, lead, conv, handle, disposition, ringout_id, time.monotonic() - t0)

    async def _prewarm(self, conv: cv.Conversation) -> None:
        """Render this lead's opening lines before the phone rings, so they play without a pause."""
        models = getattr(self.agent, "models", None)
        if models is None:
            return
        texts = conv.prewarm()
        if elevenlabs.is_voice(self.campaign.voice):
            texts = texts[:1]  # billed by the character: only the opening, which an answered call says for certain
        for text in texts:
            await models.synthesize(text, self.campaign.voice)

    async def _place(self, lead: Lead, handle) -> tuple[str, str]:
        """Ring out and follow the carrier's status until the person picks up ("connected") or the attempt fails."""
        status = await self.carrier.ring_out(self.campaign.agent_line, lead.phone, self.campaign.caller_id)
        self.current.update(stage="ringing", ringout=status.id)
        t0 = time.monotonic()
        while True:
            if status.callee == "Success" or handle.connected_at is not None:
                handle.connected()
                self.current["stage"] = "connected"
                return status.id, "connected"
            if status.callee in CALLEE_FAILED or status.call == "CannotReach" or status.caller in CALLEE_FAILED:
                failed = status.callee if status.callee in CALLEE_FAILED else status.caller
                return status.id, CALLEE_FAILED.get(failed, "failed")
            if time.monotonic() - t0 > self.ring_limit_s:
                await self.carrier.cancel(status.id)
                return status.id, "no_answer"
            try:
                await asyncio.wait_for(handle.ended.wait(), self.poll_s)
            except asyncio.TimeoutError:
                status = await self.carrier.status(status.id)
                continue
            status = await self.carrier.status(status.id)  # the leg closed: ask the carrier once why
            if status.callee == "Finished":
                return status.id, "connected"
            return status.id, CALLEE_FAILED.get(status.callee, "failed")

    async def _finish(self, call_id: str, lead: Lead, conv: cv.Conversation, handle, disposition: str, ringout_id: str, seconds: float) -> str:
        now = self.clock.now()
        outcome = conv.outcome()
        asked = outcome.asked_not_to_call or lead.phone in self.crm.dnc()
        if asked:
            disposition = "do_not_call"
        callback_at = outcome.callback_at.astimezone(timezone.utc) if outcome.callback_at else None
        decision = decide(self.policy, lead, disposition, now, asked_not_to_call=asked, callback_at=callback_at)
        theirs = lead_zones(self.policy, lead)[0]
        when = self.local(decision.next_attempt_at if disposition == "callback" else outcome.walkthrough_at, theirs)
        facts = {"name": lead.name, "company": lead.company, "result": disposition, "answers": outcome.fields,
                 "time_asked_for": when, "attempt": lead.attempts}
        note = None
        if self.groq is not None and handle.transcript:
            note = await self.groq.note({**facts, "conversation": [f"{t['speaker']}: {t['text']}" for t in handle.transcript]})
        note = note or self.fallback(lead.name, disposition, outcome.fields, when)
        self.crm.apply(lead.id, decision, disposition, now)
        if asked:
            self.crm.add_dnc(lead.phone, "asked not to be called", now)
        self.crm.finish_call(call_id, now=now, disposition=disposition, summary=note, duration_s=round(seconds, 1), ringout_id=ringout_id,
                             transcript=handle.transcript)
        self.event("outcome", f"{lead.name}: {disposition.replace('_', ' ')} ({decision.why})")
        self.current = None
        await self.sync_sheet(lead.id)
        if self.on_finished:
            await self.on_finished(call_id, lead, conv, handle, disposition, note)
        if self.outbox is not None:
            payload = {"event": "call.finished", "call_id": call_id, "business": self.campaign.business, "lead_id": lead.id,
                       "name": lead.name, "company": lead.company, "phone": lead.phone, "disposition": disposition,
                       "lead_status": decision.status, "attempt": lead.attempts, "fields": outcome.fields, "note": note,
                       "when_spoken": when, "callback_at": decision.next_attempt_at.isoformat() if disposition == "callback" else "",
                       "walkthrough_at": outcome.walkthrough_at.isoformat() if outcome.walkthrough_at else "",
                       "next_attempt": self.local(decision.next_attempt_at),
                       "at": now.astimezone(self.policy.zone).strftime("%Y-%m-%d %H:%M")}  # the campaign's clock, for the rows n8n writes
            self.outbox.enqueue("n8n", f"call-{call_id}", payload, tenant_id=self.campaign.name, call_id=call_id)
            await self.outbox.deliver_due()
        return disposition

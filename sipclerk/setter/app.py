"""One appointment setter running: the voice line that answers the agency's number, the dialer that rings uploaded leads, the calendar, the CRM,
the mail server, and the local stand-ins for whatever is not real on this run.

    python -m sipclerk setter [--calendar standin|highlevel|google|calendly] [--demo] [--clock 2026-12-29T10:00]
    python -m sipclerk setter --carrier twilio|signalwire --public-url https://<tunnel to port 8803>

Keys come from the environment (docs/setter.md); none is ever printed.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import secrets
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

import httpx
import yaml
from aiohttp import web

from sipclerk.delivery import Outbox, Target
from sipclerk.google_token import GoogleToken
from sipclerk.outbound import app as dialer_app
from sipclerk.outbound import settings
from sipclerk.outbound.agent import AgentLine
from sipclerk.outbound.crm import Crm
from sipclerk.outbound.dashboard import Dashboard
from sipclerk.outbound.dialer import Clock, Dialer
from sipclerk.outbound.groq import Groq
from sipclerk.outbound.leads import NewLead, Upload
from sipclerk.outbound.policy import Decision, decide, is_open
from sipclerk.outbound.ringcentral import RingCentral
from sipclerk.outbound.sheets import SHEETS_URL, GoogleSheets, LeadSheet
from sipclerk.outbound.standin.carrier import CarrierStandIn, SipSwitch
from sipclerk.outbound.standin.prospects import ProspectPhones
from sipclerk.outbound.standin.sheets import STANDIN_WORD, SheetsStandIn
from sipclerk.outbound.twilio import API_URL as TWILIO_API_URL
from sipclerk.outbound.twilio import SIGNALWIRE_HEADER, SIGNATURE_HEADER, VOICE_PATH, Recorder, TwilioBridge, TwilioCarrier, signalwire_api
from sipclerk.outbound.when import spoken
from sipclerk.server import master_key_from_env
from sipclerk.setter import calendars, crmlog, intents
from sipclerk.setter.agent import SetterCall, Tools
from sipclerk.setter.confirm import Mailer, Texter
from sipclerk.setter.conversation import SetterConversation
from sipclerk.setter.highlevel import HighLevel, HighLevelError
from sipclerk.setter.memory import Memory
from sipclerk.setter.standin import callers
from sipclerk.setter.standin.mail import MailCatcher
from sipclerk.setter.standin.services import HighLevelStandIn
from sipclerk.sip import message as sm
from sipclerk.sip.phone import StaffEndpoint
from sipclerk.sip.stack import SipStack
from sipclerk.voice import elevenlabs
from sipclerk.voice import models as vm
from sipclerk.voice.llm import Llm

log = logging.getLogger("sipclerk.setter")

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CAMPAIGN = ROOT / "campaigns" / "fernway.yaml"
TWILIO_PORT = 8803  # the only port a tunnel should reach: the webhook and the media socket, never the dashboard
DESK_VOICE = "bf_emma"
DESK_HELLO = "Hi, this is Jess on the desk. I have your details."


def summary_line(name: str, disposition: str, fields: dict, when: str) -> str:
    """The note written without a language model: what happened and what the caller said, nothing else."""
    parts = [f"{name or 'Caller'}: {disposition.replace('_', ' ')}."]
    if fields.get("need") and fields["need"] not in ("none", "unsure"):
        parts.append(intents.need_sentence(fields["need"]))
    if isinstance(fields.get("budget_usd_month"), int):
        parts.append(f"Budget ${fields['budget_usd_month']} a month.")
    if isinstance(fields.get("timeline_months"), int):
        months = fields["timeline_months"]
        parts.append("Wants to start now." if months == 0 else f"Wants to start in {months} month{'s' if months > 1 else ''}.")
    if fields.get("decision_maker"):
        parts.append(f"Decision maker: {fields['decision_maker']}.")
    if fields.get("objections"):
        parts.append("Objections: " + ", ".join(x.replace("_", " ") for x in fields["objections"]) + ".")
    if when:
        parts.append(f"Time: {when}.")
    return " ".join(parts)


class Setter:
    """What the two directions share: how a conversation is built, how a call is made of it, and what is kept afterwards."""

    def __init__(self, *, campaign: settings.Campaign, raw: dict, calendar, crm: Crm, memory: Memory, mailer: Mailer, line: AgentLine,
                 clock: Clock, data_dir: Path, transfer: dict, crm_api: HighLevel | None = None, groq: Groq | None = None, outbox=None,
                 reader: Llm | None = None, texter: Texter | None = None):
        self.reader, self.texter = reader, texter
        self._loading: asyncio.Task | None = None
        self.campaign, self.raw, self.calendar, self.crm, self.memory, self.mailer = campaign, raw, calendar, crm, memory, mailer
        self.line, self.clock, self.data_dir, self.transfer, self.crm_api, self.groq, self.outbox = (
            line, clock, data_dir, transfer, crm_api, groq, outbox)
        self.inbound_number = sm.caller_number(raw["inbound_line"])
        self.records: list[dict] = []
        self.tasks: set[asyncio.Task] = set()
        self.on_event = lambda kind, text: None
        self.on_transcript = lambda speaker, text: None
        line.make_call = self.make_call
        line.inbound_number, line.inbound = self.inbound_number, self.inbound_call

    def desk_open(self) -> bool:
        return is_open(self.campaign.policy, self.clock.now())

    def conversation(self, *, phone: str, direction: str, now_local: datetime, name: str = "", company: str = "") -> SetterConversation:
        known = self.memory.recall(phone)
        return SetterConversation(self.campaign.script, name or known.get("name", ""), company or known.get("company", ""), now_local,
                                  rules=self.raw["qualification"], direction=direction, known=known, lookup=self.memory.lookup,
                                  desk_open=self.desk_open, phone=phone, reader=self.reader is not None, answers=self.memory.answers())

    def for_lead(self, lead, now_local: datetime) -> SetterConversation:
        return self.conversation(phone=lead.phone, direction="outbound", now_local=now_local, name=lead.name, company=lead.company)

    def lead_accepted(self, lead: NewLead) -> None:
        self.memory.remember(lead.phone, name=lead.name, company=lead.company, email=lead.email)

    def make_call(self, line: AgentLine, conversation: SetterConversation, on_line, on_do_not_call) -> SetterCall:
        if self.reader is not None:  # an idle model is dropped from memory: have it back before the first sentence the rules miss
            self._loading = asyncio.get_running_loop().create_task(self.reader.load())
        tools = Tools(calendar=self.calendar, mailer=self.mailer, information=self.raw["information"], business=self.campaign.business,
                      booking=self.raw["booking"], call_key=secrets.token_hex(8), conversation=conversation, reader=self.reader,
                      texter=self.texter)

        def heard_or_said(speaker: str, text: str) -> None:
            on_line(speaker, text)
            self.on_transcript(speaker, text)

        return SetterCall(line, conversation, heard_or_said, on_do_not_call, tools=tools, transfer=self.transfer, did=self.inbound_number)

    # ---- inbound

    def inbound_call(self, invite) -> SetterCall:
        """Someone rang the agency's number. Calls are answered whenever they come; only a person at the desk keeps hours."""
        phone = sm.caller_number(invite.caller)
        if sm.caller_is_withheld(phone):
            phone = ""  # two withheld calls are two callers: nothing is recalled for them or kept under a shared key
        now = self.clock.now()
        conversation = self.conversation(phone=phone, direction="inbound", now_local=now.astimezone(self.campaign.policy.zone))
        call = self.make_call(self.line, conversation, lambda *_: None,
                              lambda: phone and self.crm.add_dnc(phone, "asked not to be called", self.clock.now()))
        self.on_event("call", f"inbound call from {phone or 'a withheld number'}")
        task = asyncio.get_running_loop().create_task(self._after_inbound(call, phone, now))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return call

    def _lead_row(self, phone: str, name: str, company: str, now: datetime):
        row = next((x for x in self.crm.leads() if x.phone == phone), None)
        if row is None:
            self.crm.add_upload(Upload(accepted=[NewLead(name or "Inbound caller", company, phone)]), now)
            row = next(x for x in self.crm.leads() if x.phone == phone)
        return row

    async def _after_inbound(self, call: SetterCall, phone: str, started: datetime) -> None:
        await call.ended.wait()
        conv = call.conversation
        now = self.clock.now()
        outcome = conv.outcome()
        disposition = "do_not_call" if outcome.asked_not_to_call else outcome.disposition
        call_id = secrets.token_hex(6)
        lead = self._lead_row(phone or f"withheld-{call_id}", conv.name, conv.company, now)
        when = spoken(outcome.walkthrough_at, conv.now) if outcome.walkthrough_at else ""
        note = None
        if self.groq is not None and call.transcript:
            note = await self.groq.note({"name": conv.name, "company": conv.company, "result": disposition, "answers": outcome.fields,
                                         "time_asked_for": when,
                                         "conversation": [f"{t['speaker']}: {t['text']}" for t in call.transcript]})
        note = note or summary_line(conv.name, disposition, outcome.fields, when)
        if disposition == "callback" and not phone:
            decision = Decision("exhausted", lead.attempts, None, "number withheld, so nobody can be rung back")
        elif disposition == "callback":  # the dialer rings them at the time they gave
            back = outcome.callback_at.astimezone(started.tzinfo) if outcome.callback_at else None
            decision = decide(self.campaign.policy, lead, disposition, now, callback_at=back)
        else:  # someone who rang us and hung up is not put on the retry list
            decision = Decision(disposition, lead.attempts, None, "inbound call")
        self.crm.start_call(call_id, lead, started)
        self.crm.apply(lead.id, decision, disposition, now)
        self.crm.finish_call(call_id, now=now, disposition=disposition, summary=note, ringout_id="", transcript=call.transcript,
                             duration_s=round((now - started).total_seconds(), 1))
        self.on_event("outcome", f"{conv.name or phone or 'Caller'}: {disposition.replace('_', ' ')}")
        await self.record(call, call_id, "inbound", disposition, note)
        if self.outbox is not None:
            self.outbox.enqueue("n8n", f"call-{call_id}", {
                "event": "call.finished", "call_id": call_id, "business": self.campaign.business, "lead_id": lead.id, "name": conv.name,
                "company": conv.company, "phone": phone, "disposition": disposition, "lead_status": decision.status,
                "fields": outcome.fields, "note": note, "when_spoken": when,
                "next_attempt": spoken(decision.next_attempt_at.astimezone(conv.now.tzinfo), conv.now) if decision.next_attempt_at else "",
                "at": now.astimezone(self.campaign.policy.zone).strftime("%Y-%m-%d %H:%M")}, tenant_id=self.campaign.name, call_id=call_id)
            await self.outbox.deliver_due()

    async def dialled(self, call_id: str, lead, conv, handle, disposition: str, note: str) -> None:
        """The dialer's hook: one of the leads was called."""
        await self.record(handle, call_id, "outbound", disposition, note, phone=lead.phone)

    # ---- what is kept

    async def record(self, call: SetterCall, call_id: str, direction: str, disposition: str, note: str, phone: str = "") -> None:
        conv = call.conversation
        phone = phone or conv.phone
        recording = self.data_dir / "recordings" / f"{call_id}.wav"
        if not call.recording.write(recording):
            recording = None
        appointment = None
        if call.appointment:
            appointment = {"id": call.appointment.id, "start": call.appointment.start.isoformat(), "provider": call.appointment.provider}
            try:
                appointment["read_back"] = await self.calendar.read(call.appointment.id)
            except Exception as e:  # the booking stands; only the reading of it failed
                log.warning("appointment not read back: %s", type(e).__name__)
        booked = {"id": call.appointment.id, "start": call.appointment.start.isoformat()} if call.appointment else None
        kept = {k: v for k, v in conv.fields.items() if k in ("need", "budget_usd_month", "timeline_months", "decision_maker")}
        changes = {"name": conv.name, "company": conv.company, "email": conv.email, "fields": kept}
        if booked or disposition == "cancelled":
            changes["booking"] = booked
        if phone:
            self.memory.remember(phone, **changes)
        record = {"call_id": call_id, "direction": direction, "at": self.clock.now().astimezone(self.campaign.policy.zone).strftime(
            "%Y-%m-%d %H:%M %Z"), "name": conv.name, "company": conv.company, "phone": phone, "email": conv.email, "disposition": disposition,
            "summary": note, "fields": conv.fields, "transcript": call.transcript, "appointment": appointment,
            "recording": str(recording) if recording else "", "actions": call.tools.log}
        self.memory.save_call(call_id, phone, direction, self.clock.now(), record)
        filed = await self.sync_crm()
        self.records.append(record)  # last, so a record in this list has been filed as far as it can be
        for r in self.records:
            if r["call_id"] in filed:
                r["crm"] = filed[r["call_id"]]

    async def sync_crm(self) -> dict[str, dict]:
        """File every call the CRM has not taken yet. One that it refuses stays, and is tried again after the next call."""
        filed: dict[str, dict] = {}
        if self.crm_api is None:
            return filed
        for call_id, record in self.memory.unsynced():
            if not record["phone"] and not record["email"]:
                self.memory.synced(call_id, {"skipped": "no number or email to file it under"})
                continue
            try:
                refs = await crmlog.file_call(self.crm_api, record)
            except (HighLevelError, httpx.HTTPError, OSError) as e:
                log.warning("CRM not updated for a call: %s", type(e).__name__)
                self.on_event("crm", f"a call was not filed in the CRM yet ({type(e).__name__})")
                if isinstance(e, HighLevelError) and 400 <= e.status < 500 and e.status != 429:
                    continue  # this record was refused: the ones behind it still go
                break
            self.memory.synced(call_id, refs)
            filed[call_id] = refs
            self.on_event("crm", f"call filed in the CRM: contact {refs['contact_id']}, note {refs['note_id']}")
        return filed


def _need(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SystemExit(f"set {name} (see docs/setter.md)")
    return value


async def open_calendar(kind: str, raw: dict, campaign: settings.Campaign) -> tuple[object, HighLevel | None, list]:
    """(calendar, CRM API or None, web runners to clean up)."""
    booking, policy = raw["booking"], campaign.policy
    minutes, runners, api = booking["minutes"], [], None
    if os.environ.get("SIPCLERK_GHL_TOKEN") and kind != "standin":
        api = HighLevel(os.environ["SIPCLERK_GHL_TOKEN"], _need("SIPCLERK_GHL_LOCATION"))
    if kind == "standin":
        standin = HighLevelStandIn()
        runner = web.AppRunner(standin.app(), access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        runners.append(runner)
        port = runner.addresses[0][1]
        api = HighLevel(standin.token, standin.location_id, f"http://127.0.0.1:{port}")
    if kind in ("standin", "highlevel"):
        if api is None:
            api = HighLevel(_need("SIPCLERK_GHL_TOKEN"), _need("SIPCLERK_GHL_LOCATION"))
        calendar_id, user = await api.ensure_calendar(booking["title"], minutes, policy.opens.hour, policy.closes.hour)
        calendar = calendars.HighLevelCalendar(api, calendar_id, user, minutes)
        if kind == "standin":
            calendar.provider = "GoHighLevel stand-in"
        return calendar, api, runners
    if kind == "google":
        calendar = calendars.GoogleCalendar.from_token_file(
            _need("SIPCLERK_GOOGLE_TOKEN_FILE"), _need("SIPCLERK_GOOGLE_CALENDAR"), zone=policy.zone, opens=policy.opens,
            closes=policy.closes, days=policy.days, minutes=minutes)
        return calendar, api, runners
    if kind == "calendly":
        calendar = calendars.CalendlyCalendar(_need("SIPCLERK_CALENDLY_TOKEN"), _need("SIPCLERK_CALENDLY_EVENT_TYPE"), zone=policy.zone,
                                              minutes=minutes)
        return calendar, api, runners
    raise SystemExit(f"unknown calendar {kind!r}: standin, highlevel, google or calendly")


@dataclass
class Running:
    setter: Setter
    dialer: Dialer
    agent: AgentLine
    people: ProspectPhones
    stacks: dict
    mail: MailCatcher | None
    models: object
    desk: StaffEndpoint
    inbound_uri: str
    extra: dict = field(default_factory=dict)

    async def ring_in(self, number: str, persona, on_call=None) -> None:
        """A simulated caller rings the agency, and the call is filed before this returns."""
        before = len(self.setter.records)
        await callers.ring_in(self.people, self.stacks["people"], self.inbound_uri, number, persona, on_call=on_call)
        end = asyncio.get_running_loop().time() + 90
        while len(self.setter.records) == before and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.1)


@contextlib.asynccontextmanager
async def running(*, data_dir: Path, calendar: str = "standin", campaign_file: Path = DEFAULT_CAMPAIGN, demo: bool = False,
                  clock: datetime | None = None, n8n_url: str = "", ports: dict | None = None, models=None, dashboard: bool = True,
                  catch_mail: bool = True, people_models=None, voice: str = "", carrier: str = "standin", public_url: str = "", twilio_api: str = "",
                  reader: Llm | None = None):
    ports = {**dialer_app.PORTS, **(ports or {})}
    campaign = settings.load(campaign_file, demo=demo)
    if voice:
        campaign = replace(campaign, voice=voice)
    hosted_voice = elevenlabs.is_voice(campaign.voice)
    if hosted_voice:
        _need("ELEVENLABS_API_KEY")  # said now, not on the first call
    account = None  # a real or stand-in carrier: (id, API token, our number)
    carrier_api, signing_key, signature_header = twilio_api or TWILIO_API_URL, "", SIGNATURE_HEADER
    if carrier == "twilio":
        account = tuple(_need(n) for n in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_NUMBER"))
        signing_key = account[1]
    elif carrier == "signalwire":
        account = tuple(_need(n) for n in ("SIGNALWIRE_PROJECT", "SIGNALWIRE_TOKEN", "SIGNALWIRE_NUMBER"))
        carrier_api = twilio_api or signalwire_api(_need("SIGNALWIRE_SPACE"))
        signing_key, signature_header = _need("SIGNALWIRE_SIGNING_KEY"), SIGNALWIRE_HEADER
    if account and not public_url:
        raise SystemExit(f"--carrier {carrier} needs --public-url, the public address that reaches the carrier port (see docs/setter.md)")
    raw = yaml.safe_load(Path(campaign_file).read_text(encoding="utf-8"))
    if clock is not None and clock.tzinfo is None:
        clock = clock.replace(tzinfo=campaign.policy.zone)

    if models is None:
        vm.quiet_pipecat_logs()
        log.info("loading the speech models on the CPU")
        models = vm.load("cpu")
        await models.transcribe(bytes(32000))
    groq = Groq()
    if reader is not None and not await reader.load():
        log.warning("the language model %s did not load: calls are read by the rules alone until it does", reader.model)
    names = ("agent", "carrier", "people", "desk", "twilio")
    stacks = {n: SipStack("127.0.0.1", 0) for n in names}
    for s in stacks.values():
        await s.start()
    agent = AgentLine(stacks["agent"], models, groq, campaign.voice)
    people = ProspectPhones(stacks["people"], people_models or models, callers.LEADS, cues=callers.CUES)  # tests give the callers their own ears
    desk = StaffEndpoint(stacks["desk"], answer_delay=1.0)
    desk.hello_after_whisper = True  # the scripted caller answers what they hear once the two calls are joined
    desk.hello_pcm, _ = await models.synthesize(DESK_HELLO, DESK_VOICE)
    log.info("rendering the fixed lines")
    await people.warm()
    if not hosted_voice:  # a hosted voice bills every character, so it renders a line when a call first says it
        for line in settings.all_fixed_lines(campaign):
            await models.synthesize(line, campaign.voice)

    mail = None
    mailer = Mailer.from_env()
    if catch_mail and not os.environ.get("SIPCLERK_SMTP_HOST"):
        mail = MailCatcher(data_dir / "mail")
        mailer = Mailer(port=await mail.start(), sender=mailer.sender)

    texter = Texter.from_env(carrier_api, account)
    calendar_api, crm_api, runners = await open_calendar(calendar, raw, campaign)
    client_id, client_secret, jwt = (secrets.token_hex(8) for _ in range(3))  # made up per run, for the stand-in carrier only
    switch = SipSwitch(stacks["carrier"], lines={campaign.agent_line: agent.uri}, gateway=people.uri)
    carrier_standin = CarrierStandIn(client_id=client_id, client_secret=client_secret, jwt=jwt, switch=switch)
    sheets_standin = SheetsStandIn(STANDIN_WORD)
    sheets_standin.tabs = {"Leads": [], "FollowUps": [["Name", "Company", "Kind", "Due", "Detail"]], "DoNotCall": [["Phone", "Name", "Company", "Added"]]}
    servers = [await dialer_app._serve(carrier_standin.app(), ports["carrier"]), await dialer_app._serve(sheets_standin.app(), ports["sheets"])]
    carrier_port, sheets_port = (r.addresses[0][1] for r in servers)  # a port of 0 means any free one
    runners += servers

    crm = Crm(data_dir / "crm.sqlite")
    memory = Memory(crm.db, raw.get("knowledge", []))
    for number in campaign.do_not_call:
        crm.add_dnc(number, "on the campaign's list before this run", Clock(clock).now())
    bridge = recorder = None
    if account:
        account_sid, auth_token, number = account
        if os.environ.get("SIPCLERK_CARRIER_RECORDING", "").lower() == "on":
            recorder = Recorder(account_sid, auth_token, data_dir / "carrier-recordings", base_url=carrier_api)
        bridge = TwilioBridge(stack=stacks["twilio"], agent_port=stacks["agent"].port, auth_token=signing_key, public_url=public_url,
                              inbound_number=sm.caller_number(raw["inbound_line"]), signature_header=signature_header, recorder=recorder)
        server = await dialer_app._serve(bridge.app(), ports.get("twilio", TWILIO_PORT))
        runners.append(server)
        log.info("the voice webhook for the number is %s%s (port %d here)", bridge.public_url, VOICE_PATH, server.addresses[0][1])
        phone_carrier = TwilioCarrier(account_sid, auth_token, number, bridge, base_url=carrier_api)
    else:
        phone_carrier = RingCentral(f"http://127.0.0.1:{carrier_port}", client_id, client_secret, jwt)
    google_auth = None
    if sheet_id := os.environ.get("SIPCLERK_SHEET_ID", "").strip():  # a real spreadsheet (scripts/setter_sheet.py create)
        google_auth = GoogleToken.from_file(_need("SIPCLERK_GOOGLE_TOKEN_FILE"))
        sheets = GoogleSheets(SHEETS_URL, sheet_id, google_auth)
    else:
        sheets = GoogleSheets(f"http://127.0.0.1:{sheets_port}", sheets_standin.id, lambda: STANDIN_WORD)
    outbox = None
    if n8n_url:
        master = master_key_from_env()
        secret = os.environ.get("SIPCLERK_WEBHOOK_SECRET") or secrets.token_hex(16)
        outbox = Outbox(data_dir / "outbox.jsonl", {"n8n": Target("n8n", n8n_url, secret)},
                        keys=lambda name: hashlib.sha256(master + name.encode()).digest())

    run_clock = Clock(clock)
    desk_port = stacks["desk"].port
    transfer = {**raw["transfer"], "destination": f"sip:setter-desk@127.0.0.1:{desk_port}"}  # the stand-in desk phone of this run
    if os.environ.get("SIPCLERK_DESK_URI"):
        transfer["destination"] = os.environ["SIPCLERK_DESK_URI"]
    setter = Setter(campaign=campaign, raw=raw, calendar=calendar_api, crm=crm, memory=memory, mailer=mailer, line=agent, clock=run_clock,
                    data_dir=data_dir, transfer=transfer, crm_api=crm_api, groq=groq, outbox=outbox, reader=reader, texter=texter)
    dialer = Dialer(campaign=campaign, crm=crm, carrier=phone_carrier, agent=agent, clock=run_clock, sheet=LeadSheet(sheets), outbox=outbox,
                    groq=groq, conversation=setter.for_lead, on_lead=setter.lead_accepted, on_finished=setter.dialled, fallback=summary_line)
    setter.on_event = dialer.event

    if dashboard:
        def sip_log() -> list[dict]:
            rows = sorted((at, d, line) for d, line, at in stacks["carrier"].log)[-60:]
            return [{"at": datetime.fromtimestamp(at).strftime("%H:%M:%S"), "direction": d, "line": line} for at, d, line in rows]

        real = {"highlevel": "GoHighLevel (calendar and CRM)", "google": "Google Calendar", "calendly": "Calendly"}.get(calendar)
        board = Dashboard(dialer, simulated=[
            f"The phone carrier: {'SignalWire' if carrier == 'signalwire' else 'Twilio'}, through Media Streams." if account
            else "The phone carrier: a local stand-in for RingCentral's RingOut API.",
            "The people calling and called: a local SIP client with scripted answers and synthetic voices. Every name and number is invented.",
            f"Calendar and CRM: {real}." if real else "Calendar and CRM: a local stand-in for HighLevel.",
            "Mail: kept by a local SMTP catcher, none delivered." if mail else "Mail: the SMTP server named in the environment.",
        ], sheets_tabs=lambda: sheets_standin.tabs, sip_log=sip_log, links={"n8n": n8n_url.rsplit("/webhook", 1)[0]} if n8n_url else {})
        runners.append(await dialer_app._serve(board.app(), ports["dashboard"]))

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    work = [loop.create_task(dialer.run(stop))]
    if outbox:
        work.append(loop.create_task(outbox.run(stop)))
    try:
        yield Running(setter, dialer, agent, people, stacks, mail, models, desk,
                      f"sip:{setter.inbound_number}@127.0.0.1:{stacks['agent'].port}",
                      {"sheets": sheets_standin, "crm": crm, "calendar": calendar_api, "crm_api": crm_api, "twilio": bridge,
                       "recorder": recorder})
    finally:
        stop.set()
        await asyncio.wait(work, timeout=15)
        if setter.tasks:
            await asyncio.wait(setter.tasks, timeout=15)
        for s in stacks.values():
            await s.stop()
        await carrier_standin.close()
        await calendar_api.close()
        if crm_api:
            await crm_api.close()
        for r in runners:
            await r.cleanup()
        if mail:
            await mail.stop()
        if recorder is not None:
            await recorder.close()
        await phone_carrier.close()
        await sheets.close()
        if texter is not None:
            await texter.close()
        if google_auth is not None:
            await google_auth.close()
        await groq.close()
        if reader is not None:
            await reader.close()
        if getattr(models, "eleven", None) is not None:
            await models.eleven.close()
            models.eleven = None
        crm.close()


async def run(*, stop: asyncio.Event, **kw) -> None:
    async with running(**kw) as line:
        port = (kw.get("ports") or {}).get("dashboard", dialer_app.PORTS["dashboard"])
        reader = line.setter.reader
        models = [*(["Groq for the CRM note"] if line.dialer.groq.enabled else []),
                  *([f"{reader.model} for replies the rules cannot read"] if reader else [])]
        print(f"setter ready: calls to {line.inbound_uri} are answered; dashboard on http://127.0.0.1:{port} "
              f"(language model: {', '.join(models) or 'off, rules only'})", flush=True)
        await stop.wait()

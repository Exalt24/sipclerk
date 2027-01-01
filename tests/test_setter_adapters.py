"""The setter's calendars, CRM filing, mail and memory, each against the local stand-in for the service it speaks to."""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
import yaml
from aiohttp.test_utils import TestServer
from fake_models import FakeModels

from sipclerk.outbound import settings
from sipclerk.outbound.crm import Crm
from sipclerk.outbound.dialer import Clock
from sipclerk.setter import app, calendars, confirm, crmlog
from sipclerk.setter.highlevel import HighLevel, HighLevelError
from sipclerk.setter.memory import Memory
from sipclerk.setter.standin.mail import MailCatcher
from sipclerk.setter.standin.services import CalendlyStandIn, GoogleStandIn, HighLevelStandIn

ZONE = ZoneInfo("America/Chicago")
MONDAY = datetime(2027, 1, 4, 10, 0, tzinfo=ZONE)
TUESDAY_10 = MONDAY.replace(day=5)
WHO = calendars.Attendee("Maria Lopez", "+13125550211", "Harbor Dental", "maria@example.com")
RAW = yaml.safe_load((Path(__file__).resolve().parent.parent / "campaigns" / "fernway.yaml").read_text(encoding="utf-8"))


async def serve(app) -> TestServer:
    server = TestServer(app)
    await server.start_server()
    return server


def url(server: TestServer) -> str:
    return str(server.make_url("")).rstrip("/")


async def highlevel():
    standin = HighLevelStandIn()
    server = await serve(standin.app())
    api = HighLevel(standin.token, standin.location_id, url(server))
    calendar_id, user = await api.ensure_calendar("Strategy call", 30)
    return standin, server, api, calendars.HighLevelCalendar(api, calendar_id, user, 30)


async def google(standin: GoogleStandIn):
    server = await serve(standin.app())
    calendar = calendars.GoogleCalendar(
        {"token_uri": url(server) + "/token", "refresh_token": "r", "client_id": "c", "client_secret": "s"}, "team@example.com",
        zone=ZONE, opens=time(9), closes=time(17), days=(0, 1, 2, 3, 4), minutes=30, base_url=url(server))
    return server, calendar


async def calendly():
    standin = CalendlyStandIn()
    server = await serve(standin.app())
    calendar = calendars.CalendlyCalendar(standin.token, "https://api.calendly.com/event_types/abc", zone=ZONE, minutes=30, base_url=url(server))
    return standin, server, calendar


# ---- the three calendars behave the same way


@pytest.mark.parametrize("provider", ["highlevel", "google", "calendly"])
async def test_a_slot_is_read_booked_read_back_gone_and_freed_again_by_cancelling(provider):
    if provider == "highlevel":
        _, server, api, calendar = await highlevel()
    elif provider == "google":
        server, calendar = await google(GoogleStandIn())
        api = None
    else:
        _, server, calendar = await calendly()
        api = None
    try:
        week = (MONDAY, MONDAY + timedelta(days=7))
        free = await calendar.free_slots(*week)
        assert TUESDAY_10 in free and all(9 <= s.astimezone(ZONE).hour < 17 and s.astimezone(ZONE).weekday() < 5 for s in free)
        booking = await calendar.book(TUESDAY_10, WHO, "Strategy call", "call-1")
        read = await calendar.read(booking.id)
        assert datetime.fromisoformat(read["start"].replace("Z", "+00:00")) == TUESDAY_10 and read["status"] in ("confirmed", "active")
        assert TUESDAY_10 not in await calendar.free_slots(*week)
        with pytest.raises(calendars.SlotTaken):
            await calendar.book(TUESDAY_10, calendars.Attendee("Sam", "+13125550212", email="sam@example.com"), "Strategy call", "call-2")
        await calendar.cancel(booking.id)
        assert TUESDAY_10 in await calendar.free_slots(*week)
    finally:
        await calendar.close()
        if api:
            await api.close()
        await server.close()


async def test_a_google_calendar_that_cannot_be_read_is_an_error_and_never_looks_free():
    standin = GoogleStandIn()
    server, calendar = await google(standin)
    try:
        standin.unreadable.add("team@example.com")
        with pytest.raises(calendars.CalendarError, match="notFound"):
            await calendar.free_slots(MONDAY, MONDAY + timedelta(days=1))
    finally:
        await calendar.close()
        await server.close()


async def test_calendly_says_it_cannot_book_without_an_email():
    _, server, calendar = await calendly()
    try:
        with pytest.raises(calendars.CalendarError, match="email"):
            await calendar.book(TUESDAY_10, calendars.Attendee("Sam", "+13125550212"), "x", "k")
    finally:
        await calendar.close()
        await server.close()


# ---- which two times are offered


def free_week() -> list[datetime]:
    return calendars.slots_from_busy(MONDAY, MONDAY + timedelta(days=5), [], zone=ZONE, opens=time(9), closes=time(17),
                                     days=(0, 1, 2, 3, 4), minutes=30)


def test_with_no_wish_a_morning_and_a_later_afternoon_are_offered_past_the_notice_time():
    first, second = calendars.pick_slots(free_week(), MONDAY, notice_minutes=120)
    assert first == MONDAY.replace(hour=12) and second == MONDAY.replace(day=5, hour=14)


def test_a_wished_day_is_offered_near_the_wished_time_and_an_exact_time_alone():
    wish = MONDAY.replace(day=7, hour=15)
    assert calendars.pick_slots(free_week(), MONDAY, wish, exact=True) == [wish]
    near = calendars.pick_slots(free_week(), MONDAY, wish)
    assert len(near) == 2 and all(s.day == 7 for s in near) and wish in near
    saturday = MONDAY.replace(day=9, hour=10)
    assert all(s.day == 8 for s in calendars.pick_slots(free_week(), MONDAY, saturday))


def test_a_full_calendar_offers_nothing():
    assert calendars.pick_slots([], MONDAY) == []


# ---- HighLevel: limits and filing a call


async def test_a_rate_limited_request_is_waited_out_and_the_token_is_not_in_the_log():
    waits, answers = [], [429, 200]

    async def sleep(seconds):
        waits.append(seconds)

    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(answers.pop(0), json={"users": []})), base_url="http://x")
    api = HighLevel("secret-token", "loc", client=client, sleep=sleep)
    assert await api.request("GET", "/users/") == {"users": []}
    assert waits == [10.0] and "secret-token" not in str(list(api.log))
    await api.close()


async def test_requests_are_paced_to_twenty_in_ten_seconds():
    now = [0.0]

    async def sleep(seconds):
        now[0] += seconds

    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})), base_url="http://x")
    api = HighLevel("t", "loc", client=client, sleep=sleep, clock=lambda: now[0])
    for _ in range(21):
        await api.request("GET", "/users/")
    assert now[0] == 10.0
    await api.close()


def record(tmp_path) -> dict:
    wav = tmp_path / "call.wav"
    wav.write_bytes(b"RIFF" + bytes(200))
    return {"call_id": "abc", "direction": "outbound", "at": "2027-01-04 10:00 CST", "name": "Maria Lopez", "company": "Harbor Dental",
            "phone": "+13125550211", "email": "maria@example.com", "disposition": "booked", "summary": "Maria booked a call.",
            "fields": {"need": "more leads and bookings", "qualified": "yes", "qualified_why": "all fit", "objections": ["price"]},
            "transcript": [{"speaker": "AGENT", "text": "Hi Maria."}, {"speaker": "PROSPECT", "text": "How much do you charge?"}],
            "appointment": {"id": "a1", "start": "2027-01-05T10:00:00-06:00", "provider": "GoHighLevel"}, "recording": str(wav)}


async def test_a_call_is_filed_with_recording_note_and_fields_and_read_back(tmp_path):
    standin, server, api, _ = await highlevel()
    try:
        refs = await crmlog.file_call(api, record(tmp_path))
        assert refs["note_read_back"] and refs["fields_read_back"]
        note = standin.notes[refs["note_id"]]["body"]
        for part in ("Outcome: booked", "Summary: Maria booked a call.", refs["recording_url"], "PROSPECT: How much do you charge?",
                     "Objections: price", "Appointment: 2027-01-05"):
            assert part in note
        async with httpx.AsyncClient() as web:
            assert (await web.get(refs["recording_url"])).content == Path(record(tmp_path)["recording"]).read_bytes()
        again = await crmlog.file_call(api, record(tmp_path))
        assert again["contact_id"] == refs["contact_id"] and len(standin.fields) == 3  # the same person, no second set of fields
        moved = {**record(tmp_path), "disposition": "rescheduled", "fields": {}}
        await crmlog.file_call(api, moved)
        held = {standin.fields[f["id"]]["name"]: f["value"] for f in standin.contacts[refs["contact_id"]]["customFields"]}
        assert held["Setter outcome"] == "rescheduled" and held["Setter qualification"] == "yes"  # a call that asks nothing keeps it
    finally:
        await api.close()
        await server.close()


async def test_a_refused_request_raises_with_the_status():
    standin, server, api, _ = await highlevel()
    try:
        standin.refuse.add("/contacts/")
        with pytest.raises(HighLevelError) as error:
            await api.upsert_contact(name="A", phone="+13125550299")
        assert error.value.status == 500
    finally:
        await api.close()
        await server.close()


# ---- mail


async def test_the_confirmation_is_delivered_to_the_catcher_with_a_calendar_file():
    catcher = MailCatcher()
    mailer = confirm.Mailer(port=await catcher.start())
    try:
        message = confirm.confirmation(to="maria@example.com", name="Maria Lopez", business="Fernway Growth", title="Strategy call, 30 min",
                                       start=TUESDAY_10, minutes=30, uid="a1", now=MONDAY)
        assert await mailer.send(message)
        got = catcher.messages[0]
        assert catcher.envelopes[0] == ("setter@fernway.example", ["maria@example.com"])
        assert got["Subject"] == "Confirmed: Strategy call, 30 min, Tuesday, January 5 at 10:00 AM CST"
        invite = next(p for p in got.iter_attachments() if p.get_filename() == "invite.ics").get_content()
        assert "DTSTART:20270105T160000Z" in invite and "SUMMARY:Strategy call\\, 30 min" in invite
    finally:
        await catcher.stop()


async def test_mail_that_cannot_be_sent_is_reported_not_raised():
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    mailer = confirm.Mailer(port=server.sockets[0].getsockname()[1])
    try:
        assert not await mailer.send(confirm.information(to="a@example.com", name="A", business="B", answers=["x"]))
    finally:
        server.close()


# ---- memory


def test_memory_answers_from_the_campaigns_knowledge_and_keeps_what_a_caller_said():
    memory = Memory(sqlite3.connect(":memory:"), RAW["knowledge"])
    assert "dental practices" in memory.lookup("Do you work with dentists?")
    assert "three months" in memory.lookup("Is there a long contract?")
    assert memory.lookup("Do you sponsor football teams?") is None and memory.lookup("Is it you?") is None
    memory.remember("+1312", name="Maria", fields={"need": "ads"}, booking={"id": "a", "start": "2027-01-05T10:00:00-06:00"})
    memory.remember("+1312", name="", fields={"budget_usd_month": 2000})
    known = memory.recall("+1312")
    assert known["name"] == "Maria" and known["fields"] == {"need": "ads", "budget_usd_month": 2000} and known["booking"]["id"] == "a"
    assert memory.remember("+1312", booking=None)["booking"] is None
    memory.save_call("c1", "+1312", "inbound", MONDAY, {"x": 1})
    assert memory.unsynced() == [("c1", {"x": 1})]
    memory.synced("c1", {"note": "n"})
    assert memory.unsynced() == []


# ---- what is kept after a call


def a_setter(tmp_path, crm_api=None) -> app.Setter:
    campaign = settings.load(Path(app.DEFAULT_CAMPAIGN))
    crm = Crm(tmp_path / "crm.sqlite")
    line = SimpleNamespace(stack=None, models=FakeModels(), voice="af_heart", audio=None, groq=None)
    return app.Setter(campaign=campaign, raw=RAW, calendar=None, crm=crm, memory=Memory(crm.db), mailer=None, line=line,
                      clock=Clock(MONDAY), data_dir=tmp_path, transfer=dict(RAW["transfer"]), crm_api=crm_api)


async def ring(setter: app.Setter, caller: str, *heard: str):
    call = setter.inbound_call(SimpleNamespace(caller=caller))
    call.conversation.opening()
    for text in heard:
        call.conversation.on_text(text)
    call.ended.set()
    await asyncio.gather(*setter.tasks)
    return call


async def test_a_caller_is_remembered_by_number_and_two_withheld_callers_are_never_mixed(tmp_path):
    setter = a_setter(tmp_path)
    said = ("I want more leads.", "Devon Reed.", "Reed Roofing.")
    await ring(setter, "<sip:+13125550231@127.0.0.1>", *said)
    assert (await ring(setter, "<sip:+13125550231@127.0.0.1>")).conversation.name == "Devon Reed"
    await ring(setter, "<sip:anonymous@anonymous.invalid>", *said)
    second = await ring(setter, "<sip:anonymous@anonymous.invalid>")
    assert second.conversation.name == "" and second.conversation.phone == ""
    assert len([x for x in setter.crm.leads() if x.phone.startswith("withheld-")]) == 2


async def test_a_record_the_crm_refuses_does_not_hold_back_the_next_one(tmp_path):
    standin, server, api, _ = await highlevel()
    try:
        setter = a_setter(tmp_path, crm_api=api)
        bad = {**record(tmp_path), "call_id": "bad", "phone": "+13125550240"}
        good = {**record(tmp_path), "call_id": "good", "phone": "+13125550241"}
        for r in (bad, good):
            setter.memory.save_call(r["call_id"], r["phone"], "inbound", MONDAY, r)
        real = api.upsert_contact

        async def refuse_the_first(**kw):
            if kw["phone"] == bad["phone"]:
                raise HighLevelError(422, "invalid phone")
            return await real(**kw)

        api.upsert_contact = refuse_the_first
        assert list(await setter.sync_crm()) == ["good"]
        assert [call_id for call_id, _ in setter.memory.unsynced()] == ["bad"]
    finally:
        await api.close()
        await server.close()

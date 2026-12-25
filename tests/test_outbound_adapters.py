"""The carrier and sheet adapters over real HTTP against the stand-ins, and the carrier's two SIP legs on loopback."""
from __future__ import annotations

import asyncio
import json
import sys

import pytest
from aiohttp.test_utils import TestServer

from sipclerk import audio
from sipclerk.outbound import settings
from sipclerk.outbound.ringcentral import CarrierError, RingCentral
from sipclerk.outbound.sheets import GoogleSheets, LeadSheet
from sipclerk.outbound.standin.carrier import CarrierStandIn, RingOut, SipSwitch
from sipclerk.outbound.standin.sheets import STANDIN_WORD, SheetsStandIn
from sipclerk.sip.phone import StaffEndpoint, goertzel_power, tone
from sipclerk.sip.rtp import wait_for
from sipclerk.sip.stack import SipStack


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.waits: list[float] = []

    def __call__(self):
        return self.t

    async def sleep(self, seconds: float):
        self.waits.append(round(seconds))
        self.t += seconds


class Switch:
    def __init__(self):
        self.calls: list[RingOut] = []

    async def run(self, ro: RingOut):
        self.calls.append(ro)


async def carrier(clock=None, **kw):
    clock = clock or Clock()
    standin = CarrierStandIn(client_id="id", client_secret="secret", jwt="jwt", switch=Switch(), clock=clock, **kw)
    server = TestServer(standin.app(), host="127.0.0.1")
    await server.start_server()
    rc = RingCentral(str(server.make_url("")), "id", "secret", "jwt", clock=clock, sleep=clock.sleep)
    return standin, server, rc, clock


async def close(server, rc):
    await rc.close()
    await server.close()


async def test_a_ring_out_names_both_numbers_and_reuses_one_token():
    standin, server, rc, _ = await carrier()
    status = await rc.ring_out("+13125550101", "+13125550111", "+13125550100")
    await asyncio.sleep(0.05)
    assert status.callee == "InProgress" and (await rc.status(status.id)).id == status.id
    ro = standin.switch.calls[0]
    assert (ro.from_number, ro.to_number, ro.caller_id) == ("+13125550101", "+13125550111", "+13125550100")
    assert len(standin.tokens) == 1
    assert await rc.cancel(status.id) is True and standin.calls[status.id].cancel.is_set()
    assert [x["path"] for x in rc.log][0] == "/restapi/oauth/token" and "secret" not in str(list(rc.log))
    await close(server, rc)


async def test_an_expired_token_is_replaced_once():
    standin, server, rc, _ = await carrier()
    await rc.ring_out("+13125550101", "+13125550111")
    standin.tokens = {k: 0 for k in standin.tokens}
    await rc.ring_out("+13125550101", "+13125550112")
    assert len(standin.tokens) == 2
    await close(server, rc)


async def test_after_a_429_nothing_is_sent_until_retry_after_has_passed():
    standin, server, rc, clock = await carrier()
    for i in range(11):  # ten ring-outs a minute are allowed
        await rc.ring_out("+13125550101", f"+131255501{20 + i}")
    assert clock.waits == [60], "one wait of the Retry-After, and no request during the penalty"
    assert [x["status"] for x in rc.log].count(429) == 1
    await close(server, rc)


@pytest.mark.parametrize(("source", "target", "code"), [("+13125550101", "3125550111", "TEL-109"), ("", "+13125550111", "TEL-108"),
                                                        ("+13125550111", "+13125550111", "RNG-104")])
async def test_the_carrier_errors_carry_their_codes(source, target, code):
    _, server, rc, _ = await carrier()
    with pytest.raises(CarrierError) as e:
        await rc.ring_out(source, target)
    assert e.value.code == code
    await close(server, rc)


async def test_a_wrong_secret_is_refused():
    clock = Clock()
    _, server, rc, _ = await carrier(clock)
    bad = RingCentral(str(server.make_url("")), "id", "wrong", "jwt", clock=clock, sleep=clock.sleep)
    with pytest.raises(CarrierError) as e:
        await bad.ring_out("+13125550101", "+13125550111")
    assert e.value.status == 401
    await bad.close()
    await close(server, rc)


async def sheet():
    standin = SheetsStandIn("tok")
    server = TestServer(standin.app(), host="127.0.0.1")
    await server.start_server()
    return standin, server, GoogleSheets(str(server.make_url("")), standin.id, lambda: "tok")


async def test_a_lead_gets_one_row_that_later_changes_rewrite():
    standin, server, sheets = await sheet()

    class L:
        def __init__(self, i, status, name):
            self.id, self.status, self.name, self.company, self.phone = i, status, name, "Co", f"+1312555011{i}"
            self.attempts, self.last_outcome, self.note = 0, "", ""

    book = LeadSheet(sheets)
    await book.sync(L(1, "new", "=HYPERLINK(\"x\")"), "", "t")
    await book.sync(L(2, "new", "B"), "", "t")
    await book.sync(L(1, "interested", "=HYPERLINK(\"x\")"), "", "t")
    rows = standin.tabs["Leads"]
    assert [r[0] for r in rows] == ["Name", "=HYPERLINK(\"x\")", "B"] and rows[1][3] == "interested" and rows[2][3] == "new"
    assert [x["method"] for x in sheets.log] == ["GET", "PUT", "POST", "GET", "POST", "GET", "PUT"]  # a read before every write; header once
    await sheets.close()
    await server.close()


async def test_a_sorted_sheet_keeps_each_leads_update_on_its_own_row():
    standin, server, sheets = await sheet()

    class L:
        def __init__(self, i, status, name, phone):
            self.id, self.status, self.name, self.company, self.phone = i, status, name, "Co", phone
            self.attempts, self.last_outcome, self.note = 0, "", ""

    book = LeadSheet(sheets)
    await book.sync(L(1, "new", "Maria", "+13125550111"), "", "t")
    await book.sync(L(2, "new", "Devon", "+13125550112"), "", "t")
    rows = standin.tabs["Leads"]
    rows[1:] = sorted(rows[1:])  # someone sorts by name: Devon now sits where Maria was
    await book.sync(L(1, "interested", "Maria", "+13125550111"), "", "t")
    assert [(r[0], r[2], r[3]) for r in standin.tabs["Leads"][1:]] == [("Devon", "+13125550112", "new"),
                                                                      ("Maria", "+13125550111", "interested")]
    await sheets.close()
    await server.close()


async def test_values_are_written_raw_so_a_name_is_never_a_formula():
    asked: list = []
    standin = SheetsStandIn("tok")
    app = standin.app()

    async def note(request, handler):
        asked.append(request.query.get("valueInputOption"))
        return await handler(request)

    from aiohttp import web

    app.middlewares.append(web.middleware(note))
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    sheets = GoogleSheets(str(server.make_url("")), standin.id, lambda: "tok")
    assert await sheets.append("Leads", [["=1+1"]]) == "Leads!A1:A1"
    await sheets.update("Leads!A1:A1", [["=2+2"]])
    assert asked == ["RAW", "RAW"]
    await sheets.close()
    await server.close()


def test_the_workflow_file_holds_no_header_values_and_its_credential_is_the_one_made_for_the_stand_in():
    sys.path.insert(0, str(settings.ROOT / "scripts"))
    import n8n_local

    text = (settings.ROOT / "n8n" / "call_outcomes.json").read_text(encoding="utf-8")
    nodes = json.loads(text)["nodes"]
    sheet = [n for n in nodes if ":8802/" in str(n["parameters"].get("url", ""))]
    assert len(sheet) == 2 and "Bearer" not in text
    assert {n["credentials"]["httpHeaderAuth"]["id"] for n in sheet} == {n8n_local.credential()[0]["id"]}
    assert n8n_local.credential()[0]["data"]["value"] == f"Bearer {STANDIN_WORD}"
    assert json.loads(text)["id"] == n8n_local.WORKFLOW_ID


class Lines:
    """An agent line and a person, both as plain softphones, behind the stand-in's SIP switch."""

    async def __aenter__(self):
        self.stacks = [SipStack("127.0.0.1", 0) for _ in range(3)]
        for s in self.stacks:
            await s.start()
        self.agent = StaffEndpoint(self.stacks[0])
        self.person = StaffEndpoint(self.stacks[2])
        self.switch = SipSwitch(self.stacks[1], lines={"+13125550101": f"sip:agent@127.0.0.1:{self.stacks[0].port}"},
                                gateway=lambda n: f"sip:{n}@127.0.0.1:{self.stacks[2].port}", ring_timeout_s=1.0)
        return self

    async def __aexit__(self, *exc):
        for call in self.agent.calls + self.person.calls:
            await call.rtp.close()
        for s in self.stacks:
            await s.stop()

    def ringout(self) -> RingOut:
        return RingOut("r1", "+13125550101", "+13125550111", "+13125550100")


async def test_the_two_legs_are_real_calls_with_audio_bridged_both_ways():
    async with Lines() as lab:
        ro = lab.ringout()
        run = asyncio.create_task(lab.switch.run(ro))
        assert await wait_for(lambda: ro.callee == "Success" and lab.agent.calls and lab.person.calls, 8)
        agent, person = lab.agent.calls[0], lab.person.calls[0]
        await asyncio.sleep(0.3)
        agent.say(tone(1000, 0.8, amp=6000))
        person.say(tone(700, 0.8, amp=6000))
        await asyncio.sleep(1.3)
        assert goertzel_power(person.heard_pcm(), 1000) > 20 * goertzel_power(person.heard_pcm(), 2500)
        assert goertzel_power(agent.heard_pcm(), 700) > 20 * goertzel_power(agent.heard_pcm(), 2500)
        await person.hangup()
        await asyncio.wait_for(run, 5)
        assert ro.callee == "Finished" and agent.ended


@pytest.mark.parametrize(("mode", "status"), [("busy", "Busy"), ("no_answer", "NoAnswer")])
async def test_a_busy_or_unanswered_person_is_reported_and_the_agent_leg_is_closed(mode, status):
    async with Lines() as lab:
        lab.person.mode = mode
        ro = lab.ringout()
        await asyncio.wait_for(lab.switch.run(ro), 8)
        assert (ro.callee, ro.call) == (status, "CannotReach")
        assert await wait_for(lambda: lab.agent.calls[0].ended, 2)


async def test_cancel_stops_the_phone_ringing():
    async with Lines() as lab:
        lab.person.mode = "no_answer"
        lab.switch.ring_timeout_s = 20
        ro = lab.ringout()
        run = asyncio.create_task(lab.switch.run(ro))
        assert await wait_for(lambda: bool(lab.person.invites), 5)
        ro.cancel.set()
        await asyncio.wait_for(run, 8)
        assert ro.callee == "Rejected"
        assert await wait_for(lambda: lab.person.invites[0].cancelled.is_set(), 3)


async def test_the_stand_in_carrier_calls_nothing_but_this_machine():
    async with Lines() as lab:
        lab.switch.lines = {"+13125550101": "sip:agent@203.0.113.9:5060"}
        ro = lab.ringout()
        await lab.switch.run(ro)
        assert ro.call == "CannotReach" and lab.stacks[1].stats["responses"] == 0 and not lab.stacks[1].log

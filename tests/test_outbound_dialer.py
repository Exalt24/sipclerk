"""The dialer engine with a scripted carrier and a scripted line: what is recorded, what is dialled next and what n8n is sent.

The conversation, the rules and the CRM are the real ones; only the phone and the pipeline are replaced.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import pytest
from aiohttp.test_utils import TestClient, TestServer

from sipclerk.delivery import Outbox, Target
from sipclerk.outbound import settings
from sipclerk.outbound.crm import Crm
from sipclerk.outbound.dashboard import Dashboard
from sipclerk.outbound.dialer import Clock, Dialer
from sipclerk.outbound.policy import RETRY_DISPOSITIONS, Policy
from sipclerk.outbound.ringcentral import RingOutStatus

UTC = timezone.utc
TUESDAY_10 = datetime(2026, 12, 29, 16, 0, tzinfo=UTC)
CSV = "name,company,phone\nMaria Lopez,Harbor Dental,3125550111\nDevon Price,Price Accounting,3125550112\n"


class Carrier:
    """Answers the calls, or reports them busy, per number."""

    def __init__(self, results: dict[str, str]):
        self.results = results
        self.dialled: list[str] = []
        self.log: list = []

    async def ring_out(self, from_number, to_number, caller_id=None):
        self.dialled.append(to_number)
        return RingOutStatus(to_number, "InProgress", "InProgress", "InProgress")

    async def status(self, ringout_id):
        result = self.results.get(ringout_id, "Success")
        return RingOutStatus(ringout_id, "Success" if result == "Success" else "CannotReach", "Success", result)

    async def cancel(self, ringout_id):
        return True


class Handle:
    def __init__(self, conversation, on_line, on_dnc, words: list[str], line: "Line"):
        self.conversation, self.on_line, self.on_dnc, self.words, self.line = conversation, on_line, on_dnc, words, line
        self.ended = asyncio.Event()
        self.connected_at = None
        self.dialog = None
        self.transcript: list[dict] = []

    def connected(self):
        self.connected_at = 1.0
        for text in self.words:
            self.transcript.append({"speaker": "PROSPECT", "text": text})
            for action in self.conversation.on_text(text):
                if type(action).__name__ == "MarkDoNotCall":
                    self.on_dnc()
                    self.line.on_suppressed()
        self.conversation.on_hangup()
        self.ended.set()

    async def hang_up(self):
        self.ended.set()


class Line:
    def __init__(self, words: dict[str, list[str]]):
        self.words = words
        self.models = None
        self.on_suppressed = lambda: None

    def expect(self, conversation, on_line, on_dnc):
        return Handle(conversation, on_line, on_dnc, self.words.get(conversation.values["name"], []), self)

    def forget(self, handle):
        pass


def make(tmp_path, *, results=None, words=None, sent=None, demo=False):
    async def sender(url, body, headers):
        sent.append((url, headers, json.loads(body)))
        return 200, "ok"

    campaign = settings.load(demo=demo)
    outbox = None
    if sent is not None:
        outbox = Outbox(tmp_path / "outbox.jsonl", {"n8n": Target("n8n", "http://127.0.0.1:9/hook", "s")}, sender=sender, keys=lambda _: b"k" * 32)
    carrier = Carrier(results or {})
    dialer = Dialer(campaign=campaign, crm=Crm(tmp_path / "crm.sqlite"), carrier=carrier, agent=Line(words or {}), clock=Clock(TUESDAY_10),
                    outbox=outbox, poll_s=0.01, pause_s=0)
    return dialer, carrier


async def run_all(dialer, *, seconds: float = 2.0):
    stop = asyncio.Event()
    dialer.start()
    task = asyncio.create_task(dialer.run(stop))
    end = asyncio.get_running_loop().time() + seconds
    while asyncio.get_running_loop().time() < end and dialer.state not in ("finished", "waiting"):
        await asyncio.sleep(0.02)
    stop.set()
    await asyncio.wait_for(task, 5)


YES = ["Hello?", "Sure.", "Yes.", "Yes.", "Twelve.", "Yes.", "Thursday at ten."]


async def test_outcomes_reach_the_crm_and_n8n(tmp_path):
    sent: list = []
    dialer, carrier = make(tmp_path, words={"Maria Lopez": YES}, results={"+13125550112": "Busy"}, sent=sent)
    await dialer.upload(CSV)
    await run_all(dialer)
    assert carrier.dialled == ["+13125550111", "+13125550112"]
    assert [(x.name, x.status, x.attempts) for x in dialer.crm.leads()] == [("Maria Lopez", "interested", 1), ("Devon Price", "retry", 1)]
    assert [(p["name"], p["disposition"], p["lead_status"]) for _, _, p in sent] == [("Maria Lopez", "interested", "interested"),
                                                                                    ("Devon Price", "busy", "retry")]
    assert sent[0][2]["when_spoken"] == "Thursday at 10 AM" and "x-signature" in sent[0][1]
    assert dialer.state == "waiting"


async def test_a_number_suppressed_during_a_call_stays_suppressed_and_is_not_redialled(tmp_path):
    dialer, carrier = make(tmp_path, words={"Maria Lopez": ["Hello?", "Take me off your list."]})
    await dialer.upload(CSV.split("\n", 2)[0] + "\n" + CSV.split("\n")[1] + "\n")
    seen: list[set] = []
    dialer.agent.on_suppressed = lambda: seen.append(dialer.crm.dnc())  # read while the call is still up
    await run_all(dialer)
    assert seen == [{"+13125550111"}], "the number is on the list the moment it is heard, not after the call"
    assert dialer.crm.lead(1).status == "do_not_call" and carrier.dialled == ["+13125550111"]
    assert dialer.state == "finished"


async def test_a_number_added_to_the_list_just_before_the_ring_is_not_rung(tmp_path):
    dialer, carrier = make(tmp_path, words={"Maria Lopez": YES})
    await dialer.upload(CSV)
    lead = dialer.crm.lead(1)

    async def suppress_while_preparing(conv):
        dialer.crm.add_dnc(lead.phone, "asked by mail", TUESDAY_10)

    dialer._prewarm = suppress_while_preparing
    assert await dialer.call(lead) == "do_not_call"
    assert carrier.dialled == [] and dialer.crm.lead(1).status == "do_not_call"


async def test_a_lead_the_rules_refuse_is_not_dialled_even_when_asked_for_directly(tmp_path):
    dialer, carrier = make(tmp_path)
    await dialer.upload(CSV)
    dialer.crm.add_dnc("+13125550111", "asked", TUESDAY_10)
    stale = dialer.crm.lead(1)
    assert "do-not-call" in await dialer.call(stale)
    assert carrier.dialled == []


async def test_a_busy_line_is_retried_until_the_attempts_run_out(tmp_path):
    dialer, carrier = make(tmp_path, results={"+13125550111": "Busy"})
    object.__setattr__(dialer.campaign, "policy", Policy(retry_s=tuple((d, 0) for d in RETRY_DISPOSITIONS)))
    await dialer.upload("name,company,phone\nMaria Lopez,Harbor Dental,3125550111\n")
    await run_all(dialer)
    assert carrier.dialled == ["+13125550111"] * 3
    assert (dialer.crm.lead(1).status, dialer.crm.lead(1).attempts) == ("exhausted", 3)


async def test_a_callback_time_is_the_leads_own_clock(tmp_path):
    sent: list = []
    dialer, _ = make(tmp_path, words={"Maria Lopez": ["Hello?", "Can you call me back tomorrow at 10?"]}, sent=sent)
    await dialer.upload("name,company,phone\nMaria Lopez,Harbor Dental,2125550111\n")  # New York, an hour ahead of the campaign
    await run_all(dialer)
    assert dialer.crm.lead(1).next_attempt_at == datetime(2026, 12, 30, 15, 0, tzinfo=UTC)
    assert sent[0][2]["when_spoken"] == "tomorrow at 10 AM"


async def test_a_later_list_that_says_no_consent_stops_a_lead_already_on_it(tmp_path):
    dialer, carrier = make(tmp_path)
    await dialer.upload(CSV)
    result = await dialer.upload("name,company,phone,consent\nMaria Lopez,Harbor Dental,3125550111,no\n")
    assert result["rejected"][0]["reason"] == "consent is no"
    await run_all(dialer)
    assert carrier.dialled == ["+13125550112"] and dialer.crm.lead(1).status == "do_not_call"


async def test_a_paused_campaign_places_no_call(tmp_path):
    dialer, carrier = make(tmp_path)
    await dialer.upload(CSV)
    stop = asyncio.Event()
    task = asyncio.create_task(dialer.run(stop))
    await asyncio.sleep(0.3)
    stop.set()
    await task
    assert carrier.dialled == []


async def test_the_follow_up_endpoint_files_one_task_per_call_and_refuses_other_sites(tmp_path):
    dialer, _ = make(tmp_path)
    await dialer.upload(CSV)
    async with TestClient(TestServer(Dashboard(dialer, simulated=[]).app(), host="127.0.0.1")) as client:
        body = {"lead_id": 1, "call_id": "abc", "kind": "send_quote", "detail": "x"}
        first = await (await client.post("/api/followups", json=body)).json()
        second = await (await client.post("/api/followups", json=body)).json()
        assert (first["created"], second["created"]) == (True, False)
        assert (await client.post("/api/followups", json={**body, "lead_id": 99})).status == 400
        assert (await client.post("/api/followups", data="x", headers={"content-type": "text/plain"})).status == 415
        foreign = await client.post("/api/start", headers={"origin": "http://evil.example"})
        assert foreign.status == 403 and not dialer.running
        rebound = await client.post("/api/start", headers={"host": "evil.example"})
        assert rebound.status == 403 and not dialer.running
        state = await (await client.get("/api/state")).json()
        assert len(state["followups"]) == 1 and len(state["leads"]) == 2
        assert (await client.post("/api/upload", data="nonsense")).status == 400

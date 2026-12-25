"""Wires one local run together: the dialer and its dashboard, the voice agent's SIP line, and the three stand-ins (carrier, people, sheet).

    python -m sipclerk dialer [--demo] [--clock 2026-12-29T10:00]

Speech to text and text to speech run on the CPU. n8n is a separate process (`scripts/n8n_local.py`).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import secrets
from datetime import datetime
from pathlib import Path

from aiohttp import web

from sipclerk.delivery import Outbox, Target
from sipclerk.outbound import settings
from sipclerk.outbound.agent import AgentLine
from sipclerk.outbound.crm import Crm
from sipclerk.outbound.dashboard import Dashboard
from sipclerk.outbound.dialer import Clock, Dialer
from sipclerk.outbound.groq import Groq
from sipclerk.outbound.ringcentral import RingCentral
from sipclerk.outbound.sheets import GoogleSheets, LeadSheet
from sipclerk.outbound.standin.carrier import CarrierStandIn, SipSwitch
from sipclerk.outbound.standin.prospects import ProspectPhones
from sipclerk.outbound.standin.sheets import STANDIN_WORD, SheetsStandIn
from sipclerk.server import master_key_from_env
from sipclerk.sip.stack import SipStack
from sipclerk.voice import models as vm

log = logging.getLogger("sipclerk.outbound.app")

PORTS = {"dashboard": 8800, "carrier": 8801, "sheets": 8802}
N8N_WEBHOOK = "http://127.0.0.1:5678/webhook/call-outcome"
SIMULATED = [
    "The phone carrier: a local stand-in for RingCentral's RingOut API, written from its documentation.",
    "The people called: a local SIP client with scripted answers and synthetic voices. Every name and number (555-01xx) is invented.",
    "The Google Sheet: a local stand-in with the Sheets API shapes.",
    "Real here: the SIP and RTP calls (on this machine only), speech to text and text to speech on the CPU, the dialer rules and n8n.",
]


async def _serve(app: web.Application, port: int) -> web.AppRunner:
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    return runner


async def run(*, demo: bool = False, clock: datetime | None = None, data_dir: Path, campaign_file: Path = settings.DEFAULT_CAMPAIGN,
              n8n_url: str = N8N_WEBHOOK, ports: dict | None = None, stop: asyncio.Event | None = None, audio_out: Path | None = None) -> None:
    ports = {**PORTS, **(ports or {})}
    campaign = settings.load(campaign_file, demo=demo)
    if clock is not None and clock.tzinfo is None:
        clock = clock.replace(tzinfo=campaign.policy.zone)
    stop = stop or asyncio.Event()

    vm.quiet_pipecat_logs()
    log.info("loading the speech models on the CPU")
    models = vm.load("cpu")
    await models.transcribe(bytes(32000))
    groq = Groq()

    stacks = [SipStack("127.0.0.1", 0) for _ in range(3)]
    for s in stacks:
        await s.start()
    agent_stack, carrier_stack, people_stack = stacks
    agent = AgentLine(agent_stack, models, groq, campaign.voice)
    people = ProspectPhones(people_stack, models)
    log.info("rendering the fixed lines")
    await people.warm()
    for line in settings.all_fixed_lines(campaign):
        await models.synthesize(line, campaign.voice)

    client_id, client_secret, jwt = (secrets.token_hex(8) for _ in range(3))  # made up per run, for the stand-in only
    switch = SipSwitch(carrier_stack, lines={campaign.agent_line: agent.uri}, gateway=people.uri)
    carrier = CarrierStandIn(client_id=client_id, client_secret=client_secret, jwt=jwt, switch=switch)
    sheets_standin = SheetsStandIn(STANDIN_WORD)
    sheets_standin.tabs = {"Leads": [], "FollowUps": [["Name", "Company", "Kind", "Due", "Detail"]], "DoNotCall": [["Phone", "Name", "Company", "Added"]]}
    runners = [await _serve(carrier.app(), ports["carrier"]), await _serve(sheets_standin.app(), ports["sheets"])]

    crm = Crm(data_dir / "crm.sqlite")
    started_at = Clock(clock).now()
    for number in campaign.do_not_call:
        crm.add_dnc(number, "on the campaign's list before this run", started_at)
    ringcentral = RingCentral(f"http://127.0.0.1:{ports['carrier']}", client_id, client_secret, jwt)
    sheets = GoogleSheets(f"http://127.0.0.1:{ports['sheets']}", sheets_standin.id, lambda: STANDIN_WORD)
    master = master_key_from_env()
    webhook_secret = os.environ.get("SIPCLERK_WEBHOOK_SECRET") or secrets.token_hex(16)
    outbox = Outbox(data_dir / "outbox.jsonl", {"n8n": Target("n8n", n8n_url, webhook_secret)},
                    keys=lambda name: hashlib.sha256(master + name.encode()).digest())
    dialer = Dialer(campaign=campaign, crm=crm, carrier=ringcentral, agent=agent, clock=Clock(clock), sheet=LeadSheet(sheets, crm),
                    outbox=outbox, groq=groq)

    def sip_log() -> list[dict]:
        rows = sorted((at, direction, line) for direction, line, at in carrier_stack.log)[-60:]
        return [{"at": datetime.fromtimestamp(at).strftime("%H:%M:%S"), "direction": d, "line": line} for at, d, line in rows]

    board = Dashboard(dialer, simulated=SIMULATED, sheets_tabs=lambda: sheets_standin.tabs, sip_log=sip_log,
                      links={"n8n": n8n_url.rsplit("/webhook", 1)[0]})
    runners.append(await _serve(board.app(), ports["dashboard"]))
    loop = asyncio.get_running_loop()
    work = [loop.create_task(dialer.run(stop)), loop.create_task(outbox.run(stop))]
    print(f"dashboard ready on http://127.0.0.1:{ports['dashboard']} (language model: {'Groq' if groq.enabled else 'off, rules only'})",
          flush=True)
    try:
        await stop.wait()
    finally:
        stop.set()
        await asyncio.wait(work, timeout=15)
        for s in stacks:
            await s.stop()
        await carrier.close()
        for r in runners:
            await r.cleanup()
        await ringcentral.close()
        await sheets.close()
        await groq.close()
        crm.close()
        if audio_out:
            start = agent.audio.write(audio_out)
            audio_out.with_suffix(".start").write_text(str(start), encoding="utf-8")
            print(f"call audio written to {audio_out}", flush=True)

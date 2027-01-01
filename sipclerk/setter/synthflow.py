"""The setter's backend behind a Synthflow agent: Synthflow does the talking, this keeps the logic and the records.

Written from docs.synthflow.ai and tested against stand-ins; no call has gone through a Synthflow account.

- Two custom actions, `availability` and `book`, run during the call against the same calendars as the setter's own calls. Synthflow does not
  sign custom actions, so each one carries a token set in the action's headers.
- The post-call webhook is signed (HMAC-SHA256 of the call id, base64). It files the call in HighLevel the way the setter files its own, once.
- `SynthflowClient` makes an agent and starts an outbound call.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import yaml
from aiohttp import web

from sipclerk.setter import calendars, crmlog

log = logging.getLogger("sipclerk.synthflow")
API_URL = "https://api.synthflow.ai/v2"
#: The header as Synthflow's security page names it, and as a server that strips the `HTTP_` prefix would pass it on.
SIGNATURE_HEADERS = ("HTTP_SYNTHFLOW_SIGNATURE", "Synthflow-Signature")
DAYS_AHEAD = 5
OFFERED = 3


def sign(secret: str, message: bytes) -> str:
    return base64.b64encode(hmac.new(secret.encode(), message, hashlib.sha256).digest()).decode()


class SynthflowClient:
    def __init__(self, token: str, base_url: str = API_URL):
        self._http = httpx.AsyncClient(base_url=base_url, headers={"Authorization": f"Bearer {token}"}, timeout=20.0)

    async def close(self) -> None:
        await self._http.aclose()

    async def _post(self, path: str, body: dict) -> dict:
        response = await self._http.post(path, json=body)
        response.raise_for_status()
        answer = response.json()
        if answer.get("status") not in ("success", "ok"):
            raise RuntimeError(f"Synthflow {path}: {answer.get('status')}")
        return answer.get("response") or {}

    async def create_agent(self, *, name: str, prompt: str, greeting: str, post_call_url: str, outbound: bool = True) -> dict:
        return await self._post("/assistants", {"type": "outbound" if outbound else "inbound", "name": name, "is_recording": True,
                                                "external_webhook_url": post_call_url,
                                                "agent": {"prompt": prompt, "greeting_message": greeting, "language": "en-US"}})

    async def call(self, *, model_id: str, phone: str, name: str, post_call_url: str) -> str:
        made = await self._post("/calls", {"model_id": model_id, "phone": phone, "name": name, "external_webhook_url": post_call_url})
        return made["call_id"]


def turns(transcript: str) -> list[dict]:
    """Synthflow sends the transcript as one text with `bot:` and `human:` lines."""
    out: list[dict] = []
    for line in (transcript or "").splitlines():
        who, colon, said = line.partition(":")
        if colon and who.strip() in ("bot", "human"):
            out.append({"speaker": "Agent" if who.strip() == "bot" else "Caller", "text": said.strip()})
        elif out and line.strip():
            out[-1]["text"] += " " + line.strip()
    return out


def answers(actions: dict) -> dict:
    """What the agent's information extractors got, as `{question name: value}`."""
    found = {}
    for action in (actions or {}).values():
        if action.get("action_type") == "extract_info_action_type":
            for key, value in (action.get("return_value") or {}).items():
                if value not in (None, ""):
                    found[key.replace(" ", "_")] = value
    return found


class Calls:
    """What is kept between a call's actions and its webhook: the booking made, and whether the call was filed."""

    def __init__(self, path: Path | str):
        self._db = sqlite3.connect(path)
        self._db.execute("create table if not exists synthflow_call (call_id text primary key, booking text, filed text)")
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def get(self, call_id: str, column: str):
        row = self._db.execute(f"select {column} from synthflow_call where call_id = ?", (call_id,)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def put(self, call_id: str, column: str, value) -> None:
        self._db.execute(f"insert into synthflow_call (call_id, {column}) values (?, ?) "
                         f"on conflict (call_id) do update set {column} = excluded.{column}", (call_id, json.dumps(value)))
        self._db.commit()


async def run(*, calendar: str, port: int, data_dir: Path, secret: str, action_token: str, stop_file: Path | None = None) -> None:
    """The server behind a Synthflow agent on 127.0.0.1, with the sample campaign's calendar. An https tunnel makes it reachable."""
    from sipclerk.outbound import settings
    from sipclerk.setter import app as setter_app

    campaign = settings.load(setter_app.DEFAULT_CAMPAIGN)
    raw = yaml.safe_load(setter_app.DEFAULT_CAMPAIGN.read_text(encoding="utf-8"))
    diary, crm, runners = await setter_app.open_calendar(calendar, raw, campaign)
    data_dir.mkdir(parents=True, exist_ok=True)
    calls = Calls(data_dir / "synthflow.db")
    runner = web.AppRunner(app(calendar=diary, crm=crm, calls=calls, secret=secret, action_token=action_token, title=raw["booking"]["title"],
                               now=lambda: datetime.now(campaign.policy.zone)), access_log=None)
    try:
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", port).start()
        log.info("synthflow backend on http://127.0.0.1:%d, calendar %s", port, diary.provider)
        while not (stop_file and stop_file.exists()):
            await asyncio.sleep(0.5)
    finally:
        await runner.cleanup()
        calls.close()
        await crm.close()
        for other in runners:
            await other.cleanup()


def app(*, calendar, crm, calls: Calls, secret: str, action_token: str, title: str, now) -> web.Application:
    """`now()` gives the time in the agency's zone. `crm` is a HighLevel client."""
    if not secret or not action_token:
        raise ValueError("the webhook signing secret and the action token are both needed")

    async def asked(request: web.Request) -> dict:
        if not hmac.compare_digest(request.headers.get("Authorization", "").encode(), f"Bearer {action_token}".encode()):
            raise web.HTTPUnauthorized()
        try:
            body = await request.json()
        except (ValueError, UnicodeDecodeError):
            body = None
        if not isinstance(body, dict) or not body.get("call_id"):
            raise web.HTTPBadRequest(text="a call_id is needed")
        return body

    async def open_slots() -> list[datetime]:
        start = now()
        return sorted(await calendar.free_slots(start, start + timedelta(days=DAYS_AHEAD)))

    async def availability(request: web.Request) -> web.Response:
        await asked(request)
        try:
            slots = await open_slots()
        except calendars.CalendarError:
            return web.json_response({"slots": [], "say": "I can't see the calendar right now, so someone will call you with a time."})
        return web.json_response({"slots": [s.isoformat() for s in slots[:OFFERED]]})

    async def book(request: web.Request) -> web.Response:
        body = await asked(request)
        call_id = str(body["call_id"])
        if done := calls.get(call_id, "booking"):  # a repeated action answers with the booking already made
            return web.json_response({"booked": True, **done})
        try:
            start = datetime.fromisoformat(str(body.get("start", "")))
            slots = await open_slots()
            if start.tzinfo is None or start not in slots:  # only a time the calendar offers is booked
                raise calendars.SlotTaken("that time is not free")
            who = calendars.Attendee(str(body.get("name") or "Caller"), str(body.get("phone", "")), str(body.get("company", "")),
                                     str(body.get("email", "")))
            booking = await calendar.book(start, who, title, f"synthflow:{call_id}")
        except ValueError:
            return web.json_response({"booked": False, "reason": "the time was not understood"})
        except calendars.SlotTaken:
            return web.json_response({"booked": False, "reason": "that time is not free",
                                      "slots": [s.isoformat() for s in (await open_slots())[:OFFERED]]})
        except calendars.CalendarError:
            return web.json_response({"booked": False, "reason": "the calendar could not be reached"})
        done = {"id": booking.id, "start": booking.start.isoformat(), "provider": booking.provider}
        calls.put(call_id, "booking", done)
        return web.json_response({"booked": True, **done})

    async def post_call(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
            call, lead = payload["call"], payload.get("lead") or {}
            call_id = str(call["call_id"])
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            raise web.HTTPBadRequest(text="not a post call payload") from None
        given = next((request.headers[h] for h in SIGNATURE_HEADERS if h in request.headers), "")
        if not hmac.compare_digest(given.encode(), sign(secret, call_id.encode()).encode()):
            raise web.HTTPUnauthorized()
        if filed := calls.get(call_id, "filed"):
            return web.json_response({"filed": True, "already": True, **filed})
        booking = calls.get(call_id, "booking")
        spoken = turns(call.get("transcript", ""))
        disposition = "booked" if booking else "completed" if spoken else str(payload.get("status") or call.get("status") or "no answer")
        name = str(lead.get("name") or "Caller")
        record = {"call_id": call_id, "direction": "synthflow", "at": now().strftime("%Y-%m-%d %H:%M"), "disposition": disposition,
                  "summary": f"{name}: {disposition.replace('_', ' ')}, {len(spoken)} turns, ended by {call.get('end_call_reason') or 'unknown'}.",
                  "fields": answers(payload.get("executed_actions")), "name": name, "phone": str(lead.get("phone_number", "")),
                  "transcript": spoken, "appointment": booking}
        written = await crmlog.file_call(crm, record)
        kept = {"contact_id": written["contact_id"], "note_id": written["note_id"]}
        calls.put(call_id, "filed", kept)
        return web.json_response({"filed": True, **kept})

    site = web.Application(client_max_size=2 * 1024 * 1024)
    site.add_routes([web.post("/synthflow/availability", availability), web.post("/synthflow/book", book),
                     web.post("/synthflow/post-call", post_call)])
    return site

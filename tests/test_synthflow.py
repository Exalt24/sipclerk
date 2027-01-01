"""The backend behind a Synthflow agent: signed webhooks, guarded actions, one booking and one CRM note per call, against stand-ins."""
from __future__ import annotations

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
from aiohttp import web

from sipclerk.setter import calendars, synthflow
from sipclerk.setter.highlevel import HighLevel
from sipclerk.setter.standin.services import HighLevelStandIn

SECRET, TOKEN = "signing-secret", "action-token"
NOW = datetime(2027, 1, 4, 10, 0, tzinfo=ZoneInfo("America/Chicago"))


async def serve(application: web.Application):
    runner = web.AppRunner(application, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    return runner, f"http://127.0.0.1:{runner.addresses[0][1]}"


def run(check, tmp_path):
    async def go():
        standin = HighLevelStandIn()
        highlevel, url = await serve(standin.app())
        api = HighLevel(standin.token, standin.location_id, url)
        calendar_id, user = await api.ensure_calendar("Strategy call", 30, 9, 17)
        calls = synthflow.Calls(tmp_path / "calls.db")
        backend, base = await serve(synthflow.app(calendar=calendars.HighLevelCalendar(api, calendar_id, user, 30), crm=api, calls=calls,
                                                  secret=SECRET, action_token=TOKEN, title="Strategy call", now=lambda: NOW))
        try:
            async with httpx.AsyncClient(base_url=base) as http:
                await check(http, standin, api)
        finally:
            calls.close()
            await backend.cleanup()
            await highlevel.cleanup()

    asyncio.run(go())


def action(http, which, token=TOKEN, **body):
    return http.post(f"/synthflow/{which}", json=body, headers={"Authorization": f"Bearer {token}"})


def post_call(http, call_id="c-1", signature=None, **call):
    payload = {"status": "completed", "lead": {"name": "Maria Lopez", "phone_number": "+15550200111"},
               "call": {"call_id": call_id, "end_call_reason": "agent_goodbye", "transcript": "\nbot: Hello.\nhuman: Yes,\nbooking please.", **call},
               "executed_actions": {"extract_info_budget": {"action_type": "extract_info_action_type", "return_value": {"monthly budget": "2000"}},
                                    "book": {"action_type": "custom_action", "return_value": {"booked": True}}}}
    signed = synthflow.sign(SECRET, call_id.encode()) if signature is None else signature
    return http.post("/synthflow/post-call", json=payload, headers={"HTTP_SYNTHFLOW_SIGNATURE": signed})


def test_a_call_books_one_offered_time_and_is_filed_once(tmp_path):
    async def check(http, standin, api):
        slots = (await action(http, "availability", call_id="c-1")).json()["slots"]
        assert len(slots) == 3
        first = (await action(http, "book", call_id="c-1", start=slots[0], name="Maria Lopez", phone="+15550200111")).json()
        again = (await action(http, "book", call_id="c-1", start=slots[1], name="Maria Lopez", phone="+15550200111")).json()
        assert first["booked"] and again == first

        filed = (await post_call(http)).json()
        assert filed["filed"] and "already" not in filed
        note = await api.note(filed["contact_id"], filed["note_id"])
        assert "Outcome: booked" in note and "monthly budget: 2000" in note and "Caller: Yes, booking please." in note
        assert f"Appointment: {first['start']}" in note
        assert (await post_call(http)).json() == {**filed, "already": True}

    run(check, tmp_path)


def test_a_time_not_offered_is_not_booked_and_other_times_are_given(tmp_path):
    async def check(http, standin, api):
        for start in ("2027-01-04T03:00:00-06:00", "2027-01-04T11:00:00"):
            answer = (await action(http, "book", call_id="c-2", start=start, name="Lee")).json()
            assert answer["booked"] is False and answer["slots"]
        assert (await action(http, "book", call_id="c-2", start="noon", name="Lee")).json() == {"booked": False,
                                                                                               "reason": "the time was not understood"}

    run(check, tmp_path)


def test_a_wrong_token_or_signature_changes_nothing(tmp_path):
    async def check(http, standin, api):
        assert (await action(http, "availability", token="guess", call_id="c-3")).status_code == 401
        assert (await http.post("/synthflow/book", json={"call_id": "c-3", "start": "x"})).status_code == 401
        assert (await action(http, "availability")).status_code == 400
        assert (await post_call(http, "c-3", signature="")).status_code == 401
        assert (await post_call(http, "c-3", signature=synthflow.sign(SECRET, b"c-other"))).status_code == 401
        assert (await http.post("/synthflow/post-call", json={"no": "call"})).status_code == 400

    run(check, tmp_path)


def test_the_client_makes_an_agent_and_a_call_and_says_a_refusal(tmp_path):
    seen = []

    async def api(request: web.Request) -> web.Response:
        seen.append((request.path, request.headers.get("Authorization"), await request.json()))
        if request.path == "/v2/calls":
            return web.json_response({"status": "success", "response": {"answer": "ok", "call_id": "c-9"}})
        return web.json_response({"status": "error"} if len(seen) > 2 else {"status": "success", "response": {"model_id": "m-1"}})

    async def go():
        application = web.Application()
        application.add_routes([web.post("/v2/assistants", api), web.post("/v2/calls", api)])
        runner, url = await serve(application)
        client = synthflow.SynthflowClient("key", url + "/v2")
        try:
            made = await client.create_agent(name="Setter", prompt="Book calls.", greeting="Hi.", post_call_url="https://x/post")
            assert made == {"model_id": "m-1"}
            assert await client.call(model_id="m-1", phone="+15550200111", name="Maria", post_call_url="https://x/post") == "c-9"
            try:
                await client.create_agent(name="Setter", prompt="p", greeting="g", post_call_url="https://x/post")
            except RuntimeError as refused:
                assert "error" in str(refused)
            else:
                raise AssertionError("a refused request passed")
        finally:
            await client.close()
            await runner.cleanup()

    asyncio.run(go())
    assert seen[0][1] == "Bearer key" and seen[0][2]["external_webhook_url"] == "https://x/post"

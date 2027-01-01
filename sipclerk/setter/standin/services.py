"""SIMULATED HIGHLEVEL, GOOGLE CALENDAR AND CALENDLY. Each holds its records in memory and answers only the calls the adapters make.

The HighLevel shapes follow what the live API answered in a developer sandbox, the Google shapes the Calendar API v3, and the Calendly shapes its
developer docs. A stand-in proves what the adapter sends and how it reads an answer, not how the service behaves.
"""
from __future__ import annotations

import secrets
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from aiohttp import web

from sipclerk.setter.calendars import slots_from_busy

ZONE = ZoneInfo("America/Chicago")
TAKEN = "The slot you have selected is no longer available."


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _open_slots(start: datetime, end: datetime, busy: list, minutes: int, zone: ZoneInfo) -> list[datetime]:
    return slots_from_busy(start, end, busy, zone=zone, opens=time(9), closes=time(17), days=(0, 1, 2, 3, 4), minutes=minutes)


class HighLevelStandIn:
    def __init__(self, token: str = "stand-in-token", location_id: str = "standinLocation", zone: ZoneInfo = ZONE):
        self.token, self.location_id, self.zone = token, location_id, zone
        self.calendars: dict[str, dict] = {}
        self.appointments: dict[str, dict] = {}
        self.contacts: dict[str, dict] = {}
        self.notes: dict[str, dict] = {}
        self.fields: dict[str, dict] = {}
        self.media: dict[str, bytes] = {}
        self.refuse: set[str] = set()  # test hook: path prefixes that answer 500

    def app(self) -> web.Application:
        @web.middleware
        async def guard(request: web.Request, handler):
            if request.path.startswith("/file/"):
                return await handler(request)
            if request.headers.get("authorization") != f"Bearer {self.token}":
                return web.json_response({"message": "Invalid JWT"}, status=401)
            if not request.headers.get("version"):
                return web.json_response({"message": "version header was not found"}, status=401)
            if any(request.path.startswith(p) for p in self.refuse):
                return web.json_response({"message": "Internal Server Error"}, status=500)
            return await handler(request)

        app = web.Application(middlewares=[guard], client_max_size=25 * 1024 * 1024)
        r = app.router
        r.add_get("/users/", self.users)
        r.add_get("/calendars/", self.list_calendars)
        r.add_post("/calendars/", self.make_calendar)
        r.add_get("/calendars/{id}/free-slots", self.free_slots)
        r.add_post("/calendars/events/appointments", self.book)
        r.add_get("/calendars/events/appointments/{id}", self.appointment)
        r.add_delete("/calendars/events/{id}", self.delete_event)
        r.add_post("/contacts/upsert", self.upsert)
        r.add_get("/contacts/{id}", self.contact)
        r.add_put("/contacts/{id}", self.update_contact)
        r.add_post("/contacts/{id}/notes", self.add_note)
        r.add_get("/contacts/{id}/notes/{note}", self.note)
        r.add_get("/locations/{loc}/customFields", self.list_fields)
        r.add_post("/locations/{loc}/customFields", self.make_field)
        r.add_post("/medias/upload-file", self.upload)
        r.add_get("/file/{id}/{name}", self.download)
        return app

    def _new(self) -> str:
        return secrets.token_urlsafe(12)

    async def users(self, request):
        return web.json_response({"users": [{"id": "standinUser", "name": "Team Lead", "deleted": False}]})

    async def list_calendars(self, request):
        return web.json_response({"calendars": list(self.calendars.values())})

    async def make_calendar(self, request):
        body = await request.json()
        cal = {**body, "id": self._new()}
        self.calendars[cal["id"]] = cal
        return web.json_response({"calendar": cal}, status=201)

    def _busy(self, calendar_id: str) -> list:
        return [(_at(a["startTime"]), _at(a["endTime"])) for a in self.appointments.values()
                if a["calendarId"] == calendar_id and not a["deleted"]]

    async def free_slots(self, request):
        cal = self.calendars.get(request.match_info["id"])
        if cal is None:
            return web.json_response({"message": "Calendar not found"}, status=400)
        start, end = (datetime.fromtimestamp(int(request.query[k]) / 1000, timezone.utc) for k in ("startDate", "endDate"))
        out: dict = {}
        for s in _open_slots(start, end, self._busy(cal["id"]), int(cal["slotDuration"]), self.zone):
            out.setdefault(s.date().isoformat(), {"slots": []})["slots"].append(s.isoformat())
        return web.json_response({**out, "traceId": self._new()})

    async def book(self, request):
        body = await request.json()
        if body.get("calendarId") not in self.calendars or body.get("contactId") not in self.contacts:
            return web.json_response({"message": "Calendar or contact not found"}, status=400)
        start, end = _at(body["startTime"]), _at(body["endTime"])
        overlap = any(start < b and a < end for a, b in self._busy(body["calendarId"]))
        if overlap or start not in _open_slots(start, end, [], int((end - start).total_seconds() // 60), self.zone):
            return web.json_response({"message": TAKEN}, status=400)
        a = {**body, "id": self._new(), "deleted": False}
        self.appointments[a["id"]] = a
        return web.json_response({"id": a["id"], "status": "booked", "appointmentStatus": "confirmed"}, status=201)

    async def appointment(self, request):
        a = self.appointments.get(request.match_info["id"])
        if a is None:
            return web.json_response({"message": "Event not found"}, status=404)
        return web.json_response({"appointment": a})

    async def delete_event(self, request):
        a = self.appointments.get(request.match_info["id"])
        if a is None:
            return web.json_response({"message": "Event not found"}, status=404)
        a["deleted"] = True
        return web.json_response({"succeeded": True})

    async def upsert(self, request):
        body = await request.json()
        if not body.get("phone") and not body.get("email"):
            return web.json_response({"message": "phone or email is required"}, status=422)
        key = "phone" if body.get("phone") else "email"
        found = next((c for c in self.contacts.values() if c.get(key) == body[key]), None)
        contact = found or {"id": self._new(), "customFields": []}
        contact.update({k: v for k, v in body.items() if v})
        self.contacts[contact["id"]] = contact
        return web.json_response({"new": found is None, "contact": contact}, status=201)

    async def contact(self, request):
        c = self.contacts.get(request.match_info["id"])
        return web.json_response({"contact": c}) if c else web.json_response({"message": "Contact not found"}, status=400)

    async def update_contact(self, request):
        c = self.contacts.get(request.match_info["id"])
        if c is None:
            return web.json_response({"message": "Contact not found"}, status=400)
        body = await request.json()
        kept = {f["id"]: f for f in c["customFields"]}
        for f in body.get("customFields", []):
            kept[f["id"]] = {"id": f["id"], "value": f["field_value"]}
        c["customFields"] = list(kept.values())
        return web.json_response({"succeeded": True, "contact": c})

    async def add_note(self, request):
        note = {"id": self._new(), "body": (await request.json())["body"], "contactId": request.match_info["id"]}
        self.notes[note["id"]] = note
        return web.json_response({"note": note}, status=201)

    async def note(self, request):
        n = self.notes.get(request.match_info["note"])
        return web.json_response({"note": n}) if n else web.json_response({"message": "Note not found"}, status=400)

    async def list_fields(self, request):
        return web.json_response({"customFields": list(self.fields.values())})

    async def make_field(self, request):
        f = {**await request.json(), "id": self._new()}
        self.fields[f["id"]] = f
        return web.json_response({"customField": f}, status=201)

    async def upload(self, request):
        form = await request.post()
        media_id = self._new()
        self.media[media_id] = form["file"].file.read()
        return web.json_response({"fileId": media_id, "url": f"{request.scheme}://{request.host}/file/{media_id}/{form['name']}"}, status=201)

    async def download(self, request):
        data = self.media.get(request.match_info["id"])
        return web.Response(body=data, content_type="audio/wav") if data is not None else web.Response(status=404)


class GoogleStandIn:
    def __init__(self):
        self.events: dict[str, dict] = {}
        self.token = "stand-in-access"
        self.unreadable: set[str] = set()  # calendar ids that answer freeBusy with an error, as one nobody shared with you does

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/token", self.sign_in)
        app.router.add_post("/calendar/v3/freeBusy", self.free_busy)
        app.router.add_post("/calendar/v3/calendars/{cal}/events", self.insert)
        app.router.add_get("/calendar/v3/calendars/{cal}/events/{id}", self.get)
        app.router.add_delete("/calendar/v3/calendars/{cal}/events/{id}", self.delete)
        return app

    def _allowed(self, request) -> bool:
        return request.headers.get("authorization") == f"Bearer {self.token}"

    async def sign_in(self, request):
        form = await request.post()
        if form.get("grant_type") != "refresh_token" or not form.get("refresh_token"):
            return web.json_response({"error": "invalid_grant"}, status=400)
        return web.json_response({"access_token": self.token, "expires_in": 3600, "token_type": "Bearer"})

    async def free_busy(self, request):
        if not self._allowed(request):
            return web.json_response({"error": {"code": 401}}, status=401)
        body = await request.json()
        start, end = _at(body["timeMin"]), _at(body["timeMax"])
        cal = body["items"][0]["id"]
        if cal in self.unreadable:
            return web.json_response({"calendars": {cal: {"errors": [{"domain": "global", "reason": "notFound"}], "busy": []}}})
        busy = [{"start": e["start"]["dateTime"], "end": e["end"]["dateTime"]} for e in self.events.values()
                if e["calendar"] == cal and e["status"] != "cancelled" and _at(e["start"]["dateTime"]) < end and start < _at(e["end"]["dateTime"])]
        return web.json_response({"calendars": {cal: {"busy": busy}}})

    async def insert(self, request):
        if not self._allowed(request):
            return web.json_response({"error": {"code": 401}}, status=401)
        body = await request.json()
        if body["id"] in self.events:
            return web.json_response({"error": {"code": 409, "message": "The requested identifier already exists."}}, status=409)
        event = {**body, "status": "confirmed", "calendar": request.match_info["cal"]}
        self.events[body["id"]] = event
        return web.json_response(event)

    async def get(self, request):
        e = self.events.get(request.match_info["id"])
        if not self._allowed(request) or e is None:
            return web.json_response({"error": {"code": 404}}, status=404)
        return web.json_response(e)

    async def delete(self, request):
        e = self.events.get(request.match_info["id"])
        if not self._allowed(request) or e is None:
            return web.json_response({"error": {"code": 404}}, status=404)
        if e["status"] == "cancelled":
            return web.json_response({"error": {"code": 410}}, status=410)
        e["status"] = "cancelled"
        return web.Response(status=204)


class CalendlyStandIn:
    def __init__(self, token: str = "stand-in-token", minutes: int = 30, zone: ZoneInfo = ZONE):
        self.token, self.minutes, self.zone = token, minutes, zone
        self.events: dict[str, dict] = {}

    def app(self) -> web.Application:
        @web.middleware
        async def guard(request, handler):
            if request.headers.get("authorization") != f"Bearer {self.token}":
                return web.json_response({"title": "Unauthenticated", "message": "The access token is invalid"}, status=401)
            return await handler(request)

        app = web.Application(middlewares=[guard])
        app.router.add_get("/event_type_available_times", self.available)
        app.router.add_post("/invitees", self.invite)
        app.router.add_get("/scheduled_events/{uuid}", self.event)
        app.router.add_post("/scheduled_events/{uuid}/cancellation", self.cancel)
        return app

    def _free(self, start: datetime, end: datetime) -> list[datetime]:
        busy = [(_at(e["start_time"]), _at(e["end_time"])) for e in self.events.values() if e["status"] == "active"]
        return _open_slots(start, end, busy, self.minutes, self.zone)

    async def available(self, request):
        start, end = _at(request.query["start_time"]), _at(request.query["end_time"])
        if end - start > timedelta(days=31):
            return web.json_response({"title": "Invalid Argument", "message": "The supplied parameters are invalid."}, status=400)
        return web.json_response({"collection": [{"status": "available", "invitees_remaining": 1,
                                                  "start_time": s.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")}
                                                 for s in self._free(start, end)]})

    async def invite(self, request):
        body = await request.json()
        start = _at(body["start_time"])
        who = body.get("invitee", {})
        if not who.get("email") or not who.get("timezone") or start not in self._free(start, start + timedelta(minutes=self.minutes)):
            return web.json_response({"title": "Invalid Argument", "message": "The supplied parameters are invalid."}, status=400)
        uuid = secrets.token_hex(8)
        base = f"{request.scheme}://{request.host}/scheduled_events/{uuid}"
        self.events[uuid] = {"uri": base, "status": "active", "start_time": body["start_time"],
                             "end_time": (start + timedelta(minutes=self.minutes)).astimezone(timezone.utc).isoformat(), "invitee": who}
        return web.json_response({"resource": {"event": base, "uri": f"{base}/invitees/{secrets.token_hex(4)}", "status": "active"}}, status=201)

    async def event(self, request):
        e = self.events.get(request.match_info["uuid"])
        return web.json_response({"resource": e}) if e else web.json_response({"title": "Resource Not Found"}, status=404)

    async def cancel(self, request):
        e = self.events.get(request.match_info["uuid"])
        if not e:
            return web.json_response({"title": "Resource Not Found"}, status=404)
        e["status"] = "canceled"
        return web.json_response({"resource": {"reason": (await request.json()).get("reason", "")}}, status=201)

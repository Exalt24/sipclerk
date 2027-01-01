"""The HighLevel (GoHighLevel) API v2 calls the setter makes: contacts, custom fields, notes, media and calendars.

The token is a sub-account Private Integration Token. It goes in the Authorization header and is never logged or put in an error message. HighLevel
allows 100 requests in 10 seconds (25 on a developer sandbox), so at most 20 leave in any 10 seconds, and a 429 is waited out.
"""
from __future__ import annotations

import asyncio
import time
from collections import deque
from datetime import datetime, timezone

import httpx

BASE_URL = "https://services.leadconnectorhq.com"
VERSION = "2021-07-28"
PER_WINDOW, WINDOW_S = 20, 10.0


class HighLevelError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status, self.message = status, message


class HighLevel:
    def __init__(self, token: str, location_id: str, base_url: str = BASE_URL, *, client: httpx.AsyncClient | None = None,
                 sleep=asyncio.sleep, clock=time.monotonic):
        self._token = token
        self.location_id = location_id
        self.http = client or httpx.AsyncClient(base_url=base_url, timeout=30)
        self.sleep, self.clock = sleep, clock
        self._sent: deque[float] = deque()
        self.log: deque[dict] = deque(maxlen=300)  # method, path and status of each call: never a header or a body

    async def close(self) -> None:
        await self.http.aclose()

    async def request(self, method: str, path: str, **kw) -> dict:
        for attempt in (1, 2, 3):
            now = self.clock()
            while self._sent and self._sent[0] <= now - WINDOW_S:
                self._sent.popleft()
            if len(self._sent) >= PER_WINDOW:
                await self.sleep(self._sent[0] + WINDOW_S - now)
            self._sent.append(self.clock())
            r = await self.http.request(method, path, headers={"Authorization": f"Bearer {self._token}", "Version": VERSION,
                                                              "Accept": "application/json"}, **kw)
            self.log.append({"at": time.time(), "method": method, "path": path, "status": r.status_code})
            if r.status_code != 429 or attempt == 3:
                break
            await self.sleep(WINDOW_S)
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 300:
            message = body.get("message") if isinstance(body, dict) else None
            raise HighLevelError(r.status_code, str(message or r.text[:200]))
        return body

    # ---- users, contacts

    async def first_user_id(self) -> str:
        users = (await self.request("GET", "/users/", params={"locationId": self.location_id})).get("users", [])
        live = [u for u in users if not u.get("deleted")]
        if not live:
            raise HighLevelError(404, "the sub-account has no user to own a calendar")
        return live[0]["id"]

    async def upsert_contact(self, *, name: str, phone: str, company: str = "", email: str = "") -> str:
        first, _, last = (name or "Caller").partition(" ")
        body = {"locationId": self.location_id, "firstName": first, "lastName": last, "source": "appointment setter"}
        if phone:
            body["phone"] = phone
        if company:
            body["companyName"] = company
        if email:
            body["email"] = email
        return (await self.request("POST", "/contacts/upsert", json=body))["contact"]["id"]

    async def contact(self, contact_id: str) -> dict:
        return (await self.request("GET", f"/contacts/{contact_id}"))["contact"]

    async def ensure_custom_field(self, name: str, data_type: str = "TEXT") -> str:
        """The field's id, made the first time and found by name after that."""
        path = f"/locations/{self.location_id}/customFields"
        for f in (await self.request("GET", path, params={"model": "contact"})).get("customFields", []):
            if f["name"] == name:
                return f["id"]
        return (await self.request("POST", path, json={"name": name, "dataType": data_type, "model": "contact"}))["customField"]["id"]

    async def set_custom_fields(self, contact_id: str, values: dict[str, str]) -> None:
        fields = [{"id": field_id, "field_value": value} for field_id, value in values.items()]
        await self.request("PUT", f"/contacts/{contact_id}", json={"customFields": fields})

    async def add_note(self, contact_id: str, text: str) -> str:
        return (await self.request("POST", f"/contacts/{contact_id}/notes", json={"body": text}))["note"]["id"]

    async def note(self, contact_id: str, note_id: str) -> str:
        return (await self.request("GET", f"/contacts/{contact_id}/notes/{note_id}"))["note"]["body"]

    async def upload_media(self, name: str, data: bytes, mime: str = "audio/wav") -> tuple[str, str]:
        """A file in the sub-account's media library. Returns its id and the link HighLevel serves it at (anyone with the link can open it)."""
        body = await self.request("POST", "/medias/upload-file", files={"file": (name, data, mime)}, data={"name": name, "hosted": "false"})
        return body["fileId"], body["url"]

    # ---- calendars

    async def ensure_calendar(self, name: str, minutes: int, open_hour: int = 9, close_hour: int = 17) -> tuple[str, str]:
        """(calendar id, its team member's user id). The calendar is made once, on weekdays, and found by name after that."""
        user = await self.first_user_id()
        for c in (await self.request("GET", "/calendars/", params={"locationId": self.location_id})).get("calendars", []):
            if c["name"] == name:
                members = c.get("teamMembers") or []
                return c["id"], members[0]["userId"] if members else user
        hours = [{"openHour": open_hour, "openMinute": 0, "closeHour": close_hour, "closeMinute": 0}]
        made = await self.request("POST", "/calendars/", json={
            "locationId": self.location_id, "name": name, "calendarType": "personal", "isActive": True, "autoConfirm": True,
            "slotDuration": minutes, "slotDurationUnit": "mins", "slotInterval": minutes, "slotIntervalUnit": "mins",
            "allowBookingAfter": 0, "allowBookingAfterUnit": "mins", "allowBookingFor": 30, "allowBookingForUnit": "days",
            "teamMembers": [{"userId": user, "priority": 0.5, "selected": True}],
            "openHours": [{"daysOfTheWeek": [day], "hours": hours} for day in (1, 2, 3, 4, 5)]})
        return made["calendar"]["id"], user

    async def free_slots(self, calendar_id: str, start: datetime, end: datetime) -> list[datetime]:
        body = await self.request("GET", f"/calendars/{calendar_id}/free-slots",
                                  params={"startDate": int(start.timestamp() * 1000), "endDate": int(end.timestamp() * 1000)})
        out = [datetime.fromisoformat(s) for day, v in body.items() if isinstance(v, dict) for s in v.get("slots", [])]
        return sorted(out)

    async def create_appointment(self, *, calendar_id: str, contact_id: str, user_id: str, start: datetime, end: datetime, title: str) -> str:
        body = await self.request("POST", "/calendars/events/appointments", json={
            "calendarId": calendar_id, "locationId": self.location_id, "contactId": contact_id, "assignedUserId": user_id, "title": title,
            "appointmentStatus": "confirmed", "startTime": start.isoformat(), "endTime": end.isoformat(),
            "toNotify": False,  # the setter sends its own confirmation, and no HighLevel automation runs
            "ignoreFreeSlotValidation": False})
        return body["id"]

    async def appointment(self, appointment_id: str) -> dict:
        body = await self.request("GET", f"/calendars/events/appointments/{appointment_id}")
        return body.get("appointment") or body.get("event") or {}  # the docs show `event`; the API answers `appointment`

    async def delete_event(self, event_id: str) -> None:
        await self.request("DELETE", f"/calendars/events/{event_id}")


def utc(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

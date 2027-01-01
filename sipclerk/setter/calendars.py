"""Where a call gets booked. Three calendars with one shape, so the conversation never knows which one it is on:

    free_slots(start, end) -> [datetime]
    book(start, who, title, key) -> Booking      raises SlotTaken when the time went while the caller was talking
    read(booking_id) -> {"id", "start", "end", "status"}
    cancel(booking_id)

HighLevel and Google Calendar were run against the live APIs. Calendly is written from its developer docs and tested against
`standin/calendly.py`; booking through its Scheduling API needs a paid Calendly plan.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import time as clock_time
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from sipclerk.setter.highlevel import HighLevel, HighLevelError, utc

GOOGLE_URL = "https://www.googleapis.com"
CALENDLY_URL = "https://api.calendly.com"


class CalendarError(RuntimeError):
    pass


class SlotTaken(CalendarError):
    pass


@dataclass(frozen=True)
class Attendee:
    name: str
    phone: str
    company: str = ""
    email: str = ""


@dataclass(frozen=True)
class Booking:
    id: str
    start: datetime
    end: datetime
    provider: str


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


class HighLevelCalendar:
    provider = "GoHighLevel"

    def __init__(self, api: HighLevel, calendar_id: str, user_id: str, minutes: int):
        self.api, self.calendar_id, self.user_id, self.minutes = api, calendar_id, user_id, minutes

    async def close(self) -> None:
        pass  # the API client is shared with the CRM log and closed by its owner

    async def free_slots(self, start: datetime, end: datetime) -> list[datetime]:
        try:
            return await self.api.free_slots(self.calendar_id, start, end)
        except (HighLevelError, httpx.HTTPError) as e:
            raise CalendarError(f"free slots: {e}") from e

    async def book(self, start: datetime, who: Attendee, title: str, key: str) -> Booking:
        end = start + timedelta(minutes=self.minutes)
        try:
            contact = await self.api.upsert_contact(name=who.name, phone=who.phone, company=who.company, email=who.email)
            booking_id = await self.api.create_appointment(calendar_id=self.calendar_id, contact_id=contact, user_id=self.user_id,
                                                           start=start, end=end, title=title)
        except HighLevelError as e:
            if e.status in (400, 422) and "slot" in e.message.lower():
                raise SlotTaken(e.message) from e
            raise CalendarError(f"booking: {e}") from e
        except httpx.HTTPError as e:
            raise CalendarError(f"booking: {type(e).__name__}") from e
        return Booking(booking_id, start, end, self.provider)

    async def read(self, booking_id: str) -> dict:
        a = await self.api.appointment(booking_id)
        status = "cancelled" if a.get("deleted") else str(a.get("appointmentStatus") or a.get("appoinmentStatus") or "")
        return {"id": a.get("id", ""), "start": a.get("startTime", ""), "end": a.get("endTime", ""), "status": status,
                "calendar": a.get("calendarId", ""), "contact": a.get("contactId", "")}

    async def cancel(self, booking_id: str) -> None:
        try:
            await self.api.delete_event(booking_id)
        except (HighLevelError, httpx.HTTPError) as e:
            raise CalendarError(f"cancel: {e}") from e


def slots_from_busy(start: datetime, end: datetime, busy: list[tuple[datetime, datetime]], *, zone: ZoneInfo, opens: clock_time,
                    closes: clock_time, days: tuple[int, ...], minutes: int) -> list[datetime]:
    """The free slots of the booking hours: every `minutes` from opening time, on working days, overlapping nothing that is busy."""
    step, out = timedelta(minutes=minutes), []
    day = start.astimezone(zone).date()
    while day <= end.astimezone(zone).date():
        if day.weekday() in days:
            at = datetime.combine(day, opens, tzinfo=zone)
            last = datetime.combine(day, closes, tzinfo=zone)
            while at + step <= last:
                if start <= at < end and not any(at < b and a < at + step for a, b in busy):
                    out.append(at)
                at += step
        day += timedelta(days=1)
    return out


class GoogleCalendar:
    """Calendar API v3: `freeBusy` for what is taken, `events.insert` to book. The booking hours are the campaign's, since a Google calendar has none."""

    provider = "Google Calendar"

    def __init__(self, credentials: dict, calendar_id: str, *, zone: ZoneInfo, opens: clock_time, closes: clock_time,
                 days: tuple[int, ...], minutes: int, base_url: str = GOOGLE_URL, client: httpx.AsyncClient | None = None):
        self.credentials = credentials  # refresh_token, client_id, client_secret, token_uri
        self.calendar_id, self.zone, self.opens, self.closes, self.days, self.minutes = calendar_id, zone, opens, closes, days, minutes
        self.http = client or httpx.AsyncClient(base_url=base_url, timeout=20)
        self._token, self._expires = "", 0.0

    @classmethod
    def from_token_file(cls, path: Path | str, calendar_id: str, **kw) -> "GoogleCalendar":
        """`path` is an authorized-user token file, as Google's auth libraries write it."""
        return cls(json.loads(Path(path).read_text(encoding="utf-8")), calendar_id, **kw)

    async def close(self) -> None:
        await self.http.aclose()

    async def access_token(self) -> str:
        if self._token and time.monotonic() < self._expires:
            return self._token
        r = await self.http.post(self.credentials["token_uri"], data={
            "grant_type": "refresh_token", "refresh_token": self.credentials["refresh_token"],
            "client_id": self.credentials["client_id"], "client_secret": self.credentials["client_secret"]})
        if r.status_code != 200:
            raise CalendarError(f"Google sign-in refused: HTTP {r.status_code}")
        body = r.json()
        self._token, self._expires = body["access_token"], time.monotonic() + int(body.get("expires_in", 3600)) - 120
        return self._token

    async def _request(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            return await self.http.request(method, path, headers={"Authorization": f"Bearer {await self.access_token()}"}, **kw)
        except httpx.HTTPError as e:
            raise CalendarError(f"{method} {path}: {type(e).__name__}") from e

    async def busy(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        r = await self._request("POST", "/calendar/v3/freeBusy",
                                json={"timeMin": utc(start), "timeMax": utc(end), "items": [{"id": self.calendar_id}]})
        if r.status_code != 200:
            raise CalendarError(f"freeBusy: HTTP {r.status_code}")
        entry = r.json()["calendars"][self.calendar_id]
        if entry.get("errors"):  # a calendar that cannot be read must not look empty
            raise CalendarError(f"freeBusy: {entry['errors'][0].get('reason', 'error')}")
        return [(_at(b["start"]), _at(b["end"])) for b in entry.get("busy", [])]

    async def free_slots(self, start: datetime, end: datetime) -> list[datetime]:
        return slots_from_busy(start, end, await self.busy(start, end), zone=self.zone, opens=self.opens, closes=self.closes,
                               days=self.days, minutes=self.minutes)

    def _events(self, event_id: str = "") -> str:
        path = f"/calendar/v3/calendars/{quote(self.calendar_id, safe='')}/events"
        return f"{path}/{event_id}" if event_id else path

    async def book(self, start: datetime, who: Attendee, title: str, key: str) -> Booking:
        end = start + timedelta(minutes=self.minutes)
        if await self.busy(start, end):
            raise SlotTaken("the time is busy on the calendar")
        event_id = hashlib.sha1(f"{key}|{utc(start)}".encode()).hexdigest()  # the same call and time twice is one event
        r = await self._request("POST", self._events(), params={"sendUpdates": "none"}, json={
            "id": event_id, "summary": f"{title}: {who.name or who.phone}",
            "description": "\n".join(x for x in (f"Phone: {who.phone}", f"Business: {who.company}" if who.company else "",
                                                 f"Email: {who.email}" if who.email else "") if x),
            "start": {"dateTime": start.isoformat(), "timeZone": str(self.zone)},
            "end": {"dateTime": end.isoformat(), "timeZone": str(self.zone)}})
        if r.status_code not in (200, 409):  # 409: this id exists, so an earlier attempt got through
            raise CalendarError(f"booking: HTTP {r.status_code}")
        return Booking(event_id, start, end, self.provider)

    async def read(self, booking_id: str) -> dict:
        r = await self._request("GET", self._events(booking_id))
        if r.status_code != 200:
            raise CalendarError(f"read: HTTP {r.status_code}")
        e = r.json()
        return {"id": e["id"], "start": e["start"].get("dateTime", ""), "end": e["end"].get("dateTime", ""), "status": e.get("status", "")}

    async def cancel(self, booking_id: str) -> None:
        r = await self._request("DELETE", self._events(booking_id), params={"sendUpdates": "none"})
        if r.status_code not in (200, 204, 410):
            raise CalendarError(f"cancel: HTTP {r.status_code}")


class CalendlyCalendar:
    """Calendly API v2 with a personal access token: `event_type_available_times`, then the Scheduling API's `POST /invitees`."""

    provider = "Calendly"

    def __init__(self, token: str, event_type: str, *, zone: ZoneInfo, minutes: int, base_url: str = CALENDLY_URL,
                 client: httpx.AsyncClient | None = None):
        self._token, self.event_type, self.zone, self.minutes = token, event_type, zone, minutes
        self.http = client or httpx.AsyncClient(base_url=base_url, timeout=20)

    async def close(self) -> None:
        await self.http.aclose()

    async def _request(self, method: str, path: str, expect: int, **kw) -> dict:
        try:
            r = await self.http.request(method, path, headers={"Authorization": f"Bearer {self._token}"}, **kw)
        except httpx.HTTPError as e:
            raise CalendarError(f"{method} {path}: {type(e).__name__}") from e
        if r.status_code != expect:
            raise CalendarError(f"{method} {path}: HTTP {r.status_code}")
        return r.json()

    async def free_slots(self, start: datetime, end: datetime) -> list[datetime]:
        out = []
        while start < end:  # a request may cover 31 days at most
            stop = min(end, start + timedelta(days=31))
            body = await self._request("GET", "/event_type_available_times", 200,
                                       params={"event_type": self.event_type, "start_time": utc(start), "end_time": utc(stop)})
            out += [_at(x["start_time"]) for x in body["collection"] if x["status"] == "available"]
            start = stop
        return sorted(out)

    async def book(self, start: datetime, who: Attendee, title: str, key: str) -> Booking:
        if not who.email:
            raise CalendarError("Calendly books by email address, and this call has none")
        if start not in await self.free_slots(start, start + timedelta(minutes=self.minutes)):
            raise SlotTaken("the time is no longer offered")
        body = await self._request("POST", "/invitees", 201, json={
            "event_type": self.event_type, "start_time": utc(start),
            "invitee": {"name": who.name or who.email, "email": who.email, "timezone": str(self.zone)}})
        event_uri = body["resource"]["event"]
        return Booking(event_uri.rsplit("/", 1)[-1], start, start + timedelta(minutes=self.minutes), self.provider)

    async def read(self, booking_id: str) -> dict:
        e = (await self._request("GET", f"/scheduled_events/{booking_id}", 200))["resource"]
        return {"id": booking_id, "start": e["start_time"], "end": e["end_time"], "status": e["status"]}

    async def cancel(self, booking_id: str) -> None:
        await self._request("POST", f"/scheduled_events/{booking_id}/cancellation", 201, json={"reason": "cancelled on the phone"})


def pick_slots(slots: list[datetime], now: datetime, preferred: datetime | None = None, notice_minutes: int = 120,
               exact: bool = False) -> list[datetime]:
    """The two times to offer, from everything free. With no wish: one on the first day that has any, late morning if it can be, and one on a later
    day in the afternoon. With a wish: the two free times closest to it, that day first, or that very time alone when the caller named the clock
    time and it is free."""
    earliest = now + timedelta(minutes=notice_minutes)
    free = sorted(s.astimezone(now.tzinfo) for s in slots if s >= earliest)
    if not free:
        return []
    if preferred:
        if exact and preferred in free:
            return [preferred]
        same_day = [s for s in free if s.date() == preferred.date()]
        pool = same_day if len(same_day) >= 2 else same_day + [s for s in free if s.date() != preferred.date()]
        return sorted(sorted(pool, key=lambda s: (s.date() != preferred.date(), abs((s - preferred).total_seconds())))[:2])
    first_day = [s for s in free if s.date() == free[0].date()]
    first = next((s for s in first_day if s.hour >= 10), first_day[0])
    later = [s for s in free if s.date() > first.date()]
    if not later:
        rest = [s for s in first_day if (s - first).total_seconds() >= 3600]
        return [first, rest[0]] if rest else [first]
    second_day = [s for s in later if s.date() == later[0].date()]
    return [first, next((s for s in second_day if s.hour >= 14), second_day[-1])]

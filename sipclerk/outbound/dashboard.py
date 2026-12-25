"""The dashboard's HTTP API: the page, what it polls, the upload, start and pause, and the endpoint n8n files follow-ups through.

It listens on this machine only. A request that a browser sends from another site is refused (its Origin does not match), so a page elsewhere
cannot start a campaign or upload a list.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from aiohttp import web

from sipclerk.outbound.dialer import Dialer
from sipclerk.outbound.leads import MAX_BYTES

PAGE = Path(__file__).resolve().parent / "web" / "index.html"


def _same_origin(request: web.Request) -> bool:
    origin = request.headers.get("origin")
    return origin is None or origin == f"{request.scheme}://{request.host}"


class Dashboard:
    def __init__(self, dialer: Dialer, *, simulated: list[str], sheets_tabs=None, sip_log=None, links: dict | None = None):
        self.dialer = dialer
        self.simulated = simulated  # what on this screen is not the real thing, in words
        self.sheets_tabs = sheets_tabs or (lambda: {})
        self.sip_log = sip_log or (lambda: [])
        self.links = links or {}

    def app(self) -> web.Application:
        @web.middleware
        async def guard(request: web.Request, handler):
            if request.host.split(":")[0] not in ("127.0.0.1", "localhost") or not _same_origin(request):
                return web.json_response({"error": "this dashboard answers only its own page on this machine"}, status=403)
            return await handler(request)

        app = web.Application(middlewares=[guard], client_max_size=MAX_BYTES + 4096)
        app.router.add_get("/", self.page)
        app.router.add_get("/api/state", self.state)
        app.router.add_post("/api/upload", self.upload)
        app.router.add_post("/api/start", self.start)
        app.router.add_post("/api/pause", self.pause)
        app.router.add_post("/api/followups", self.followups)
        return app

    async def page(self, request: web.Request) -> web.Response:
        return web.Response(text=PAGE.read_text(encoding="utf-8"), content_type="text/html")

    async def upload(self, request: web.Request) -> web.Response:
        try:
            text = (await request.read()).decode("utf-8-sig")
            return web.json_response(await self.dialer.upload(text))
        except (ValueError, UnicodeDecodeError) as e:
            return web.json_response({"error": str(e)}, status=400)

    async def start(self, request: web.Request) -> web.Response:
        self.dialer.start()
        return web.json_response({"running": True})

    async def pause(self, request: web.Request) -> web.Response:
        self.dialer.pause()
        return web.json_response({"running": False})

    async def followups(self, request: web.Request) -> web.Response:
        """Called by the n8n workflow. The same call and kind twice is one task."""
        if request.content_type != "application/json":
            return web.json_response({"error": "send JSON"}, status=415)
        try:
            body = await request.json()
            lead_id, call_id, kind = int(body["lead_id"]), str(body["call_id"]), str(body["kind"])
            self.dialer.crm.lead(lead_id)
        except (ValueError, KeyError, TypeError):
            return web.json_response({"error": "lead_id, call_id and kind are needed, for a lead that exists"}, status=400)
        created = self.dialer.crm.add_followup(call_id=call_id, lead_id=lead_id, kind=kind, due_at=str(body.get("due", ""))[:80],
                                               detail=str(body.get("detail", ""))[:400], draft=str(body.get("draft", ""))[:1000],
                                               now=self.dialer.clock.now())
        if created:
            self.dialer.event("followup", f"n8n filed a task: {kind.replace('_', ' ')} for lead {lead_id}")
        return web.json_response({"created": created})

    async def state(self, request: web.Request) -> web.Response:
        d = self.dialer
        policy = d.policy
        now = d.clock.now()
        leads = d.crm.leads()
        calls = d.crm.calls()
        finished = [c for c in calls if c["ended_at"]]
        by_status: dict[str, int] = {}
        for x in leads:
            by_status[x.status] = by_status.get(x.status, 0) + 1
        spoke = sum(1 for c in finished if any(t["speaker"] == "PROSPECT" for t in c["transcript"]) and c["disposition"] != "voicemail")
        return web.json_response({
            "business": d.campaign.business,
            "simulated": self.simulated,
            "clock": now.astimezone(policy.zone).strftime("%a %b %d %Y, %I:%M %p"),
            "clock_set": d.clock.start is not None,
            "rules": {"hours": f"{policy.opens:%H:%M} to {policy.closes:%H:%M} {policy.tz}, Monday to Friday" if policy.days == (0, 1, 2, 3, 4)
                      else f"{policy.opens:%H:%M} to {policy.closes:%H:%M} {policy.tz}",
                      "max_attempts": policy.max_attempts, "retry_s": dict(policy.retry_s), "demo_delays": d.campaign.demo_delays},
            "status": {"state": d.state, "running": d.running, "wake": d.local(d.wake) if d.state == "waiting" else ""},
            "totals": {"leads": len(leads), "calls": len(finished), "conversations": spoke, **by_status},
            "current": d.current,
            "leads": [{"id": x.id, "name": x.name, "company": x.company, "phone": x.phone, "status": x.status, "attempts": x.attempts,
                       "next": d.local(x.next_attempt_at), "note": x.note, "last": x.last_outcome} for x in leads],
            "calls": [{"name": c["name"], "company": c["company"], "attempt": c["attempt"], "disposition": c["disposition"],
                       "summary": c["summary"], "seconds": c["duration_s"], "transcript": c["transcript"]} for c in finished],
            "followups": d.crm.followups(),
            "dnc": d.crm.dnc_entries(),
            "upload": d.last_upload,
            "events": list(d.events)[-40:],
            "carrier_log": [{**r, "at": _hms(r["at"])} for r in list(d.carrier.log)[-40:]],
            "sheet_log": [{**r, "at": _hms(r["at"])} for r in list(d.sheet.sheets.log)[-30:]] if d.sheet else [],
            "model_log": [{**r, "at": _hms(r["at"])} for r in list(d.groq.log)[-20:]] if d.groq else [],
            "deliveries": [{"key": e.key, "status": e.status, "attempts": e.attempts, "last": e.last} for e in list(d.outbox.entries.values())[-20:]]
            if d.outbox else [],
            "sip_log": self.sip_log()[-60:],
            "sheet": self.sheets_tabs(),
            "links": self.links,
        })


def _hms(at: float) -> str:
    return datetime.fromtimestamp(at).strftime("%H:%M:%S")

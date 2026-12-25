"""SIMULATED GOOGLE SHEETS. The three `spreadsheets.values` calls the adapter and the n8n workflow use (get, append, update), with the response
shapes from the Sheets API v4 reference, kept in memory. Rows are stored exactly as sent, as `valueInputOption=RAW` does.
"""
from __future__ import annotations

import re

from aiohttp import web

STANDIN_WORD = "local-stand-in"  # what a local run sends to the stand-in; a real sheet takes an OAuth token
PREFIX = "/v4/spreadsheets/{sheet}/values/{range}"
A1 = re.compile(r"^(?P<tab>[^!]+?)(?:!(?P<c1>[A-Z]+)(?P<r1>\d+)(?::(?P<c2>[A-Z]+)(?P<r2>\d+))?)?$")


def _column(index: int) -> str:
    out = ""
    while index:
        index, rem = divmod(index - 1, 26)
        out = chr(65 + rem) + out
    return out


def _bad(status: int, message: str) -> web.Response:
    return web.json_response({"error": {"code": status, "message": message}}, status=status)


class SheetsStandIn:
    def __init__(self, token: str, spreadsheet_id: str = "local-campaign-sheet"):
        self.token, self.id = token, spreadsheet_id
        self.tabs: dict[str, list[list]] = {}

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/v4/spreadsheets/{sheet}/values/{range:.+}", self.get)
        app.router.add_post("/v4/spreadsheets/{sheet}/values/{range:.+}", self.append)
        app.router.add_put("/v4/spreadsheets/{sheet}/values/{range:.+}", self.update)
        return app

    def _check(self, request: web.Request) -> web.Response | None:
        if request.headers.get("authorization") != f"Bearer {self.token}":
            return _bad(401, "Request had invalid authentication credentials.")
        if request.match_info["sheet"] != self.id:
            return _bad(404, "Requested entity was not found.")
        return None

    async def _values(self, request: web.Request) -> list[list] | None:
        if request.query.get("valueInputOption") not in ("RAW", "USER_ENTERED"):
            return None
        try:
            values = (await request.json())["values"]
        except (ValueError, KeyError, TypeError):
            return None
        return values if isinstance(values, list) and all(isinstance(r, list) for r in values) else None

    async def get(self, request: web.Request) -> web.Response:
        if refused := self._check(request):
            return refused
        m = A1.match(request.match_info["range"])
        if not m:
            return _bad(400, "Unable to parse range")
        return web.json_response({"range": request.match_info["range"], "majorDimension": "ROWS", "values": self.tabs.get(m["tab"], [])})

    async def append(self, request: web.Request) -> web.Response:
        if refused := self._check(request):
            return refused
        spec = request.match_info["range"]
        if not spec.endswith(":append"):
            return _bad(404, "Not Found")
        m = A1.match(spec.removesuffix(":append"))
        values = await self._values(request)
        if not m or values is None:
            return _bad(400, "Invalid values or range")
        rows = self.tabs.setdefault(m["tab"], [])
        first = len(rows) + 1
        rows.extend([list(r) for r in values])
        width = max((len(r) for r in values), default=1)
        written = f"{m['tab']}!A{first}:{_column(width)}{len(rows)}"
        return web.json_response({"spreadsheetId": self.id, "updates": {"spreadsheetId": self.id, "updatedRange": written,
                                  "updatedRows": len(values), "updatedColumns": width}})

    async def update(self, request: web.Request) -> web.Response:
        if refused := self._check(request):
            return refused
        m = A1.match(request.match_info["range"])
        values = await self._values(request)
        if not m or m["r1"] is None or values is None:
            return _bad(400, "Invalid values or range")
        rows = self.tabs.setdefault(m["tab"], [])
        first = int(m["r1"])
        while len(rows) < first + len(values) - 1:
            rows.append([])
        for i, row in enumerate(values):
            rows[first - 1 + i] = list(row)
        return web.json_response({"spreadsheetId": self.id, "updatedRange": request.match_info["range"], "updatedRows": len(values)})

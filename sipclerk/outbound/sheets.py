"""The sheet adapter: the lead table kept as rows of a Google Sheet, through the Sheets API v4 `values.get`, `values.append` and `values.update`
calls.

Values are written with `valueInputOption=RAW`, so a lead named `=HYPERLINK(...)` is stored as that text and never runs as a formula. The tests
use the stand-in in `standin/sheets.py`; the appointment setter has also been run against a real spreadsheet (`SIPCLERK_SHEET_ID`).
"""
from __future__ import annotations

import asyncio
import inspect
import time
from collections import deque
from urllib.parse import quote

import httpx

from sipclerk.google_token import GoogleSignInError
from sipclerk.outbound.leads import normalise_phone

LEAD_HEADER = ["Name", "Company", "Phone", "Status", "Attempts", "Last outcome", "Next attempt", "Note", "Updated"]
TAB_HEADERS = {"Leads": LEAD_HEADER, "FollowUps": ["Name", "Company", "Kind", "Due", "Detail"], "DoNotCall": ["Phone", "Name", "Company", "Added"]}
SHEETS_URL = "https://sheets.googleapis.com"


class SheetsError(RuntimeError):
    pass


class GoogleSheets:
    def __init__(self, base_url: str, spreadsheet_id: str, token, *, client: httpx.AsyncClient | None = None, sleep=asyncio.sleep):
        self.id = spreadsheet_id
        self.token = token  # a callable that returns a current OAuth access token, or an awaitable of one
        self.http = client or httpx.AsyncClient(base_url=base_url, timeout=10)
        self.sleep = sleep
        self.log: deque[dict] = deque(maxlen=200)

    async def close(self) -> None:
        await self.http.aclose()

    async def _send(self, method: str, a1: str, suffix: str, values: list[list] | None, params: dict) -> dict:
        path = f"/v4/spreadsheets/{self.id}/values/{quote(a1, safe='!:')}{suffix}"
        for attempt in range(1, 4):
            try:
                token = self.token()
                if inspect.isawaitable(token):
                    token = await token
            except GoogleSignInError as e:
                raise SheetsError(str(e)) from e
            r = await self.http.request(method, path, params=params, json=None if values is None else {"values": values},
                                        headers={"authorization": f"Bearer {token}"})
            self.log.append({"at": time.time(), "method": method, "path": path, "status": r.status_code})
            if r.status_code < 300:
                return r.json()
            if r.status_code != 429 and r.status_code < 500:
                break
            await self.sleep(2 ** attempt)
        raise SheetsError(f"{method} {a1}: HTTP {r.status_code}")

    async def read(self, tab: str) -> list[list]:
        """Every row of `tab` as it stands now. The API leaves `values` out for an empty one."""
        return (await self._send("GET", tab, "", None, {})).get("values", [])

    async def append(self, tab: str, rows: list[list]) -> str:
        """Append after the table on `tab`. Returns the range written, such as `Leads!A5:I5`."""
        body = await self._send("POST", tab, ":append", rows, {"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"})
        return body["updates"]["updatedRange"]

    async def update(self, a1: str, rows: list[list]) -> None:
        await self._send("PUT", a1, "", rows, {"valueInputOption": "RAW"})


class LeadSheet:
    """One row per lead, found by its phone number (column C) just before each write. People sort and edit a sheet, so a row number
    remembered from an earlier write can hold another lead by now. The header is written only into an empty tab, for the same reason."""

    def __init__(self, sheets: GoogleSheets, tab: str = "Leads"):
        self.sheets, self.tab = sheets, tab
        self._lock = asyncio.Lock()

    async def sync(self, lead, next_attempt: str, updated: str) -> None:
        values = [lead.name, lead.company, lead.phone, lead.status, lead.attempts, lead.last_outcome, next_attempt, lead.note, updated]
        async with self._lock:
            rows = await self.sheets.read(self.tab)
            if not rows:
                await self.sheets.update(f"{self.tab}!A1:I1", [LEAD_HEADER])
            row = next((n for n, r in enumerate(rows, start=1) if len(r) > 2 and normalise_phone(str(r[2])) == lead.phone), None)
            if row is None:
                await self.sheets.append(self.tab, [values])
            else:
                await self.sheets.update(f"{self.tab}!A{row}:I{row}", [values])

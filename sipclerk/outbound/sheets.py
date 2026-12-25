"""The sheet adapter: the lead table kept as rows of a Google Sheet, through the Sheets API v4 `values.append` and `values.update` calls.

Values are written with `valueInputOption=RAW`, so a lead named `=HYPERLINK(...)` is stored as that text and never runs as a formula. Tested
against the stand-in in `standin/sheets.py`; it has not been run against a live Google account (that needs an OAuth token, which `token` supplies).
"""
from __future__ import annotations

import asyncio
import re
import time
from collections import deque
from urllib.parse import quote

import httpx

LEAD_HEADER = ["Name", "Company", "Phone", "Status", "Attempts", "Last outcome", "Next attempt", "Note", "Updated"]


class SheetsError(RuntimeError):
    pass


class GoogleSheets:
    def __init__(self, base_url: str, spreadsheet_id: str, token, *, client: httpx.AsyncClient | None = None, sleep=asyncio.sleep):
        self.id = spreadsheet_id
        self.token = token  # a callable that returns a current OAuth access token
        self.http = client or httpx.AsyncClient(base_url=base_url, timeout=10)
        self.sleep = sleep
        self.log: deque[dict] = deque(maxlen=200)

    async def close(self) -> None:
        await self.http.aclose()

    async def _send(self, method: str, a1: str, suffix: str, values: list[list], params: dict) -> dict:
        path = f"/v4/spreadsheets/{self.id}/values/{quote(a1, safe='!:')}{suffix}"
        for attempt in range(1, 4):
            r = await self.http.request(method, path, params=params, json={"values": values},
                                        headers={"authorization": f"Bearer {self.token()}"})
            self.log.append({"at": time.time(), "method": method, "path": path, "status": r.status_code})
            if r.status_code < 300:
                return r.json()
            if r.status_code != 429 and r.status_code < 500:
                break
            await self.sleep(2 ** attempt)
        raise SheetsError(f"{method} {a1}: HTTP {r.status_code}")

    async def append(self, tab: str, rows: list[list]) -> str:
        """Append after the table on `tab`. Returns the range written, such as `Leads!A5:I5`."""
        body = await self._send("POST", tab, ":append", rows, {"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"})
        return body["updates"]["updatedRange"]

    async def update(self, a1: str, rows: list[list]) -> None:
        await self._send("PUT", a1, "", rows, {"valueInputOption": "RAW"})


def row_of(updated_range: str) -> int:
    m = re.search(r"![A-Z]+(\d+)", updated_range)
    if not m:
        raise SheetsError(f"no row in {updated_range!r}")
    return int(m.group(1))


class LeadSheet:
    """One row per lead. The row number is remembered in the CRM, so a later change rewrites the same row."""

    def __init__(self, sheets: GoogleSheets, crm, tab: str = "Leads"):
        self.sheets, self.crm, self.tab = sheets, crm, tab
        self._lock = asyncio.Lock()
        self._header_written = False

    async def sync(self, lead, next_attempt: str, updated: str) -> None:
        values = [lead.name, lead.company, lead.phone, lead.status, lead.attempts, lead.last_outcome, next_attempt, lead.note, updated]
        async with self._lock:
            if not self._header_written:
                await self.sheets.update(f"{self.tab}!A1:I1", [LEAD_HEADER])
                self._header_written = True
            row = self.crm.sheet_row(lead.id)
            if row is None:
                self.crm.set_sheet_row(lead.id, row_of(await self.sheets.append(self.tab, [values])))
            else:
                await self.sheets.update(f"{self.tab}!A{row}:I{row}", [values])

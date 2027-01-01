"""Make the Google Sheet the setter keeps its lead table in, or print what is on it.

    python scripts/setter_sheet.py create                 # a new spreadsheet with the Leads, FollowUps and DoNotCall tabs; prints its id
    python scripts/setter_sheet.py show <spreadsheet id>  # every row of each tab

Needs SIPCLERK_GOOGLE_TOKEN_FILE: an authorized-user token file with the spreadsheets scope. Put the id in SIPCLERK_SHEET_ID for the setter.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sipclerk.google_token import GoogleToken  # noqa: E402
from sipclerk.outbound.sheets import SHEETS_URL, TAB_HEADERS, GoogleSheets  # noqa: E402


async def main(a: argparse.Namespace) -> int:
    token_file = os.environ.get("SIPCLERK_GOOGLE_TOKEN_FILE", "")
    if not token_file:
        print("SIPCLERK_GOOGLE_TOKEN_FILE is not set")
        return 2
    auth = GoogleToken.from_file(token_file)
    try:
        if a.command == "create":
            async with httpx.AsyncClient(base_url=SHEETS_URL, timeout=20) as http:
                r = await http.post("/v4/spreadsheets", headers={"authorization": f"Bearer {await auth()}"}, json={
                    "properties": {"title": a.title}, "sheets": [{"properties": {"title": tab}} for tab in TAB_HEADERS]})
                r.raise_for_status()
                spreadsheet = r.json()["spreadsheetId"]
            sheets = GoogleSheets(SHEETS_URL, spreadsheet, auth)
            for tab, header in TAB_HEADERS.items():
                await sheets.update(f"{tab}!A1:{chr(ord('A') + len(header) - 1)}1", [header])
            await sheets.close()
            print(spreadsheet)
        else:
            sheets = GoogleSheets(SHEETS_URL, a.spreadsheet, auth)
            for tab in TAB_HEADERS:
                print(f"--- {tab}")
                for row in await sheets.read(tab):
                    print(" | ".join(str(x) for x in row))
            await sheets.close()
    finally:
        await auth.close()
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("create").add_argument("--title", default="sipclerk setter leads")
    sub.add_parser("show").add_argument("spreadsheet")
    raise SystemExit(asyncio.run(main(p.parse_args())))

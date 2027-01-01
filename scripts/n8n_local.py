"""Run n8n on this machine with the workflow in n8n/call_outcomes.json imported and published.

    python scripts/n8n_local.py                      # uses `npx -y n8n@2.50.20`
    N8N_BIN=path/to/n8n/bin/n8n python scripts/n8n_local.py

n8n keeps its database under scratch/n8n (git ignored). It listens on 127.0.0.1:5678 only, with telemetry, version checks and templates off.

The workflow file carries no header values: its sheet requests name an n8n credential, which is made here for the local sheet stand-in.

    python scripts/n8n_local.py --sheet-id <id>          # the rows go to a real spreadsheet instead (SIPCLERK_GOOGLE_TOKEN_FILE)

That writes a Google access token into the credential, which lasts an hour: enough for a trial run. A deployment uses n8n's own Google
credential.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / "n8n" / "call_outcomes.json"
WORKFLOW_ID = "sipclerkOutcomes"  # the id inside the JSON file
VERSION = "2.50.20"
CREDENTIAL_ID = "sipclerkSheetAuth"  # named by the sheet nodes in the workflow
STANDIN_WORD = "local-stand-in"  # what the sheet stand-in accepts (sipclerk/outbound/standin/sheets.py); it opens nothing else


STANDIN_SHEET = "http://127.0.0.1:8802/v4/spreadsheets/local-campaign-sheet/"


def credential(word: str = STANDIN_WORD) -> list[dict]:
    return [{"id": CREDENTIAL_ID, "name": "Sheet access", "type": "httpHeaderAuth", "data": {"name": "Authorization", "value": f"Bearer {word}"}}]


def real_sheet(data: Path, sheet_id: str) -> tuple[Path, str]:
    """The workflow pointed at a real spreadsheet, and an access token for it."""
    sys.path.insert(0, str(ROOT))
    from sipclerk.google_token import GoogleToken

    async def token() -> str:
        auth = GoogleToken.from_file(os.environ["SIPCLERK_GOOGLE_TOKEN_FILE"])
        try:
            return await auth()
        finally:
            await auth.close()

    text = WORKFLOW.read_text(encoding="utf-8")
    assert STANDIN_SHEET in text, "the workflow no longer names the stand-in sheet"
    path = data / "call_outcomes_real_sheet.json"
    path.write_text(text.replace(STANDIN_SHEET, f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}/"), encoding="utf-8")
    return path, asyncio.run(token())


def command() -> list[str]:
    binary = os.environ.get("N8N_BIN")
    if binary:
        return [shutil.which("node") or "node", binary]
    return [shutil.which("npx") or "npx", "-y", f"n8n@{VERSION}"]


def environment(data: Path, port: int) -> dict:
    return {**os.environ, "N8N_USER_FOLDER": str(data), "N8N_PORT": str(port), "N8N_LISTEN_ADDRESS": "127.0.0.1",
            "N8N_DIAGNOSTICS_ENABLED": "false", "N8N_VERSION_NOTIFICATIONS_ENABLED": "false", "N8N_TEMPLATES_ENABLED": "false",
            "N8N_PERSONALIZATION_ENABLED": "false", "N8N_HIRING_BANNER_ENABLED": "false", "N8N_SECURE_COOKIE": "false",
            "EXTERNAL_FRONTEND_HOOKS_URLS": "", "N8N_DYNAMIC_BANNERS_ENABLED": "false"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "scratch" / "n8n"))
    ap.add_argument("--port", type=int, default=5678)
    ap.add_argument("--sheet-id", default="")
    a = ap.parse_args()
    data = Path(a.data).resolve()
    data.mkdir(parents=True, exist_ok=True)
    env = environment(data, a.port)
    workflow, word = real_sheet(data, a.sheet_id) if a.sheet_id else (WORKFLOW, STANDIN_WORD)
    credentials = data / "sheet_credential.json"
    credentials.write_text(json.dumps(credential(word)), encoding="utf-8")
    try:  # ten minutes: a first `npx` run downloads n8n before it can do any of them
        for step in (["import:credentials", f"--input={credentials}"], ["import:workflow", f"--input={workflow}"],
                     ["publish:workflow", f"--id={WORKFLOW_ID}"]):
            subprocess.run([*command(), *step], env=env, check=True, timeout=600)
    except subprocess.TimeoutExpired:
        print("n8n did not finish preparing the workflow in 10 minutes", file=sys.stderr)
        return 1
    finally:
        if a.sheet_id:
            credentials.unlink(missing_ok=True)  # it holds a live token, and n8n has its own encrypted copy now
    print(f"starting n8n on http://127.0.0.1:{a.port}", flush=True)
    server = subprocess.Popen([*command(), "start"], env=env)  # a server: it runs until stopped
    try:
        return server.wait()
    except KeyboardInterrupt:
        server.terminate()
        return server.wait(timeout=30)


if __name__ == "__main__":
    sys.exit(main())

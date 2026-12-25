"""Run n8n on this machine with the workflow in n8n/call_outcomes.json imported and published.

    python scripts/n8n_local.py                      # uses `npx -y n8n@2.50.20`
    N8N_BIN=path/to/n8n/bin/n8n python scripts/n8n_local.py

n8n keeps its database under scratch/n8n (git ignored). It listens on 127.0.0.1:5678 only, with telemetry, version checks and templates off.

The workflow file carries no header values: its sheet requests name an n8n credential, which is made here for the local sheet stand-in. For a
real sheet, replace that credential in n8n with a Google one.
"""
from __future__ import annotations

import argparse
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


def credential() -> list[dict]:
    return [{"id": CREDENTIAL_ID, "name": "Sheet access", "type": "httpHeaderAuth",
             "data": {"name": "Authorization", "value": f"Bearer {STANDIN_WORD}"}}]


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
    a = ap.parse_args()
    data = Path(a.data).resolve()
    data.mkdir(parents=True, exist_ok=True)
    env = environment(data, a.port)
    credentials = data / "sheet_credential.json"
    credentials.write_text(json.dumps(credential()), encoding="utf-8")
    try:  # ten minutes: a first `npx` run downloads n8n before it can do any of them
        for step in (["import:credentials", f"--input={credentials}"], ["import:workflow", f"--input={WORKFLOW}"],
                     ["publish:workflow", f"--id={WORKFLOW_ID}"]):
            subprocess.run([*command(), *step], env=env, check=True, timeout=600)
    except subprocess.TimeoutExpired:
        print("n8n did not finish preparing the workflow in 10 minutes", file=sys.stderr)
        return 1
    print(f"starting n8n on http://127.0.0.1:{a.port}", flush=True)
    server = subprocess.Popen([*command(), "start"], env=env)  # a server: it runs until stopped
    try:
        return server.wait()
    except KeyboardInterrupt:
        server.terminate()
        return server.wait(timeout=30)


if __name__ == "__main__":
    sys.exit(main())

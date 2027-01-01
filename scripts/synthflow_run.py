"""One Synthflow-shaped call against `python -m sipclerk synthflow`: availability, a booking, the signed post-call webhook, read back.

    python scripts/synthflow_run.py                          # the local HighLevel stand-in
    python scripts/synthflow_run.py --calendar highlevel     # a real HighLevel sub-account (SIPCLERK_GHL_TOKEN, SIPCLERK_GHL_LOCATION)

The requests are made by this script in Synthflow's documented shape; no Synthflow account is involved. The booked time is cancelled afterwards.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sipclerk.setter import synthflow  # noqa: E402
from sipclerk.setter.highlevel import HighLevel  # noqa: E402


async def cancel_and_read(booking_id: str, contact_id: str, note_id: str) -> tuple[str, str]:
    api = HighLevel(os.environ["SIPCLERK_GHL_TOKEN"], os.environ["SIPCLERK_GHL_LOCATION"])
    try:
        note = await api.note(contact_id, note_id)
        from sipclerk.setter import calendars

        diary = calendars.HighLevelCalendar(api, "", "", 30)
        held = await diary.read(booking_id)
        await diary.cancel(booking_id)
        after = await diary.read(booking_id)
        return f"{held['status']} at {held['start']}, then {after['status']}", note
    finally:
        await api.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--calendar", default="standin", choices=["standin", "highlevel"])
    ap.add_argument("--port", type=int, default=8805)
    ap.add_argument("--out", help="write the record of the run to this markdown file")
    a = ap.parse_args()
    secret, token = secrets.token_hex(16), secrets.token_hex(16)
    stop = ROOT / "scratch" / "synthflow-stop"
    stop.parent.mkdir(exist_ok=True)
    stop.unlink(missing_ok=True)
    server = subprocess.Popen([sys.executable, "-m", "sipclerk", "synthflow", "--calendar", a.calendar, "--port", str(a.port),
                               "--data-dir", str(ROOT / "scratch" / f"synthflow-{secrets.token_hex(4)}"), "--stop-file", str(stop)],
                              cwd=ROOT, env={**os.environ, "SYNTHFLOW_WEBHOOK_SECRET": secret, "SYNTHFLOW_ACTION_TOKEN": token})
    lines = []
    try:
        http = httpx.Client(base_url=f"http://127.0.0.1:{a.port}", timeout=60.0)
        auth = {"Authorization": f"Bearer {token}"}
        call_id = f"run-{secrets.token_hex(6)}"
        for _ in range(100):
            try:
                slots = http.post("/synthflow/availability", json={"call_id": call_id}, headers=auth).json()["slots"]
                break
            except httpx.TransportError:
                if server.poll() is not None:
                    return 1
                time.sleep(0.3)
        else:
            return 1
        lines.append(f"- free times offered: {', '.join(slots)}")
        booked = http.post("/synthflow/book", headers=auth, json={"call_id": call_id, "start": slots[-1], "name": "Maria Lopez",
                                                                   "phone": "+15550200111", "company": "Harbor Dental"}).json()
        lines.append(f"- booked: {booked}")
        payload = {"status": "completed", "lead": {"name": "Maria Lopez", "phone_number": "+15550200111"},
                   "call": {"call_id": call_id, "end_call_reason": "agent_goodbye",
                            "transcript": "bot: I have a time tomorrow. Does that work?\nhuman: Yes, book it."},
                   "executed_actions": {"extract_info_budget": {"action_type": "extract_info_action_type",
                                                                "return_value": {"monthly budget": "2000"}}}}
        signed = {"HTTP_SYNTHFLOW_SIGNATURE": synthflow.sign(secret, call_id.encode())}
        refused = http.post("/synthflow/post-call", json=payload, headers={"HTTP_SYNTHFLOW_SIGNATURE": "wrong"}).status_code
        filed = http.post("/synthflow/post-call", json=payload, headers=signed).json()
        again = http.post("/synthflow/post-call", json=payload, headers=signed).json()
        lines.append(f"- post call with a wrong signature: {refused}; signed: filed {filed.get('filed')}; sent again: already {again.get('already')}")
        if a.calendar == "highlevel" and booked.get("booked"):
            appointment, note = asyncio.run(cancel_and_read(booked["id"], filed["contact_id"], filed["note_id"]))
            lines.append(f"- the appointment read back from HighLevel: {appointment}")
            lines.append("\nThe note read back from HighLevel:\n\n" + "\n".join("    " + line for line in note.splitlines()))
    finally:
        stop.touch()
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            server.kill()
        stop.unlink(missing_ok=True)
    text = "\n".join(lines) + "\n"
    sys.stdout.write(text)
    if a.out:
        where = "a real HighLevel developer sandbox" if a.calendar == "highlevel" else "the local HighLevel stand-in"
        Path(a.out).write_text(f"# The Synthflow backend, one run\n\n`scripts/synthflow_run.py` against {where}. The requests are made by the "
                               f"script in Synthflow's documented shape; no Synthflow account is involved.\n\n{text}", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

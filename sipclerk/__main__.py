"""Command line for the stored calls.

    python -m sipclerk qa fixtures --data-dir scratch/qa-data        file the scripted callers and the planted bad calls through the encrypted store
    python -m sipclerk qa score --data-dir scratch/qa-data --out scratch/qa-out [--strict]
                                                                     score every stored call against qa/rubric.yaml: JSON per call, a CSV and a text report
    python -m sipclerk after-hours --out docs/after-hours-run.txt    take the scripted callers with the office closed and show what the line did
    python -m sipclerk dialer [--demo] [--clock 2026-12-29T10:00]    run the outbound dialer and its dashboard against the local stand-ins
    python -m sipclerk setter [--calendar highlevel] [--clock ...]   run the appointment setter: answers the inbound number and dials leads
    python -m sipclerk setter --carrier twilio --public-url https://...     the same, with Twilio carrying the phone calls
    python -m sipclerk synthflow [--calendar highlevel] [--port 8805]       serve a Synthflow agent's actions and post-call webhook

The at-rest key is the lab key (`SIPCLERK_MASTER_KEY`, or the one in `.secrets/`); it is never printed.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _open(data_dir: Path, tenants_dir: Path):
    from sipclerk.server import master_key_from_env
    from sipclerk.store import TenantStore
    from sipclerk.tenants import TenantRegistry

    registry = TenantRegistry.from_dir(tenants_dir)
    return registry, TenantStore(data_dir, registry, master_key_from_env())


def cmd_fixtures(a: argparse.Namespace) -> int:
    from sipclerk import qa_fixtures

    registry, store = _open(Path(a.data_dir), Path(a.tenants_dir))
    store.clock = lambda: qa_fixtures.STORED_AT
    n = qa_fixtures.build_fixtures(store, registry)
    print(f"filed {n['scripted']} scripted calls and {n['planted']} planted bad calls under {a.data_dir}")
    return 0


def cmd_score(a: argparse.Namespace) -> int:
    from sipclerk import qa

    rubric, digest = qa.load_rubric(Path(a.rubric))
    registry, store = _open(Path(a.data_dir), Path(a.tenants_dir))
    cards = qa.score_store(store, registry, rubric, digest, tenant=a.tenant, call=a.call)
    paths = qa.write_reports(cards, rubric, Path(a.out))
    sys.stdout.write(qa.report_text(cards, rubric))
    print(f"wrote {len(cards)} scorecards to {paths['scorecards']}, {paths['csv'].name} and {paths['text'].name} in {a.out}")
    return 1 if a.strict and any(c.result != "PASS" for c in cards) else 0


def cmd_after_hours(a: argparse.Namespace) -> int:
    from sipclerk import after_hours_demo

    text = after_hours_demo.run(Path(a.tenants_dir))
    sys.stdout.write(text)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(text, encoding="utf-8")
    return 0


def cmd_dialer(a: argparse.Namespace) -> int:
    import asyncio
    import logging
    import signal
    from datetime import datetime

    from sipclerk.outbound import app

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    async def go() -> None:
        stop = asyncio.Event()
        for sig in (signal.SIGINT, getattr(signal, "SIGBREAK", signal.SIGTERM)):
            signal.signal(sig, lambda *_: stop.set())
        if a.stop_file:  # for a script that drives a run: creating this file ends it cleanly
            async def watch() -> None:
                while not Path(a.stop_file).exists():
                    await asyncio.sleep(0.5)
                stop.set()
            watcher = asyncio.get_running_loop().create_task(watch())
        await app.run(demo=a.demo, clock=datetime.fromisoformat(a.clock) if a.clock else None, data_dir=Path(a.data_dir), n8n_url=a.n8n_url,
                      stop=stop, audio_out=Path(a.audio_out) if a.audio_out else None)
        if a.stop_file:
            watcher.cancel()

    asyncio.run(go())
    return 0


def cmd_setter(a: argparse.Namespace) -> int:
    import asyncio
    import logging
    import signal
    from datetime import datetime

    from sipclerk.outbound.groq import Groq
    from sipclerk.setter import app
    from sipclerk.voice.llm import Llm

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    async def go() -> None:
        stop = asyncio.Event()
        for sig in (signal.SIGINT, getattr(signal, "SIGBREAK", signal.SIGTERM)):
            signal.signal(sig, lambda *_: stop.set())
        await app.run(stop=stop, data_dir=Path(a.data_dir), calendar=a.calendar, demo=a.demo, n8n_url=a.n8n_url, voice=a.voice,
                      carrier=a.carrier, public_url=a.public_url, reader={"local": Llm, "groq": Groq, "": lambda: None}[a.llm](),
                      clock=datetime.fromisoformat(a.clock) if a.clock else None)

    asyncio.run(go())
    return 0


def cmd_synthflow(a: argparse.Namespace) -> int:
    import asyncio
    import logging
    import os

    from sipclerk.setter import synthflow

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    secret, token = os.environ.get("SYNTHFLOW_WEBHOOK_SECRET", ""), os.environ.get("SYNTHFLOW_ACTION_TOKEN", "")
    if not secret or not token:
        print("SYNTHFLOW_WEBHOOK_SECRET and SYNTHFLOW_ACTION_TOKEN are needed", file=sys.stderr)
        return 2
    asyncio.run(synthflow.run(calendar=a.calendar, port=a.port, data_dir=Path(a.data_dir), secret=secret, action_token=token,
                              stop_file=Path(a.stop_file) if a.stop_file else None))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sipclerk")
    sub = ap.add_subparsers(dest="group", required=True)
    d = sub.add_parser("dialer", help="the outbound dialer and its dashboard, with local stand-ins for the carrier, the people and the sheet")
    d.add_argument("--data-dir", default=str(ROOT / "scratch" / "dialer"))
    d.add_argument("--demo", action="store_true", help="short retry delays, so retries happen within one run")
    d.add_argument("--clock", help="start the campaign clock at this local time, e.g. 2026-12-29T10:00")
    d.add_argument("--n8n-url", default="http://127.0.0.1:5678/webhook/call-outcome")
    d.add_argument("--audio-out", help="write the call audio of the whole run to this WAV when the dialer stops")
    d.add_argument("--stop-file", help=argparse.SUPPRESS)
    d.set_defaults(fn=cmd_dialer)
    s = sub.add_parser("setter", help="the appointment setter: inbound and outbound calls, booked on a calendar and filed in a CRM")
    s.add_argument("--data-dir", default=str(ROOT / "scratch" / "setter"))
    s.add_argument("--calendar", default="standin", choices=["standin", "highlevel", "google", "calendly"])
    s.add_argument("--demo", action="store_true", help="short retry delays, so retries happen within one run")
    s.add_argument("--clock", help="start the campaign clock at this local time, e.g. 2026-12-29T10:00")
    s.add_argument("--n8n-url", default="", help="send each finished call to this n8n webhook")
    s.add_argument("--carrier", default="standin", choices=["standin", "twilio", "signalwire"],
                   help="with --public-url: twilio needs TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_NUMBER; signalwire needs SIGNALWIRE_SPACE, "
                        "SIGNALWIRE_PROJECT, SIGNALWIRE_TOKEN, SIGNALWIRE_SIGNING_KEY, SIGNALWIRE_NUMBER")
    s.add_argument("--public-url", default="", help="the https address that reaches port 8803 of this machine")
    s.add_argument("--llm", nargs="?", const="local", default="", choices=["local", "groq"],
                   help="ask a language model about replies the rules cannot read: local (Ollama, SIPCLERK_LLM) or groq (GROQ_API_KEY)")
    s.add_argument("--voice", default="", help="the agent's voice: a Kokoro name, or elevenlabs[:voice id] with ELEVENLABS_API_KEY set")
    s.set_defaults(fn=cmd_setter)
    sf = sub.add_parser("synthflow", help="the setter's calendar and CRM behind a Synthflow agent")
    sf.add_argument("--data-dir", default=str(ROOT / "scratch" / "synthflow"))
    sf.add_argument("--calendar", default="standin", choices=["standin", "highlevel"])
    sf.add_argument("--port", type=int, default=8805)
    sf.add_argument("--stop-file", help=argparse.SUPPRESS)
    sf.set_defaults(fn=cmd_synthflow)
    qa_p = sub.add_parser("qa", help="QA scoring of stored calls").add_subparsers(dest="cmd", required=True)
    for name, fn in (("fixtures", cmd_fixtures), ("score", cmd_score)):
        p = qa_p.add_parser(name)
        p.add_argument("--data-dir", required=True)
        p.add_argument("--tenants-dir", default=str(ROOT / "tenants"))
        p.set_defaults(fn=fn)
        if name == "score":
            p.add_argument("--rubric", default=str(ROOT / "qa" / "rubric.yaml"))
            p.add_argument("--out", required=True)
            p.add_argument("--tenant")
            p.add_argument("--call")
            p.add_argument("--strict", action="store_true", help="exit 1 when any call fails")
    p = sub.add_parser("after-hours", help="run the scripted callers with the office closed")
    p.add_argument("--tenants-dir", default=str(ROOT / "tenants"))
    p.add_argument("--out")
    p.set_defaults(fn=cmd_after_hours)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())

"""The scripted callers rung in while the office is closed, on a clock that is moved by hand, with what the line did printed call by call.

Each case names a firm, a scenario from `voice_scripts/scenarios.py`, and the UTC moment the call is placed. The moment is chosen where the firm's own clock
makes it hard: the night the clocks go back, the night before they go forward, a Saturday firm that closes at 13:00, and a call that is still going when the
office closes. Everything is played through the real `IntakeMachine` on the firm's own tenant file, with no audio.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sipclerk import qa_fixtures
from sipclerk.qa_fixtures import AFTER_HOURS_CASES as CASES
from sipclerk.intake.machine import IntakeMachine, Say, StartTransfer
from sipclerk.tenants import TenantRegistry
from voice_scripts.scenarios import BY_NAME


class ManualClock:
    """A clock nobody runs: a test or a demo sets it, and moves it, by hand. Naive UTC, like the line's own `now_fn`."""

    def __init__(self, start: datetime):
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)



def _fmt(local: datetime) -> str:
    return f"{local:%a %Y-%m-%d %H:%M}"


def _show(tenant, sc, utc: datetime, clock: ManualClock | None = None) -> list[str]:
    record, transcript, _ = qa_fixtures.play_scripted(tenant, sc, utc, now_fn=clock)
    zone = ZoneInfo(tenant.config.hours.timezone)
    out = [f"placed {utc:%Y-%m-%d %H:%M} UTC = {_fmt(utc.replace(tzinfo=timezone.utc).astimezone(zone))} at {tenant.config.display_name} ({tenant.config.hours.timezone})"
           f", in_hours={record['in_hours']}"]
    for t in transcript:
        out.append(f"  {t['speaker']:6} {t['text']}")
    out.append(f"  outcome={record['outcome']}, transfer attempted={record['transfer'].get('attempted')}")
    for t in record["tasks"]:
        due = f", due {t['due_at']} UTC = {t['due_local']}" if t.get("due_at") else ""
        out.append(f"  task {t['kind']}: {t['reason']}{due}")
    return out


def run(tenants_dir: Path) -> str:
    registry = TenantRegistry.from_dir(tenants_dir)
    out = ["After hours, scripted callers, a clock set by hand. Sample firms and scripted callers; no audio and no carrier.", ""]
    for n, case in enumerate(CASES, 1):
        sc = BY_NAME[case.scenario]
        tenant = registry.by_did(sc.did)
        out += [f"{n}. {case.title}", f"   {case.note}", *["   " + x for x in _show(tenant, sc, case.utc)], ""]
    out += _straddle(registry)
    return "\n".join(out) + "\n"


def _straddle(registry: TenantRegistry) -> list[str]:
    """A call that starts with the office open and asks for a person after it has closed: the clock is moved by hand between the two."""
    tenant = registry.by_did(BY_NAME["normal_intake"].did)
    clock = ManualClock(datetime(2026, 10, 30, 23, 58))  # Friday 16:58 in Los Angeles, two minutes before the 17:00 close
    m = IntakeMachine(tenant, "straddle", "+14155550199", clock(), now_fn=clock)
    m.begin()
    m.handle_text("Yes, that is fine.")
    out = [f"{len(CASES) + 1}. a call that is still going when the office closes",
           f"   call placed {clock():%Y-%m-%d %H:%M} UTC = Fri 16:58 in Los Angeles, in_hours={m.in_hours}"]
    clock.advance(minutes=4)
    local = tenant.config.hours.local(clock())
    out.append(f"   the clock is moved by hand to {clock():%Y-%m-%d %H:%M} UTC = {_fmt(local)} in Los Angeles; the caller now asks for a person")
    acts = m.handle_text("I want to talk to a person please.")
    out.append(f"   transfer started={any(isinstance(a, StartTransfer) for a in acts)}")
    out += [f"   AGENT  {a.text}" for a in acts if isinstance(a, Say)]
    out += [f"   task {t['kind']}: {t['reason']}, due {t.get('due_at')} UTC = {t.get('due_local')}" for t in m.record()["tasks"]]
    return out

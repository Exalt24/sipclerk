"""The campaign file: the script, the calling hours and the retry rules.

The calling hours apply in each lead's own zone (see `policy`); `calling_hours.timezone` is the operator's clock and the zone for a lead whose
number says nothing.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import time
from pathlib import Path

import yaml

from sipclerk.outbound.policy import RETRY_DISPOSITIONS, Policy
from sipclerk.sip import message as sm

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CAMPAIGN = ROOT / "campaigns" / "lakeside.yaml"
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass(frozen=True)
class Campaign:
    name: str
    business: str
    voice: str
    caller_id: str
    agent_line: str
    policy: Policy
    script: dict
    demo_delays: bool = False
    do_not_call: tuple[str, ...] = ()


def _clock(value: str) -> time:
    h, m = value.split(":")
    return time(int(h), int(m))


def load(path: Path | str = DEFAULT_CAMPAIGN, *, demo: bool = False) -> Campaign:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    rules = {**raw, **(raw.get("demo", {}) if demo else {})}
    retry = {**raw["retry_seconds"], **rules["retry_seconds"]}
    missing = [d for d in RETRY_DISPOSITIONS if d not in retry]
    if missing:
        raise ValueError(f"retry_seconds is missing {', '.join(missing)}")
    hours = raw["calling_hours"]
    policy = Policy(tz=hours["timezone"], opens=_clock(hours["opens"]), closes=_clock(hours["closes"]),
                    days=tuple(DAY_NAMES.index(d) for d in hours["days"]), max_attempts=int(rules["max_attempts"]),
                    retry_s=tuple((k, int(v)) for k, v in retry.items()))
    return Campaign(raw["campaign"], raw["business"], raw["voice"], sm.caller_number(raw["caller_id"]), sm.caller_number(raw["agent_line"]),
                    policy, {"business": raw["business"], "lines": raw["lines"]}, demo_delays=demo,
                    do_not_call=tuple(sm.caller_number(n) for n in raw.get("do_not_call", ())))


def all_fixed_lines(campaign: Campaign) -> list[str]:
    """The lines with nothing of a lead in them, for rendering ahead of the first call."""
    out = []
    for text in campaign.script["lines"].values():
        if "{" not in text.replace("{business}", ""):
            out.append(text.format(business=campaign.business))
    return out

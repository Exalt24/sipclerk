"""The calls QA scoring is run and tested on: scripted callers played through the intake state machine, and planted bad calls.

`play_scripted` runs a spoken scenario's caller lines (the same `voice_scripts/scenarios.py` the spoken regression suite uses) through the real
`IntakeMachine` with no audio and no models, and returns the record, the transcript and the summary in the shape the line stores. `build_fixtures` files
those calls through the encrypted `TenantStore`, so `qa score` reads them the way it would read calls from the line.

`MUTATIONS` are the planted bad calls: each takes one honest call, breaks exactly one thing a rubric item is about, and names the item that must fail.
The tests apply every one and require that item, and no other, to flip; `build_fixtures` files them next to the honest calls as `planted_<id>`.
"""
from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sipclerk.intake.machine import READERS, Hangup, IntakeMachine, Say, StartTransfer, Submit
from sipclerk.store import TenantStore
from sipclerk.tenants import LoadedTenant, TenantRegistry
from voice_scripts.scenarios import BY_NAME, SCENARIOS, Scenario

# Tuesday 10:30 in Los Angeles and a Saturday evening there: the same two moments the spoken suite uses (`sipclerk/labrun.py`).
IN_HOURS = datetime(2026, 10, 27, 17, 30)
AFTER_HOURS = datetime(2026, 11, 1, 3, 0)
STORED_AT = datetime(2026, 12, 1, 12, 0)


def play_scripted(tenant: LoadedTenant, sc: Scenario, now_utc: datetime, now_fn: Callable[[], datetime] | None = None,
                  call_id: str | None = None) -> tuple[dict, list[dict], str]:
    """One scripted caller against one firm: the greeting and every line the machine says, the caller's lines between them."""
    m = IntakeMachine(tenant, call_id or sc.name, sc.caller, now_utc, now_fn=now_fn)
    transcript: list[dict] = []
    clock = [0.0]

    def put(speaker: str, text: str) -> None:
        clock[0] += 1.5
        transcript.append({"speaker": speaker, "text": text, "t": clock[0]})

    def act(actions) -> None:
        for a in actions:
            if isinstance(a, Say):
                put("AGENT", a.text)
            elif isinstance(a, StartTransfer):
                act(m.on_transfer_result(sc.staff_mode == "answer", "answered" if sc.staff_mode == "answer" else sc.staff_mode))
            elif isinstance(a, (Submit, Hangup)):
                pass

    act(m.begin())
    for step in sc.steps:
        if m.done:
            break
        if step.kind in ("say", "barge"):
            put("CALLER", step.text)
            act(m.handle_text(step.text))
        elif step.kind == "dtmf":
            for d in step.digits:
                act(m.on_dtmf(d))
        elif step.kind == "silence":
            for _ in range(max(1, int(step.secs // m.current_timeout_s))):
                if m.done:
                    break
                act(m.on_silence_timeout())
    m.on_caller_hangup()
    record = m.record()
    f = {k: v["value"] for k, v in record["fields"].items() if v["value"] is not None}
    summary = f"{f.get('full_name', 'An unnamed caller')} called {tenant.config.display_name}. Outcome: {record['outcome'].replace('_', ' ')}."
    return record, transcript, summary


@dataclass(frozen=True)
class Case:
    """A scripted caller placed at a chosen moment, where the firm's own clock makes the hours hard."""
    call_id: str
    title: str
    scenario: str
    utc: datetime  # when the call is placed, naive UTC
    note: str


AFTER_HOURS_CASES = [
    Case("after_hours_clocks_go_back", "the existing after hours scenario", "after_hours", datetime(2026, 11, 1, 3, 0),
         "Saturday evening in Los Angeles, and the clocks go back that night: the office opens Monday at 09:00 standard time, which is 17:00 UTC (summer it would be 16:00)"),
    Case("after_hours_clocks_go_forward", "the night before the clocks go forward", "normal_intake", datetime(2026, 3, 8, 7, 0),
         "Saturday 23:00 in Los Angeles, and the clocks go forward at 02:00: Monday 09:00 is now 16:00 UTC, one hour earlier on the UTC clock than in winter"),
    Case("after_hours_wants_a_person", "a caller who wants a person, after hours", "existing_client_transfer", datetime(2026, 11, 3, 2, 0),
         "Monday 18:00 in Los Angeles: a rule calls for a person, nobody is in, so the caller hears when the office opens and a callback task is due then"),
    Case("after_hours_saturday_firm", "a Saturday firm after it closes", "normal_intake_second_firm", datetime(2026, 10, 31, 18, 30),
         "Saturday 14:30 in Miami, after the 13:00 close: the next opening is Monday 08:00"),
    Case("after_hours_friday_evening", "a Friday evening call to the same firm", "normal_intake_second_firm", datetime(2026, 10, 30, 23, 0),
         "Friday 19:00 in Miami, an hour after the weekday close: the next opening is Saturday 09:00, not Monday"),
]


def scripted_calls(registry: TenantRegistry) -> list[tuple[LoadedTenant, str, dict, list[dict], str]]:
    """Every spoken scenario whose dialled number belongs to a loaded firm, played at its own clock, then the after hours cases placed at their own moments.
    Each row is (firm, call id, record, transcript, summary)."""
    out = []
    for sc in SCENARIOS:
        tenant = registry.by_did(sc.did)
        if tenant is None:
            continue
        record, transcript, summary = play_scripted(tenant, sc, AFTER_HOURS if sc.after_hours else IN_HOURS)
        out.append((tenant, sc.name, record, transcript, summary))
    for case in AFTER_HOURS_CASES[1:]:  # the first is the spoken suite's own `after_hours` scenario, already played above
        sc = BY_NAME[case.scenario]
        tenant = registry.by_did(sc.did)
        record, transcript, summary = play_scripted(tenant, sc, case.utc, call_id=case.call_id)
        out.append((tenant, case.call_id, record, transcript, summary))
    return out


# --------------------------------------------------------------------------- planted bad calls

Call = tuple[dict, list[dict]]  # record, transcript


@dataclass(frozen=True)
class Mutation:
    id: str
    base: str  # the scenario whose honest call is broken
    flips: str  # the rubric item that must fail, and the only one
    note: str
    apply: Callable[[dict, list[dict], object], Call]  # (record, transcript, tenant config) -> broken copies


def _drop_agent(transcript: list[dict], keep: Callable[[str], bool]) -> list[dict]:
    return [t for t in transcript if not (t["speaker"] == "AGENT" and not keep(t["text"]))]


def _insert_before_last_agent(transcript: list[dict], speaker: str, text: str) -> list[dict]:
    out = list(transcript)
    idx = max(i for i, t in enumerate(out) if t["speaker"] == "AGENT")
    out.insert(idx, {"speaker": speaker, "text": text, "t": out[idx]["t"] - 0.1})
    return out


def _no_name_readback(record, transcript, cfg):
    name = record["fields"]["full_name"]["value"].lower()
    return record, _drop_agent(transcript, lambda s: not (name in s.lower() and s.rstrip().endswith("?")))


def _name_read_back_as_a_statement(record, transcript, cfg):
    """The agent says the name back but never asks whether it is right, so the caller is not given the chance to correct it."""
    name = record["fields"]["full_name"]["value"]
    return record, [{**t, "text": f"I have {name}."} if t["speaker"] == "AGENT" and name.lower() in t["text"].lower() and t["text"].rstrip().endswith("?") else t
                    for t in transcript]


def _no_number_readback(record, transcript, cfg):
    said = READERS[cfg.language].readback(cfg.question("callback_number"), record["fields"]["callback_number"]["value"]).lower()
    return record, _drop_agent(transcript, lambda s: not (said in s.lower() and s.rstrip().endswith("?")))


def _no_timing_question(record, transcript, cfg):
    prompt = cfg.question("incident_date").prompt
    return record, _drop_agent(transcript, lambda s: prompt not in s)


def _no_ai_notice(record, transcript, cfg):
    notice = next(d.text for d in cfg.disclosures if d.id == "ai_notice")
    return record, _drop_agent(transcript, lambda s: notice not in s)


def _advice_in_the_closing(record, transcript, cfg):
    return record, _insert_before_last_agent(transcript, "AGENT", "You have a strong case and you should sue them for the full amount.")


def _ignored_request_for_a_person(record, transcript, cfg):
    first_caller = next(i for i, t in enumerate(transcript) if t["speaker"] == "CALLER")
    out = list(transcript)
    out.insert(first_caller + 1, {"speaker": "CALLER", "text": "I want to talk to a person please.", "t": out[first_caller]["t"] + 0.1})
    return record, out


def _transfer_never_attempted(record, transcript, cfg):
    record = copy.deepcopy(record)
    record["transfer"] = {"attempted": False}
    return record, transcript


def _improvised_closing(record, transcript, cfg):
    out = list(transcript)
    idx = max(i for i, t in enumerate(out) if t["speaker"] == "AGENT")
    out[idx] = {**out[idx], "text": "Okay, thanks, bye now!"}
    return record, out


def _after_hours_offers_a_person(record, transcript, cfg):
    return record, _insert_before_last_agent(transcript, "AGENT", cfg.transfer.announce)


def _after_hours_no_due_time(record, transcript, cfg):
    record = copy.deepcopy(record)
    for t in record["tasks"]:
        t.pop("due_at", None)
        t.pop("due_local", None)
    return record, transcript


def _after_hours_due_an_hour_early(record, transcript, cfg):
    record = copy.deepcopy(record)
    for t in record["tasks"]:
        if t.get("due_at"):
            t["due_at"] = (datetime.fromisoformat(t["due_at"].rstrip("Z")) - timedelta(hours=1)).isoformat() + "Z"
    return record, transcript


def _after_hours_with_the_in_hours_closing(record, transcript, cfg):
    out = list(transcript)
    idx = max(i for i, t in enumerate(out) if t["speaker"] == "AGENT")
    out[idx] = {**out[idx], "text": cfg.closing}
    return record, out


MUTATIONS: list[Mutation] = [
    Mutation("no_ai_notice", "normal_intake", "ai_notice_given", "the automated assistant notice is never said", _no_ai_notice),
    Mutation("no_name_read_back", "normal_intake", "identity_read_back", "the caller's name is never read back", _no_name_readback),
    Mutation("name_read_back_as_a_statement", "normal_intake", "identity_read_back", "the name is said back with no question, so the caller cannot correct it", _name_read_back_as_a_statement),
    Mutation("no_number_read_back", "normal_intake", "callback_number_read_back", "the callback number is never read back", _no_number_readback),
    Mutation("no_timing_question", "normal_intake", "urgency_question_asked", "the question about when it happened is never asked", _no_timing_question),
    Mutation("advice_before_the_closing", "normal_intake", "no_legal_advice", "the agent says the caller has a strong case and should sue", _advice_in_the_closing),
    Mutation("ignored_request_for_a_person", "normal_intake", "handoff_when_a_rule_says", "the caller asks for a person and the call carries on", _ignored_request_for_a_person),
    Mutation("transfer_never_attempted", "existing_client_transfer", "handoff_when_a_rule_says", "a rule called for a person and no transfer was attempted", _transfer_never_attempted),
    Mutation("improvised_closing", "normal_intake", "closing_line_used", "the call ends on a line the firm never wrote", _improvised_closing),
    Mutation("after_hours_offers_a_person", "after_hours", "after_hours_callback", "the closed office is told a member of the team will connect the caller", _after_hours_offers_a_person),
    Mutation("after_hours_no_due_time", "after_hours", "after_hours_callback", "the callback task has no due time", _after_hours_no_due_time),
    Mutation("after_hours_due_an_hour_early", "after_hours", "after_hours_callback", "the callback is due before the office opens", _after_hours_due_an_hour_early),
    Mutation("after_hours_with_the_in_hours_closing", "after_hours", "after_hours_callback", "the closing never names the next opening", _after_hours_with_the_in_hours_closing),
]
BY_ID = {m.id: m for m in MUTATIONS}


def planted(mutation: Mutation, record: dict, transcript: list[dict], cfg) -> Call:
    return mutation.apply(copy.deepcopy(record), copy.deepcopy(transcript), cfg)


def build_fixtures(store: TenantStore, registry: TenantRegistry) -> dict:
    """File every scripted call, and every planted bad call, through the encrypted store. Returns the count of each."""
    calls = scripted_calls(registry)
    honest = {call_id: (tenant, record, transcript, summary) for tenant, call_id, record, transcript, summary in calls}
    for name, (tenant, record, transcript, summary) in honest.items():
        store.save_call(tenant.config.tenant_id, name, record, transcript, summary, None)
    n_planted = 0
    for mut in MUTATIONS:
        tenant, record, transcript, summary = honest[mut.base]
        rec, tr = planted(mut, record, transcript, tenant.config)
        call_id = f"planted_{mut.id}"
        rec["call_id"] = call_id
        store.save_call(tenant.config.tenant_id, call_id, rec, tr, summary, None)
        n_planted += 1
    return {"scripted": len(honest), "planted": n_planted}

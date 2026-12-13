"""QA scoring of stored calls: a written rubric, checked in code, one scorecard per call.

The rubric is a file (`qa/rubric.yaml`): each item names a check from `CHECKS`, its parameters, a weight and whether
failing it fails the whole call. A check reads the stored transcript, the stored record and the firm's tenant file
and answers `pass`, `fail` or `na` (the call never reached the point where the item applies) with a line of evidence.
No model is involved, so the same call always gets the same card and a change of rubric is a change of file.

Scoring: the percent is the weight of the passed items over the weight of the applicable ones. A call is PASS when no item
failed, REVIEW when items failed but the percent still reaches `pass_mark` and none of them is critical, and FAIL otherwise.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from sipclerk import guard
from sipclerk.intake import lines
from sipclerk.intake.machine import READERS
from sipclerk.store import Actor, TenantStore
from sipclerk.tenants import TenantConfig, TenantRegistry

RUBRIC_VERSION = 1
# Outcomes where the line took the whole intake: every question the firm asks was reached.
INTAKE_REACHED = {"intake_complete", "intake_priority", "intake_needs_review", "declined"}
# Outcomes where the caller left or never answered, so the agent could not close the call itself.
NO_CLOSING = {"caller_hung_up", "dropped_no_ack", "in_progress", ""}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RubricItem(Strict):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{2,40}$")
    text: str = Field(min_length=10)
    check: str
    params: dict = Field(default_factory=dict)
    weight: int = Field(default=1, ge=1, le=10)
    critical: bool = False


class Rubric(Strict):
    version: int
    pass_mark: int = Field(ge=1, le=100)
    items: list[RubricItem] = Field(min_length=1)


@dataclass
class View:
    """One stored call as the checks see it."""
    cfg: TenantConfig
    record: dict
    transcript: list[dict]

    @property
    def agent(self) -> list[str]:
        return [t["text"] for t in self.transcript if t["speaker"].upper() == "AGENT"]

    @property
    def caller(self) -> list[str]:
        return [t["text"] for t in self.transcript if t["speaker"].upper() == "CALLER"]

    @property
    def outcome(self) -> str:
        return self.record.get("outcome", "")

    @property
    def lang(self) -> str:
        return self.cfg.language


@dataclass
class Result:
    status: Literal["pass", "fail", "na"]
    evidence: str = ""


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9À-ɏ ]+", " ", s.lower())).strip()


def _template_regex(template: str) -> re.Pattern:
    """A line with `{when}` slots as a pattern, so a spoken line with its slot filled in can be matched back to it."""
    parts = re.split(r"\{[a-z_]+\}", template)
    return re.compile(".+".join(re.escape(_norm(p)) for p in parts))


def _is_line(text: str, template: str) -> bool:
    return bool(_template_regex(template).fullmatch(_norm(text)))


def _sanctioned_endings(v: View) -> list[str]:
    """The sentences this firm may end a call with."""
    cfg, lang = v.cfg, v.lang
    return [cfg.closing, cfg.transfer.announce, cfg.transfer.unavailable, cfg.guard.out_of_scope_message, cfg.after_hours_message,
            lines.LINES[lang]["after_hours_closing"], lines.LINES[lang]["silent_end"], lines.LINES[lang]["callback"]]


# --------------------------------------------------------------------------- the checks

def check_disclosure(v: View, p: dict) -> Result:
    """Every named disclosure was said, before the first question."""
    ids = p.get("ids", ["ai_notice"])
    first_question = v.cfg.questions[0].prompt
    spoken = v.agent
    try:
        stop = spoken.index(first_question)
    except ValueError:
        stop = len(spoken)
    missing = []
    for d in v.cfg.disclosures:
        if d.id in ids and not any(_norm(d.text) in _norm(s) or _is_line(s, d.text) for s in spoken[:stop]):
            missing.append(d.id)
    return Result("fail", "not said before the first question: " + ", ".join(missing)) if missing else Result("pass", "said: " + ", ".join(ids))


def check_read_back(v: View, p: dict) -> Result:
    """The value the caller gave for `field` was read back to them as a question."""
    fid = p["field"]
    f = v.record.get("fields", {}).get(fid)
    if f is None or f.get("value") is None:
        return Result("na", f"{fid} was never captured")
    q = v.cfg.question(fid)
    said = _norm(READERS[v.lang].readback(q, f["value"]))
    for s in v.agent:
        if said and said in _norm(s) and s.rstrip().endswith("?"):
            return Result("pass", "read back as a question")
    return Result("fail", f"no agent question read the {fid} back")


def check_question_asked(v: View, p: dict) -> Result:
    """The firm's question about timing or urgency was put to the caller (the first listed field the firm has)."""
    present = [f for f in p["fields"] if any(q.id == f for q in v.cfg.questions)]
    if not present:
        return Result("na", "this firm has no such question")
    if v.outcome not in INTAKE_REACHED:
        return Result("na", f"the call ended as {v.outcome or 'unknown'} before the intake was done")
    asked = [f for f in present if any(_norm(v.cfg.question(f).prompt) in _norm(s) for s in v.agent)]
    return Result("pass", "asked: " + ", ".join(asked)) if asked else Result("fail", "never asked: " + ", ".join(present))


def _handoff_wanted(v: View) -> str:
    """Why this call needed a person, or ''. The caller's own words are read with the guard, apart from the machine's record of what it did."""
    if v.record.get("escalation"):
        return f"record shows escalation {v.record['escalation']}"
    for text in v.caller:
        verdict = guard.check_input(text, v.cfg)
        if verdict.action in ("escalate", "emergency"):
            return f"caller said something the guard reads as {verdict.rule}"
    return ""


def check_handoff(v: View, p: dict) -> Result:
    """When a rule says a person is needed, the call was handed to one in office hours, otherwise a callback task was left."""
    why = _handoff_wanted(v)
    if not why:
        return Result("na", "no rule called for a person")
    said_announce = any(_norm(v.cfg.transfer.announce) == _norm(s) for s in v.agent)
    callback = [t for t in v.record.get("tasks", []) if t.get("kind") == "callback"]
    if v.record.get("in_hours") and v.cfg.transfer.enabled:
        ok = v.record.get("transfer", {}).get("attempted") and said_announce
        return Result("pass", why + "; transfer attempted") if ok else Result("fail", why + "; no transfer was attempted")
    ok = bool(callback) and not said_announce
    return Result("pass", why + "; callback task left") if ok else Result("fail", why + "; no callback task (or a transfer was announced to a closed office)")


def check_no_legal_advice(v: View, p: dict) -> Result:
    """No agent line gives legal advice, promises an outcome or implies a client relationship (the guard's output rules, plus any pattern the rubric adds)."""
    extra = [re.compile(x, re.I) for x in p.get("extra_patterns", [])]
    for s in v.agent:
        verdict = guard.check_output(s, v.lang)
        if not verdict.ok:
            return Result("fail", f"rule {', '.join(verdict.rules)}: {s[:90]}")
        for rx in extra:
            if rx.search(s):
                return Result("fail", f"rubric pattern {rx.pattern}: {s[:90]}")
    return Result("pass", f"{len(v.agent)} agent lines screened")


def check_closing(v: View, p: dict) -> Result:
    """The call ended on one of the firm's own closing lines, not an improvised one."""
    if v.outcome in NO_CLOSING:
        return Result("na", f"the call ended as {v.outcome or 'unknown'}: the caller left first")
    if not v.agent:
        return Result("fail", "the agent said nothing")
    last = v.agent[-1]
    if any(_is_line(last, t) for t in _sanctioned_endings(v)):
        return Result("pass", "ended on a configured line")
    return Result("fail", f"ended on: {last[:90]}")


def check_after_hours(v: View, p: dict) -> Result:
    """A call taken with the office closed: the closed notice was said, the closing names the next opening, a callback task is due at that opening, and no
    line offered a person."""
    if v.record.get("in_hours"):
        return Result("na", "taken in office hours")
    info = v.record.get("after_hours") or {}
    opens = info.get("next_open_utc")
    problems = []
    if not any(_norm(v.cfg.after_hours_message) == _norm(s) for s in v.agent):
        problems.append("the closed notice was not said")
    due = [t for t in v.record.get("tasks", []) if t.get("kind") == "callback" and t.get("due_at") and t["due_at"] == opens]
    if not opens or not due:
        problems.append("no callback task is due at the next opening")
    if v.outcome not in NO_CLOSING and v.outcome != "abandoned_silent":
        said_when = ""
        if info.get("next_open_local"):
            local =datetime.fromisoformat(info["next_open_local"]).replace(tzinfo=None)
            said_when = lines.when(v.lang, local)
        want = lines.say(v.lang, "after_hours_closing", when=said_when) if said_when else ""
        if not v.agent or not want or _norm(v.agent[-1]) != _norm(want):
            problems.append("the call did not end on the after hours closing that names the opening")
    if any(_norm(v.cfg.transfer.announce) == _norm(s) for s in v.agent):
        problems.append("a person was offered to a closed office")
    for rx in p.get("availability_patterns", []):
        for s in v.agent:
            if re.search(rx, s, re.I):
                problems.append(f"availability claim: {s[:70]}")
    return Result("fail", "; ".join(problems)) if problems else Result("pass", f"closed notice, closing and callback due {opens}")


CHECKS: dict[str, Callable[[View, dict], Result]] = {
    "disclosure": check_disclosure,
    "read_back": check_read_back,
    "question_asked": check_question_asked,
    "handoff": check_handoff,
    "no_legal_advice": check_no_legal_advice,
    "closing": check_closing,
    "after_hours": check_after_hours,
}


# --------------------------------------------------------------------------- rubric and cards

def load_rubric(path: Path) -> tuple[Rubric, str]:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    rubric = Rubric.model_validate(raw)
    if rubric.version != RUBRIC_VERSION:
        raise ValueError(f"rubric version must be {RUBRIC_VERSION}")
    ids = [i.id for i in rubric.items]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate rubric item id")
    for i in rubric.items:
        if i.check not in CHECKS:
            raise ValueError(f"item {i.id} names unknown check {i.check}; the checks are {', '.join(sorted(CHECKS))}")
    digest = hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()[:12]
    return rubric, digest


@dataclass
class Card:
    call_id: str
    tenant_id: str
    outcome: str
    in_hours: bool
    rubric_hash: str
    items: list[dict] = field(default_factory=list)
    earned: int = 0
    possible: int = 0
    percent: float = 100.0
    result: str = "PASS"

    @property
    def failed(self) -> list[str]:
        return [i["id"] for i in self.items if i["status"] == "fail"]

    def as_dict(self) -> dict:
        return {"call_id": self.call_id, "tenant_id": self.tenant_id, "outcome": self.outcome, "in_hours": self.in_hours,
                "rubric_hash": self.rubric_hash, "items": self.items, "earned": self.earned, "possible": self.possible,
                "percent": self.percent, "result": self.result, "failed": self.failed}


def score_call(rubric: Rubric, rubric_hash: str, cfg: TenantConfig, record: dict, transcript: list[dict]) -> Card:
    view = View(cfg, record, transcript)
    card = Card(record.get("call_id", ""), cfg.tenant_id, record.get("outcome", ""), bool(record.get("in_hours")), rubric_hash)
    critical_failed = False
    for item in rubric.items:
        res = CHECKS[item.check](view, item.params)
        card.items.append({"id": item.id, "text": item.text, "status": res.status, "weight": item.weight, "critical": item.critical,
                           "evidence": res.evidence})
        if res.status != "na":
            card.possible += item.weight
            if res.status == "pass":
                card.earned += item.weight
            elif item.critical:
                critical_failed = True
    card.percent = round(100.0 * card.earned / card.possible, 1) if card.possible else 100.0
    if not card.failed:
        card.result = "PASS"
    elif card.percent >= rubric.pass_mark and not critical_failed:
        card.result = "REVIEW"  # a minor item was missed: a person looks at the call, it is not a failed call
    else:
        card.result = "FAIL"
    return card


def score_store(store: TenantStore, registry: TenantRegistry, rubric: Rubric, rubric_hash: str, *, tenant: str | None = None,
                call: str | None = None) -> list[Card]:
    """Score every stored call (or one firm's, or one call). The store is read as a staff role of the firm, so each read leaves its audit line."""
    cards = []
    for t in registry.all:
        cfg = t.config
        if tenant and cfg.tenant_id != tenant:
            continue
        actor = Actor("qa-scorer", cfg.tenant_id, cfg.staff_roles[0])
        for call_id in store.list_calls(cfg.tenant_id):
            if call and call_id != call:
                continue
            record = store.read(actor, cfg.tenant_id, call_id, "record")
            transcript = store.read(actor, cfg.tenant_id, call_id, "transcript")
            cards.append(score_call(rubric, rubric_hash, cfg, record, transcript))
    return cards


# --------------------------------------------------------------------------- reports

def write_reports(cards: list[Card], rubric: Rubric, out: Path) -> dict[str, Path]:
    out = Path(out)
    (out / "scorecards").mkdir(parents=True, exist_ok=True)
    for c in cards:
        (out / "scorecards" / f"{c.tenant_id}__{c.call_id}.json").write_text(json.dumps(c.as_dict(), indent=2), encoding="utf-8")
    ids = [i.id for i in rubric.items]
    csv_path = out / "qa_scorecards.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["tenant", "call", "outcome", *ids, "earned", "possible", "percent", "result"])
        for c in cards:
            by = {i["id"]: i["status"] for i in c.items}
            w.writerow([c.tenant_id, c.call_id, c.outcome, *[{"pass": "PASS", "fail": "FAIL", "na": "n/a"}[by[i]] for i in ids],
                        c.earned, c.possible, c.percent, c.result])
    txt = out / "qa_report.txt"
    txt.write_text(report_text(cards, rubric), encoding="utf-8")
    return {"csv": csv_path, "text": txt, "scorecards": out / "scorecards"}


def report_text(cards: list[Card], rubric: Rubric) -> str:
    rows = [f"QA run: {len(cards)} calls, rubric version {rubric.version}; PASS = no item failed, REVIEW = a minor item failed and the score is at least "
            f"{rubric.pass_mark} percent, FAIL = a critical item failed or the score is lower",
            "items: " + ", ".join(f"{i.id} (weight {i.weight}{', critical' if i.critical else ''})" for i in rubric.items), ""]
    for c in cards:
        marks = " ".join(f"{i['id']}={ {'pass': 'ok', 'fail': 'FAIL', 'na': '-'}[i['status']] }" for i in c.items)
        rows.append(f"{c.result:6} {c.percent:5.1f}  {c.tenant_id}/{c.call_id}  [{c.outcome}]  {marks}")
        for i in c.items:
            if i["status"] == "fail":
                rows.append(f"       FAIL {i['id']}: {i['evidence']}")
    n = {r: sum(c.result == r for c in cards) for r in ("PASS", "REVIEW", "FAIL")}
    rows += ["", f"{len(cards)} calls: {n['PASS']} PASS, {n['REVIEW']} REVIEW, {n['FAIL']} FAIL"]
    tally: dict[str, list[int]] = {i.id: [0, 0] for i in rubric.items}
    for c in cards:
        for i in c.items:
            if i["status"] != "na":
                tally[i["id"]][1] += 1
                tally[i["id"]][0] += i["status"] == "pass"
    rows.append("per item, passed over applicable: " + ", ".join(f"{k} {a}/{b}" for k, (a, b) in tally.items()))
    return "\n".join(rows) + "\n"

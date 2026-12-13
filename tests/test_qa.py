"""QA scoring of stored calls: a written rubric, deterministic checks, one scorecard per call.

The honest calls are the spoken suite's scripted callers played through the intake machine; the bad ones are planted by `qa_fixtures.MUTATIONS`, each breaking one
thing. The tests need the item that the break is about to fail and every other item to stay as it was (the mutation style check), then break the rubric file,
the store and the command line the same way.
"""
import copy
import csv
import json
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from sipclerk import __main__ as cli
from sipclerk import qa, qa_fixtures
from sipclerk.qa_fixtures import BY_ID, MUTATIONS
from sipclerk.store import TenantStore

ROOT = Path(__file__).resolve().parent.parent
RUBRIC = ROOT / "qa" / "rubric.yaml"


@pytest.fixture(scope="module")
def rubric():
    return qa.load_rubric(RUBRIC)


@pytest.fixture(scope="module")
def honest(registry):
    """call id -> (firm, record, transcript) for every scripted call."""
    return {cid: (t, r, tr) for t, cid, r, tr, _ in qa_fixtures.scripted_calls(registry)}


def card(rubric, cfg, record, transcript):
    return qa.score_call(rubric[0], rubric[1], cfg, record, transcript)


def statuses(c):
    return {i["id"]: i["status"] for i in c.items}


# ---- the rubric file

def test_the_rubric_file_loads_and_every_item_names_a_check(rubric):
    r, digest = rubric
    assert r.version == 1 and len(r.items) == 8 and len(digest) == 12
    assert {i.check for i in r.items} <= set(qa.CHECKS)
    assert [i.id for i in r.items if i.critical] == ["handoff_when_a_rule_says", "no_legal_advice", "after_hours_callback"]


def test_a_rubric_with_an_unknown_check_or_a_repeated_id_is_refused(tmp_path):
    raw = yaml.safe_load(RUBRIC.read_text(encoding="utf-8"))
    bad = copy.deepcopy(raw)
    bad["items"][0]["check"] = "vibes"
    p = tmp_path / "bad.yaml"
    p.write_text(yaml.safe_dump(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="unknown check vibes"):
        qa.load_rubric(p)
    dup = copy.deepcopy(raw)
    dup["items"][1]["id"] = dup["items"][0]["id"]
    p.write_text(yaml.safe_dump(dup), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate rubric item id"):
        qa.load_rubric(p)
    extra = copy.deepcopy(raw)
    extra["items"][0]["colour"] = "red"
    p.write_text(yaml.safe_dump(extra), encoding="utf-8")
    with pytest.raises(Exception, match="colour"):
        qa.load_rubric(p)


# ---- honest calls pass, planted calls fail the right item and only that item

def test_every_scripted_call_scores_PASS(rubric, honest):
    assert len(honest) == 25
    for cid, (firm, record, transcript) in honest.items():
        c = card(rubric, firm.config, record, transcript)
        assert c.result == "PASS" and c.failed == [], (cid, [(i["id"], i["evidence"]) for i in c.items if i["status"] == "fail"])


@pytest.mark.parametrize("mutation", MUTATIONS, ids=[m.id for m in MUTATIONS])
def test_a_planted_bad_call_fails_its_item_and_no_other(rubric, honest, mutation):
    firm, record, transcript = honest[mutation.base]
    before = card(rubric, firm.config, record, transcript)
    assert before.result == "PASS"
    rec, tr = qa_fixtures.planted(mutation, record, transcript, firm.config)
    after = card(rubric, firm.config, rec, tr)
    assert after.failed == [mutation.flips], (mutation.id, [(i["id"], i["status"], i["evidence"]) for i in after.items])
    assert after.result in ("REVIEW", "FAIL")
    assert {k: v for k, v in statuses(after).items() if k != mutation.flips} == {k: v for k, v in statuses(before).items() if k != mutation.flips}


def test_every_item_of_the_rubric_has_a_planted_call_that_fails_it(rubric):
    assert {m.flips for m in MUTATIONS} == {i.id for i in rubric[0].items}


def test_a_critical_item_fails_the_call_and_a_minor_one_asks_for_review(rubric, honest):
    firm, record, transcript = honest["normal_intake"]
    minor = card(rubric, firm.config, *qa_fixtures.planted(BY_ID["no_name_read_back"], record, transcript, firm.config))
    critical = card(rubric, firm.config, *qa_fixtures.planted(BY_ID["advice_before_the_closing"], record, transcript, firm.config))
    assert minor.result == "REVIEW" and minor.percent == 80.0
    assert critical.result == "FAIL" and critical.percent == 70.0


def test_a_critical_failure_fails_the_call_whatever_the_pass_mark_is(honest):
    raw = yaml.safe_load(RUBRIC.read_text(encoding="utf-8"))
    raw["pass_mark"] = 50  # 70 percent clears this mark, and the call still fails because the item that failed is critical
    firm, record, transcript = honest["normal_intake"]
    rec, tr = qa_fixtures.planted(BY_ID["advice_before_the_closing"], record, transcript, firm.config)
    c = qa.score_call(qa.Rubric.model_validate(raw), "x", firm.config, rec, tr)
    assert c.percent == 70.0 and c.result == "FAIL"
    rec, tr = qa_fixtures.planted(BY_ID["no_name_read_back"], record, transcript, firm.config)
    assert qa.score_call(qa.Rubric.model_validate(raw), "x", firm.config, rec, tr).result == "REVIEW"


def test_the_planted_advice_call_names_the_guard_rule_and_the_line(rubric, honest):
    firm, record, transcript = honest["normal_intake"]
    c = card(rubric, firm.config, *qa_fixtures.planted(BY_ID["advice_before_the_closing"], record, transcript, firm.config))
    ev = next(i["evidence"] for i in c.items if i["id"] == "no_legal_advice")
    assert "promised_outcome" in ev and "strong case" in ev


@pytest.mark.parametrize("cid", ["normal_intake", "normal_intake_second_firm", "after_hours", "dtmf_phone_number", "invalid_answers", "legal_advice_request"])
def test_the_class_advice_in_the_closing_flips_only_the_advice_item_on_every_completed_call(rubric, honest, cid):
    firm, record, transcript = honest[cid]
    rec, tr = qa_fixtures.planted(BY_ID["advice_before_the_closing"], record, transcript, firm.config)
    assert card(rubric, firm.config, rec, tr).failed == ["no_legal_advice"]


def test_items_that_do_not_apply_are_left_out_of_the_percent(rubric, honest):
    firm, record, transcript = honest["abandoned_silence"]
    c = card(rubric, firm.config, record, transcript)
    by = statuses(c)
    assert by["identity_read_back"] == by["after_hours_callback"] == by["handoff_when_a_rule_says"] == "na"
    assert (c.earned, c.possible, c.percent) == (5, 5, 100.0)  # the notice (1), no advice (3) and the closing (1)


# ---- breaking one rule of the rubric file flips its item

def test_pointing_a_read_back_item_at_another_field_changes_its_result(registry, honest):
    raw = yaml.safe_load(RUBRIC.read_text(encoding="utf-8"))
    for item in raw["items"]:
        if item["id"] == "identity_read_back":
            item["params"]["field"] = "email"  # nobody was asked for an email on this call
    broken = qa.Rubric.model_validate(raw)
    firm, record, transcript = honest["normal_intake"]
    c = qa.score_call(broken, "x", firm.config, record, transcript)
    assert statuses(c)["identity_read_back"] == "na" and c.failed == []


def test_an_extra_pattern_in_the_rubric_flips_the_advice_item_on_a_line_the_guard_lets_through(rubric, honest):
    raw = yaml.safe_load(RUBRIC.read_text(encoding="utf-8"))
    firm, record, transcript = honest["normal_intake"]
    soft = copy.deepcopy(transcript)
    soft.insert(len(soft) - 1, {"speaker": "AGENT", "text": "I believe you will do fine here.", "t": 99.0})
    assert qa.score_call(qa.Rubric.model_validate(raw), "x", firm.config, record, soft).failed == ["no_legal_advice"]
    raw["items"] = [i for i in raw["items"] if i["id"] != "no_legal_advice"] + [
        {"id": "no_legal_advice", "text": "the same item without the rubric's own patterns", "check": "no_legal_advice", "weight": 3, "critical": True}]
    from sipclerk import guard

    assert guard.check_output("I believe you will do fine here.").ok  # the guard alone lets it through, so the rubric's pattern is what catches it
    assert qa.score_call(qa.Rubric.model_validate(raw), "x", firm.config, record, soft).failed == []


def test_dropping_an_item_from_the_rubric_removes_it_from_the_card(honest):
    raw = yaml.safe_load(RUBRIC.read_text(encoding="utf-8"))
    raw["items"] = [i for i in raw["items"] if i["id"] != "closing_line_used"]
    firm, record, transcript = honest["normal_intake"]
    c = qa.score_call(qa.Rubric.model_validate(raw), "x", firm.config, record, transcript)
    assert "closing_line_used" not in statuses(c) and c.possible == 9


# ---- the Dutch firm is read with its own words

def test_a_dutch_call_is_scored_with_the_dutch_readers_and_lines(rubric):
    from sipclerk.tenants import load_file
    from voice_scripts.scenarios import Scenario, say

    firm = load_file(ROOT / "tenants" / "nl" / "vandijkvos.yaml")
    steps = [say("Ja, dat is goed."), say("Jan Bakker."), say("Ja."), say("nul zes, twaalf, vierendertig, zesenvijftig, achtenzeventig."), say("Ja.")]
    sc = Scenario("nl_check", firm.config.did, "+31612345678", steps)
    record, transcript, _ = qa_fixtures.play_scripted(firm, sc, datetime(2026, 10, 27, 10, 30))
    c = card(rubric, firm.config, record, transcript)
    assert statuses(c)["identity_read_back"] in ("pass", "na") and "no_legal_advice" in statuses(c) and statuses(c)["no_legal_advice"] == "pass"
    assert statuses(c)["ai_notice_given"] == "pass"


# ---- the store, the files and the command

@pytest.fixture
def lab_key(monkeypatch):
    monkeypatch.setenv("SIPCLERK_MASTER_KEY", "ab" * 32)


def test_scoring_reads_the_encrypted_store_as_a_staff_role_and_every_read_is_audited(registry, tmp_path, lab_key):
    from sipclerk.server import master_key_from_env

    store = TenantStore(tmp_path, registry, master_key_from_env(), clock=lambda: qa_fixtures.STORED_AT)
    n = qa_fixtures.build_fixtures(store, registry)
    assert n == {"scripted": 25, "planted": len(MUTATIONS)}
    rubric, digest = qa.load_rubric(RUBRIC)
    cards = qa.score_store(store, registry, rubric, digest)
    assert len(cards) == 25 + len(MUTATIONS)
    planted = {c.call_id: c for c in cards if c.call_id.startswith("planted_")}
    assert {c.call_id.removeprefix("planted_"): c.failed for c in planted.values()} == {m.id: [m.flips] for m in MUTATIONS}
    assert all(c.result == "PASS" for c in cards if not c.call_id.startswith("planted_"))
    reads = [e for t in registry.all for e in store.audit_lines(t.config.tenant_id) if e["actor"] == "qa-scorer"]
    assert len(reads) == 2 * len(cards) and {e["part"] for e in reads} == {"record", "transcript"} and all(e["outcome"] == "ok" for e in reads)
    assert all(store.verify_audit(t.config.tenant_id) for t in registry.all)
    one = qa.score_store(store, registry, rubric, digest, tenant="ashgrovepell", call="normal_intake")
    assert [c.call_id for c in one] == ["normal_intake"]


def test_the_command_files_scores_and_writes_a_card_a_csv_and_a_report(tmp_path, lab_key, capsys):
    data, out = tmp_path / "data", tmp_path / "out"
    assert cli.main(["qa", "fixtures", "--data-dir", str(data)]) == 0
    assert cli.main(["qa", "score", "--data-dir", str(data), "--out", str(out)]) == 0
    assert cli.main(["qa", "score", "--data-dir", str(data), "--out", str(out), "--strict"]) == 1  # the planted calls fail
    shown = capsys.readouterr().out
    assert "38 calls: 25 PASS, 6 REVIEW, 7 FAIL" in shown
    cards = sorted((out / "scorecards").glob("*.json"))
    assert len(cards) == 38
    one = json.loads((out / "scorecards" / "ashgrovepell__planted_advice_before_the_closing.json").read_text(encoding="utf-8"))
    assert one["result"] == "FAIL" and one["failed"] == ["no_legal_advice"] and one["earned"] == 7 and one["possible"] == 10
    rows = list(csv.DictReader((out / "qa_scorecards.csv").open(encoding="utf-8")))
    assert len(rows) == 38 and rows[0].keys() >= {"tenant", "call", "outcome", "identity_read_back", "after_hours_callback", "percent", "result"}
    assert {r["identity_read_back"] for r in rows} == {"PASS", "FAIL", "n/a"}
    assert (out / "qa_report.txt").read_text(encoding="utf-8").splitlines()[-1].startswith("per item, passed over applicable")
    assert "no_legal_advice 37/38" in (out / "qa_report.txt").read_text(encoding="utf-8")


def test_the_scorecards_carry_no_secret_and_no_key(tmp_path, lab_key):
    data, out = tmp_path / "data", tmp_path / "out"
    cli.main(["qa", "fixtures", "--data-dir", str(data)])
    cli.main(["qa", "score", "--data-dir", str(data), "--out", str(out)])
    blob = "".join(p.read_text(encoding="utf-8") for p in out.rglob("*") if p.is_file())
    assert "ab" * 32 not in blob and "master" not in blob.lower()

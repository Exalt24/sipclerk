"""The diagnosis of each fault, run offline on captures and logs taken from the real lab (tests/fixtures/pbx), and the
regression pairs: the faulty evidence is diagnosed to its layer, the evidence taken after the fix is healthy."""
from pathlib import Path

import pytest

from pbxkit import confgen, faults, report, review
from pbxkit.diagnose import Diagnosis, diagnose
from pbxkit.evidence import Evidence

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pbx"
IDS = [f.id for f in faults.FAULTS]


def load(fault_id: str, state: str) -> Evidence:
    return Evidence.load(FIXTURES / fault_id / state)


def test_every_fault_has_both_fixtures():
    for fid in IDS:
        for state in ("fault", "fixed"):
            assert (FIXTURES / fid / state / "meta.json").exists(), f"{fid}/{state}"


@pytest.mark.parametrize("fid", IDS)
def test_faulty_evidence_is_diagnosed_to_the_right_layer(fid):
    d = diagnose(load(fid, "fault"))
    fault = faults.by_id(fid)
    assert (d.fault, d.layer) == (fid, fault.layer)
    assert d.summary and d.evidence and d.fix


@pytest.mark.parametrize("fid", IDS)
def test_evidence_after_the_fix_is_healthy(fid):
    ev = load(fid, "fixed")
    assert ev.ok
    assert diagnose(ev).fault == "healthy"


@pytest.mark.parametrize("fid", IDS)
def test_the_probe_failed_on_the_fault_and_worked_after_the_fix(fid):
    assert load(fid, "fault").ok is False and load(fid, "fixed").ok is True


@pytest.mark.parametrize("fid", IDS)
def test_no_other_fault_claims_the_evidence(fid):
    """A diagnosis names the fault the evidence shows and no other: the layers are told apart by what was captured."""
    d = diagnose(load(fid, "fault"))
    assert d.fault == fid
    for other in IDS:
        if other != fid:
            assert diagnose(load(other, "fixed")).fault == "healthy"


def test_the_symptom_is_recorded_with_the_evidence():
    for f in faults.FAULTS:
        assert load(f.id, "fault").symptom == f.symptom


def test_evidence_with_no_captures_and_a_working_call_is_healthy():
    assert diagnose(Evidence("empty", True)).fault == "healthy"


def test_evidence_with_no_captures_and_a_failed_call_is_unknown():
    d = diagnose(Evidence("empty", False))
    assert d.fault == "unknown" and d.layer == "unknown"


def test_the_nat_diagnosis_names_the_private_address_and_the_log_line():
    d = diagnose(load("no_rtp_symmetric", "fault"))
    assert "10.77.20.51" in d.summary and any("Cannot connect to 10.77.20.51" in e for e in d.evidence)


def test_the_firewall_diagnosis_says_where_the_audio_stopped():
    d = diagnose(load("rtp_firewall", "fault"))
    assert "router" in d.summary and "did not forward" in d.summary


def test_the_codec_diagnosis_lists_what_the_phone_offered():
    d = diagnose(load("codec_mismatch", "fault"))
    assert any("PCMU" in e and "101" in e for e in d.evidence)


def test_the_auth_diagnosis_quotes_the_failed_challenge():
    d = diagnose(load("wrong_secret", "fault"))
    assert any("Failed to authenticate" in e or "ChallengeResponseFailed" in e for e in d.evidence) and "1001" in d.summary


def test_the_acl_diagnosis_quotes_the_rejection():
    d = diagnose(load("acl_block", "fault"))
    assert any("ACL" in e for e in d.evidence) and "403" in d.summary


def test_the_dtmf_diagnosis_names_the_digit_heard_as_a_tone():
    d = diagnose(load("dtmf_inband", "fault"))
    assert any("digit 1 as a tone" in e for e in d.evidence)


def test_the_dialplan_diagnosis_names_the_dialled_number():
    d = diagnose(load("dialplan_pattern", "fault"))
    assert "92025550123" in d.summary and "_9NXXNXXXXXX" in d.fix


def test_evidence_survives_a_save_and_load(tmp_path):
    ev = load("codec_mismatch", "fault")
    ev.save(tmp_path / "copy")
    again = Evidence.load(tmp_path / "copy")
    assert diagnose(again) == diagnose(ev) and again.symptom == ev.symptom and again.log == ev.log


def test_a_fixture_keeps_at_most_140_rtp_packets_per_flow():
    from pbxkit import pcap
    for fid in IDS:
        for f in pcap.rtp_flows(load(fid, "fault").pbx):
            assert f.packets <= 140


def test_a_diagnosis_is_immutable_and_comparable():
    a = Diagnosis("x", "y", "s", ("e",), "f")
    assert a == Diagnosis("x", "y", "s", ("e",), "f")
    with pytest.raises(Exception):
        a.fault = "z"  # type: ignore[misc]


def test_the_fault_block_for_the_log_carries_symptom_evidence_diagnosis_and_fix():
    f = faults.by_id("codec_mismatch")
    ev1, ev2 = load(f.id, "fault"), load(f.id, "fixed")
    text = report.fault_block(4, f.id, f.title, f.symptom, "variant", ev1, diagnose(ev1), "restored", ev2, diagnose(ev2), ["PBX010 high: x"])
    for needle in ("### Fault 4", "Symptom a user would report", "488 Not Acceptable Here", "diagnosis: codec_mismatch", "fix:", "diagnosis: healthy", "PBX010"):
        assert needle in text


# ----------------------------------------------- regression: what the static review would have caught before the call was made
@pytest.mark.parametrize("fid,rule", [("no_rtp_symmetric", "PBX009"), ("codec_mismatch", "PBX010"), ("dialplan_pattern", "PBX012")])
def test_static_review_flags_the_faulty_configuration_and_passes_the_fixed_one(tmp_path, fid, rule):
    confgen.write(tmp_path / "bad", fid)
    confgen.write(tmp_path / "good")
    bad = {f.rule for f in review.review(tmp_path / "bad" / "pbx") if f.rank() >= review.SEVERITIES.index("medium")}
    good = {f.rule for f in review.review(tmp_path / "good" / "pbx") if f.rank() >= review.SEVERITIES.index("medium")}
    assert rule in bad and good == set()


@pytest.mark.parametrize("fid", ["wrong_secret", "acl_block", "dtmf_inband", "rtp_firewall"])
def test_the_runtime_only_faults_are_not_claimed_by_the_static_review(tmp_path, fid):
    confgen.write(tmp_path / "bad", faults.by_id(fid).config_fault)
    assert [f for f in review.review(tmp_path / "bad" / "pbx") if f.rank() >= review.SEVERITIES.index("medium")] == []

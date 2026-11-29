"""The live PBX tests: real SIP and RTP through Asterisk in Docker. Run on a machine with the lab up:

    python scripts/pbx_lab.py up
    python -m pytest -m pbx_lab tests/test_pbx_live.py
    python scripts/pbx_lab.py down
"""
import subprocess

import pytest

from pbxkit import faults, runs
from pbxkit.diagnose import diagnose
from pbxkit.lab import C_PBX, Lab

pytestmark = pytest.mark.pbx_lab


def _lab_is_up() -> bool:
    try:
        out = subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True, encoding="utf-8", timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return C_PBX in out.split()


@pytest.fixture(scope="module")
def lab():
    if not _lab_is_up():
        pytest.skip("the PBX lab is not running: python scripts/pbx_lab.py up")
    lab = Lab()
    lab.apply_config(None)
    return lab


@pytest.mark.parametrize("fault", faults.FAULTS, ids=lambda f: f.id)
def test_fault_fails_diagnoses_to_its_layer_then_works_after_the_fix(lab, fault):
    faults.inject(lab, fault)
    try:
        ev = fault.probe(lab, f"live-{fault.id}")
        d = diagnose(ev)
    finally:
        faults.fix(lab, fault)
    assert ev.ok is False
    assert (d.fault, d.layer) == (fault.id, fault.layer)
    after = fault.probe(lab, f"live-fixed-{fault.id}")
    assert after.ok is True and diagnose(after).fault == "healthy"


def test_extension_to_extension_call_has_audio_both_ways_a_cdr_row_and_a_recording(lab):
    result, _ = runs.call_ext(lab, "1001", "1002")
    assert result.ok, result.render()


def test_a_phone_behind_nat_can_be_called_and_heard(lab):
    result, _ = runs.call_ext(lab, "1003", "1005")
    assert result.ok, result.render()


@pytest.mark.parametrize("digit", ["1", "2", "3"])
def test_the_menu_routes_each_digit(lab, digit):
    result = runs.ivr_checks(lab, digit)
    assert result.ok, result.render()


def test_outbound_call_carries_the_company_caller_id(lab):
    result = runs.outbound(lab)
    assert result.ok, result.render()


def test_voicemail_is_left_and_mailed(lab):
    result = runs.voicemail(lab, "direct")
    assert result.ok, result.render()

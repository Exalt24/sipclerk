"""Guards of the PBX review tool that the mutation check (scripts/pbx_mutation_check.py) showed no earlier test pinned.

Each test names the guard it holds: a limit at its edge, a table entry, a branch of a helper, or the words of a finding.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pbxkit import confgen, review, spec

PBX = Path(__file__).resolve().parent.parent / "pbx"
OFFICE_HOST = "10.77.10.41"


@pytest.fixture
def conf(tmp_path: Path) -> Path:
    confgen.write(tmp_path)
    return tmp_path / "pbx"


def edit(conf: Path, name: str, old: str, new: str) -> None:
    text = (conf / name).read_text(encoding="utf-8")
    assert old in text, f"{old!r} not in {name}"
    (conf / name).write_text(text.replace(old, new, 1), encoding="utf-8", newline="\n")


def append(conf: Path, name: str, text: str) -> None:
    (conf / name).write_text((conf / name).read_text(encoding="utf-8") + text, encoding="utf-8", newline="\n")


def findings(conf: Path, rule: str | None = None) -> list[review.Finding]:
    return [f for f in review.review(conf) if rule is None or f.rule == rule]


# ------------------------------------------------------------------------------------------------------------------ tables
COMMON_SECRETS = ["password", "passw0rd", "secret", "changeme", "changeit", "admin", "administrator", "asterisk", "freepbx", "welcome", "letmein", "qwerty",
                  "qwertyuiop", "default", "test", "testing", "guest", "user", "pbx", "voip", "sip", "abc123", "trustno1", "iloveyou", "p@ssw0rd", "unsecurepassword"]
COMMON_PINS = ["112233", "121212", "123123", "159753"]
CATCH_ALL = ["_.", "_!", "_X.", "_X!", "_N.", "_Z.", "_[0-9].", "_[0-9a-z*#].", "_.!"]
ALL_CODECS = ["ulaw", "alaw", "g722", "gsm", "g729"]


@pytest.mark.parametrize("word", COMMON_SECRETS)
def test_every_common_default_is_named_as_one(word):
    assert review.weak_secret_reason(word, "x") == "a common default"
    assert review.weak_secret_reason(word.upper(), "x") == "a common default"


@pytest.mark.parametrize("pin", COMMON_PINS)
def test_every_common_pin_is_named_as_one(pin):
    assert review.weak_pin_reason(pin, "1001") == "a common PIN"


@pytest.mark.parametrize("pattern", CATCH_ALL)
def test_every_catch_all_spelling_is_flagged(conf, pattern):
    edit(conf, "extensions.conf", "[from-carrier]\n", f"[from-carrier]\nexten => {pattern},1,Hangup()\n")
    assert findings(conf, "PBX006")


@pytest.mark.parametrize("codec", ALL_CODECS)
def test_allow_all_meets_every_codec(conf, codec):
    edit(conf, "pjsip.conf", "allow=ulaw,alaw\ndirect_media=no\ndtmf_mode=rfc4733\nrtp_symmetric=no", "allow=all\ndirect_media=no\ndtmf_mode=rfc4733\nrtp_symmetric=no")
    edit(conf, "pjsip.conf", "allow=ulaw,alaw\ndirect_media=no\ndtmf_mode=auto", f"allow={codec}\ndirect_media=no\ndtmf_mode=auto")
    assert findings(conf, "PBX010") == []


# ------------------------------------------------------------------------------------------------------------------ limits
def test_the_jail_limits_are_ten_attempts_and_ten_minutes_exactly(conf):
    edit(conf, "fail2ban/jail.local", "maxretry = 5", "maxretry = 10")
    edit(conf, "fail2ban/jail.local", "bantime = 3600", "bantime = 600")
    assert findings(conf, "PBX005") == []
    edit(conf, "fail2ban/jail.local", "maxretry = 10", "maxretry = 11")
    assert findings(conf, "PBX005")
    edit(conf, "fail2ban/jail.local", "maxretry = 11", "maxretry = 10")
    edit(conf, "fail2ban/jail.local", "bantime = 600", "bantime = 599")
    assert findings(conf, "PBX005")


def test_a_jail_without_maxretry_is_not_a_limit(conf):
    edit(conf, "fail2ban/jail.local", "maxretry = 5\n", "")
    assert findings(conf, "PBX005")


def test_a_jail_without_enabled_is_off(conf):
    edit(conf, "fail2ban/jail.local", "enabled = true\n", "")
    assert findings(conf, "PBX005")


def test_a_security_channel_needs_the_name_and_the_level(conf):
    edit(conf, "logger.conf", "security => security", "security => notice")
    assert any(f.rule == "PBX005" and f.severity == "medium" for f in findings(conf))
    edit(conf, "logger.conf", "security => notice", "audit => security")
    assert any(f.rule == "PBX005" and f.severity == "medium" for f in findings(conf))


def test_three_distinct_characters_are_weak_and_four_are_not():
    assert "distinct" in review.weak_secret_reason("aabbccaabbcc", "x")
    assert review.weak_secret_reason("aabbccddaabb", "x") is None


def test_a_three_letter_user_name_inside_the_secret_counts_but_two_letters_do_not():
    assert "user name" in review.weak_secret_reason("xxabcxxQ9v2Lp", "abc")
    assert review.weak_secret_reason("xxabxxxQ9v2Lp", "ab") is None


def test_sequential_needs_four_characters():
    assert review._sequential("abc") is False
    assert review._sequential("abcd") is True and review._sequential("dcba") is True and review._sequential("abdc") is False


def test_a_finding_cannot_be_changed_after_it_is_made():
    f = review.Finding("PBX001", "high", "w", "m", "x")
    with pytest.raises(Exception):
        f.rule = "other"  # type: ignore[misc]


def test_others_with_only_the_execute_bit_do_not_make_recordings_readable(conf):
    edit(conf, "modes.txt", f"750 {confgen.RECDIR}", f"751 {confgen.RECDIR}")
    assert findings(conf, "PBX007") == []


# ------------------------------------------------------------------------------------------------------------------ secrets
def test_a_short_secret_that_is_not_a_default_or_digits_is_high_not_critical(conf):
    edit(conf, "pjsip.conf", f"password={spec.sip_secret('1004')}", "password=Qx7mLp2v")
    hits = [f for f in findings(conf, "PBX001") if "[1004]" in f.where]
    assert hits and hits[0].severity == "high"


def test_a_secret_is_checked_against_the_username_when_it_differs_from_the_section(conf):
    edit(conf, "pjsip.conf", f"username=1003\npassword={spec.sip_secret('1003')}", "username=bobby\npassword=bobbyQx7mLp2vZ")
    assert any(f.rule == "PBX001" and "bobby" in f.message for f in findings(conf))


def test_an_auth_type_other_than_userpass_is_not_judged_as_a_password(conf):
    edit(conf, "pjsip.conf", f"auth_type=userpass\nusername=1003\npassword={spec.sip_secret('1003')}", "auth_type=md5\nusername=1003\npassword=1003")
    assert not any(f.rule == "PBX001" and "[1003]" in f.where for f in findings(conf))


def test_a_missing_auth_type_means_userpass(conf):
    edit(conf, "pjsip.conf", f"auth_type=userpass\nusername=1003\npassword={spec.sip_secret('1003')}", "username=1003\npassword=1003")
    assert any(f.rule == "PBX001" and "[1003]" in f.where for f in findings(conf))


# ------------------------------------------------------------------------------------------------------------------ ACL and exposure
def test_an_acl_with_a_deny_all_and_no_permit_is_not_an_acl(conf):
    edit(conf, "pjsip.conf", "permit=10.77.0.0/255.255.0.0\n", "")
    assert findings(conf, "PBX004")


def test_contact_acl_on_every_endpoint_is_accepted(conf):
    text = (conf / "pjsip.conf").read_text(encoding="utf-8")
    start = text.index("; Only the lab networks")
    end = text.index("[endpoint-lan](!)")
    text = (text[:start] + text[end:]).replace("type=endpoint\n", "type=endpoint\ncontact_acl=office\n")
    (conf / "pjsip.conf").write_text(text, encoding="utf-8", newline="\n")
    assert findings(conf, "PBX004") == []


def test_an_authenticated_endpoint_that_is_also_matched_by_address_makes_its_context_exposed(conf):
    append(conf, "pjsip.conf", f"\n[identify-1001]\ntype=identify\nendpoint=1001\nmatch={OFFICE_HOST}\n")
    edit(conf, "extensions.conf", "[from-internal]\n", "[from-internal]\nexten => _X.,1,Hangup()\n")
    assert findings(conf, "PBX006")[0].severity == "high"


def test_an_unauthenticated_endpoint_without_a_context_exposes_the_default_context(conf):
    append(conf, "pjsip.conf", "\n[odd]\ntype=endpoint\n")
    append(conf, "extensions.conf", "\n[default]\nexten => _.,1,Hangup()\n")
    assert [f.severity for f in findings(conf, "PBX006")] == ["high"]


def test_the_voicemail_timezone_table_is_not_read_as_pins(conf):
    append(conf, "voicemail.conf", "\n[zonemessages]\neastern=America/New_York|'vm-received' Q 'digits/at' IMp\n")
    assert findings(conf, "PBX008") == []


def test_rewrite_contact_alone_marks_an_endpoint_as_behind_nat(conf):
    edit(conf, "pjsip.conf", "[1002](endpoint-lan)\ntype=endpoint\n", "[1002](endpoint-lan)\ntype=endpoint\nrewrite_contact=yes\n")
    assert any(f.rule == "PBX009" and "[1002]" in f.where and "rtp_symmetric" in f.message for f in findings(conf))


def test_only_the_endpoint_without_a_shared_codec_is_named(conf):
    edit(conf, "pjsip.conf", "mailboxes=1001@default\n", "mailboxes=1001@default\ndisallow=all\nallow=g722\n")
    hits = findings(conf, "PBX010")
    assert len(hits) == 1 and "[1001]" in hits[0].where and "carrier" in hits[0].message


def test_a_same_line_before_any_exten_is_ignored(conf):
    append(conf, "extensions.conf", "\n[late]\n same => n,Hangup()\n")
    assert review.review(conf)


# ------------------------------------------------------------------------------------------------------------------ routes
def test_a_wrong_route_is_high_unless_it_sends_a_blocked_number_to_the_trunk(conf):
    edit(conf, "extensions.conf", f"exten => {confgen.OUTBOUND_PATTERN_OK},1", f"exten => {confgen.OUTBOUND_PATTERN_BROKEN},1")
    assert findings(conf, "PBX012")[0].severity == "high"
    confgen.write(conf.parent)
    edit(conf, "extensions.conf", "exten => _9011.,1,Playback(invalid)", "exten => _9011.,1,Dial(PJSIP/${EXTEN:1}@carrier,45)")
    assert findings(conf, "PBX012")[0].severity == "critical"
    dial = review.parse((conf / "extensions.conf").read_text(encoding="utf-8"))
    assert review.check_routes(dial, (("92025550123", "blocked"),))[0].severity == "critical"
    assert review.check_routes(dial, (("92025550123", "queue"),))[0].severity == "high"


def test_a_voicemail_only_route_and_a_dial_plus_voicemail_route_are_told_apart(conf):
    dial = review.parse((conf / "extensions.conf").read_text(encoding="utf-8"))
    assert review.classify_route(dial, "from-internal", "81004") == "voicemail"
    assert review.classify_route(dial, "from-internal", "600") == "other"
    assert review.classify_route(dial, "ivr", "3") == "other"


@pytest.mark.parametrize("protocol", ["udp", "tcp"])
def test_unencrypted_transports_are_reported(conf, protocol):
    edit(conf, "pjsip.conf", "protocol=udp", f"protocol={protocol}")
    assert findings(conf, "PBX013")


def test_a_transport_without_a_protocol_is_udp(conf):
    edit(conf, "pjsip.conf", "protocol=udp\n", "")
    assert findings(conf, "PBX013")


def test_a_tls_transport_is_not_reported(conf):
    edit(conf, "pjsip.conf", "protocol=udp", "protocol=tls")
    assert findings(conf, "PBX013") == []


# ------------------------------------------------------------------------------------------------------------ finding text
def _scenarios():
    def e(name, old, new):
        return lambda c: edit(c, name, old, new)

    return {
        "weak secret": e("pjsip.conf", f"password={spec.sip_secret('1001')}", "password=x"),
        "no password": e("pjsip.conf", f"password={spec.sip_secret('1002')}\n", ""),
        "anonymous endpoint": lambda c: append(c, "pjsip.conf", "\n[anonymous]\ntype=endpoint\n"),
        "anonymous in the identifier order": e("pjsip.conf", "type=global\n", "type=global\nendpoint_identifier_order=anonymous\n"),
        "open trunk": e("pjsip.conf", f"match={spec.CARRIER_NET}", "match=0.0.0.0/0"),
        "wide trunk": e("pjsip.conf", f"match={spec.CARRIER_NET}", "match=10.0.0.0/8"),
        "endpoint without identity": lambda c: append(c, "pjsip.conf", "\n[mystery]\ntype=endpoint\n"),
        "no acl": e("pjsip.conf", "permit=10.77.0.0/255.255.0.0", "permit=0.0.0.0/0.0.0.0"),
        "no security log": e("logger.conf", "security => security", "; none"),
        "no jail": lambda c: (c / "fail2ban" / "jail.local").unlink(),
        "weak jail": e("fail2ban/jail.local", "maxretry = 5", "maxretry = 500"),
        "catch-all": e("extensions.conf", "[from-carrier]\n", "[from-carrier]\nexten => _.,1,Hangup()\n"),
        "world-writable recordings": e("modes.txt", f"750 {confgen.RECDIR}", f"777 {confgen.RECDIR}"),
        "world-readable recordings": e("modes.txt", f"750 {confgen.RECDIR}", f"754 {confgen.RECDIR}"),
        "undeclared recording mode": e("modes.txt", f"750 {confgen.RECDIR}\n", ""),
        "weak voicemail pin": e("voicemail.conf", f"1002 => {spec.vm_pin('1002')},", "1002 => 1002,"),
        "nat without symmetric media": e("pjsip.conf", "rtp_symmetric=yes", "rtp_symmetric=no"),
        "direct media": e("pjsip.conf", "direct_media=no\ndtmf_mode=rfc4733\nrtp_symmetric=no", "dtmf_mode=rfc4733\nrtp_symmetric=no"),
        "no codec": e("pjsip.conf", "disallow=all\nallow=ulaw,alaw\ndirect_media=no\ndtmf_mode=rfc4733\nrtp_symmetric=no", "disallow=all\ndirect_media=no\ndtmf_mode=rfc4733\nrtp_symmetric=no"),
        "disjoint codec": e("pjsip.conf", "mailboxes=1001@default\n", "mailboxes=1001@default\ndisallow=all\nallow=g722\n"),
        "unbounded contacts": e("pjsip.conf", "max_contacts=1", "max_contacts=0"),
        "wrong route": e("extensions.conf", f"exten => {confgen.OUTBOUND_PATTERN_OK},1", f"exten => {confgen.OUTBOUND_PATTERN_BROKEN},1"),
    }


@pytest.mark.parametrize("name", sorted(_scenarios()))
def test_every_finding_of_every_scenario_says_where_what_and_how_to_fix_it(conf, name):
    _scenarios()[name](conf)
    out = [f for f in review.review(conf) if f.rule != "PBX013"]
    assert out, name
    for f in out:
        assert f.rule and f.where.strip() and len(f.message) > 10 and len(f.fix) > 10, (name, f)


def test_the_module_runs_as_a_program(conf):
    env = {"PYTHONPATH": str(PBX), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}
    ok = subprocess.run([sys.executable, "-m", "pbxkit.review", str(conf)], cwd=PBX, capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)
    assert ok.returncode == 0 and "finding(s)" in ok.stdout
    edit(conf, "pjsip.conf", f"password={spec.sip_secret('1002')}", "password=1002")
    bad = subprocess.run([sys.executable, "-m", "pbxkit.review", str(conf)], cwd=PBX, capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)
    assert bad.returncode == 1 and "PBX001" in bad.stdout


def test_the_tables_in_the_tests_are_the_tables_in_the_tool():
    assert sorted(COMMON_SECRETS) == sorted(review.COMMON_SECRETS) and sorted(COMMON_PINS) == sorted(review.COMMON_PINS)
    assert sorted(CATCH_ALL) == sorted(review.CATCH_ALL) and sorted(ALL_CODECS) == sorted(review.ALL_CODECS)


def test_a_route_that_only_hangs_up_is_neither_voicemail_nor_a_dial():
    dial = review.parse("[x]\nexten => 5,1,Hangup()\n")
    assert review.classify_route(dial, "x", "5") == "other"


def test_the_voicemail_timezone_table_is_skipped_even_when_an_entry_looks_like_a_weak_pin(conf):
    append(conf, "voicemail.conf", "\n[zonemessages]\nshort=1234\n")
    assert findings(conf, "PBX008") == []


def test_a_deny_that_is_not_a_deny_all_does_not_make_an_acl(conf):
    edit(conf, "pjsip.conf", "deny=0.0.0.0/0.0.0.0", "deny=10.99.0.0/255.255.0.0")
    assert findings(conf, "PBX004")


@pytest.mark.parametrize("permit,accepted", [("10.0.0.0/255.0.0.0", True), ("10.0.0.0/254.0.0.0", False), ("0.0.0.0/128.0.0.0", False)])
def test_a_permit_wider_than_a_slash_eight_is_the_whole_internet(conf, permit, accepted):
    edit(conf, "pjsip.conf", "permit=10.77.0.0/255.255.0.0", f"permit={permit}")
    assert (findings(conf, "PBX004") == []) is accepted


def test_a_trunk_matched_by_the_word_any_is_critical_with_advice(conf):
    edit(conf, "pjsip.conf", f"match={spec.CARRIER_NET}", "match=any")
    hits = findings(conf, "PBX003")
    assert hits and hits[0].severity == "critical" and len(hits[0].fix) > 10


def test_an_undefined_variable_in_a_recording_path_is_left_as_written():
    dial = review.parse("[x]\nexten => 5,1,MixMonitor(/rec/${WHO}/a.wav,b)\n")
    assert review.recording_dirs(dial) == {"/rec/${WHO}"}


def test_expect_pairs_are_split_at_the_first_equals_sign(conf):
    assert review.main([str(conf), "--expect", "92025550123=trunk"]) == 0
    assert review.main([str(conf), "--expect", "92025550123=trunk=more"]) == 1

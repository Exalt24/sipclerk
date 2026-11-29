"""The PBX configuration review: every rule fires on the thing it names and stays quiet on the generated baseline."""
import json
from pathlib import Path

import pytest

from pbxkit import confgen, review, spec


@pytest.fixture
def conf(tmp_path: Path) -> Path:
    confgen.write(tmp_path)
    return tmp_path / "pbx"


def edit(conf: Path, name: str, old: str, new: str) -> None:
    text = (conf / name).read_text(encoding="utf-8")
    assert old in text, f"{old!r} not in {name}"
    (conf / name).write_text(text.replace(old, new, 1), encoding="utf-8", newline="\n")


def findings(conf: Path, rule: str | None = None) -> list[review.Finding]:
    out = review.review(conf)
    return [f for f in out if rule is None or f.rule == rule]


def serious(conf: Path) -> list[review.Finding]:
    return [f for f in review.review(conf) if f.rank() >= review.SEVERITIES.index("medium")]


# ---------------------------------------------------------------------------------------------------------------- baseline
def test_generated_baseline_has_nothing_medium_or_worse(conf):
    assert serious(conf) == []


def test_generated_baseline_only_reports_the_unencrypted_transport(conf):
    assert {f.rule for f in review.review(conf)} == {"PBX013"}


def test_cli_exits_zero_on_the_baseline(conf):
    assert review.main([str(conf)]) == 0


def test_cli_fail_on_info_exits_one_on_the_baseline(conf):
    assert review.main([str(conf), "--fail-on", "info"]) == 1


def test_cli_json_is_a_list_of_findings(conf, capsys):
    review.main([str(conf), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data and {"rule", "severity", "where", "message", "fix"} <= set(data[0])


def test_cli_exits_one_when_a_secret_is_weak(conf):
    edit(conf, "pjsip.conf", f"password={spec.sip_secret('1002')}", "password=1002")
    assert review.main([str(conf)]) == 1


def test_missing_directory_is_reported_not_crashed(tmp_path):
    assert review.review(tmp_path)  # no files at all: the review still answers, with findings


# ------------------------------------------------------------------------------------------------------------ PBX001 secrets
@pytest.mark.parametrize("secret,user,reason", [
    ("short", "1001", "characters"),
    ("1234567890123", "1001", "digits only"),
    ("password", "1001", "common default"),
    ("abababababab", "1001", "distinct"),
    ("aaaabbbbaaaabbbb", "1001", "distinct"),
    ("abcdefghijklmnop", "1001", "consecutive"),
    ("zz1001zzQx9vK2mLp", "1001", "user name"),
])
def test_weak_secret_is_named_with_its_reason(secret, user, reason):
    assert reason in (review.weak_secret_reason(secret, user) or "")


def test_a_common_default_of_enough_length_is_still_weak():
    assert review.weak_secret_reason("administrator", "x") == "a common default"


def test_a_strong_secret_passes():
    assert review.weak_secret_reason("kQ7vLw2xRt9ZpM4nYb3D", "1001", "1001") is None


def test_secret_at_the_length_limit_passes_and_one_below_fails():
    ok = "aB3dE6gH9jK2"
    assert len(ok) == review.MIN_SECRET_LENGTH and review.weak_secret_reason(ok, "x") is None
    assert "characters" in review.weak_secret_reason(ok[:-1], "x")


def test_review_flags_a_weak_secret_on_the_endpoint_it_belongs_to(conf):
    edit(conf, "pjsip.conf", f"password={spec.sip_secret('1003')}", "password=changeme")
    hits = findings(conf, "PBX001")
    assert len(hits) == 1 and "[1003]" in hits[0].where and hits[0].severity == "critical"


def test_review_flags_a_secret_equal_to_the_user_name(conf):
    edit(conf, "pjsip.conf", f"password={spec.sip_secret('1004')}", "password=1004")
    assert any(f.rule == "PBX001" and f.severity == "critical" for f in findings(conf))


def test_auth_section_without_password_is_flagged(conf):
    edit(conf, "pjsip.conf", f"password={spec.sip_secret('1005')}\n", "")
    assert any(f.rule == "PBX001" and "without a password" in f.message for f in findings(conf))


def test_generated_secrets_are_all_strong():
    for e in spec.EXTENSIONS:
        assert review.weak_secret_reason(spec.sip_secret(e.number), e.number) is None


# ---------------------------------------------------------------------------------------------------------------- PBX002 anonymous
def test_anonymous_endpoint_is_critical(conf):
    (conf / "pjsip.conf").write_text((conf / "pjsip.conf").read_text(encoding="utf-8") + "\n[anonymous]\ntype=endpoint\ncontext=from-internal\n", encoding="utf-8")
    assert any(f.rule == "PBX002" and f.severity == "critical" for f in findings(conf))


def test_anonymous_in_identifier_order_is_critical(conf):
    edit(conf, "pjsip.conf", "type=global\n", "type=global\nendpoint_identifier_order=ip,username,anonymous\n")
    assert any(f.rule == "PBX002" for f in findings(conf))


def test_endpoint_named_anonymous_in_any_case_is_caught(conf):
    (conf / "pjsip.conf").write_text((conf / "pjsip.conf").read_text(encoding="utf-8") + "\n[Anonymous]\ntype=endpoint\n", encoding="utf-8")
    assert any(f.rule == "PBX002" for f in findings(conf))


# ---------------------------------------------------------------------------------------------------------------- PBX003 trunk open
@pytest.mark.parametrize("match,severity", [
    ("0.0.0.0/0", "critical"),
    ("0.0.0.0/0.0.0.0", "critical"),
    ("*", "critical"),
    ("10.0.0.0/8", "high"),
    ("10.77.0.0/15", "high"),
])
def test_wide_or_open_identify_match_is_flagged(conf, match, severity):
    edit(conf, "pjsip.conf", f"match={spec.CARRIER_NET}", f"match={match}")
    hits = findings(conf, "PBX003")
    assert hits and hits[0].severity == severity


@pytest.mark.parametrize("match", ["10.77.30.0/24", "10.77.30.20/32", "10.77.30.20", "10.77.30.0/16"])
def test_narrow_identify_match_is_accepted(conf, match):
    edit(conf, "pjsip.conf", f"match={spec.CARRIER_NET}", f"match={match}")
    assert findings(conf, "PBX003") == []


def test_endpoint_with_neither_auth_nor_identify_is_flagged(conf):
    (conf / "pjsip.conf").write_text((conf / "pjsip.conf").read_text(encoding="utf-8") + "\n[mystery]\ntype=endpoint\ncontext=from-internal\n", encoding="utf-8")
    assert any(f.rule == "PBX003" and "mystery" in f.where for f in findings(conf))


def test_a_comma_list_with_one_open_entry_is_flagged(conf):
    edit(conf, "pjsip.conf", f"match={spec.CARRIER_NET}", f"match={spec.CARRIER_NET},0.0.0.0/0")
    assert any(f.rule == "PBX003" and f.severity == "critical" for f in findings(conf))


# ------------------------------------------------------------------------------------------------------------------ PBX004 ACL
def test_missing_acl_section_is_high(conf):
    text = (conf / "pjsip.conf").read_text(encoding="utf-8")
    start = text.index("; Only the lab networks")
    end = text.index("[endpoint-lan](!)")
    (conf / "pjsip.conf").write_text(text[:start] + text[end:], encoding="utf-8", newline="\n")
    hits = findings(conf, "PBX004")
    assert hits and hits[0].severity == "high"


def test_acl_that_permits_everything_counts_as_missing(conf):
    edit(conf, "pjsip.conf", "permit=10.77.0.0/255.255.0.0", "permit=0.0.0.0/0.0.0.0")
    assert findings(conf, "PBX004")


def test_acl_without_a_deny_all_counts_as_missing(conf):
    edit(conf, "pjsip.conf", "deny=0.0.0.0/0.0.0.0\n", "")
    assert findings(conf, "PBX004")


def test_endpoint_level_acl_on_every_endpoint_is_accepted(conf):
    text = (conf / "pjsip.conf").read_text(encoding="utf-8")
    start = text.index("; Only the lab networks")
    end = text.index("[endpoint-lan](!)")
    text = text[:start] + text[end:]
    text = text.replace("type=endpoint\n", "type=endpoint\nacl=office\n")
    (conf / "pjsip.conf").write_text(text, encoding="utf-8", newline="\n")
    assert findings(conf, "PBX004") == []


# ------------------------------------------------------------------------------------------------------------- PBX005 rate control
def test_missing_jail_file_is_high(conf):
    (conf / "fail2ban" / "jail.local").unlink()
    hits = findings(conf, "PBX005")
    assert any(f.severity == "high" and "jail" in f.message for f in hits)


@pytest.mark.parametrize("old,new", [
    ("maxretry = 5", "maxretry = 50"),
    ("bantime = 3600", "bantime = 60"),
    ("enabled = true", "enabled = false"),
    ("maxretry = 5", "maxretry = abc"),
])
def test_weak_or_disabled_jail_is_high(conf, old, new):
    edit(conf, "fail2ban/jail.local", old, new)
    assert any(f.rule == "PBX005" and f.severity == "high" for f in findings(conf))


def test_jail_limits_at_the_edge_are_accepted(conf):
    edit(conf, "fail2ban/jail.local", "maxretry = 5", f"maxretry = {review.MAX_RETRY_LIMIT}")
    edit(conf, "fail2ban/jail.local", "bantime = 3600", f"bantime = {review.MIN_BANTIME}")
    assert findings(conf, "PBX005") == []


def test_missing_security_log_channel_is_medium(conf):
    edit(conf, "logger.conf", "security => security", "; no security channel")
    assert any(f.rule == "PBX005" and f.severity == "medium" for f in findings(conf))


# ---------------------------------------------------------------------------------------------------------------- PBX006 catch-all
@pytest.mark.parametrize("pattern", ["_.", "_X.", "_!", "_N.", "_[0-9a-z*#]."])
def test_catch_all_in_the_trunk_context_is_high(conf, pattern):
    edit(conf, "extensions.conf", "[from-carrier]\n", f"[from-carrier]\nexten => {pattern},1,Hangup()\n")
    hits = findings(conf, "PBX006")
    assert hits and hits[0].severity == "high"


def test_catch_all_in_the_internal_context_is_medium(conf):
    edit(conf, "extensions.conf", "[from-internal]\n", "[from-internal]\nexten => _X.,1,Dial(PJSIP/${EXTEN}@carrier)\n")
    hits = findings(conf, "PBX006")
    assert hits and hits[0].severity == "medium"


@pytest.mark.parametrize("pattern", ["_9X.", "_9011.", "_100[1-6]", "_9NXXNXXXXXX"])
def test_specific_patterns_are_not_catch_alls(conf, pattern):
    assert not any(f.rule == "PBX006" for f in findings(conf))
    edit(conf, "extensions.conf", "[from-internal]\n", f"[from-internal]\nexten => {pattern},1,Hangup()\n")
    assert findings(conf, "PBX006") == []


# ---------------------------------------------------------------------------------------------------------- PBX007 recording dir
@pytest.mark.parametrize("mode,severity", [("777", "high"), ("772", "high"), ("755", "medium"), ("754", "medium")])
def test_recording_directory_modes(conf, mode, severity):
    edit(conf, "modes.txt", f"750 {confgen.RECDIR}", f"{mode} {confgen.RECDIR}")
    hits = findings(conf, "PBX007")
    assert hits and hits[0].severity == severity


def test_private_recording_directory_is_accepted(conf):
    assert findings(conf, "PBX007") == []


def test_undeclared_recording_directory_mode_is_low(conf):
    edit(conf, "modes.txt", f"750 {confgen.RECDIR}\n", "")
    hits = findings(conf, "PBX007")
    assert hits and hits[0].severity == "low"


def test_a_parent_directory_mode_applies_to_the_recording_directory(conf):
    edit(conf, "modes.txt", f"750 {confgen.RECDIR}", "777 /var/spool/asterisk")
    assert any(f.rule == "PBX007" and f.severity == "high" for f in findings(conf))


def test_recording_directories_are_read_from_mixmonitor_with_the_global_resolved(conf):
    dial = review.parse((conf / "extensions.conf").read_text(encoding="utf-8"))
    assert review.recording_dirs(dial) == {confgen.RECDIR}


# ----------------------------------------------------------------------------------------------------------- PBX008 voicemail PIN
@pytest.mark.parametrize("pin,reason", [
    ("123", "digits"), ("1001", "equal to the mailbox"), ("777777", "repeated"), ("123456", "consecutive"), ("654321", "consecutive"),
    ("1234", "consecutive"),
])
def test_weak_voicemail_pins_are_named(pin, reason):
    assert reason in (review.weak_pin_reason(pin, "1001") or "")


def test_a_random_pin_passes():
    assert review.weak_pin_reason("482913", "1001") is None


def test_review_flags_a_voicemail_pin_equal_to_the_mailbox(conf):
    edit(conf, "voicemail.conf", f"1002 => {spec.vm_pin('1002')},", "1002 => 1002,")
    assert any(f.rule == "PBX008" and "1002" in f.where for f in findings(conf))


def test_generated_voicemail_pins_are_all_acceptable():
    for e in spec.EXTENSIONS:
        assert review.weak_pin_reason(spec.vm_pin(e.number), e.number) is None


# ----------------------------------------------------------------------------------------------------- PBX009 NAT and media
@pytest.mark.parametrize("option", ["rtp_symmetric", "force_rport"])
def test_nat_endpoint_without_symmetric_media_is_high(conf, option):
    edit(conf, "pjsip.conf", f"{option}=yes\n", f"{option}=no\n")
    hits = [f for f in findings(conf, "PBX009") if option in f.message]
    assert hits and hits[0].severity == "high"


def test_nat_endpoint_without_rewrite_contact_is_high(conf):
    edit(conf, "pjsip.conf", "[endpoint-nat](!,endpoint-lan)\nrtp_symmetric=yes\nforce_rport=yes\nrewrite_contact=yes", "[endpoint-nat](!,endpoint-lan)\nrtp_symmetric=yes\nforce_rport=yes\nrewrite_contact=no")
    assert findings(conf, "PBX009")


def test_direct_media_left_at_the_pjsip_default_is_medium(conf):
    edit(conf, "pjsip.conf", "direct_media=no\ndtmf_mode=rfc4733\nrtp_symmetric=no", "dtmf_mode=rfc4733\nrtp_symmetric=no")
    assert any(f.rule == "PBX009" and f.severity == "medium" and "direct_media" in f.message for f in findings(conf))


def test_nat_is_recognised_from_the_template_name_alone(conf):
    # an endpoint that inherits the nat template but turns rtp_symmetric off must still be flagged
    edit(conf, "pjsip.conf", "[1002](endpoint-lan)\ntype=endpoint\n", "[1002](endpoint-nat)\ntype=endpoint\nrtp_symmetric=no\n")
    assert any(f.rule == "PBX009" and "[1002]" in f.where for f in findings(conf))


# ------------------------------------------------------------------------------------------------------------ PBX010 codecs
def test_endpoint_whose_codecs_do_not_meet_the_trunk_is_high(conf):
    edit(conf, "pjsip.conf", "[1001](endpoint-lan)\ntype=endpoint\nauth=1001\naors=1001\ncallerid=\"Alice\" <1001>\nmailboxes=1001@default\n",
         "[1001](endpoint-lan)\ntype=endpoint\nauth=1001\naors=1001\ncallerid=\"Alice\" <1001>\nmailboxes=1001@default\ndisallow=all\nallow=g722\n")
    hits = findings(conf, "PBX010")
    assert hits and "1001" in hits[0].where and "488" in hits[0].message


def test_endpoint_with_no_codec_at_all_is_high(conf):
    edit(conf, "pjsip.conf", "disallow=all\nallow=ulaw,alaw\ndirect_media=no\ndtmf_mode=rfc4733\nrtp_symmetric=no", "disallow=all\ndirect_media=no\ndtmf_mode=rfc4733\nrtp_symmetric=no")
    assert any(f.rule == "PBX010" and "no codec is allowed" in f.message for f in findings(conf))


def test_one_shared_codec_is_enough(conf):
    edit(conf, "pjsip.conf", "allow=ulaw,alaw\ndirect_media=no\ndtmf_mode=rfc4733\nrtp_symmetric=no", "allow=g722,alaw\ndirect_media=no\ndtmf_mode=rfc4733\nrtp_symmetric=no")
    assert findings(conf, "PBX010") == []


# --------------------------------------------------------------------------------------------------------- PBX011 registrations
@pytest.mark.parametrize("value", ["0", "6", "100", "x"])
def test_unbounded_or_large_max_contacts_is_medium(conf, value):
    edit(conf, "pjsip.conf", "max_contacts=1", f"max_contacts={value}")
    assert any(f.rule == "PBX011" for f in findings(conf))


def test_unset_max_contacts_is_medium(conf):
    edit(conf, "pjsip.conf", "max_contacts=1\n", "")
    assert any(f.rule == "PBX011" and "unset" in f.message for f in findings(conf))


@pytest.mark.parametrize("value", ["1", "2", str(review.MAX_CONTACTS_LIMIT)])
def test_small_max_contacts_is_accepted(conf, value):
    edit(conf, "pjsip.conf", "max_contacts=1", f"max_contacts={value}")
    assert findings(conf, "PBX011") == []


# ------------------------------------------------------------------------------------------------------------- PBX012 routes
def test_baseline_routes_match_the_expected_classes(conf):
    dial = review.parse((conf / "extensions.conf").read_text(encoding="utf-8"))
    assert review.classify_route(dial, "from-internal", "92025550123") == "trunk"
    assert review.classify_route(dial, "from-internal", "9011442071234567") == "blocked"
    assert review.classify_route(dial, "from-internal", "1002") == "endpoint"
    assert review.classify_route(dial, "from-internal", "700") == "queue"


def test_the_one_digit_short_pattern_sends_a_ten_digit_number_to_the_refusal(conf):
    edit(conf, "extensions.conf", f"exten => {confgen.OUTBOUND_PATTERN_OK},1", f"exten => {confgen.OUTBOUND_PATTERN_BROKEN},1")
    dial = review.parse((conf / "extensions.conf").read_text(encoding="utf-8"))
    assert review.classify_route(dial, "from-internal", "92025550123") == "blocked"
    hits = findings(conf, "PBX012")
    assert hits and "92025550123" in hits[0].message


def test_international_routed_to_the_trunk_is_critical(conf):
    edit(conf, "extensions.conf", "exten => _9011.,1,Playback(invalid)", "exten => _9011.,1,Dial(PJSIP/${EXTEN:1}@carrier,45)")
    hits = findings(conf, "PBX012")
    assert hits and hits[0].severity == "critical"


def test_a_number_that_matches_nothing_is_none(conf):
    dial = review.parse((conf / "extensions.conf").read_text(encoding="utf-8"))
    assert review.classify_route(dial, "from-internal", "5551234") == "none"


def test_custom_expectations_on_the_command_line(conf):
    assert review.main([str(conf), "--expect", "92025550123=blocked"]) == 1
    assert review.main([str(conf), "--expect", "92025550123=trunk"]) == 0


# ----------------------------------------------------------------------------------------------------------- PBX013 transport
def test_unencrypted_transport_is_info_only(conf):
    hits = findings(conf, "PBX013")
    assert hits and all(f.severity == "info" for f in hits)


# --------------------------------------------------------------------------------------------------------------- ordering
def test_findings_are_sorted_worst_first(conf):
    edit(conf, "pjsip.conf", f"password={spec.sip_secret('1002')}", "password=1002")
    ranks = [f.rank() for f in review.review(conf)]
    assert ranks == sorted(ranks, reverse=True)


def test_every_rule_id_is_documented_in_the_readme():
    text = (Path(__file__).resolve().parent.parent / "pbx" / "README.md").read_text(encoding="utf-8") if (Path(__file__).resolve().parent.parent / "pbx" / "README.md").exists() else None
    if text is None:
        pytest.skip("pbx/README.md is written after the code")
    for n in range(1, 14):
        assert f"PBX{n:03d}" in text


def test_allow_all_counts_as_every_codec(conf):
    edit(conf, "pjsip.conf", "allow=ulaw,alaw\ndirect_media=no\ndtmf_mode=rfc4733\nrtp_symmetric=no", "allow=all\ndirect_media=no\ndtmf_mode=rfc4733\nrtp_symmetric=no")
    assert findings(conf, "PBX010") == []


def test_a_codec_that_is_removed_with_a_bang_is_not_allowed(conf):
    edit(conf, "pjsip.conf", "allow=ulaw,alaw\ndirect_media=no\ndtmf_mode=rfc4733\nrtp_symmetric=no", "allow=!ulaw,!alaw\ndirect_media=no\ndtmf_mode=rfc4733\nrtp_symmetric=no")
    assert any(f.rule == "PBX010" and "no codec is allowed" in f.message for f in findings(conf))


def test_every_finding_has_a_where_a_message_and_a_fix(conf):
    edit(conf, "pjsip.conf", f"password={spec.sip_secret('1002')}", "password=1002")
    edit(conf, "modes.txt", f"750 {confgen.RECDIR}", f"777 {confgen.RECDIR}")
    edit(conf, "extensions.conf", "[from-carrier]\n", "[from-carrier]\nexten => _.,1,Hangup()\n")
    for f in review.review(conf):
        assert f.rule.startswith("PBX") and f.severity in review.SEVERITIES and f.where and f.message and f.fix

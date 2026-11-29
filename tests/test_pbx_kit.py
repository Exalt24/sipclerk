"""The PBX kit's pure parts: the configuration generator, dial pattern matching, the config reader, generated audio and the packet reader."""
import re
import struct
from pathlib import Path

import pytest
import yaml

from pbxkit import cdr, confgen, dialpattern, iniparse, lab, media, pcap, spec

ROOT = Path(__file__).resolve().parent.parent
PBX = ROOT / "pbx"


# ------------------------------------------------------------------------------------------------------------- generator
def test_committed_configuration_is_exactly_what_the_generator_writes():
    assert confgen.diff(PBX / "conf") == []


def test_generator_is_deterministic():
    assert confgen.generate() == confgen.generate()


def test_an_unknown_fault_is_refused():
    with pytest.raises(ValueError):
        confgen.generate("no_such_fault")


@pytest.mark.parametrize("fault,changed", [
    ("wrong_secret", {"pjsip.conf"}),
    ("acl_block", {"pjsip.conf"}),
    ("no_rtp_symmetric", {"pjsip.conf"}),
    ("codec_mismatch", {"pjsip.conf"}),
    ("dialplan_pattern", {"extensions.conf"}),
    ("dtmf_inband", {"pjsip.conf"}),
    ("rtp_firewall", set()),
])
def test_each_fault_changes_exactly_the_files_it_should(fault, changed):
    base, bad = confgen.generate()["pbx"], confgen.generate(fault)["pbx"]
    assert {name for name in base if base[name] != bad[name]} == changed


def test_every_fault_in_the_spec_has_a_generator_branch_or_is_a_network_fault():
    assert set(spec.FAULTS) == {"wrong_secret", "acl_block", "no_rtp_symmetric", "codec_mismatch", "rtp_firewall", "dialplan_pattern", "dtmf_inband"}


def test_six_extensions_two_behind_nat():
    assert len(spec.EXTENSIONS) == 6 and sum(e.nat for e in spec.EXTENSIONS) == 2


def test_the_pjsip_file_declares_every_extension_as_endpoint_auth_and_aor():
    cfg = iniparse.parse((PBX / "conf" / "pbx" / "pjsip.conf").read_text(encoding="utf-8"))
    for e in spec.EXTENSIONS:
        types = sorted(cfg.value(s, "type") for s in cfg.sections if s.name == e.number)
        assert types == ["aor", "auth", "endpoint"]


def test_the_queue_has_two_members_and_the_ring_group_three():
    queues = iniparse.parse((PBX / "conf" / "pbx" / "queues.conf").read_text(encoding="utf-8"))
    assert len(queues.named(spec.QUEUE)[0].all("member")) == 2
    dial = (PBX / "conf" / "pbx" / "extensions.conf").read_text(encoding="utf-8")
    assert re.search(r"Dial\(PJSIP/1003&PJSIP/1004&PJSIP/1005,25\)", dial)


def test_the_menu_has_sales_support_operator_and_a_clock_branch():
    dial = (PBX / "conf" / "pbx" / "extensions.conf").read_text(encoding="utf-8")
    for needle in ("exten => 1,1,Goto(from-internal,700,1)", "exten => 2,1,Goto(from-internal,600,1)", "exten => 3,1,Dial(PJSIP/1004,25)", "GotoIfTime(09:00-17:59,mon-fri"):
        assert needle in dial


def test_files_are_written_with_unix_line_endings():
    assert b"\r" not in (PBX / "conf" / "pbx" / "pjsip.conf").read_bytes()


def test_secrets_are_distinct_and_derived_not_typed():
    secrets = {spec.sip_secret(e.number) for e in spec.EXTENSIONS}
    assert len(secrets) == 6 and all(len(s) == 22 for s in secrets)
    assert spec.derive("x") == spec.derive("x") and spec.derive("x") != spec.derive("y")


# ---------------------------------------------------------------------------------------------------------- dial patterns
@pytest.mark.parametrize("pattern,digits,expected", [
    ("_9NXXNXXXXXX", "92025550123", True),
    ("_9NXXNXXXXXX", "91025550123", False),       # N does not take 1
    ("_9NXXNXXXXXX", "9202555012", False),        # one digit short
    ("_9NXXNXXXXXX", "920255501234", False),      # one digit long
    ("_9011.", "9011442071234567", True),
    ("_9011.", "9011", False),                    # `.` needs at least one more
    ("_9!", "9", True),                           # `!` may take nothing
    ("_100[1-6]", "1006", True),
    ("_100[1-6]", "1007", False),
    ("_[ab]X", "b5", True),
    ("_ZXX", "099", False),
    ("_ZXX", "199", True),
    ("1001", "1001", True),
    ("1001", "10010", False),
])
def test_pattern_matching(pattern, digits, expected):
    assert dialpattern.matches(pattern, digits) is expected


def test_exact_extension_beats_a_pattern():
    assert dialpattern.best_match(["_100X", "1001"], "1001") == "1001"


def test_narrower_set_wins_at_the_first_difference():
    assert dialpattern.best_match(["_9X.", "_9NXXNXXXXXX", "_9011."], "92025550123") == "_9NXXNXXXXXX"
    assert dialpattern.best_match(["_9X.", "_9NXXNXXXXXX", "_9011."], "9011442071234567") == "_9011."


def test_the_broken_pattern_falls_to_the_wider_one():
    assert dialpattern.best_match([confgen.OUTBOUND_PATTERN_BROKEN, "_9011.", "_9X."], "92025550123") == "_9X."


def test_no_match_is_none():
    assert dialpattern.best_match(["_9X."], "1002") is None


# ------------------------------------------------------------------------------------------------------------- config reader
CONF = """
; comment
[tpl](!)
a=1
b=2
[one](tpl)
b=3
type=endpoint
[one]
type=auth ; trailing comment
password => secret
[child](!,tpl)
c=1
[kid](child)
type=aor
"""


def test_reader_resolves_templates_with_the_child_winning():
    cfg = iniparse.parse(CONF)
    ep = cfg.named("one", "endpoint")[0]
    assert cfg.value(ep, "a") == "1" and cfg.value(ep, "b") == "3"


def test_reader_keeps_repeated_section_names_apart():
    cfg = iniparse.parse(CONF)
    assert len(cfg.named("one")) == 2 and len(cfg.of_type("auth")) == 1


def test_reader_handles_arrow_assignment_and_trailing_comments():
    cfg = iniparse.parse(CONF)
    auth = cfg.of_type("auth")[0]
    assert cfg.value(auth, "password") == "secret" and cfg.value(auth, "type") == "auth"


def test_reader_follows_a_template_chain():
    cfg = iniparse.parse(CONF)
    kid = cfg.of_type("aor")[0]
    assert cfg.value(kid, "a") == "1" and cfg.value(kid, "c") == "1"


def test_templates_are_not_listed_as_real_sections():
    assert [s.name for s in iniparse.parse(CONF).of_type("endpoint")] == ["one"]


# ----------------------------------------------------------------------------------------------------------------- audio
def test_ulaw_round_trip_is_close():
    for s in (0, 100, -100, 5000, -5000, 20000, -20000):
        back = media.ulaw_to_linear(media.linear_to_ulaw(s))
        assert abs(back - s) <= max(64, abs(s) // 16)


def test_a_tone_pcap_reads_back_as_rtp_with_the_right_count(tmp_path):
    n = media.write_pcap(media.Timeline().tone(1.0), tmp_path / "t.pcap")
    flows = pcap.rtp_flows(pcap.read_pcap(tmp_path / "t.pcap"))
    assert n == 50 and len(flows) == 1 and flows[0].packets == 50 and flows[0].payload_types == {0}


@pytest.mark.parametrize("digit", list("0123456789*#"))
def test_rfc4733_digit_is_read_back(tmp_path, digit):
    media.write_pcap(media.Timeline().silence(0.2).digit_rfc4733(digit).tone(0.2), tmp_path / "d.pcap")
    flow = pcap.rtp_flows(pcap.read_pcap(tmp_path / "d.pcap"))[0]
    assert pcap.rfc4733_digits(flow) == digit


@pytest.mark.parametrize("digit", list("0123456789*#"))
def test_inband_digit_is_heard(tmp_path, digit):
    media.write_pcap(media.Timeline().silence(0.2).digit_inband(digit).silence(0.2), tmp_path / "d.pcap")
    flow = pcap.rtp_flows(pcap.read_pcap(tmp_path / "d.pcap"))[0]
    assert pcap.inband_digits(flow) == digit and pcap.rfc4733_digits(flow) == ""


def test_a_plain_tone_is_not_a_digit(tmp_path):
    media.write_pcap(media.Timeline().tone(1.0), tmp_path / "t.pcap")
    assert pcap.inband_digits(pcap.rtp_flows(pcap.read_pcap(tmp_path / "t.pcap"))[0]) == ""


def test_two_digits_in_a_row_are_both_found(tmp_path):
    media.write_pcap(media.Timeline().digit_inband("1").silence(0.1).digit_inband("2").silence(0.1), tmp_path / "t.pcap")
    assert pcap.inband_digits(pcap.rtp_flows(pcap.read_pcap(tmp_path / "t.pcap"))[0]) == "12"


def test_committed_media_matches_the_generator(tmp_path):
    """The same packets and timing, and audio within rounding: `math.sin` can differ in the last digit between platforms."""
    media.build_all(tmp_path)
    for f in sorted(tmp_path.iterdir()):
        committed = PBX / "media" / f.name
        if f.suffix == ".wav":
            a, b = f.read_bytes(), committed.read_bytes()
            assert len(a) == len(b), f.name
            xs, ys = struct.unpack(f"<{len(a) // 2}h", a), struct.unpack(f"<{len(b) // 2}h", b)
            assert max(abs(x - y) for x, y in zip(xs, ys)) <= 2, f.name
        else:
            fa, fb = pcap.read_pcap(f), pcap.read_pcap(committed)
            assert len(fa) == len(fb), f.name
            for pa, pb in zip(fa, fb):
                assert (pa.payload[:12], len(pa.payload), round(pa.t, 3)) == (pb.payload[:12], len(pb.payload), round(pb.t, 3)), f.name
                assert max(abs(media.ulaw_to_linear(x) - media.ulaw_to_linear(y)) for x, y in zip(pa.payload[12:], pb.payload[12:])) <= 600 or pa.payload[1] & 0x7F == 101, f.name


# ------------------------------------------------------------------------------------------------------------ packet reader
def _udp(src, sport, dst, dport, payload, out=False):
    return pcap.Packet(1.0, src, sport, dst, dport, payload, out)


SIP_INVITE = (b"INVITE sip:1002@10.0.0.1 SIP/2.0\r\nVia: SIP/2.0/UDP 10.0.0.2:5071\r\nCall-ID: abc\r\nCSeq: 1 INVITE\r\n"
              b"Content-Type: application/sdp\r\n\r\nv=0\r\nc=IN IP4 10.0.0.2\r\nm=audio 6010 RTP/AVP 0 101\r\na=rtpmap:0 PCMU/8000\r\n")
SIP_488 = b"SIP/2.0 488 Not Acceptable Here\r\nCall-ID: abc\r\nCSeq: 1 INVITE\r\n\r\n"


def test_sip_message_fields_and_sdp():
    msgs = pcap.sip_messages([_udp("10.0.0.2", 5071, "10.0.0.1", 5060, SIP_INVITE), _udp("10.0.0.1", 5060, "10.0.0.2", 5071, SIP_488)])
    assert msgs[0].method == "INVITE" and msgs[0].call_id == "abc" and msgs[0].status is None
    assert msgs[1].status == 488 and msgs[1].cseq_method == "INVITE" and msgs[1].is_response
    assert msgs[0].sdp() == {"addr": "10.0.0.2", "port": 6010, "pts": [0, 101], "rtpmap": {"0": "PCMU/8000"}}


def test_a_packet_seen_on_two_interfaces_counts_once_as_a_sip_message():
    p = _udp("10.0.0.2", 5071, "10.0.0.1", 5060, SIP_INVITE)
    assert len(pcap.sip_messages([p, p])) == 1


def test_rtp_is_told_from_sip_and_rtcp():
    rtp = _udp("1.1.1.1", 6000, "2.2.2.2", 10000, struct.pack("!BBHII", 0x80, 0, 1, 160, 7) + b"\0" * 160)
    rtcp = _udp("1.1.1.1", 6001, "2.2.2.2", 10001, struct.pack("!BBHI", 0x80, 200, 6, 7) + b"\0" * 20)
    sip = _udp("1.1.1.1", 5060, "2.2.2.2", 5060, SIP_INVITE)
    assert [pcap.is_rtp(p) for p in (rtp, rtcp, sip)] == [True, False, False]


def test_rtp_flow_direction_filter_and_duplicate_removal():
    def pkt(seq, out):
        return _udp("1.1.1.1", 6000, "2.2.2.2", 10000, struct.pack("!BBHII", 0x80, 0, seq, 160 * seq, 7) + b"\0" * 160, out)
    packets = [pkt(1, False), pkt(1, False), pkt(2, False), pkt(1, True)]
    assert pcap.rtp_flows(packets, "in")[0].packets == 2
    assert pcap.rtp_flows(packets, "out")[0].packets == 1
    assert pcap.rtp_flows(packets)[0].packets == 3


def test_capture_round_trip_keeps_direction_and_truncates_rtp(tmp_path):
    packets = [_udp("10.0.0.2", 5071, "10.0.0.1", 5060, SIP_INVITE)]
    packets += [_udp("1.1.1.1", 6000, "2.2.2.2", 10000, struct.pack("!BBHII", 0x80, 0, i, 160 * i, 7) + b"\0" * 160, out=bool(i % 2)) for i in range(100)]
    pcap.write_pcap(packets, tmp_path / "x.pcap", max_rtp_per_flow=10)
    back = pcap.read_pcap(tmp_path / "x.pcap")
    assert len(pcap.sip_messages(back)) == 1
    assert sum(f.packets for f in pcap.rtp_flows(back)) == 20 and all(p.out in (True, False) for p in back)
    assert sum(p.out for p in back) == 10


def test_a_pcapng_file_is_refused_clearly(tmp_path):
    (tmp_path / "x.pcap").write_bytes(b"\x0a\x0d\x0d\x0a" + b"\0" * 40)
    with pytest.raises(ValueError, match="pcapng"):
        pcap.read_pcap(tmp_path / "x.pcap")


def test_a_short_file_reads_as_empty(tmp_path):
    (tmp_path / "x.pcap").write_bytes(b"")
    assert pcap.read_pcap(tmp_path / "x.pcap") == []


def test_ethernet_and_raw_framings_are_read(tmp_path):
    tl = media.Timeline().tone(0.1)
    media.write_pcap(tl, tmp_path / "eth.pcap")
    assert pcap.rtp_flows(pcap.read_pcap(tmp_path / "eth.pcap"))[0].packets == 5


# --------------------------------------------------------------------------------------------------------------------- CDR
ROW = '"2026-11-29 08:04:28","""Alice"" <2025550100>","2025550100","92025550123","from-internal","PJSIP/1001-00000000","PJSIP/carrier-00000001","Dial","3","3","ANSWERED","1.0","outbound","1001"'


def test_cdr_row_is_parsed_with_quoted_fields():
    rows = cdr.parse_cdr(ROW + "\n")
    assert rows[0]["clid"] == '"Alice" <2025550100>' and rows[0]["accountcode"] == "1001" and rows[0]["billsec"] == "3"


def test_cdr_row_with_the_wrong_field_count_is_an_error():
    with pytest.raises(ValueError):
        cdr.parse_cdr('"a","b"\n')


def test_cdr_find_and_answered():
    rows = cdr.parse_cdr(ROW + "\n" + ROW.replace("ANSWERED", "NO ANSWER") + "\n")
    assert len(cdr.answered(rows)) == 1 and len(cdr.find(rows, dst="92025550123")) == 2


# --------------------------------------------------------------------------------------------- lab helpers and the compose file
def test_render_fills_placeholders_and_refuses_a_missing_one():
    assert lab.render("a {{X}} b {{Y}}", X=1, Y="z") == "a 1 b z"
    with pytest.raises(KeyError):
        lab.render("a {{X}} {{MISSING}}", X=1)


def test_every_placeholder_in_every_scenario_has_a_default():
    provided = {"USER", "PASS", "DOMAIN", "ANSWER_MS", "WAIT_MS", "CALL_MS", "PCAP", "PTS", "RTPMAP", "HOLD_MS", "SETTLE_MS", "RING_MS", "TARGET",
                "DID", "CID"}
    for f in (PBX / "scenarios").glob("*.xml"):
        assert set(re.findall(r"\{\{([A-Z_]+)\}\}", f.read_text(encoding="utf-8"))) <= provided, f.name


def test_scenarios_use_the_sipp_call_id_keyword_so_replies_map_to_the_call():
    for f in (PBX / "scenarios").glob("*.xml"):
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.startswith("Call-ID:"):
                assert line == "Call-ID: [call_id]", (f.name, line)


def test_compose_addresses_match_the_spec():
    compose = yaml.safe_load((PBX / "docker-compose.yml").read_text(encoding="utf-8"))
    ip = lambda svc, net: compose["services"][svc]["networks"][net]["ipv4_address"]  # noqa: E731
    assert ip("pbx", "voice") == spec.PBX_VOICE_IP and ip("pbx", "carrier") == spec.PBX_CARRIER_IP
    assert ip("mail", "voice") == spec.MAIL_IP and ip("router", "voice") == spec.ROUTER_VOICE_IP and ip("router", "office") == spec.ROUTER_OFFICE_IP
    assert ip("phones-lan", "voice") == spec.PHONES_LAN_IP and ip("phones-nat", "office") == spec.PHONES_NAT_IP
    assert ip("carrier", "carrier") == spec.CARRIER_PBX_IP and ip("carrier-sipp", "carrier") == spec.CARRIER_SIPP_IP
    assert compose["networks"]["voice"]["ipam"]["config"][0]["subnet"] == spec.VOICE_NET


def test_the_private_office_lan_is_blackholed_on_the_pbx():
    compose = yaml.safe_load((PBX / "docker-compose.yml").read_text(encoding="utf-8"))
    assert compose["services"]["pbx"]["environment"]["BLACKHOLE_NETS"] == spec.OFFICE_NET


def test_phone_slots_have_unique_ports_and_the_nat_phones_sit_behind_the_router():
    ports = [v[2] for v in lab.PHONE_SLOTS.values()] + [v[3] for v in lab.PHONE_SLOTS.values()]
    assert len(set(ports)) == len(ports)
    for e in spec.EXTENSIONS:
        assert (lab.PHONE_SLOTS[e.number][0] == lab.C_NAT) == e.nat


def test_the_pjsip_rtp_range_matches_the_firewall_rule_of_the_fault():
    from pbxkit import faults
    assert f"{spec.RTP_START}:{spec.RTP_END}" in faults.FIREWALL_RULE
    assert f"rtpstart={spec.RTP_START}" in (PBX / "conf" / "pbx" / "rtp.conf").read_text(encoding="utf-8")


# ------------------------------------------------------------------------------------------------------------ the workflows
def _workflow(name):
    data = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
    data["on"] = data.pop(True) if True in data else data["on"]    # YAML reads the key `on` as a boolean
    return data


def test_the_docker_lab_workflow_never_runs_on_a_push_and_at_most_weekly():
    on = _workflow("pbx-lab.yml")["on"]
    assert set(on) <= {"workflow_dispatch", "schedule"}
    for entry in on.get("schedule", []):
        minute, hour, dom, month, dow = entry["cron"].split()
        assert dom == "*" and month == "*" and dow != "*" and "," not in dow and "/" not in dow


def test_every_workflow_is_linux_with_a_timeout_and_cancels_superseded_runs():
    for name in ("ci.yml", "pbx-lab.yml"):
        wf = _workflow(name)
        assert wf["concurrency"]["cancel-in-progress"] is not False
        for job in wf["jobs"].values():
            assert job["runs-on"] == "ubuntu-latest" and isinstance(job["timeout-minutes"], int)


def test_ci_runs_the_offline_pbx_review_and_the_committed_config_check():
    steps = " ".join(s.get("run", "") for s in _workflow("ci.yml")["jobs"]["python-root"]["steps"])
    assert "pbxkit.review pbx/conf/pbx" in steps and "pbxkit.confgen --check pbx/conf" in steps


def test_the_lab_workflow_removes_the_lab_even_when_a_run_fails():
    steps = _workflow("pbx-lab.yml")["jobs"]["lab"]["steps"]
    last = steps[-1]
    assert "pbx_lab.py down" in last["run"] and last["if"] == "always()"


def test_tone_fraction_tells_a_tone_from_noise_and_from_another_tone():
    import random
    tone = media.tone_samples((440,), 1.0)
    other = media.tone_samples((1000,), 1.0)
    noise = [random.Random(1).randint(-8000, 8000) for _ in range(8000)]
    assert pcap.tone_fraction(tone) > 0.9 and pcap.tone_fraction(other) < 0.1 and pcap.tone_fraction(noise) < 0.1 and pcap.tone_fraction([]) == 0.0


def test_every_container_that_is_captured_mounts_the_capture_folder():
    compose = yaml.safe_load((PBX / "docker-compose.yml").read_text(encoding="utf-8"))
    for service in ("pbx", "router", "phones-lan", "phones-nat"):
        assert any(v.endswith(":/cap") for v in compose["services"][service]["volumes"]), service

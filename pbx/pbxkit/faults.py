"""The seven faults of the troubleshooting set: how each is induced, the probe that shows it, and how it is put right.

A fault is induced in the Docker lab (a changed generated file, or a firewall rule on the NAT router), the probe places the
call a user would, and `Evidence` is collected from the PBX, the router and the phone's host. `diagnose.diagnose` reads that
evidence and names the failing layer; the fix is applied and the same probe must then pass.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from . import pcap, runs, spec
from .evidence import Evidence
from .lab import C_PBX, C_ROUTER, RTPMAP_PCMU_NO_EVENTS, Lab, sh
from .runs import Session

FIREWALL_RULE = ["iptables", "-I", "FORWARD", "-p", "udp", "--dport", f"{spec.RTP_START}:{spec.RTP_END}", "-j", "DROP"]
FIREWALL_RULE_REMOVE = ["iptables", "-D", "FORWARD", "-p", "udp", "--dport", f"{spec.RTP_START}:{spec.RTP_END}", "-j", "DROP"]


@dataclass(frozen=True)
class Fault:
    id: str
    title: str
    symptom: str                    # what the user would report
    layer: str                      # the layer the diagnosis must name
    config_fault: str | None        # the fault name given to confgen, None when the fault is in the network
    probe: Callable[[Lab, str], Evidence]


def probe_register(ext: str, symptom: str) -> Callable[[Lab, str], Evidence]:
    def run(lab: Lab, name: str) -> Evidence:
        runs.prep(lab)
        with Session(lab, name, hosts={C_PBX: "pbx"}) as s:
            rc = lab.phone(ext, "register", HOLD_MS=300).wait(40)
        return s.evidence(f"register-{ext}", rc == 0, symptom, meta={"rc": rc, "ext": ext})
    return run


def probe_call(caller: str, callee: str, symptom: str) -> Callable[[Lab, str], Evidence]:
    def run(lab: Lab, name: str) -> Evidence:
        _, ev = runs.call_ext(lab, caller, callee, session_name=name, full=True)
        ev.symptom = symptom
        ev.meta.update({"caller": caller, "callee": callee})
        return ev
    return run


def probe_outbound(symptom: str) -> Callable[[Lab, str], Evidence]:
    def run(lab: Lab, name: str) -> Evidence:
        runs.prep(lab)
        with Session(lab, name, hosts=runs.CAPTURE_HOSTS) as s:
            rc = lab.phone("1001", "phone_call", TARGET="92025550123", HOLD_MS=3500, RING_MS=30000).wait(60)
            time.sleep(1.0)
        inv = [m for m in pcap.sip_messages(s.packets("pbx")) if m.method == "INVITE" and m.dst == spec.CARRIER_PBX_IP]
        return s.evidence("outbound-92025550123", bool(inv), symptom, meta={"rc": rc, "dialled": "92025550123"})
    return run


def probe_ivr(symptom: str) -> Callable[[Lab, str], Evidence]:
    def run(lab: Lab, name: str) -> Evidence:
        _, ev = runs.carrier_ivr(lab, "1", "ivr_1_inband.pcap", pts="0", rtpmap=RTPMAP_PCMU_NO_EVENTS, full=True)
        ev.symptom = symptom
        ev.ok = "Queue(" in ev.log
        return ev
    return run


FAULTS: tuple[Fault, ...] = (
    Fault("wrong_secret", "Registration fails with 401: the secret on the PBX differs from the phone's",
          "Alice says her phone shows 'registration failed' since the password was changed.", "sip-auth", "wrong_secret",
          probe_register("1001", "Alice says her phone shows 'registration failed' since the password was changed.")),
    Fault("acl_block", "Registration fails with 403: the PBX ACL does not permit the phone's network",
          "Carol's phone cannot register at all, and nothing else changed on her side.", "sip-access", "acl_block",
          probe_register("1003", "Carol's phone cannot register at all, and nothing else changed on her side.")),
    Fault("no_rtp_symmetric", "One-way audio from a phone behind NAT: rtp_symmetric and force_rport are off",
          "Erin, in the branch office behind the router, can be heard by Carol but hears nothing.", "nat-media", "no_rtp_symmetric",
          probe_call("1005", "1003", "Erin, in the branch office behind the router, can be heard by Carol but hears nothing.")),
    Fault("codec_mismatch", "Calls fail with 488: the endpoint only allows a codec the phone does not offer",
          "Alice dials 1002 and gets a fast busy; the phone says 'not acceptable here'.", "sdp-codec", "codec_mismatch",
          probe_call("1001", "1002", "Alice dials 1002 and gets a fast busy; the phone says 'not acceptable here'.")),
    Fault("rtp_firewall", "No audio either way: the firewall drops the PBX media port range",
          "Calls from the branch office connect and ring, then both sides hear silence.", "firewall-media", None,
          probe_call("1005", "1003", "Calls from the branch office connect and ring, then both sides hear silence.")),
    Fault("dialplan_pattern", "Outside calls go to the wrong route: the outbound pattern is one digit short",
          "Alice dials 9 and a ten digit number and hears a recorded refusal instead of the call going out.", "dialplan", "dialplan_pattern",
          probe_outbound("Alice dials 9 and a ten digit number and hears a recorded refusal instead of the call going out.")),
    Fault("dtmf_inband", "Menu key presses are ignored: the carrier sends digits as tones, the trunk listens for RFC 4733 events",
          "A caller presses 1 for sales and the menu waits, then connects them to the operator instead.", "dtmf", "dtmf_inband",
          probe_ivr("A caller presses 1 for sales and the menu waits, then connects them to the operator instead.")),
)


def by_id(fault_id: str) -> Fault:
    return next(f for f in FAULTS if f.id == fault_id)


def inject(lab: Lab, fault: Fault) -> None:
    if fault.id == "rtp_firewall":
        lab.apply_config(None)
        sh(["docker", "exec", C_ROUTER, *FIREWALL_RULE])
    else:
        lab.apply_config(fault.config_fault)


def fix(lab: Lab, fault: Fault) -> None:
    if fault.id == "rtp_firewall":
        sh(["docker", "exec", C_ROUTER, *FIREWALL_RULE_REMOVE])
    else:
        lab.apply_config(None)

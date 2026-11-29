"""Text blocks for the run logs in docs/test-runs: one per fault, with the symptom, the evidence read back, the diagnosis and the fix."""
from __future__ import annotations

import re

from . import pcap
from .diagnose import Diagnosis
from .evidence import Evidence
from .runs import flow_lines, names, sip_lines

LOG_KEEP = re.compile(r"WARNING|ERROR|NOTICE|did not pass ACL|Failed to authenticate|Playing '|Executing \[(?:9\d+@|t@ivr)|Queue\(|DTMF")


def evidence_lines(ev: Evidence, who: dict[str, str] | None = None) -> list[str]:
    who = who or names()
    out = ["SIP at the PBX (OPTIONS and NOTIFY keep-alives left out):"]
    out += [f"  {ln}" for ln in sip_lines(ev.pbx)]
    out.append("RTP at the PBX:")
    out += [f"  {ln}" for ln in flow_lines(ev.pbx, who)] or ["  none"]
    if ev.router:
        out.append("RTP at the NAT router (in = entering it, out = leaving it):")
        for d in ("in", "out"):
            for f in pcap.rtp_flows(ev.router, d):
                out.append(f"  {d:3} {who.get(f.src, f.src)}:{f.sport} -> {who.get(f.dst, f.dst)}:{f.dport}  {f.packets} packets")
        if not pcap.rtp_flows(ev.router):
            out.append("  none")
    if ev.phone:
        out.append("RTP at the phone's own host:")
        out += [f"  {ln}" for ln in flow_lines(ev.phone, who)] or ["  none"]
    keep = [ln.strip()[:210] for ln in ev.log.splitlines() if LOG_KEEP.search(ln) and "Remote UNIX" not in ln][-8:]
    if keep:
        out.append("PBX log, the lines that matter:")
        out += [f"  {ln}" for ln in keep]
    return out


def diagnosis_lines(d: Diagnosis) -> list[str]:
    out = [f"diagnosis: {d.fault} | layer: {d.layer}", f"  {d.summary}"]
    out += [f"  evidence: {e}" for e in d.evidence]
    if d.fix:
        out.append(f"  fix: {d.fix}")
    return out


def capture_totals(paths) -> dict[str, int]:
    """SIP calls answered and RTP packets seen, summed over PBX captures (each packet appears once in a capture of one host)."""
    paths = list(paths)
    calls = rtp = invites = 0
    for path in paths:
        pk = pcap.read_pcap(path)
        sip = pcap.sip_messages(pk)
        invites += len({m.call_id for m in sip if m.method == "INVITE"})
        calls += len({m.call_id for m in sip if m.status == 200 and m.cseq_method == "INVITE"})
        rtp += sum(f.packets for d in ("in", "out") for f in pcap.rtp_flows(pk, d))
    return {"captures": len(paths), "invite_dialogs": invites, "calls_answered": calls, "rtp_packets": rtp}


def fault_block(index: int, fault_id: str, title: str, symptom: str, induced: str, ev_fault: Evidence, d_fault: Diagnosis,
                fixed: str, ev_fixed: Evidence, d_fixed: Diagnosis, static: list[str]) -> str:
    out = [f"### Fault {index}: {fault_id}", title, f"Symptom a user would report: {symptom}", f"Induced: {induced}", "",
           f"-- with the fault: the probe call {'worked' if ev_fault.ok else 'FAILED'} --"]
    out += evidence_lines(ev_fault)
    out += diagnosis_lines(d_fault)
    out += ["", f"-- fix applied: {fixed} --", f"-- after the fix: the probe call {'worked' if ev_fixed.ok else 'FAILED'} --"]
    out += evidence_lines(ev_fixed)
    out += diagnosis_lines(d_fixed)
    out += ["", "static review (pbx/pbxkit/review.py) of the faulty configuration: " + ("; ".join(static) if static else "nothing flagged, this one is only visible at run time")]
    return "\n".join(out)

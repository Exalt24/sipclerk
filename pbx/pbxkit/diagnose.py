"""Name the failing layer of a call from the evidence, the way a support engineer reads a ticket: SIP first, then media, then the dial plan.

    diagnose(evidence) -> Diagnosis(fault, layer, summary, evidence lines, fix)

`fault` is one of the ids in `spec.FAULTS`, "healthy" when the call did what a user expects, or "unknown". Every rule reads
only captures and log lines, never the lab's configuration, so it works on a capture from any PBX that logs like this one.
"""
from __future__ import annotations

import ipaddress
import re
from collections import defaultdict
from dataclasses import dataclass

from . import pcap
from .evidence import Evidence

RTP_OK = 20            # packets in one direction that count as audio (committed fixtures keep 140 per flow, close to three seconds)


@dataclass(frozen=True)
class Diagnosis:
    fault: str
    layer: str
    summary: str
    evidence: tuple[str, ...]
    fix: str


def _private(addr: str) -> bool:
    return ipaddress.ip_address(addr).is_private


def _log_lines(log: str, pattern: str, limit: int = 3) -> list[str]:
    return [ln.strip()[:200] for ln in log.splitlines() if re.search(pattern, ln)][:limit]


def _acl(ev: Evidence, sip: list[pcap.SipMessage]) -> Diagnosis | None:
    refused = [m for m in sip if m.status == 403]
    logged = _log_lines(ev.log, r"did not pass ACL test|failure to pass ACL")
    if not refused and not logged:
        return None
    first = refused[0] if refused else None
    lines = [f"{first.src} answered {first.start} to a {first.cseq_method} from {first.dst}" if first else "the PBX log reports an ACL rejection"] + logged
    return Diagnosis("acl_block", "sip-access", "The PBX refuses the phone's address before it even asks for a password: 403 Forbidden and an ACL rejection in the log.",
                     tuple(lines), "Permit the phone's network in the type=acl section of pjsip.conf (or the endpoint's acl), then `pjsip reload`.")


def _auth(ev: Evidence, sip: list[pcap.SipMessage]) -> Diagnosis | None:
    seen: dict[str, int] = defaultdict(int)
    for m in sip:
        if m.status == 401 and m.cseq_method == "REGISTER":
            seen[m.call_id] += 1
    looped = [cid for cid, n in seen.items() if n >= 2]
    if not looped:
        return None
    account = re.search(r'AccountID="(\d+)"', ev.security_log)
    lines = [f"REGISTER {looped[0]} was answered 401 twice: the second request already carried the phone's credentials"]
    lines += _log_lines(ev.log, r"Failed to authenticate")
    lines += _log_lines(ev.security_log, r"ChallengeResponseFailed", 1)
    who = f" for {account.group(1)}" if account else ""
    return Diagnosis("wrong_secret", "sip-auth", f"The phone's credentials were refused twice{who}: the password the phone sends is not the one the PBX holds.",
                     tuple(lines), "Set the same secret on the phone and in the auth section of pjsip.conf (a changed password is the usual cause), then reload.")


def _codec(ev: Evidence, sip: list[pcap.SipMessage]) -> Diagnosis | None:
    refused = [m for m in sip if m.status == 488 and m.cseq_method == "INVITE"]
    if not refused:
        return None
    offers = [m for m in sip if m.method == "INVITE" and m.call_id == refused[0].call_id and m.sdp()]
    pts = offers[-1].sdp()["pts"] if offers else []
    maps = offers[-1].sdp()["rtpmap"] if offers else {}
    offered = ", ".join(f"{p} {maps.get(str(p), '')}".strip() for p in pts)
    return Diagnosis("codec_mismatch", "sdp-codec", "The PBX answered 488 Not Acceptable Here to an INVITE: the phone's codec offer and the endpoint's allowed codecs have nothing in common.",
                     (f"INVITE offered payload types: {offered or 'none seen'}", f"{refused[0].src} answered {refused[0].start}"),
                     "Allow a codec both sides speak (allow=ulaw,alaw) on the endpoint, or enable the phone's codec on the PBX, then reload.")


def _dialplan(ev: Evidence, sip: list[pcap.SipMessage]) -> Diagnosis | None:
    hit = re.search(r"Executing \[(9\d{6,}@[\w-]+):1\] Playback\([^\n]*\"invalid\"", ev.log)
    if not hit:
        return None
    number = hit.group(1).split("@")[0]
    context = hit.group(1).split("@")[1]
    if any(m.method == "INVITE" and m.start.startswith(f"INVITE sip:{number[1:]}@") for m in sip):
        return None            # the call did leave for the trunk with the 9 stripped
    return Diagnosis("dialplan_pattern", "dialplan", f"The number {number} matched the catch-all refusal pattern in {context} instead of the outbound route, so no INVITE went to the trunk.",
                     (f"log: {_log_lines(ev.log, re.escape(hit.group(1)), 1)[0]}", "no INVITE left the PBX toward the carrier"),
                     "Correct the outbound pattern so a nine plus ten digits matches it (_9NXXNXXXXXX), then `dialplan reload`; test with `dialplan show` and a test call.")


def _dtmf(ev: Evidence, sip: list[pcap.SipMessage]) -> Diagnosis | None:
    if "Executing [t@ivr:1]" not in ev.log:
        return None
    inband = []
    for f in pcap.rtp_flows(ev.pbx, "in"):
        heard, events = pcap.inband_digits(f), pcap.rfc4733_digits(f)
        if heard and not events:
            inband.append(f"{f.src}:{f.sport} sent the digit {heard} as a tone in the audio and no RFC 4733 event")
    if not inband:
        return None
    return Diagnosis("dtmf_inband", "dtmf", "The caller's key press never reached the menu: the carrier sends it as a tone inside the audio, the trunk only listens for RFC 4733 events, so the menu timed out.",
                     tuple(inband + _log_lines(ev.log, r"Executing \[t@ivr:1\]", 1)),
                     "Set dtmf_mode=auto (or inband) on the trunk endpoint so Asterisk detects the tone, or ask the carrier for RFC 4733 and offer telephone-event, then reload.")


def _media(ev: Evidence, sip: list[pcap.SipMessage]) -> Diagnosis | None:
    answered = {m.call_id for m in sip if m.status == 200 and m.cseq_method == "INVITE"}
    challenged = {m.call_id for m in sip if m.status == 401 and m.cseq_method == "INVITE"}   # an INVITE from a registered phone
    calls = [m for m in sip if m.method == "INVITE" and m.sdp() and m.call_id in challenged and m.call_id in answered]
    if not calls:
        return None
    inv = calls[-1]
    sdp = inv.sdp()
    port = sdp["port"]
    from_phone = sum(f.packets for f in pcap.rtp_flows(ev.pbx, "in") if f.src == inv.src and f.sport == port)
    to_phone = sum(f.packets for f in pcap.rtp_flows(ev.pbx, "out") if f.dport == port)
    phone_sent = sum(f.packets for f in pcap.rtp_flows(ev.phone) if f.src == sdp["addr"] and f.sport == port)
    router_in = sum(f.packets for f in pcap.rtp_flows(ev.router, "in") if f.src == sdp["addr"] and f.sport == port)
    router_out = sum(f.packets for f in pcap.rtp_flows(ev.router, "out") if f.sport == port)
    counts = f"RTP counts: phone sent {phone_sent or 'n/a'}, router received {router_in or 'n/a'} and forwarded {router_out if ev.router else 'n/a'}, PBX received {from_phone}, PBX sent {to_phone}"
    if from_phone >= RTP_OK and to_phone >= RTP_OK:
        return None
    if from_phone < RTP_OK and (phone_sent >= RTP_OK or router_in >= RTP_OK):
        where = "the NAT router received the audio and did not forward it" if router_in >= RTP_OK and router_out < RTP_OK else "the audio left the phone and never arrived"
        return Diagnosis("rtp_firewall", "firewall-media", f"The call was set up (200 OK) but no audio from the phone reaches the PBX: {where}.",
                         (counts, f"SDP says media at {sdp['addr']}:{port}"),
                         "Open the UDP range from rtpstart to rtpend in rtp.conf through every firewall between the phone and the PBX.")
    if from_phone >= RTP_OK and to_phone < RTP_OK:
        private = _private(sdp["addr"]) and sdp["addr"] != inv.src
        cannot = _log_lines(ev.log, r"Cannot connect to " + re.escape(sdp["addr"]))
        if private or cannot:
            return Diagnosis("no_rtp_symmetric", "nat-media",
                             f"One-way audio: the phone's SDP names the private address {sdp['addr']}:{port} but its packets arrive from {inv.src}; the PBX keeps sending to the private address, where no route exists.",
                             tuple([counts] + cannot), "Set rtp_symmetric=yes, force_rport=yes and rewrite_contact=yes on endpoints behind NAT, then reload.")
    return None


RULES = (_acl, _auth, _codec, _dialplan, _dtmf, _media)


def diagnose(ev: Evidence) -> Diagnosis:
    sip = pcap.sip_messages(ev.pbx)
    for rule in RULES:
        found = rule(ev, sip)
        if found:
            return found
    if ev.ok:
        return Diagnosis("healthy", "none", "The call did what a user expects: no rule found a failing layer.", (), "")
    return Diagnosis("unknown", "unknown", "No rule recognised the failure; read the SIP flow and the RTP counts by hand.", (), "")

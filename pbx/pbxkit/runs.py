"""The working-baseline runs: each places real SIP calls through the lab and reads the PBX back (packets, log, CDR, files, mail).

Every run returns a `Result` whose checks are what the run proves, with the numbers it read.
"""
from __future__ import annotations

import datetime
import time
from dataclasses import dataclass, field

from . import cdr as cdrmod
from . import pcap, spec
from .evidence import Evidence
from .lab import (C_CARRIER, C_LAN, C_NAT, C_PBX, C_ROUTER, PHONE_SLOTS, RTPMAP_PCMU, RTPMAP_PCMU_NO_EVENTS, Lab, Phone, asterisk,
                  docker_exec)

MIN_RTP = 100                      # packets in one direction that count as audio for a four second call
CAPTURE_HOSTS = {C_PBX: "pbx", C_ROUTER: "router", C_NAT: "phone-nat", C_LAN: "phone-lan"}


@dataclass
class Check:
    desc: str
    ok: bool
    detail: str = ""


@dataclass
class Result:
    name: str
    checks: list[Check] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.checks)

    def check(self, desc: str, ok: bool, detail: str = "") -> bool:
        self.checks.append(Check(desc, bool(ok), detail))
        return bool(ok)

    def render(self) -> str:
        out = [f"== {self.name}: {'PASS' if self.ok else 'FAIL'} =="]
        out += [f"  [{'PASS' if c.ok else 'FAIL'}] {c.desc}" + (f" ({c.detail})" if c.detail else "") for c in self.checks]
        out += [f"  {ln}" for ln in self.lines]
        return "\n".join(out)


def phone_ip(ext: str) -> str:
    """The address the PBX sees a phone at: a phone behind the NAT shows as the router."""
    return spec.ROUTER_VOICE_IP if spec.ext_by_number(ext).nat else spec.PHONES_LAN_IP


class Session:
    """Captures on the PBX, the router and both phone hosts while a probe runs, then reads them back."""

    def __init__(self, lab: Lab, name: str, hosts: dict[str, str] | None = None) -> None:
        self.lab, self.name = lab, name
        self.hosts = hosts or {C_PBX: "pbx"}          # the PBX only by default: four captures at once slow a two core machine enough to miss a qualify
        self.files: dict[str, object] = {}
        self.sec_mark = 0

    def __enter__(self) -> "Session":
        self.lab.clear_state()
        out = docker_exec(C_PBX, "sh", "-c", "wc -c < /var/log/asterisk/security", check=False).strip()
        self.sec_mark = int(out) if out.isdigit() else 0
        for container, label in self.hosts.items():
            self.files[label] = self.lab.capture_start(container, f"{self.name}-{label}")
        return self

    def __exit__(self, *exc) -> None:
        for container in self.hosts:
            self.lab.capture_stop(container)

    def packets(self, label: str) -> list[pcap.Packet]:
        path = self.files.get(label)
        return pcap.read_pcap(path) if path and path.exists() else []   # type: ignore[union-attr]

    def evidence(self, probe: str, ok: bool, symptom: str = "", phone: str = "phone-lan", meta: dict | None = None) -> Evidence:
        sec = docker_exec(C_PBX, "sh", "-c", f"tail -c +{self.sec_mark + 1} /var/log/asterisk/security", check=False)
        return Evidence(probe, ok, symptom, self.packets("pbx"), self.packets("router"), self.packets(phone), self.lab.log_since_mark(), sec, meta or {})


def rtp_from_phone(packets: list[pcap.Packet], ext: str) -> int:
    """RTP packets the PBX received from this phone (its media port, its address as the PBX sees it)."""
    return sum(f.packets for f in pcap.rtp_flows(packets, "in") if f.src == phone_ip(ext) and f.sport == PHONE_SLOTS[ext][3])


def rtp_to_phone(packets: list[pcap.Packet], ext: str) -> int:
    """RTP packets the PBX sent to this phone's media port."""
    return sum(f.packets for f in pcap.rtp_flows(packets, "out") if f.dst == phone_ip(ext) and f.dport == PHONE_SLOTS[ext][3])


def flow_lines(packets: list[pcap.Packet], who: dict[str, str]) -> list[str]:
    out = []
    for f in pcap.rtp_flows(packets, "in") + pcap.rtp_flows(packets, "out"):
        out.append(f"RTP {who.get(f.src, f.src)}:{f.sport} -> {who.get(f.dst, f.dst)}:{f.dport}  {f.packets} packets, payload types {sorted(f.payload_types)}")
    return out


def sip_lines(packets: list[pcap.Packet], skip=("OPTIONS", "NOTIFY")) -> list[str]:
    base = None
    out = []
    for m in pcap.sip_messages(packets):
        if m.cseq_method in skip:
            continue
        base = m.t if base is None else base
        out.append(f"SIP +{m.t - base:6.2f}s {m.src}:{m.sport} -> {m.dst}:{m.dport}  {m.start[:70]}")
    return out


def names() -> dict[str, str]:
    return {spec.PBX_VOICE_IP: "pbx", spec.PBX_CARRIER_IP: "pbx(trunk)", spec.PHONES_LAN_IP: "phones-lan", spec.ROUTER_VOICE_IP: "router(NAT)",
            spec.PHONES_NAT_IP: "phones-nat", spec.CARRIER_PBX_IP: "carrier", spec.CARRIER_SIPP_IP: "carrier-sipp"}


def log_problems(lab: Lab, limit: int = 6) -> list[str]:
    """The PBX's own warnings and errors for the run, so a failed call comes with the PBX's reason."""
    keep = [ln.strip()[:200] for ln in lab.log_since_mark().splitlines() if ("ERROR[" in ln or "WARNING[" in ln) and "Remote UNIX" not in ln]
    return [f"PBX log: {ln}" for ln in keep[:limit]]


def set_hours(lab: Lab, mode: str) -> None:
    asterisk(C_PBX, f"dialplan set global FORCE_HOURS {mode}")


def prep(lab: Lab, hours: str = "open") -> None:
    set_hours(lab, hours)
    docker_exec(C_CARRIER, "sh", "-c", "rm -f /var/log/asterisk/cdr-custom/Master.csv", check=False)


# ----------------------------------------------------------------------------------------------------------- baseline runs
def registrations(lab: Lab) -> Result:
    r = Result("registrations: six extensions, two behind the NAT")
    prep(lab)
    with Session(lab, "registrations") as s:
        phones = {e: lab.phone(e, "register", HOLD_MS=300) for e in PHONE_SLOTS}
        rcs = {e: p.wait(40) for e, p in phones.items()}
        time.sleep(0.5)
        contacts = asterisk(C_PBX, "pjsip show contacts")
    r.check("all six REGISTER runs ended with 200 OK", all(v == 0 for v in rcs.values()), str(rcs))
    pk = s.packets("pbx")
    regs = [m for m in pcap.sip_messages(pk) if m.cseq_method == "REGISTER"]
    c401 = [m for m in regs if m.status == 401]
    c200 = [m for m in regs if m.status == 200]
    r.check("each registration was challenged once (401) and accepted once (200)", len(c401) == 6 and len(c200) == 6, f"{len(c401)} x 401, {len(c200)} x 200")
    for e in ("1005", "1006"):
        line = next((ln for ln in contacts.splitlines() if ln.strip().startswith(f"Contact:  {e}/")), "")
        r.check(f"{e} behind the NAT is stored with the router address {spec.ROUTER_VOICE_IP}", spec.ROUTER_VOICE_IP in line, line.strip()[:110])
    r.lines += sip_lines(pk, skip=("OPTIONS", "NOTIFY"))[:24]
    r.lines += [ln for ln in contacts.splitlines() if ln.strip().startswith("Contact:")]
    return r


def call_ext(lab: Lab, caller: str, callee: str, hold_ms: int = 4000, session_name: str | None = None, full: bool = False) -> tuple[Result, Evidence]:
    r = Result(f"extension to extension: {caller} calls {callee}")
    prep(lab)
    with Session(lab, session_name or f"ext-{caller}-{callee}", hosts=CAPTURE_HOSTS if full else None) as s:
        b = lab.phone(callee, "phone_answer", ANSWER_MS=500, CALL_MS=40000)
        a = lab.phone(caller, "phone_call", TARGET=callee, HOLD_MS=hold_ms)
        rc_a = a.wait(60)
        rc_b = b.wait(10)
        time.sleep(0.8)
    pk = s.packets("pbx")
    who = names()
    r.check("caller's SIPp run finished cleanly", rc_a == 0, f"rc={rc_a}")
    r.check("callee's phone saw the BYE", rc_b == 0, f"rc={rc_b}")
    for ext in (caller, callee):
        got = rtp_from_phone(pk, ext)
        r.check(f"RTP from {ext} reached the PBX", got >= MIN_RTP, f"{got} packets")
    for ext in (caller, callee):
        got = rtp_to_phone(pk, ext)
        r.check(f"RTP from the PBX reached {ext}", got >= MIN_RTP, f"{got} packets")
    rows = cdrmod.find(lab.cdr_rows(), src=caller, dst=callee, disposition="ANSWERED")
    r.check("CDR row: answered, billsec of at least 3", bool(rows) and int(rows[0]["billsec"]) >= 3, str(rows[0]) if rows else "no row")
    recs = [x for x in lab.recordings() if x[0].startswith(f"int-{caller}-{callee}-")]
    r.check("a recording file was written and holds audio", bool(recs) and recs[0][1] > 20000, str(recs))
    tone = lab.recording_tone(recs[0][0]) if recs else 0.0
    r.check("the recording holds the 440 Hz tone both phones sent", tone >= 0.5, f"{tone:.2f} of the loudest second's energy is at 440 Hz")
    r.lines += sip_lines(pk) + flow_lines(pk, who) + log_problems(lab)
    return r, s.evidence(f"ext-{caller}-{callee}", r.ok, phone="phone-nat" if spec.ext_by_number(caller).nat else "phone-lan")


def ring_group(lab: Lab) -> Result:
    r = Result("ring group 600: three phones ring, the one behind the NAT answers")
    prep(lab)
    with Session(lab, "ringgroup") as s:
        p3 = lab.phone("1003", "phone_ring_only", CALL_MS=40000)
        p4 = lab.phone("1004", "phone_ring_only", CALL_MS=40000)
        p5 = lab.phone("1005", "phone_answer", ANSWER_MS=1500, CALL_MS=40000)
        for ext in ("1003", "1004", "1005"):
            lab.wait_contact_available(ext)
        a = lab.phone("1001", "phone_call", TARGET=spec.RINGGROUP_EXT, HOLD_MS=4000)
        rc = (a.wait(60), p5.wait(60), p3.wait(30), p4.wait(30))
        time.sleep(0.8)
    r.check("caller ended cleanly, 1005 answered, 1003 and 1004 were cancelled", rc == (0, 0, 0, 0), str(rc))
    rows = cdrmod.find(lab.cdr_rows(), src="1001", dst=spec.RINGGROUP_EXT, disposition="ANSWERED")
    r.check("CDR: answered, dstchannel is PJSIP/1005", bool(rows) and rows[0]["dstchannel"].startswith("PJSIP/1005"), str(rows[0]) if rows else "no row")
    pk = s.packets("pbx")
    got = sum(f.packets for f in pcap.rtp_flows(pk, "out") if f.dst == spec.ROUTER_VOICE_IP)
    r.check("RTP reached the NAT phone through the router", got >= MIN_RTP, f"{got} packets")
    r.check("the group call was recorded", any(x[0].startswith("group-1001-") and x[1] > 20000 for x in lab.recordings()), str(lab.recordings()))
    r.lines += sip_lines(pk) + flow_lines(pk, names())
    return r


def carrier_ivr(lab: Lab, digit: str, pcap_name: str | None = None, pts: str = "0 101", rtpmap: str = RTPMAP_PCMU,
                hours: str = "open", cid: str = "+12025550199", full: bool = False) -> tuple[Result, Evidence]:
    """An inbound trunk call: the menu takes the digit and routes to the queue (1), the support ring group (2) or the operator (3)."""
    r = Result(f"inbound trunk call through the IVR, digit {digit}")
    prep(lab, hours)
    pcap_name = pcap_name or f"ivr_{digit}_rfc4733.pcap"
    with Session(lab, f"ivr-{digit}-{pcap_name.split('.')[0]}", hosts=CAPTURE_HOSTS if full else None) as s:
        agents: list[Phone] = []
        answering: Phone | None = None
        if digit == "1":
            answering = lab.phone("1001", "phone_answer", ANSWER_MS=500, CALL_MS=40000)
            agents.append(lab.phone("1004", "phone_answer", ANSWER_MS=500, CALL_MS=40000))     # the operator, in case the menu times out
        elif digit == "2":
            agents += [lab.phone("1003", "phone_ring_only", CALL_MS=40000), lab.phone("1004", "phone_ring_only", CALL_MS=40000)]
            answering = lab.phone("1005", "phone_answer", ANSWER_MS=1000, CALL_MS=40000)
        else:
            answering = lab.phone("1004", "phone_answer", ANSWER_MS=500, CALL_MS=40000)
        for ext in ("1001", "1004") if digit == "1" else ("1003", "1004", "1005") if digit == "2" else ("1004",):
            lab.wait_contact_available(ext)     # every phone that may be rung is reachable at the moment the call arrives
        c = lab.carrier_call(f"carrier-{digit}-{int(time.time())}", pcap_name, cid=cid, hold_ms=14000, pts=pts, rtpmap=rtpmap)
        rc_c = c.wait(80)
        rc_a = answering.wait(30)
        for p in agents:
            p.stop()
        time.sleep(0.8)
    pk = s.packets("pbx")
    r.check("carrier call completed (200 OK, media, BYE)", rc_c == 0, f"rc={rc_c}")
    r.check("the destination phone was rung and saw the BYE", rc_a == 0, f"rc={rc_a}")
    sent = [f for f in pcap.rtp_flows(pk, "in") if f.src == spec.CARRIER_SIPP_IP]
    r.lines += [f"digits sent as RFC 4733 events: {[pcap.rfc4733_digits(f) for f in sent]}; heard inband: {[pcap.inband_digits(f) for f in sent]}"]
    r.lines += sip_lines(pk) + flow_lines(pk, names()) + log_problems(lab)
    return r, s.evidence(f"ivr-{digit}", rc_a == 0, "caller pressed 1 and was not connected to the sales queue" if digit == "1" else "", meta={"digit": digit})


def ivr_checks(lab: Lab, digit: str) -> Result:
    r, ev = carrier_ivr(lab, digit)
    target = {"1": "1001", "2": "1005", "3": "1004"}[digit]
    pk = ev.pbx
    sent = [f for f in pcap.rtp_flows(pk, "in") if f.src == spec.CARRIER_SIPP_IP]
    r.check(f"the digit {digit} was seen by the PBX as RFC 4733 events", bool(sent) and pcap.rfc4733_digits(sent[0]) == digit, str([pcap.rfc4733_digits(f) for f in sent]))
    r.check(f"the PBX log shows DTMF {digit} received on the trunk channel", f"DTMF end '{digit}' received on PJSIP/carrier" in ev.log)
    rows = [x for x in lab.cdr_rows() if x["channel"].startswith("PJSIP/carrier") and x["disposition"] == "ANSWERED"]
    r.check("CDR: the carrier channel is answered with the normalised caller ID 2025550199", bool(rows) and rows[0]["src"] == "2025550199" and int(rows[0]["billsec"]) >= 10, str(rows[0]) if rows else "no row")
    legs = [x for x in lab.cdr_rows() if x["dstchannel"].startswith(f"PJSIP/{target}")]
    r.check(f"CDR: a leg reached PJSIP/{target}", bool(legs), str(legs[0]) if legs else "no row")
    got = rtp_to_phone(pk, target)
    r.check(f"RTP from the PBX reached {target}", got >= MIN_RTP, f"{got} packets")
    toward = [f for f in pcap.rtp_flows(pk, "out") if f.dst == spec.CARRIER_SIPP_IP and f.packets >= MIN_RTP]
    r.check("RTP from the PBX reached the carrier", bool(toward), f"{sum(f.packets for f in toward)} packets")
    if digit == "1":
        r.check("a recording of the queue call exists", any(x[0].startswith("queue-2025550199-") and x[1] > 20000 for x in lab.recordings()), str(lab.recordings()))
        ql = docker_exec(C_PBX, "cat", "/var/log/asterisk/queue_log", check=False)
        r.check("the queue log records ENTERQUEUE and CONNECT to Alice", "|ENTERQUEUE|" in ql and "|CONNECT|" in ql and "|Alice|" in ql, " ; ".join(x.split("|", 4)[-1][:60] + "" for x in ql.strip().splitlines()[-3:]))
    r.lines = r.lines + ev.log.splitlines()[-0:0]
    return r


def outbound(lab: Lab) -> Result:
    r = Result("outbound call: 1001 dials 9 plus ten digits, caller ID rule applied, carrier answers")
    prep(lab)
    with Session(lab, "outbound") as s:
        a = lab.phone("1001", "phone_call", TARGET="92025550123", HOLD_MS=3500, RING_MS=30000)
        rc = a.wait(60)
        time.sleep(1.0)
    pk = s.packets("pbx")
    r.check("the call was answered and ended cleanly", rc == 0, f"rc={rc}")
    inv = [m for m in pcap.sip_messages(pk) if m.method == "INVITE" and m.dst == spec.CARRIER_PBX_IP]
    r.check("the PBX sent an INVITE to the carrier with the company caller ID", bool(inv) and f"sip:{spec.DID}@" in inv[0].headers.get("from", ""), inv[0].headers.get("from", "") if inv else "no INVITE")
    r.check("the dialled number reached the carrier without the 9", bool(inv) and inv[0].start.startswith("INVITE sip:2025550123@"), inv[0].start if inv else "")
    got = sum(f.packets for f in pcap.rtp_flows(pk, "out") + pcap.rtp_flows(pk, "in") if spec.CARRIER_PBX_IP in (f.src, f.dst))
    r.check("RTP flowed on the trunk both ways", len([f for f in pcap.rtp_flows(pk) if spec.CARRIER_PBX_IP in (f.src, f.dst) and f.packets >= 50]) >= 2, f"{got} packets")
    rows = cdrmod.find(lab.cdr_rows(), accountcode="1001", disposition="ANSWERED")
    r.check("CDR: answered, dstchannel PJSIP/carrier, the extension kept in accountcode while src shows the company number",
            bool(rows) and rows[0]["dstchannel"].startswith("PJSIP/carrier") and rows[0]["src"] == spec.DID, str(rows[0]) if rows else "no row")
    crow = cdrmod.find(lab.cdr_rows(C_CARRIER), dst="2025550123")
    r.check("the carrier's own CDR shows caller ID 2025550100", bool(crow) and crow[0]["src"] == spec.DID, str(crow[0]) if crow else "no row")
    r.check("the outbound call was recorded", any(x[0].startswith("out-2025550123-") and x[1] > 10000 for x in lab.recordings()), str(lab.recordings()))
    r.lines += sip_lines(pk) + flow_lines(pk, names())
    return r


def outbound_barred(lab: Lab) -> Result:
    r = Result("outbound caller ID and class of service: 1006 is barred from dialling out")
    prep(lab)
    with Session(lab, "barred") as s:
        a = lab.phone("1006", "phone_call", TARGET="92025550123", HOLD_MS=3000)
        rc = a.wait(60)
        time.sleep(0.8)
    pk = s.packets("pbx")
    inv = [m for m in pcap.sip_messages(pk) if m.method == "INVITE" and m.dst == spec.CARRIER_PBX_IP]
    r.check("the PBX sent no INVITE to the carrier", not inv, f"{len(inv)} INVITEs")
    r.check("the PBX played the refusal message (Playback invalid)", "Playing 'invalid.ulaw'" in lab.log_since_mark())
    r.lines += sip_lines(pk)
    _ = rc
    return r


def voicemail(lab: Lab, route: str) -> Result:
    """route 'direct' dials 8 plus the extension; 'noanswer' calls a phone that rings out and falls back to voicemail."""
    box, name = ("1004", "dave") if route == "direct" else ("1003", "carol")
    r = Result(f"voicemail left for {box} ({'direct' if route == 'direct' else 'phone rang out, 20 s timeout'}) and mailed")
    prep(lab)
    with Session(lab, f"vm-{route}") as s:
        ringer = lab.phone("1003", "phone_ring_only", CALL_MS=60000) if route == "noanswer" else None
        a = lab.phone("1001", "phone_call", TARGET=("8" + box if route == "direct" else box), PCAP="/media/leave_message.pcap",
                      HOLD_MS=(6000 if route == "direct" else 15000), RING_MS=60000)
        rc = a.wait(90)
        if ringer:
            ringer.wait(5)
        end = time.time() + 20
        mail = []
        while time.time() < end and not mail:
            mail = lab.mail()
            time.sleep(0.5)
    r.check("the caller's call ended cleanly", rc == 0, f"rc={rc}")
    boxes = lab.voicemails(box)
    r.check(f"a message file is in the INBOX of {box}", bool(boxes), str(boxes))
    r.check("the mail catcher holds one message", len(mail) == 1, f"{len(mail)} message(s)")
    if mail:
        msg = lab.mail_message(mail[0]["ID"])
        r.check(f"mailed to {name}@pbx.test with the recording attached", any(t["Address"] == f"{name}@pbx.test" for t in msg["To"]) and len(msg.get("Attachments") or []) == 1,
                f"subject {msg['Subject']!r}, attachments {[a['FileName'] + ' ' + str(a['Size']) + ' B' for a in msg.get('Attachments') or []]}")
        r.lines.append(f"mail: from {msg['From']['Address']} to {[t['Address'] for t in msg['To']]} subject {msg['Subject']!r}")
    pk = s.packets("pbx")
    r.lines += sip_lines(pk)
    return r


def after_hours(lab: Lab) -> Result:
    r = Result("time-of-day routing: forced closed, the menu sends the caller to the after-hours voicemail")
    prep(lab, "closed")
    with Session(lab, "afterhours") as s:
        c = lab.carrier_call(f"carrier-closed-{int(time.time())}", "leave_message.pcap", hold_ms=18000)
        rc = c.wait(80)
        end = time.time() + 20
        mail = []
        while time.time() < end and not mail:
            mail = lab.mail()
            time.sleep(0.5)
    log = s.lab.log_since_mark()
    r.check("carrier call completed", rc == 0, f"rc={rc}")
    r.check("the closed branch ran (message played, no menu)", "Playing 'vm-nobodyavail.ulaw'" in log and "Executing [1@ivr" not in log)
    r.check("a message was left in the 1001 INBOX", bool(lab.voicemails("1001")), str(lab.voicemails("1001")))
    r.check("the voicemail mail arrived for alice@pbx.test", len(mail) == 1, f"{len(mail)} message(s)")
    r.lines += sip_lines(s.packets("pbx"))
    return r


def hours_auto(lab: Lab) -> Result:
    now = datetime.datetime.now(datetime.timezone.utc)
    expect_open = now.weekday() < 5 and datetime.time(9, 0) <= now.time() <= datetime.time(17, 59, 59)
    r = Result(f"time-of-day routing on the clock: now {now:%a %H:%M} UTC, so the PBX should be {'open' if expect_open else 'closed'}")
    prep(lab, "auto")
    with Session(lab, "hours-auto", hosts={C_PBX: "pbx"}):
        ag = lab.phone("1001", "phone_answer", ANSWER_MS=500, CALL_MS=40000) if expect_open else None
        ag4 = lab.phone("1004", "phone_answer", ANSWER_MS=500, CALL_MS=40000) if expect_open else None
        c = lab.carrier_call(f"carrier-auto-{int(time.time())}", "ivr_1_rfc4733.pcap" if expect_open else "leave_message.pcap", hold_ms=14000 if expect_open else 18000)
        rc = c.wait(80)
        for p in (ag, ag4):
            if p:
                p.stop()
    log = lab.log_since_mark()
    r.check("carrier call completed", rc == 0, f"rc={rc}")
    if expect_open:
        r.check("open: the menu ran and the queue was entered", "Executing [s@ivr:" in log and "Queue(" in log)
    else:
        r.check("closed: the after-hours message played and the menu did not run", "Playing 'vm-nobodyavail.ulaw'" in log and "Background(" not in log)
    return r


def wrong_digit_to_operator(lab: Lab) -> Result:
    """Silence at the menu: the 6 s timeout sends the caller to the operator."""
    r = Result("IVR timeout: no digit pressed, the menu falls through to the operator")
    prep(lab)
    with Session(lab, "ivr-timeout", hosts={C_PBX: "pbx"}):
        op = lab.phone("1004", "phone_answer", ANSWER_MS=500, CALL_MS=40000)
        c = lab.carrier_call(f"carrier-t-{int(time.time())}", "talk.pcap", hold_ms=16000)
        rc, rc_op = c.wait(80), op.wait(40)
    r.check("carrier call completed and the operator (1004) answered", rc == 0 and rc_op == 0, f"carrier rc={rc}, operator rc={rc_op}")
    r.check("the menu hit its timeout extension", "Executing [t@ivr:1]" in lab.log_since_mark())
    return r


def inband_dtmf_baseline(lab: Lab) -> Result:
    r, ev = carrier_ivr(lab, "1", "ivr_1_inband.pcap", pts="0", rtpmap=RTPMAP_PCMU_NO_EVENTS)
    r.name = "inbound call whose carrier sends the digit as a tone in the audio (no telephone-event offered): trunk dtmf_mode=auto hears it"
    sent = [f for f in pcap.rtp_flows(ev.pbx, "in") if f.src == spec.CARRIER_SIPP_IP]
    r.check("the carrier's audio carries the digit 1 as a dual tone and no RFC 4733 event", bool(sent) and pcap.inband_digits(sent[0]) == "1" and pcap.rfc4733_digits(sent[0]) == "", str([pcap.inband_digits(f) for f in sent]))
    r.check("the PBX recognised the digit and entered the queue", "Executing [700@from-internal:" in ev.log or "Queue(" in ev.log)
    return r


def attach_cdr(r: Result, lab: Lab) -> Result:
    r.lines += [", ".join(f"{k}={v}" for k, v in row.items()) for row in lab.cdr_rows()]
    return r


def pjsip_state(lab: Lab) -> str:
    return asterisk(C_PBX, "pjsip show endpoints") + "\n" + asterisk(C_PBX, "queue show") + "\n" + asterisk(C_PBX, "voicemail show users")

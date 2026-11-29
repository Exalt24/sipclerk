"""Read a tcpdump capture and answer the questions a support engineer asks: which SIP messages, which RTP flows, which digits.

Pure Python, no tshark: classic pcap files with Ethernet, Linux cooked (SLL, SLL2) or raw IP framing, IPv4 over UDP.
"""
from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

from .media import DTMF_TONES, ulaw_to_linear

LINK_ETHERNET = 1
LINK_RAW = 101
LINK_SLL = 113
LINK_SLL2 = 276
SIP_PORTS = range(5060, 5100)
SIP_START = re.compile(rb"^(SIP/2\.0 \d{3}|[A-Z]+ sip:)")
DTMF_DIGITS = "0123456789*#"


@dataclass(frozen=True)
class Packet:
    t: float
    src: str
    sport: int
    dst: str
    dport: int
    payload: bytes
    out: bool = False        # a Linux cooked capture marks the copy that leaves the host (packet type 4)


@dataclass
class SipMessage:
    t: float
    src: str
    dst: str
    sport: int
    dport: int
    start: str
    headers: dict[str, str]
    body: str

    @property
    def is_response(self) -> bool:
        return self.start.startswith("SIP/2.0")

    @property
    def status(self) -> int | None:
        return int(self.start.split()[1]) if self.is_response else None

    @property
    def method(self) -> str | None:
        return None if self.is_response else self.start.split()[0]

    @property
    def cseq_method(self) -> str:
        parts = self.headers.get("cseq", "").split()
        return parts[1] if len(parts) > 1 else ""

    @property
    def call_id(self) -> str:
        return self.headers.get("call-id", "")

    def sdp(self) -> dict | None:
        """connection address, audio port, payload types and rtpmap of the SDP body, or None."""
        if "m=audio" not in self.body:
            return None
        addr = re.search(r"^c=IN IP4 (\S+)", self.body, re.M)
        media = re.search(r"^m=audio (\d+) \S+ ([\d ]+)", self.body, re.M)
        maps = dict(re.findall(r"^a=rtpmap:(\d+) ([^\r\n]+)", self.body, re.M))
        if not (addr and media):
            return None
        return {"addr": addr.group(1), "port": int(media.group(1)), "pts": [int(x) for x in media.group(2).split()], "rtpmap": maps}


@dataclass
class RtpFlow:
    src: str
    sport: int
    dst: str
    dport: int
    packets: int = 0
    payload_types: set[int] = field(default_factory=set)
    first: float = 0.0
    last: float = 0.0
    seqs: list[tuple[int, int, bytes, int]] = field(default_factory=list)   # seq, timestamp, payload, pt


def read_pcap(path: Path) -> list[Packet]:
    data = Path(path).read_bytes()
    if len(data) < 24:
        return []
    magic = data[:4]
    if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        end, nano = "<", magic == b"\x4d\x3c\xb2\xa1"
    elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        end, nano = ">", magic == b"\xa1\xb2\x3c\x4d"
    else:
        raise ValueError(f"{path}: not a classic pcap file (pcapng is not read)")
    link = struct.unpack(end + "I", data[20:24])[0]
    out: list[Packet] = []
    pos = 24
    while pos + 16 <= len(data):
        sec, frac, caplen, _ = struct.unpack(end + "IIII", data[pos:pos + 16])
        frame = data[pos + 16:pos + 16 + caplen]
        pos += 16 + caplen
        t = sec + frac / (1e9 if nano else 1e6)
        ip = _ip_of(frame, link)
        outgoing = _is_outgoing(frame, link)
        if ip is None or len(ip) < 20 or ip[0] >> 4 != 4 or ip[9] != 17:
            continue
        ihl = (ip[0] & 0x0F) * 4
        if len(ip) < ihl + 8:
            continue
        sport, dport, ulen = struct.unpack("!HHH", ip[ihl:ihl + 6])
        out.append(Packet(t, ".".join(map(str, ip[12:16])), sport, ".".join(map(str, ip[16:20])), dport, ip[ihl + 8:ihl + ulen], outgoing))
    return out


def _is_outgoing(frame: bytes, link: int) -> bool:
    if link == LINK_SLL:
        return len(frame) >= 2 and frame[1] == 4
    if link == LINK_SLL2:
        return len(frame) >= 11 and frame[10] == 4
    return False


def _ip_of(frame: bytes, link: int) -> bytes | None:
    if link == LINK_ETHERNET:
        return frame[14:] if frame[12:14] == b"\x08\x00" else None
    if link == LINK_SLL:
        return frame[16:] if frame[14:16] == b"\x08\x00" else None
    if link == LINK_SLL2:
        return frame[20:] if frame[0:2] == b"\x08\x00" else None
    if link == LINK_RAW:
        return frame
    return None


def sip_messages(packets: list[Packet]) -> list[SipMessage]:
    out = []
    seen = set()
    for p in packets:
        if not (p.sport in SIP_PORTS or p.dport in SIP_PORTS) and not SIP_START.match(p.payload):
            continue
        if not SIP_START.match(p.payload):
            continue
        head, _, body = p.payload.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        headers: dict[str, str] = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                headers.setdefault(k.strip().lower(), v.strip())
        # `-i any` shows a packet on the interface it enters and the one it leaves: count it once
        key = (round(p.t, 3), p.src, p.sport, p.dst, p.dport, p.payload)
        if key in seen:
            continue
        seen.add(key)
        out.append(SipMessage(p.t, p.src, p.dst, p.sport, p.dport, lines[0], headers, body.decode("latin-1")))
    return out


def is_rtp(p: Packet) -> bool:
    d = p.payload
    if len(d) < 12 or d[0] >> 6 != 2 or SIP_START.match(d):
        return False
    if p.sport in SIP_PORTS or p.dport in SIP_PORTS:
        return False
    pt = d[1] & 0x7F
    return not (72 <= pt <= 76)   # RTCP sender and receiver reports


def rtp_flows(packets: list[Packet], direction: str | None = None) -> list[RtpFlow]:
    """RTP flows by address pair. `direction` "in" or "out" keeps only the packets that enter or leave the capturing host."""
    flows: dict[tuple, RtpFlow] = {}
    seen_seq: set[tuple] = set()
    for p in packets:
        if not is_rtp(p):
            continue
        if direction == "in" and p.out or direction == "out" and not p.out:
            continue
        d = p.payload
        seq, ts = struct.unpack("!HI", d[2:8])
        pt = d[1] & 0x7F
        key = (p.src, p.sport, p.dst, p.dport)
        dup = (key, seq, ts, p.out)
        if dup in seen_seq:      # the same packet seen on two interfaces of one capture
            continue
        seen_seq.add(dup)
        f = flows.setdefault(key, RtpFlow(*key, first=p.t))
        f.packets += 1
        f.payload_types.add(pt)
        f.last = p.t
        f.seqs.append((seq, ts, d[12:], pt))
    return sorted(flows.values(), key=lambda f: f.first)


def rfc4733_digits(flow: RtpFlow, event_pt: int = 101) -> str:
    """Digits sent as RFC 4733 events: one per distinct event timestamp."""
    digits = []
    seen_ts = set()
    for seq, ts, payload, pt in flow.seqs:
        if pt != event_pt or len(payload) < 4 or ts in seen_ts:
            continue
        seen_ts.add(ts)
        ev = payload[0]
        if ev < len(DTMF_DIGITS):
            digits.append(DTMF_DIGITS[ev])
    return "".join(digits)


def _goertzel(samples: list[int], freq: int, rate: int = 8000) -> float:
    k = 2 * math.cos(2 * math.pi * freq / rate)
    s1 = s2 = 0.0
    for x in samples:
        s0 = x + k * s1 - s2
        s2, s1 = s1, s0
    return s1 * s1 + s2 * s2 - k * s1 * s2


def inband_digits(flow: RtpFlow, window: int = 400, pt: int = 0) -> str:
    """Digits heard as dual tones in the G.711 audio: 50 ms windows, one digit per run of identical windows."""
    samples: list[int] = []
    for _, _, payload, p in sorted(flow.seqs, key=lambda x: x[0]):
        if p == pt:
            samples += [ulaw_to_linear(b) for b in payload]
    lows, highs = (697, 770, 852, 941), (1209, 1336, 1477)
    found: list[str] = []
    prev = None
    for i in range(0, len(samples) - window + 1, window):
        w = samples[i:i + window]
        total = sum(x * x for x in w) + 1
        low = {f: _goertzel(w, f) for f in lows}
        high = {f: _goertzel(w, f) for f in highs}
        lf, hf = max(low, key=low.get), max(high, key=high.get)
        # a real digit puts most of the window's energy into one low and one high tone
        if (low[lf] + high[hf]) / (total * window / 2) > 0.6:
            digit = next((d for d, (a, b) in DTMF_TONES.items() if a == lf and b == hf), None)
        else:
            digit = None
        if digit != prev and digit is not None:
            found.append(digit)
        prev = digit
    return "".join(found)


def write_pcap(packets: list[Packet], path: Path, max_rtp_per_flow: int | None = None) -> None:
    """Write packets as a Linux cooked v2 capture. `max_rtp_per_flow` keeps a committed fixture small: every SIP message and
    the first N RTP packets of each flow stay."""
    out = bytearray(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, LINK_SLL2))
    kept: dict[tuple, int] = {}
    for p in packets:
        if max_rtp_per_flow is not None and is_rtp(p):
            k = (p.src, p.sport, p.dst, p.dport, p.out)
            kept[k] = kept.get(k, 0) + 1
            if kept[k] > max_rtp_per_flow:
                continue
        udp = struct.pack("!HHHH", p.sport, p.dport, 8 + len(p.payload), 0) + p.payload
        ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0,
                         bytes(int(x) for x in p.src.split(".")), bytes(int(x) for x in p.dst.split(".")))
        frame = struct.pack("!HHIHBB8s", 0x0800, 0, 0, 1, 4 if p.out else 0, 0, b"\0" * 8) + ip + udp
        out += struct.pack("<IIII", int(p.t), int((p.t % 1) * 1_000_000), len(frame), len(frame)) + frame
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_bytes(bytes(out))


def tone_fraction(samples: list[int], freq: int = 440, window: int = 800) -> float:
    """The share of the audio's energy that sits at one frequency, over the loudest second: how a recording is shown to hold the tone that was sent."""
    best = 0.0
    for i in range(0, max(len(samples) - window, 1), window):
        w = samples[i:i + window]
        total = sum(x * x for x in w)
        if total > 0 and len(w) == window:
            best = max(best, _goertzel(w, freq) / (total * window / 2))
    return best

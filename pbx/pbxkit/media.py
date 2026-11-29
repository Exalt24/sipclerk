"""Generated audio for the lab: tones as G.711 RTP in pcap files for SIPp, a wav the carrier plays, keypad digits two ways.

Nothing here is recorded speech. A caller sends a 440 Hz tone so that RTP carries real, countable audio, and a keypad digit
is sent either as RFC 4733 events (payload type 101) or as the dual tone inside the audio (inband).
"""
from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

RATE = 8000
FRAME = 160                  # 20 ms
PCMU = 0
DTMF_PT = 101
SSRC = 0x0A5E1A11
DTMF_TONES = {
    "1": (697, 1209), "2": (697, 1336), "3": (697, 1477),
    "4": (770, 1209), "5": (770, 1336), "6": (770, 1477),
    "7": (852, 1209), "8": (852, 1336), "9": (852, 1477),
    "*": (941, 1209), "0": (941, 1336), "#": (941, 1477),
}
DTMF_EVENT = {d: i for i, d in enumerate("0123456789*#")}

_BIAS = 0x84
_CLIP = 32635


def linear_to_ulaw(sample: int) -> int:
    sign = 0x80 if sample < 0 else 0
    s = min(abs(sample), _CLIP) + _BIAS
    exponent = 7
    mask = 0x4000
    while exponent > 0 and not (s & mask):
        exponent -= 1
        mask >>= 1
    mantissa = (s >> (exponent + 3)) & 0x0F
    return ~(sign | (exponent << 4) | mantissa) & 0xFF


def ulaw_to_linear(byte: int) -> int:
    b = ~byte & 0xFF
    sign = b & 0x80
    exponent = (b >> 4) & 0x07
    mantissa = b & 0x0F
    s = ((mantissa << 3) + _BIAS) << exponent
    s -= _BIAS
    return -s if sign else s


def tone_samples(freqs: tuple[int, ...], seconds: float, amplitude: float = 0.3) -> list[int]:
    n = int(seconds * RATE)
    per = amplitude / max(len(freqs), 1)
    return [int(32767 * per * sum(math.sin(2 * math.pi * f * i / RATE) for f in freqs)) for i in range(n)]


def silence_samples(seconds: float) -> list[int]:
    return [0] * int(seconds * RATE)


def encode(samples: list[int]) -> bytes:
    return bytes(linear_to_ulaw(s) for s in samples)


def rtp_packet(pt: int, seq: int, ts: int, payload: bytes, marker: bool = False, ssrc: int = SSRC) -> bytes:
    return struct.pack("!BBHII", 0x80, (0x80 if marker else 0) | pt, seq & 0xFFFF, ts & 0xFFFFFFFF, ssrc) + payload


def dtmf_event_payload(digit: str, end: bool, duration: int, volume: int = 10) -> bytes:
    return struct.pack("!BBH", DTMF_EVENT[digit], (0x80 if end else 0) | volume, duration)


class Timeline:
    """RTP packets with their send offsets, built segment by segment."""

    def __init__(self) -> None:
        self.packets: list[tuple[float, bytes]] = []
        self.seq = 1000
        self.ts = 160000
        self.t = 0.0
        self.first = True

    def audio(self, samples: list[int]) -> "Timeline":
        for i in range(0, len(samples) - FRAME + 1, FRAME):
            self.packets.append((self.t, rtp_packet(PCMU, self.seq, self.ts, encode(samples[i:i + FRAME]), marker=self.first)))
            self.first = False
            self.seq += 1
            self.ts += FRAME
            self.t += FRAME / RATE
        return self

    def silence(self, seconds: float) -> "Timeline":
        return self.audio(silence_samples(seconds))

    def tone(self, seconds: float, freq: int = 440) -> "Timeline":
        return self.audio(tone_samples((freq,), seconds))

    def digit_inband(self, digit: str, ms: int = 300) -> "Timeline":
        return self.audio(tone_samples(DTMF_TONES[digit], ms / 1000, amplitude=0.5))

    def digit_rfc4733(self, digit: str, ms: int = 300) -> "Timeline":
        start_ts = self.ts
        steps = ms // 20
        for n in range(steps):
            self.packets.append((self.t, rtp_packet(DTMF_PT, self.seq, start_ts, dtmf_event_payload(digit, False, (n + 1) * FRAME), marker=(n == 0))))
            self.seq += 1
            self.t += FRAME / RATE
        for _ in range(3):
            self.packets.append((self.t, rtp_packet(DTMF_PT, self.seq, start_ts, dtmf_event_payload(digit, True, steps * FRAME))))
            self.seq += 1
        self.ts = start_ts + steps * FRAME
        return self


def _ip_checksum(header: bytes) -> int:
    s = sum(struct.unpack("!10H", header))
    s = (s & 0xFFFF) + (s >> 16)
    s = (s & 0xFFFF) + (s >> 16)
    return ~s & 0xFFFF


def _frame(payload: bytes, sport: int = 6000, dport: int = 6000) -> bytes:
    udp_len = 8 + len(payload)
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + udp_len, 0, 0, 64, 17, 0, bytes([10, 0, 0, 1]), bytes([10, 0, 0, 2]))
    ip = ip[:10] + struct.pack("!H", _ip_checksum(ip)) + ip[12:]
    return bytes.fromhex("020000000002020000000001") + b"\x08\x00" + ip + struct.pack("!HHHH", sport, dport, udp_len, 0) + payload


def write_pcap(timeline: Timeline, path: Path) -> int:
    out = bytearray(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
    for t, rtp in timeline.packets:
        frame = _frame(rtp)
        out += struct.pack("<IIII", int(t), int((t % 1) * 1_000_000), len(frame), len(frame)) + frame
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))
    return len(timeline.packets)


def build_all(out: Path) -> dict[str, int]:
    """Write every media file the lab uses; returns packet counts by file."""
    counts: dict[str, int] = {}
    counts["talk.pcap"] = write_pcap(Timeline().tone(8.0), out / "talk.pcap")
    for d in "123":
        counts[f"ivr_{d}_rfc4733.pcap"] = write_pcap(Timeline().silence(1.6).digit_rfc4733(d).tone(8.0), out / f"ivr_{d}_rfc4733.pcap")
    counts["ivr_1_inband.pcap"] = write_pcap(Timeline().silence(1.6).digit_inband("1").tone(8.0), out / "ivr_1_inband.pcap")
    counts["leave_message.pcap"] = write_pcap(Timeline().silence(0.3).tone(22.0), out / "leave_message.pcap")
    wav = out / "tone5s.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(struct.pack("<h", s) for s in tone_samples((440,), 5.0)))
    counts["tone5s.wav"] = 5 * RATE
    return counts


if __name__ == "__main__":
    import sys

    target = Path(sys.argv[1] if len(sys.argv) > 1 else "pbx/media")
    for name, n in build_all(target).items():
        print(f"{name}: {n}")

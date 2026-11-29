"""What a support engineer has in hand after a failed call: captures from three places, the PBX log and what the phones reported.

An `Evidence` can be saved to a folder and loaded back, so the diagnosis tests run offline on captures taken from the real lab.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .pcap import Packet, read_pcap, write_pcap


@dataclass
class Evidence:
    probe: str
    ok: bool                                   # did the probe call do what a user expects
    symptom: str = ""                          # what the user would report
    pbx: list[Packet] = field(default_factory=list)       # capture on the PBX, all interfaces
    router: list[Packet] = field(default_factory=list)    # capture on the NAT router, all interfaces
    phone: list[Packet] = field(default_factory=list)     # capture on the phone's own host
    log: str = ""                              # the PBX log for the probe window
    security_log: str = ""                     # the PBX security log for the probe window
    meta: dict = field(default_factory=dict)   # numbers read at capture time (full RTP counts before a fixture is truncated)

    def save(self, folder: Path, max_rtp_per_flow: int | None = 140) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        for name in ("pbx", "router", "phone"):
            packets = getattr(self, name)
            if packets:
                write_pcap(packets, folder / f"{name}.pcap", max_rtp_per_flow)
        (folder / "pbx_log.txt").write_text(self.log, encoding="utf-8", newline="\n")
        (folder / "security_log.txt").write_text(self.security_log, encoding="utf-8", newline="\n")
        (folder / "meta.json").write_text(json.dumps({"probe": self.probe, "ok": self.ok, "symptom": self.symptom, "meta": self.meta}, indent=2) + "\n",
                                          encoding="utf-8", newline="\n")

    @classmethod
    def load(cls, folder: Path) -> "Evidence":
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))

        def pk(name: str) -> list[Packet]:
            return read_pcap(folder / f"{name}.pcap") if (folder / f"{name}.pcap").exists() else []

        def txt(name: str) -> str:
            return (folder / name).read_text(encoding="utf-8") if (folder / name).exists() else ""

        return cls(meta["probe"], meta["ok"], meta.get("symptom", ""), pk("pbx"), pk("router"), pk("phone"),
                   txt("pbx_log.txt"), txt("security_log.txt"), meta.get("meta", {}))

"""The lab's fixed facts: networks, addresses, extensions and how secrets are derived.

Everything in the generated configuration comes from here, so the committed files, the Docker compose file and the tests
agree on one set of numbers. The secrets are derived from a seed with HMAC: long and random-looking, the same on every
generation, and valid for these test containers only (they are committed).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
from dataclasses import dataclass

SEED = b"sipclerk-pbx-lab-seed-v1"

# Three Docker networks: the office LAN behind a NAT router, the voice LAN with the PBX, and the carrier side.
VOICE_NET = "10.77.10.0/24"
OFFICE_NET = "10.77.20.0/24"
CARRIER_NET = "10.77.30.0/24"

PBX_VOICE_IP = "10.77.10.10"
PBX_CARRIER_IP = "10.77.30.10"
MAIL_IP = "10.77.10.30"
ROUTER_VOICE_IP = "10.77.10.100"
ROUTER_OFFICE_IP = "10.77.20.254"
PHONES_LAN_IP = "10.77.10.41"
PHONES_NAT_IP = "10.77.20.51"
CARRIER_PBX_IP = "10.77.30.20"       # the second Asterisk, the carrier stand-in that terminates outbound calls
CARRIER_SIPP_IP = "10.77.30.21"      # SIPp placing inbound calls as the carrier

RTP_START = 10000
RTP_END = 10099

DID = "2025550100"                    # the inbound number of the stand-in carrier (a reserved-style test number)
DOMAIN = PBX_VOICE_IP

QUEUE = "sales"
QUEUE_EXT = "700"
RINGGROUP_EXT = "600"
OPERATOR = "1004"
AFTER_HOURS_BOX = "1001"


@dataclass(frozen=True)
class Extension:
    number: str
    name: str
    nat: bool                         # sits behind the NAT router
    outbound: bool = True             # may dial out through the trunk
    queue_member: bool = False
    ring_group: bool = False


EXTENSIONS = (
    Extension("1001", "Alice", nat=False, queue_member=True),
    Extension("1002", "Bob", nat=False, queue_member=True),
    Extension("1003", "Carol", nat=False, ring_group=True),
    Extension("1004", "Dave", nat=False, ring_group=True),
    Extension("1005", "Erin", nat=True, ring_group=True),
    Extension("1006", "Frank", nat=True, outbound=False),
)


def derive(label: str, length: int = 22) -> str:
    digest = hmac.new(SEED, label.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")[:length]


def sip_secret(number: str) -> str:
    return derive(f"sip:{number}")


def vm_pin(number: str) -> str:
    n = int.from_bytes(hmac.new(SEED, f"pin:{number}".encode(), hashlib.sha256).digest()[:4], "big")
    return f"{n % 900000 + 100000}"


def ext_by_number(number: str) -> Extension:
    for e in EXTENSIONS:
        if e.number == number:
            return e
    raise KeyError(number)


FAULTS = (
    "wrong_secret",
    "acl_block",
    "no_rtp_symmetric",
    "codec_mismatch",
    "rtp_firewall",
    "dialplan_pattern",
    "dtmf_inband",
)

"""Drive the Docker PBX lab: apply a configuration, start SIPp softphones, capture packets, read logs, CDR and mail back.

Everything here shells out to `docker`; the offline unit tests never import it past the pure helpers (`render`, `Phone`).
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import confgen, spec
from .media import build_all

PBX_DIR = Path(__file__).resolve().parent.parent
LAB_DIR = PBX_DIR / ".lab"
PROJECT = "sipclerk-pbx"
C_PBX, C_CARRIER, C_ROUTER = f"{PROJECT}-pbx-1", f"{PROJECT}-carrier-1", f"{PROJECT}-router-1"
C_LAN, C_NAT, C_SIPP = f"{PROJECT}-phones-lan-1", f"{PROJECT}-phones-nat-1", f"{PROJECT}-carrier-sipp-1"
MAIL_API = "http://127.0.0.1:18025/api/v1"

# extension -> (container, ip, SIP port, media port base)
PHONE_SLOTS = {
    "1001": (C_LAN, spec.PHONES_LAN_IP, 5071, 6010),
    "1002": (C_LAN, spec.PHONES_LAN_IP, 5072, 6020),
    "1003": (C_LAN, spec.PHONES_LAN_IP, 5073, 6030),
    "1004": (C_LAN, spec.PHONES_LAN_IP, 5074, 6040),
    "1005": (C_NAT, spec.PHONES_NAT_IP, 5075, 6050),
    "1006": (C_NAT, spec.PHONES_NAT_IP, 5076, 6060),
}
RTPMAP_PCMU = "a=rtpmap:0 PCMU/8000\na=rtpmap:101 telephone-event/8000\na=fmtp:101 0-16"
RTPMAP_PCMU_NO_EVENTS = "a=rtpmap:0 PCMU/8000"


def render(template: str, **params: object) -> str:
    """Fill {{KEY}} placeholders; an unfilled one is an error, never a silently broken scenario."""
    out = template
    for k, v in params.items():
        out = out.replace("{{" + k + "}}", str(v))
    if "{{" in out:
        left = out[out.index("{{"):out.index("{{") + 24]
        raise KeyError(f"unfilled placeholder near {left!r}")
    return out


def sh(args: list[str], timeout: int = 120, check: bool = True, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace", env=env)
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(args)[:200]} -> {p.returncode}: {p.stderr.strip()[:400]}")
    return p


def docker_exec(container: str, *cmd: str, check: bool = True, timeout: int = 120) -> str:
    return sh(["docker", "exec", container, *cmd], timeout=timeout, check=check).stdout


def asterisk(container: str, command: str) -> str:
    return docker_exec(container, "asterisk", "-rx", command, check=False)


@dataclass
class Phone:
    """One running SIPp process. A softphone that waits for calls (`until` is the message that ends its call) runs until stopped."""
    name: str
    container: str
    rc_file: Path
    msg_file: Path
    port: int = 0
    until: str = ""
    started: float = field(default_factory=time.time)

    def wait(self, timeout: float = 60.0) -> int | None:
        end = time.time() + timeout
        while time.time() < end:
            if self.until:
                if self.until in self.messages():
                    time.sleep(0.5)
                    self.stop()
                    return 0
            elif self.rc_file.exists() and self.rc_file.read_text().strip():
                return int(self.rc_file.read_text().strip())
            time.sleep(0.2)
        if self.until:
            self.stop()
        return None

    def stop(self) -> None:
        if self.port:
            sh(["docker", "exec", self.container, "pkill", "-f", f"^sipp -sf .* -p {self.port} "], check=False)
        end = time.time() + 5
        while time.time() < end and not (self.rc_file.exists() and self.rc_file.read_text().strip()):
            time.sleep(0.1)

    def messages(self) -> str:
        return self.msg_file.read_text(errors="replace") if self.msg_file.exists() else ""


class Lab:
    def __init__(self, root: Path = LAB_DIR) -> None:
        self.root = root
        self.n = 0
        self.log_marks: dict[str, int] = {}

    # ---------------------------------------------------------------- compose
    def prepare_dirs(self) -> None:
        for d in ("pbx", "carrier", "scn", "out", "cap"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        build_all(PBX_DIR / "media")

    def apply_config(self, fault: str | None = None, restart: bool = True) -> None:
        for side, files in confgen.generate(fault).items():
            for name, text in files.items():
                path = self.root / side / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(text.encode("utf-8"))
        if restart:
            sh(["docker", "restart", C_PBX, C_CARRIER], timeout=90)
            self.wait_booted(C_PBX)
            self.wait_booted(C_CARRIER)

    def compose_env(self) -> dict[str, str]:
        return {**os.environ, "LAB_DIR": self.root.as_posix()}

    def up(self, fault: str | None = None) -> None:
        self.prepare_dirs()
        self.apply_config(fault, restart=False)
        sh(["docker", "compose", "-f", str(PBX_DIR / "docker-compose.yml"), "up", "-d"], timeout=300, env=self.compose_env())
        self.wait_booted(C_PBX)
        self.wait_booted(C_CARRIER)

    def down(self) -> None:
        sh(["docker", "compose", "-f", str(PBX_DIR / "docker-compose.yml"), "down", "-v", "--remove-orphans"], timeout=180, check=False, env=self.compose_env())

    def wait_booted(self, container: str, timeout: float = 60.0) -> None:
        end = time.time() + timeout
        while time.time() < end:
            p = sh(["docker", "exec", container, "asterisk", "-rx", "core waitfullybooted"], check=False, timeout=20)
            if p.returncode == 0 and "fully booted" in p.stdout.lower():
                return
            time.sleep(0.5)
        raise TimeoutError(f"{container} did not finish booting")

    # ---------------------------------------------------------------- SIPp
    def scenario(self, name: str, **params: object) -> str:
        template = (PBX_DIR / "scenarios" / f"{name}.xml").read_text(encoding="utf-8")
        self.n += 1
        out_name = f"{name}-{self.n}.xml"
        (self.root / "scn").mkdir(parents=True, exist_ok=True)
        (self.root / "scn" / out_name).write_text(render(template, **params), encoding="utf-8", newline="\n")
        return out_name

    def sipp(self, label: str, container: str, ip: str, port: int, media_port: int, scenario_file: str, remote: str,
             extra: tuple[str, ...] = (), max_s: int = 90, until: str = "", max_calls: int = 1) -> Phone:
        rc = self.root / "out" / f"{label}.rc"
        msg = self.root / "out" / f"{label}.msg"
        for f in (rc, msg):
            if f.exists():
                f.unlink()
        cmd = (f"sipp -sf /scn/{scenario_file} -i {ip} -p {port} -mp {media_port} -m {max_calls} -nostdin -t u1 -timeout {max_s}s "
               f"-aa -trace_msg -message_file /out/{label}.msg -trace_err -error_file /out/{label}.err {' '.join(extra)} {remote} "
               f"> /out/{label}.log 2>&1; echo $? > /out/{label}.rc")
        sh(["docker", "exec", "-d", container, "sh", "-c", cmd])
        return Phone(label, container, rc, msg, port, until)

    def phone(self, ext: str, kind: str, label: str | None = None, **params: object) -> Phone:
        """Start the softphone for an extension with a scenario: phone_answer, phone_ring_only, phone_call or register."""
        container, ip, port, mp = PHONE_SLOTS[ext]
        defaults: dict[str, object] = dict(USER=ext, PASS=spec.sip_secret(ext), DOMAIN=spec.DOMAIN, ANSWER_MS=500, WAIT_MS=60000,
                                           CALL_MS=30000, PCAP="/media/talk.pcap", PTS="0 101", RTPMAP=RTPMAP_PCMU, HOLD_MS=4000,
                                           SETTLE_MS=1500, RING_MS=30000, TARGET="1002")
        defaults.update(params)
        if kind in ("phone_answer", "phone_ring_only"):
            # register on the port the phone will listen on, let that run finish, then listen: the PBX keeps the contact
            reg = self.sipp(f"reg-{ext}-{self.n}", container, ip, port, mp, self.scenario("register", **{**defaults, "HOLD_MS": 100}),
                            f"{spec.PBX_VOICE_IP}:5060")
            if reg.wait(30) != 0:
                raise RuntimeError(f"registration of {ext} failed: see {reg.msg_file}")
        scn = self.scenario(kind, **defaults)
        uas = kind in ("phone_answer", "phone_ring_only")
        phone = self.sipp(label or f"{kind}-{ext}-{self.n}", container, ip, port, mp, scn, f"{spec.PBX_VOICE_IP}:5060",
                          until=({"phone_answer": "BYE sip:", "phone_ring_only": "CANCEL sip:"}[kind] if uas else ""),
                          max_calls=(500 if uas else 1))
        if kind in ("phone_answer", "phone_ring_only"):
            self.wait_listening(container, port)
            self.wait_contact_available(ext)
        return phone

    def wait_listening(self, container: str, port: int, timeout: float = 20.0) -> None:
        """A call placed before SIPp has bound its port is refused at once, and the PBX falls back to voicemail: wait for the socket."""
        end = time.time() + timeout
        while time.time() < end:
            if f":{port} " in sh(["docker", "exec", container, "ss", "-lun"], check=False).stdout:
                return
            time.sleep(0.2)
        raise TimeoutError(f"nothing is listening on UDP {port} in {container}")

    def wait_contact_available(self, ext: str, timeout: float = 25.0) -> None:
        """Ask the PBX to qualify the contact now (an OPTIONS the listening phone answers) and wait until two checks in a row read Avail.

        Waiting for the periodic qualify is not enough: right after a new REGISTER the status line can still be the one of the contact
        the registration replaced, and a call placed then is answered by voicemail ("Could not create dialog to invalid URI").
        """
        end = time.time() + timeout
        good = 0
        while time.time() < end:
            asterisk(C_PBX, f"pjsip qualify {ext}")
            time.sleep(0.5)
            avail = any(line.strip().startswith(f"Contact:  {ext}/") and " Avail " in line for line in asterisk(C_PBX, "pjsip show contacts").splitlines())
            good = good + 1 if avail else 0
            if good >= 2:
                return
        raise TimeoutError(f"contact of {ext} never became available")

    def carrier_call(self, label: str, pcap: str, cid: str = "+12025550199", did: str = spec.DID, hold_ms: int = 9000,
                     pts: str = "0 101", rtpmap: str = RTPMAP_PCMU) -> Phone:
        scn = self.scenario("carrier_call", DID=did, CID=cid, DOMAIN=spec.PBX_CARRIER_IP, PCAP=f"/media/{pcap}", HOLD_MS=hold_ms,
                            RING_MS=40000, PTS=pts, RTPMAP=rtpmap)
        return self.sipp(label, C_SIPP, spec.CARRIER_SIPP_IP, 5081, 6100, scn, f"{spec.PBX_CARRIER_IP}:5060")

    # ---------------------------------------------------------------- capture
    def capture_start(self, container: str, name: str, iface: str = "any") -> Path:
        path = self.root / "cap" / f"{name}.pcap"
        if path.exists():
            path.unlink()
        err = self.root / "cap" / f"{name}.err"
        if err.exists():
            err.unlink()
        sh(["docker", "exec", "-d", container, "sh", "-c", f"tcpdump -i {iface} -U -n -w /cap/{name}.pcap udp 2>/cap/{name}.err"])
        # tcpdump prints "listening on" to stderr once it is capturing: a call placed before that line is not in the file
        end = time.time() + 15
        while time.time() < end:
            if err.exists() and "listening on" in err.read_text(errors="replace"):
                break
            time.sleep(0.1)
        else:
            raise TimeoutError(f"tcpdump in {container} did not start capturing")
        time.sleep(0.3)
        return path

    def capture_stop(self, container: str) -> None:
        time.sleep(0.8)
        sh(["docker", "exec", container, "pkill", "-INT", "tcpdump"], check=False)
        end = time.time() + 10
        while time.time() < end and sh(["docker", "exec", container, "pgrep", "tcpdump"], check=False).returncode == 0:
            time.sleep(0.1)       # tcpdump writes its last packets as it exits

    # ---------------------------------------------------------------- reading state back
    def pbx_log(self) -> str:
        return docker_exec(C_PBX, "cat", "/var/log/asterisk/full", check=False)

    def mark_log(self, container: str = C_PBX) -> None:
        out = docker_exec(container, "sh", "-c", "wc -c < /var/log/asterisk/full", check=False).strip()
        self.log_marks[container] = int(out) if out.isdigit() else 0

    def log_since_mark(self, container: str = C_PBX) -> str:
        start = self.log_marks.get(container, 0)
        return docker_exec(container, "sh", "-c", f"tail -c +{start + 1} /var/log/asterisk/full", check=False)

    def cdr_rows(self, container: str = C_PBX) -> list[dict[str, str]]:
        from .cdr import parse_cdr
        return parse_cdr(docker_exec(container, "cat", "/var/log/asterisk/cdr-custom/Master.csv", check=False))

    def recordings(self) -> list[tuple[str, int]]:
        out = docker_exec(C_PBX, "sh", "-c", "find /var/spool/asterisk/monitor -type f -printf '%f %s\\n'", check=False)
        rows = []
        for line in out.splitlines():
            name, _, size = line.rpartition(" ")
            if name:
                rows.append((name, int(size)))
        return rows

    def recording_tone(self, name: str, freq: int = 440) -> float:
        """Copy a recording out of the PBX and return the share of its energy at `freq`."""
        import tempfile
        import wave

        from .pcap import tone_fraction
        with tempfile.TemporaryDirectory() as d:
            sh(["docker", "cp", f"{C_PBX}:/var/spool/asterisk/monitor/{name}", d])
            with wave.open(str(Path(d) / name), "rb") as w:
                raw = w.readframes(w.getnframes())
                width = w.getsampwidth()
        samples = [int.from_bytes(raw[i:i + width], "little", signed=True) for i in range(0, len(raw) - width + 1, width)]
        return tone_fraction(samples, freq)

    def voicemails(self, box: str) -> list[str]:
        out = docker_exec(C_PBX, "sh", "-c", f"ls /var/spool/asterisk/voicemail/default/{box}/INBOX 2>/dev/null", check=False)
        return [x for x in out.split() if x.endswith(".wav")]

    def mail(self) -> list[dict]:
        try:
            with urllib.request.urlopen(f"{MAIL_API}/messages", timeout=5) as r:
                return json.loads(r.read())["messages"]
        except OSError:
            return []

    def mail_clear(self) -> None:
        req = urllib.request.Request(f"{MAIL_API}/messages", method="DELETE")
        try:
            urllib.request.urlopen(req, timeout=5).read()
        except OSError:
            pass

    def mail_message(self, message_id: str) -> dict:
        with urllib.request.urlopen(f"{MAIL_API}/message/{message_id}", timeout=5) as r:
            return json.loads(r.read())

    def clear_state(self) -> None:
        docker_exec(C_PBX, "sh", "-c", "rm -f /var/spool/asterisk/monitor/* /var/log/asterisk/cdr-custom/Master.csv && rm -rf /var/spool/asterisk/voicemail/default/*/INBOX/*", check=False)
        self.mail_clear()
        self.mark_log()

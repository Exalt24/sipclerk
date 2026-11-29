"""Offline review of a generated Asterisk configuration: weak secrets, open doors and routes that cost money.

    python -m pbxkit.review pbx/conf/pbx                 # print findings, exit 1 when any is medium or worse
    python -m pbxkit.review DIR --fail-on high --json
    python -m pbxkit.review DIR --expect 92025550123=trunk --expect 9011442071234567=blocked

It reads pjsip.conf, extensions.conf, voicemail.conf, logger.conf, modes.txt and fail2ban/jail.local from DIR and needs no
running PBX, so CI can run it. Each rule has an id (PBX001 and up) that the tests and the mutation check name.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from . import dialpattern
from .iniparse import Config, parse

SEVERITIES = ("info", "low", "medium", "high", "critical")
COMMON_SECRETS = {
    "password", "passw0rd", "secret", "changeme", "changeit", "admin", "administrator", "asterisk", "freepbx", "welcome",
    "letmein", "qwerty", "qwertyuiop", "default", "test", "testing", "guest", "user", "pbx", "voip", "sip", "abc123",
    "trustno1", "iloveyou", "p@ssw0rd", "unsecurepassword",
}
MIN_SECRET_LENGTH = 12
MIN_PIN_LENGTH = 4
MIN_ACL_PREFIX = 8             # a permit wider than a /8 is, for this purpose, the whole internet
COMMON_PINS = frozenset({"112233", "121212", "123123", "159753"})
ALL_CODECS = ("ulaw", "alaw", "g722", "gsm", "g729")
MAX_CONTACTS_LIMIT = 5
MAX_RETRY_LIMIT = 10
MIN_BANTIME = 600
CATCH_ALL = {"_.", "_!", "_X.", "_X!", "_N.", "_Z.", "_[0-9].", "_[0-9a-z*#].", "_.!"}
WIDE_PREFIX = 16
DEFAULT_EXPECT = (
    ("92025550123", "trunk"),
    ("9011442071234567", "blocked"),
    ("1002", "endpoint"),
)


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: str
    where: str
    message: str
    fix: str

    def rank(self) -> int:
        return SEVERITIES.index(self.severity)


def _sequential(s: str) -> bool:
    s = s.lower()
    if len(s) < 4:
        return False
    steps = {ord(b) - ord(a) for a, b in zip(s, s[1:])}
    return steps in ({1}, {-1})


def weak_secret_reason(secret: str, *names: str) -> str | None:  # no-mutate: the annotation is not behaviour
    """Why a secret is weak, or None. `names` are the user name and section name it must not echo."""
    low = secret.lower()
    if low in COMMON_SECRETS:
        return "a common default"
    if len(secret) < MIN_SECRET_LENGTH:
        return f"only {len(secret)} characters (minimum {MIN_SECRET_LENGTH})"
    if secret.isdigit():
        return "digits only"
    if len(set(secret)) <= 3:
        return "uses three or fewer distinct characters"
    if _sequential(secret):
        return "a run of consecutive characters"
    for n in names:
        if n and n.lower() in low and len(n) >= 3:
            return f"contains the user name {n!r}"
    return None


def weak_pin_reason(pin: str, mailbox: str) -> str | None:  # no-mutate: the annotation is not behaviour
    if len(pin) < MIN_PIN_LENGTH:
        return f"only {len(pin)} digits"
    if pin == mailbox:
        return "equal to the mailbox number"
    if len(set(pin)) == 1:
        return "one digit repeated"
    if _sequential(pin):
        return "a run of consecutive digits"
    if pin in COMMON_PINS:
        return "a common PIN"
    return None


def _net(value: str):
    """A network from `a.b.c.d/len` or `a.b.c.d/mask`, or None."""
    try:
        return ipaddress.ip_network(value.strip().replace(" ", ""), strict=False)
    except ValueError:
        return None


def _endpoints(cfg: Config):
    return cfg.of_type("endpoint")


def check_secrets(cfg: Config) -> list[Finding]:
    out = []
    for s in cfg.of_type("auth"):
        pw = cfg.value(s, "password")
        user = cfg.value(s, "username") or s.name
        if cfg.value(s, "auth_type", "userpass") != "userpass":
            continue
        if pw is None:
            out.append(Finding("PBX001", "high", f"pjsip.conf [{s.name}]", "auth section without a password", "set a long random password"))
            continue
        why = weak_secret_reason(pw, user, s.name)
        if why:
            out.append(Finding("PBX001", "critical" if pw.lower() in COMMON_SECRETS or pw == user or pw.isdigit() else "high",
                               f"pjsip.conf [{s.name}]", f"SIP secret is weak: {why}", "generate 20 or more random characters"))
    return out


def check_anonymous(cfg: Config) -> list[Finding]:
    out = []
    for s in _endpoints(cfg):
        if s.name.lower() == "anonymous":
            out.append(Finding("PBX002", "critical", f"pjsip.conf [{s.name}]", "an anonymous endpoint accepts calls from unknown senders", "remove it; identify every endpoint by auth or address"))
    for g in cfg.of_type("global"):
        order = cfg.value(g, "endpoint_identifier_order", "") or ""
        if "anonymous" in order.lower():
            out.append(Finding("PBX002", "critical", f"pjsip.conf [{g.name}]", "endpoint_identifier_order includes anonymous", "drop anonymous from the order"))
    return out


def check_trunk_open(cfg: Config) -> list[Finding]:
    out = []
    identified = set()
    for s in cfg.of_type("identify"):
        endpoint = cfg.value(s, "endpoint") or ""
        identified.add(endpoint)
        for m in cfg.values(s, "match"):
            for part in m.split(","):
                net = _net(part)
                if net is None:
                    if part.strip() in ("*", "any"):
                        out.append(Finding("PBX003", "critical", f"pjsip.conf [{s.name}]", f"identify match {part.strip()!r} is any address", "match the carrier's signalling addresses only"))
                    continue
                if net.prefixlen == 0:
                    out.append(Finding("PBX003", "critical", f"pjsip.conf [{s.name}]", f"identify match {part.strip()} is every address", "match the carrier's signalling addresses only"))
                elif net.version == 4 and net.prefixlen < WIDE_PREFIX:
                    out.append(Finding("PBX003", "high", f"pjsip.conf [{s.name}]", f"identify match {part.strip()} covers a very wide range", "narrow it to the carrier's addresses"))
    for s in _endpoints(cfg):
        if cfg.value(s, "auth") is None and s.name not in identified:
            out.append(Finding("PBX003", "high", f"pjsip.conf [{s.name}]", "endpoint has no auth and no identify, so nothing proves who is calling", "add auth or an identify by address"))
    return out


def check_acl(cfg: Config) -> list[Finding]:
    for s in cfg.of_type("acl"):
        denies = cfg.values(s, "deny")
        permits = [_net(p) for p in cfg.values(s, "permit")]
        if any(_net(d) is not None and _net(d).prefixlen == 0 for d in denies) and permits and all(p is not None and p.prefixlen >= MIN_ACL_PREFIX for p in permits):
            return []
    if _endpoints(cfg) and all(cfg.value(e, "acl") or cfg.value(e, "contact_acl") for e in _endpoints(cfg)):
        return []
    return [Finding("PBX004", "high", "pjsip.conf", "no ACL: any address may send SIP to this PBX", "add a type=acl section that denies 0.0.0.0/0 and permits only the lab or carrier networks")]


def check_rate_control(conf_dir: Path) -> list[Finding]:
    out = []
    logger = conf_dir / "logger.conf"
    if not logger.exists() or not any("security" in v.replace(" ", "") and "security" in k for s in parse(logger.read_text(encoding="utf-8")).sections for k, v, _ in s.items):
        out.append(Finding("PBX005", "medium", "logger.conf", "no security log channel, so a fail2ban jail has nothing to read", "add `security => security` under [logfiles]"))
    jail = conf_dir / "fail2ban" / "jail.local"
    if not jail.exists():
        out.append(Finding("PBX005", "high", "fail2ban/jail.local", "no fail2ban-style jail: unlimited password guessing", "ship a jail on the security log (maxretry 5, bantime 3600)"))
        return out
    sections = parse(jail.read_text(encoding="utf-8")).sections
    ok = False
    for s in sections:
        if (s.get("enabled") or "").lower() != "true":
            continue
        try:
            retry = int(s.get("maxretry") or "")
            ban = int(s.get("bantime", "0"))
        except ValueError:
            continue
        if retry <= MAX_RETRY_LIMIT and ban >= MIN_BANTIME:
            ok = True
    if not ok:
        out.append(Finding("PBX005", "high", "fail2ban/jail.local", f"no enabled jail with maxretry <= {MAX_RETRY_LIMIT} and bantime >= {MIN_BANTIME}", "enable the jail and tighten the limits"))
    return out


def check_catch_all(pjsip: Config, dial: Config) -> list[Finding]:
    out = []
    unauth_contexts = set()
    identified = {pjsip.value(s, "endpoint") for s in pjsip.of_type("identify")}
    for e in _endpoints(pjsip):
        if pjsip.value(e, "auth") is None or e.name in identified:
            unauth_contexts.add(pjsip.value(e, "context") or "default")
    for ctx in dial.sections:
        for key, value, line in ctx.items:
            if key != "exten":
                continue
            name = value.partition(",")[0].strip()
            if name.replace(" ", "") in CATCH_ALL:
                sev = "high" if ctx.name in unauth_contexts else "medium"
                out.append(Finding("PBX006", sev, f"extensions.conf [{ctx.name}] line {line}", f"catch-all pattern {name} accepts any number", "match specific numbers only"))
    return out


def recording_dirs(dial: Config) -> set[str]:
    dirs: set[str] = set()
    glob = {k: v for s in dial.sections if s.name == "globals" for k, v, _ in s.items}
    for s in dial.sections:
        for _, value, _ in s.items:
            for m in re.finditer(r"(?:MixMonitor|Monitor)\(([^,)]+)", value):
                path = m.group(1)
                path = re.sub(r"\$\{(\w+)\}", lambda mm: glob.get(mm.group(1), mm.group(0)), path)
                if path.startswith("/"):
                    dirs.add(path.rsplit("/", 1)[0])
    return dirs


def check_recording_dir(dial: Config, modes: dict[str, int]) -> list[Finding]:
    out = []
    for d in sorted(recording_dirs(dial)):
        mode = None
        probe = d
        while probe and mode is None:
            mode = modes.get(probe)
            probe = probe.rsplit("/", 1)[0] if "/" in probe.strip("/") else ""
        if mode is None:
            out.append(Finding("PBX007", "low", d, "recording directory has no declared mode", "declare it in modes.txt with 750"))
        elif mode & 0o002:
            out.append(Finding("PBX007", "high", d, f"recording directory is world-writable (mode {mode:o})", "chmod 750 and own it by the asterisk user"))
        elif mode & 0o004:
            out.append(Finding("PBX007", "medium", d, f"recordings are world-readable (mode {mode:o})", "chmod 750 and own it by the asterisk user"))
    return out


def check_voicemail(vm: Config) -> list[Finding]:
    out = []
    for s in vm.sections:
        if s.name in ("general", "zonemessages"):
            continue
        for key, value, line in s.items:
            pin = value.partition(",")[0].strip()
            if not pin:
                continue
            why = weak_pin_reason(pin, key)
            if why:
                out.append(Finding("PBX008", "medium", f"voicemail.conf [{s.name}] {key}", f"voicemail PIN is weak: {why}", "use six random digits"))
    return out


def check_nat_and_media(cfg: Config) -> list[Finding]:
    out = []
    for s in _endpoints(cfg):
        nat = cfg.value(s, "rewrite_contact") == "yes" or any("nat" in t.lower() for sec in cfg.chain(s) for t in sec.templates)
        if cfg.value(s, "direct_media", "yes") == "yes":
            out.append(Finding("PBX009", "medium", f"pjsip.conf [{s.name}]", "direct_media is on (the PJSIP default), phones behind NAT then try to reach each other", "set direct_media=no"))
        if nat:
            for opt in ("rtp_symmetric", "force_rport", "rewrite_contact"):
                if cfg.value(s, opt) != "yes":
                    out.append(Finding("PBX009", "high", f"pjsip.conf [{s.name}]", f"NAT endpoint without {opt}=yes: one-way audio or unreachable phone", f"set {opt}=yes"))
    return out


def _codecs(cfg: Config, s) -> set[str]:
    allowed: set[str] = set()
    for sec in cfg.chain(s):
        for k, v, _ in sec.items:
            if k == "disallow" and v.strip() == "all":
                allowed = set()
            elif k == "allow":
                for c in v.split(","):
                    c = c.strip().lower()
                    if c == "all":
                        allowed |= set(ALL_CODECS)
                    elif c and not c.startswith("!"):
                        allowed.add(c)
    return allowed


def check_codecs(cfg: Config) -> list[Finding]:
    out = []
    trunks = [s for s in _endpoints(cfg) if cfg.value(s, "auth") is None and _codecs(cfg, s)]
    for s in _endpoints(cfg):
        mine = _codecs(cfg, s)
        if not mine:
            out.append(Finding("PBX010", "high", f"pjsip.conf [{s.name}]", "no codec is allowed on this endpoint", "allow ulaw,alaw"))
            continue
        for t in trunks:
            if t is s:
                continue
            if not mine & _codecs(cfg, t):
                out.append(Finding("PBX010", "high", f"pjsip.conf [{s.name}]", f"no codec in common with trunk {t.name}: calls through it fail with 488", "allow at least one shared codec"))
    return out


def check_aor_limits(cfg: Config) -> list[Finding]:
    out = []
    for s in cfg.of_type("aor"):
        mc = cfg.value(s, "max_contacts")
        if cfg.value(s, "contact") is not None and mc is None:
            continue
        if mc is None or not mc.isdigit() or int(mc) == 0 or int(mc) > MAX_CONTACTS_LIMIT:
            out.append(Finding("PBX011", "medium", f"pjsip.conf [{s.name}]", f"max_contacts is {mc or 'unset'}: any number of devices may register", f"set max_contacts to 1 to {MAX_CONTACTS_LIMIT}"))
    return out


def dial_targets(dial: Config) -> dict[str, dict[str, list[tuple[str, str]]]]:
    """context -> extension name -> list of (priority token, application text)."""
    out: dict[str, dict[str, list[tuple[str, str]]]] = {}
    for ctx in dial.sections:
        cur = None
        for key, value, _ in ctx.items:
            if key == "exten":
                name, _, rest = value.partition(",")
                cur = name.strip()
                prio, _, app = rest.partition(",")
                out.setdefault(ctx.name, {}).setdefault(cur, []).append((prio.strip(), app.strip()))
            elif key == "same" and cur is not None:
                prio, _, app = value.partition(",")
                out[ctx.name][cur].append((prio.strip(), app.strip()))
    return out


def classify_route(dial: Config, context: str, number: str) -> str:
    """What happens to `number` dialled in `context`: trunk, blocked, endpoint, queue, voicemail, other or none."""
    table = dial_targets(dial).get(context, {})
    name = dialpattern.best_match(list(table), number)
    if name is None:
        return "none"
    apps = " ".join(a for _, a in table[name])
    if "@carrier" in apps or "@trunk" in apps:
        return "trunk"
    if re.search(r"Playback\((invalid|ss-noservice)\)", apps) and "Dial(" not in apps:
        return "blocked"
    if "Queue(" in apps:
        return "queue"
    if "Dial(PJSIP/${EXTEN}" in apps:
        return "endpoint"
    if "VoiceMail(" in apps and "Dial(" not in apps:
        return "voicemail"
    return "other"


def check_routes(dial: Config, expect: tuple[tuple[str, str], ...], context: str = "from-internal") -> list[Finding]:
    out = []
    for number, want in expect:
        got = classify_route(dial, context, number)
        if got != want:
            sev = "critical" if (want == "blocked" and got == "trunk") else "high"
            out.append(Finding("PBX012", sev, f"extensions.conf [{context}]", f"dialling {number} is routed to {got}, expected {want}", "fix the pattern so the best match is the intended route"))
    return out


def check_transport(cfg: Config) -> list[Finding]:
    out = []
    for s in cfg.of_type("transport"):
        proto = cfg.value(s, "protocol", "udp")
        if proto in ("udp", "tcp"):
            out.append(Finding("PBX013", "info", f"pjsip.conf [{s.name}]", f"{proto} signalling is not encrypted and media is not SRTP", "use TLS and SRTP on any network you do not control"))
    return out


def parse_modes(text: str) -> dict[str, int]:
    modes: dict[str, int] = {}
    for line in text.splitlines():
        mode, _, path = line.strip().partition(" ")
        try:
            modes[path.strip()] = int(mode, 8)
        except ValueError:
            continue
    return modes


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def review(conf_dir: Path, expect: tuple[tuple[str, str], ...] = DEFAULT_EXPECT) -> list[Finding]:
    pjsip = parse(_read(conf_dir / "pjsip.conf"))
    dial = parse(_read(conf_dir / "extensions.conf"))
    vm = parse(_read(conf_dir / "voicemail.conf"))
    modes = parse_modes(_read(conf_dir / "modes.txt"))
    out: list[Finding] = []
    out += check_secrets(pjsip)
    out += check_anonymous(pjsip)
    out += check_trunk_open(pjsip)
    out += check_acl(pjsip)
    out += check_rate_control(conf_dir)
    out += check_catch_all(pjsip, dial)
    out += check_recording_dir(dial, modes)
    out += check_voicemail(vm)
    out += check_nat_and_media(pjsip)
    out += check_codecs(pjsip)
    out += check_aor_limits(pjsip)
    out += check_routes(dial, expect)
    out += check_transport(pjsip)
    return sorted(out, key=lambda f: (-f.rank(), f.rule, f.where))


def main(argv: list[str] | None = None) -> int:  # no-mutate: the annotation is not behaviour
    ap = argparse.ArgumentParser(description="Review an Asterisk configuration directory")  # no-mutate: help text
    ap.add_argument("conf_dir")
    ap.add_argument("--fail-on", choices=SEVERITIES, default="medium")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--expect", action="append", default=[], metavar="NUMBER=ROUTE")  # no-mutate: help text
    a = ap.parse_args(argv)
    expect = tuple(tuple(x.partition("=")[::2]) for x in a.expect) if a.expect else DEFAULT_EXPECT
    findings = review(Path(a.conf_dir), expect)  # type: ignore[arg-type]
    if a.json:
        print(json.dumps([asdict(f) for f in findings], indent=2))
    else:
        for f in findings:
            print(f"{f.severity.upper():8} {f.rule} {f.where}: {f.message}  -> {f.fix}")
        print(f"{len(findings)} finding(s)")
    limit = SEVERITIES.index(a.fail_on)
    return 1 if any(f.rank() >= limit for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())

"""Write the review tool's output for the baseline configuration and for each fault variant to a text file.

    python scripts/pbx_review_log.py docs/test-runs/2026-11-29-pbx-review.txt
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pbx"))

from pbxkit import confgen, review, spec  # noqa: E402


def block(title: str, fault: str | None) -> list[str]:
    with tempfile.TemporaryDirectory() as d:
        confgen.write(Path(d), fault)
        found = review.review(Path(d) / "pbx")
    out = [f"== {title} ==", f"{len(found)} finding(s), {sum(f.rank() >= review.SEVERITIES.index('medium') for f in found)} medium or worse"]
    out += [f"  {f.severity.upper():8} {f.rule} {f.where}: {f.message}" for f in found]
    return out


def bad_block() -> list[str]:
    """The baseline with the usual mistakes put back: default secrets, an anonymous endpoint, an open trunk, a catch-all, a world-writable folder."""
    with tempfile.TemporaryDirectory() as d:
        confgen.write(Path(d))
        conf = Path(d) / "pbx"

        def edit(name: str, old: str, new: str) -> None:
            text = (conf / name).read_text(encoding="utf-8")
            assert old in text, old
            (conf / name).write_text(text.replace(old, new, 1), encoding="utf-8", newline="\n")

        edit("pjsip.conf", f"password={spec.sip_secret('1001')}", "password=1001")
        edit("pjsip.conf", f"password={spec.sip_secret('1002')}", "password=changeme")
        edit("pjsip.conf", f"match={spec.CARRIER_NET}", "match=0.0.0.0/0")
        edit("pjsip.conf", "permit=10.77.0.0/255.255.0.0", "permit=0.0.0.0/0.0.0.0")
        edit("pjsip.conf", "[endpoint-lan](!)", "[anonymous]\ntype=endpoint\ncontext=from-internal\n\n[endpoint-lan](!)")
        edit("extensions.conf", "[from-carrier]\n", "[from-carrier]\nexten => _X.,1,Dial(PJSIP/${EXTEN}@carrier)\n")
        edit("modes.txt", f"750 {confgen.RECDIR}", f"777 {confgen.RECDIR}")
        (conf / "fail2ban" / "jail.local").unlink()
        found = review.review(conf)
    out = ["== a deliberately bad configuration: default secrets, anonymous endpoint, trunk open to any address, no ACL, catch-all route, world-writable recordings, no jail ==",
           f"{len(found)} finding(s), {sum(f.rank() >= review.SEVERITIES.index('medium') for f in found)} medium or worse"]
    out += [f"  {f.severity.upper():8} {f.rule} {f.where}: {f.message}" for f in found]
    return out


def main() -> int:
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "docs/test-runs/2026-11-29-pbx-review.txt")
    lines = ["PBX configuration review (python -m pbxkit.review) of the generated baseline and of each fault variant", ""]
    lines += block("baseline", None) + [""]
    lines += bad_block() + [""]
    for fault in spec.FAULTS:
        lines += block(f"fault variant: {fault}", fault) + [""]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())

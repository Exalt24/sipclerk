"""Run the PBX lab: Asterisk, a carrier stand-in, a NAT router and SIPp softphones in Docker, then read everything back.

    python scripts/pbx_lab.py up                    # build nothing, start the containers and the generated configuration
    python scripts/pbx_lab.py baseline              # the working-call runs, writes docs/test-runs/<date>-pbx-baseline.txt
    python scripts/pbx_lab.py faults                # induce, diagnose, fix and re-test the seven faults (-> ...-pbx-faults.txt)
    python scripts/pbx_lab.py faults --save-fixtures   # also keep the captures under tests/fixtures/pbx for the offline tests
    python scripts/pbx_lab.py down                  # remove every container, network and volume the lab made

Images are built once with `docker build -t sipclerk-pbx-asterisk pbx/docker/asterisk` and `docker build -t sipclerk-pbx-tools pbx/docker/tools`.
"""
from __future__ import annotations

import argparse
import datetime
import platform
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pbx"))

from pbxkit import confgen, faults, report, review, runs  # noqa: E402
from pbxkit.diagnose import diagnose  # noqa: E402
from pbxkit.lab import C_PBX, Lab, asterisk, sh  # noqa: E402

RUNS = ROOT / "docs" / "test-runs"
FIXTURES = ROOT / "tests" / "fixtures" / "pbx"
STAMP = "2026-11-29"


def header(lab: Lab, title: str) -> list[str]:
    ver = asterisk(C_PBX, "core show version").strip()
    sipp = sh(["docker", "run", "--rm", "--entrypoint", "sipp", "sipclerk-pbx-tools", "-v"], check=False).stdout.splitlines()
    return [f"{title}", f"run: {datetime.datetime.now(datetime.timezone.utc):%Y-%m-%d %H:%M} UTC ({platform.system()} with Docker Desktop)",
            f"PBX: {ver}", f"softphones and carrier caller: {next((x.strip() for x in sipp if 'SIPp v' in x), 'SIPp')}",
            "carrier stand-in that terminates outbound calls: a second Asterisk of the same build", "mail catcher: axllent/mailpit", ""]


def clear_captures(lab: Lab) -> None:
    for f in (lab.root / "cap").glob("*"):
        f.unlink()


def totals_line(lab: Lab) -> str:
    t = report.capture_totals(sorted((lab.root / "cap").glob("*-pbx.pcap")))
    return (f"TOTALS at the PBX over {t['captures']} captures: {t['invite_dialogs']} INVITE dialogs, {t['calls_answered']} answered with 200 OK, "
            f"{t['rtp_packets']} RTP packets counted")


def baseline(lab: Lab) -> int:
    clear_captures(lab)
    results = [
        runs.registrations(lab),
        runs.call_ext(lab, "1001", "1002")[0],
        runs.call_ext(lab, "1005", "1003")[0],
        runs.call_ext(lab, "1003", "1005")[0],
        runs.ring_group(lab),
        runs.ivr_checks(lab, "1"),
        runs.ivr_checks(lab, "2"),
        runs.ivr_checks(lab, "3"),
        runs.wrong_digit_to_operator(lab),
        runs.inband_dtmf_baseline(lab),
        runs.outbound(lab),
        runs.outbound_barred(lab),
        runs.voicemail(lab, "direct"),
        runs.voicemail(lab, "noanswer"),
        runs.after_hours(lab),
        runs.hours_auto(lab),
    ]
    lines = header(lab, "PBX lab, working baseline")
    lines += [r.render() + "\n" for r in results]
    lines.append(totals_line(lab))
    lines.append(f"SUMMARY: {sum(r.ok for r in results)} of {len(results)} runs passed, {sum(c.ok for r in results for c in r.checks)} of {sum(len(r.checks) for r in results)} checks")
    out = RUNS / f"{STAMP}-pbx-baseline.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("\n".join(lines[-3:]))
    return 0 if all(r.ok for r in results) else 1


def static_findings(fault: faults.Fault) -> list[str]:
    with tempfile.TemporaryDirectory() as d:
        confgen.write(Path(d), fault.config_fault)
        found = [f for f in review.review(Path(d) / "pbx") if f.rank() >= review.SEVERITIES.index("medium")]
    return [f"{f.rule} {f.severity}: {f.message}" for f in found]


def run_faults(lab: Lab, save: bool) -> int:
    lines = header(lab, "PBX lab, troubleshooting set: seven faults, each induced alone, diagnosed from captures and logs, fixed and re-tested")
    clear_captures(lab)
    bad = 0
    for i, f in enumerate(faults.FAULTS, 1):
        faults.inject(lab, f)
        ev_fault = f.probe(lab, f"fault-{f.id}")
        d_fault = diagnose(ev_fault)
        faults.fix(lab, f)
        ev_fixed = f.probe(lab, f"fixed-{f.id}")
        d_fixed = diagnose(ev_fixed)
        induced = ("iptables -I FORWARD -p udp --dport 10000:10099 -j DROP on the NAT router" if f.id == "rtp_firewall"
                   else f"generated configuration with the `{f.config_fault}` variant, PBX restarted")
        fixed = ("iptables -D FORWARD ... on the router" if f.id == "rtp_firewall" else "baseline generated configuration restored, PBX restarted")
        static = [] if f.id == "rtp_firewall" else static_findings(f)
        lines.append(report.fault_block(i, f.id, f.title, f.symptom, induced, ev_fault, d_fault, fixed, ev_fixed, d_fixed, static) + "\n")
        ok = (not ev_fault.ok) and d_fault.fault == f.id and d_fault.layer == f.layer and ev_fixed.ok and d_fixed.fault == "healthy"
        lines.append(f"RESULT fault {i} {f.id}: {'PASS' if ok else 'FAIL'} (fault call failed: {not ev_fault.ok}; diagnosed {d_fault.fault}/{d_fault.layer}; fixed call worked: {ev_fixed.ok}; after fix {d_fixed.fault})\n")
        bad += 0 if ok else 1
        if save:
            ev_fault.save(FIXTURES / f.id / "fault")
            ev_fixed.save(FIXTURES / f.id / "fixed")
    lines.append(totals_line(lab))
    lines.append(f"SUMMARY: {len(faults.FAULTS) - bad} of {len(faults.FAULTS)} faults diagnosed to the right layer and fixed")
    out = RUNS / f"{STAMP}-pbx-faults.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print("\n".join(x for x in lines if x.startswith(("RESULT", "SUMMARY"))))
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=["up", "baseline", "faults", "down", "all"])
    ap.add_argument("--save-fixtures", action="store_true")
    a = ap.parse_args(argv)
    lab = Lab()
    try:
        if a.command in ("up", "all"):
            lab.up()
        if a.command in ("baseline", "all"):
            lab.apply_config(None)
            code = baseline(lab)
            if a.command == "baseline":
                return code
        if a.command in ("faults", "all"):
            lab.apply_config(None)
            return run_faults(lab, a.save_fixtures)
    finally:
        if a.command in ("down", "all"):
            lab.down()
    return 0


if __name__ == "__main__":
    sys.exit(main())

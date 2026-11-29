# pbx: an Asterisk PBX in Docker, its generated configuration, a review tool and a troubleshooting runbook

An Asterisk 22 PBX (built from the official source tarball) with six PJSIP extensions, two of them behind a NAT router, a ring group, a two member queue, a menu with time of day routing, voicemail mailed to a mail catcher, call recording, call detail records, an inbound route from a carrier stand-in and an outbound route with a dial plan and caller ID rules. SIPp softphones place real SIP calls with real RTP, and a set of seven induced faults is diagnosed from packet captures and logs. The run logs are in [`docs/test-runs/`](../docs/test-runs/), the write-up in [`docs/pbx.md`](../docs/pbx.md) and the fault by fault runbook in [`RUNBOOK.md`](RUNBOOK.md).

## Run it

Needs Docker and Python 3.13 (`pip install -r requirements.txt` from the repo root).

```
docker build -t sipclerk-pbx-asterisk pbx/docker/asterisk      # about ten minutes: Asterisk is compiled from the pinned tarball
docker build -t sipclerk-pbx-tools pbx/docker/tools            # SIPp, tcpdump, iptables
python scripts/pbx_lab.py up                                   # the PBX, the carrier stand-in, the mail catcher, the router, the phones
python scripts/pbx_lab.py baseline                             # working calls, writes docs/test-runs/<date>-pbx-baseline.txt
python scripts/pbx_lab.py faults --save-fixtures               # the seven faults, writes ...-pbx-faults.txt and the offline fixtures
python scripts/pbx_lab.py down                                 # removes every container, network and volume it made
```

No Docker needed for the rest:

```
PYTHONPATH=pbx python -m pbxkit.confgen --check pbx/conf       # the committed files are what the generator writes
PYTHONPATH=pbx python -m pbxkit.review pbx/conf/pbx            # review the configuration, exit 1 on a medium finding or worse
python -m pytest tests/test_pbx_review.py tests/test_pbx_review_guards.py tests/test_pbx_kit.py tests/test_pbx_diagnose.py
python scripts/pbx_mutation_check.py                           # break the review tool's guards one at a time
python -m pytest -m pbx_lab tests/test_pbx_live.py             # the live tests, with the lab up
```

## What is in it

| Part | Where |
|---|---|
| Asterisk 22.12.0 from the source tarball (checksum pinned), the sound files, msmtp for voicemail mail | `docker/asterisk/` |
| SIPp 3.6.1, tcpdump and iptables: the softphones, the NAT router and the capture | `docker/tools/` |
| The lab: three networks, the PBX, a second Asterisk as carrier stand-in, a mail catcher, a NAT router, two phone hosts, a SIPp carrier | `docker-compose.yml` |
| Addresses, extensions, secrets (derived with HMAC, never typed) | `pbxkit/spec.py` |
| The generator of every configuration file, with one deliberately broken variant per fault | `pbxkit/confgen.py`, committed output in `conf/` |
| Softphone and carrier scenarios for SIPp (register, answer, ring, call, carrier call) | `scenarios/` |
| Generated audio: a 440 Hz tone, keypad digits as RFC 4733 events and as dual tones | `pbxkit/media.py`, output in `media/` |
| The configuration review tool | `pbxkit/review.py` with its reader `iniparse.py` and the Asterisk pattern matcher `dialpattern.py` |
| Capture reader (SIP, RTP flows, RFC 4733 and tone digits), evidence and diagnosis | `pbxkit/pcap.py`, `evidence.py`, `diagnose.py` |
| The baseline runs, the seven faults and the lab driver | `pbxkit/runs.py`, `faults.py`, `lab.py`, `scripts/pbx_lab.py` |

## The review tool

`python -m pbxkit.review DIR` reads `pjsip.conf`, `extensions.conf`, `voicemail.conf`, `logger.conf`, `modes.txt` and `fail2ban/jail.local`, needs no running PBX and exits 1 on a medium finding or worse (`--fail-on` changes that, `--json` prints the findings).

| Rule | What it flags |
|---|---|
| PBX001 | a SIP secret that is short, a common default, digits only, repetitive, sequential or contains the user name |
| PBX002 | an anonymous endpoint, or `anonymous` in the identifier order |
| PBX003 | a trunk identified by any address (`0.0.0.0/0`, `*`) or a very wide range, an endpoint with neither auth nor identify |
| PBX004 | no ACL that denies everything and permits narrower networks |
| PBX005 | no fail2ban-style jail, a jail with loose limits, no security log for it to read |
| PBX006 | a catch-all dial plan pattern (`_.`, `_X.`, `_!`), worse in a context the trunk reaches |
| PBX007 | a recording directory that is world-writable or world-readable, or has no declared mode |
| PBX008 | a weak voicemail PIN (equal to the mailbox, repeated, sequential, short) |
| PBX009 | an endpoint behind NAT without `rtp_symmetric`, `force_rport` or `rewrite_contact`, or `direct_media` left on |
| PBX010 | an endpoint with no codec in common with the trunk (calls fail with 488) |
| PBX011 | `max_contacts` unset, zero or above five |
| PBX012 | a sample number that the dial plan routes to the wrong place (a ten digit number refused, an international number sent to the trunk) |
| PBX013 | signalling that is not encrypted and media that is not SRTP (information only) |

The unit tests in `tests/test_pbx_review.py` cover each rule in both directions, and `scripts/pbx_mutation_check.py` derives deliberate breakages of the tool's own guards from its syntax tree and requires a failing test for each.

## Limits

The statement of what this was built and tested against, and what it was not, is in [`docs/pbx.md`](../docs/pbx.md#limits).

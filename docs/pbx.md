---
type: reference
updated: 2026-11-29
---

# The PBX lab

*An Asterisk 22 PBX in Docker with six PJSIP extensions (two behind a NAT router), a ring group, a two member queue, a menu with time of day routing, voicemail mailed to a mail catcher, recording, call detail records, an inbound route from a carrier stand-in and an outbound route with a dial plan and caller ID rules. Built and tested on one Windows 11 PC with Docker Desktop on 2026-11-29. SIPp scripts are the phones and the carrier, a second Asterisk terminates outbound calls. The code is in [`pbx/`](../pbx/README.md), the run logs in [`test-runs/`](test-runs/), the fault by fault runbook in [`pbx/RUNBOOK.md`](../pbx/RUNBOOK.md).*

## How it is wired

```mermaid
flowchart LR
  subgraph office["office LAN 10.77.20.0/24 (private)"]
    n1["1005, 1006<br/>SIPp softphones"]
  end
  subgraph voice["voice LAN 10.77.10.0/24"]
    l1["1001 to 1004<br/>SIPp softphones"]
    pbx["Asterisk 22.12.0<br/>PJSIP, queue, menu, voicemail, MixMonitor, CDR"]
    mail["mail catcher"]
  end
  subgraph carrier["carrier side 10.77.30.0/24"]
    cs["carrier-sipp<br/>inbound calls, digits"]
    ca["second Asterisk<br/>terminates outbound calls"]
  end
  n1 -- "NAT router: masquerade" --> pbx
  l1 --> pbx
  cs -- "trunk, by address" --> pbx
  pbx -- "trunk" --> ca
  pbx -- "voicemail mail" --> mail
```

The PBX has a blackhole route for the office network, as an internet host has none for a private address, so a phone behind the router is reachable only through the address the router shows. Without that route the Docker host carried the PBX's packets straight to the private network and a NAT fault could not show. Every configuration file is written by [`pbx/pbxkit/confgen.py`](../pbx/pbxkit/confgen.py) from one set of facts, and a test fails when the committed files differ from what the generator writes.

## What was proven with real calls

Each row is a run in [`2026-11-29-pbx-baseline.txt`](test-runs/2026-11-29-pbx-baseline.txt): the SIP ladder and the RTP flows read from the capture on the PBX, the PBX log, the CDR row, the files on disk and the mail.

| Run | What it read back |
|---|---|
| Registrations | six REGISTER runs, each challenged once (401) and accepted (200); the two behind NAT stored with the router's address |
| Extension to extension (three pairs, one in each NAT direction) | INVITE, 401, authenticated INVITE, 180, 200, ACK, BYE; about 200 RTP packets each way on both legs; a CDR row with billsec of 4; a recording that holds the 440 Hz tone |
| Ring group | three phones ring, the one behind NAT answers, the other two are cancelled; the call is recorded |
| Inbound trunk call, digits 1, 2 and 3 | the digit arrives as RFC 4733 events and the log shows `DTMF end`; 1 enters the queue (queue log ENTERQUEUE, CONNECT, COMPLETECALLER), 2 rings the support group, 3 the operator; the caller ID `+12025550199` is normalised to `2025550199` in the CDR |
| Menu timeout | no digit: the timeout extension rings the operator |
| Digit as a tone in the audio | the carrier offers no telephone-event; the tone is found in its RTP by the capture reader and the trunk (`dtmf_mode=auto`) recognises it |
| Outbound call | `9` plus ten digits becomes an INVITE to the carrier with the company number as caller ID and the dialled number without the 9; RTP both ways on the trunk; the carrier's own CDR shows `2025550100` |
| Barred extension | 1006 dials out and hears the refusal; no INVITE leaves for the carrier |
| Voicemail, direct and after a phone rang out for 20 s | a message file in the INBOX and one mail with the recording attached in the mail catcher |
| Time of day | forced closed: the after-hours message and voicemail; on the clock: Sunday, so closed, and the log agrees |

In the last full run all 16 runs and all 90 checks passed. The captures on the PBX hold 30 INVITE dialogs, 25 of them answered with 200 OK, and 17,529 RTP packets. The other 5 dialogs are phone legs the PBX cancelled: the two that did not answer in each of the two ring group calls, and the extension that rang out before voicemail.

## The seven faults

Each was induced alone in the running lab, read from captures taken on the PBX, the router and the phone's host plus the PBX log, diagnosed by [`pbxkit/diagnose.py`](../pbx/pbxkit/diagnose.py), fixed, and the same call placed again. The log is [`2026-11-29-pbx-faults.txt`](test-runs/2026-11-29-pbx-faults.txt); the fixtures under `tests/fixtures/pbx/` are those captures, so the diagnosis is also tested offline, and [`RUNBOOK.md`](../pbx/RUNBOOK.md) has one page for each.

| Fault | What the user reports | Layer | What the evidence showed | Fix |
|---|---|---|---|---|
| Wrong secret | registration failed | SIP authentication | 401, authenticated REGISTER, 401 again; `Failed to authenticate`; `ChallengeResponseFailed` | same secret on both sides |
| ACL | cannot register | SIP access | 403 with no challenge; `did not pass ACL test` | permit the phone's network |
| NAT without `rtp_symmetric` | one-way audio | NAT and media | RTP arrives from the router, none leaves; SDP names the private address; `Cannot connect to 10.77.20.51` | `rtp_symmetric`, `force_rport`, `rewrite_contact` |
| Codec mismatch | fast busy | SDP | 488 Not Acceptable Here after an INVITE offering PCMU and telephone-event | allow a shared codec |
| Firewall drops the media range | silence both ways | firewall and media | the phone sends, the router receives and does not forward, the PBX sees none | open UDP 10000 to 10099 |
| Dial plan pattern one digit short | recorded refusal | dial plan | the log shows `Playback invalid` for the number and no INVITE on the trunk | `_9NXXNXXXXXX` |
| DTMF as a tone | menu waits, then the operator | DTMF | digit 1 heard as 697 and 1209 Hz in the audio, no RFC 4733 event, `t@ivr` ran | `dtmf_mode=auto` |

The review tool catches three of the seven before any call is placed (NAT, codec and dial plan), and says nothing about the other four, which are visible only at run time.

## The review tool and its mutation check

`python -m pbxkit.review` reads the generated configuration and flags weak secrets, an anonymous endpoint, a trunk open to any address, a missing ACL, a missing rate limit, a catch-all route, a world-writable recording directory and the rest of the rules in [`pbx/README.md`](../pbx/README.md#the-review-tool). It runs offline, so the CI workflow runs it on every push, and the Docker run is a separate workflow that starts by hand or weekly.

`scripts/pbx_mutation_check.py` derives deliberate breakages of the tool's own guards from its syntax tree (a comparison flipped, `and` and `or` swapped, a condition negated, a limit moved by one, a string emptied, a call deleted) and requires a failing test for each. The first pass made 603 breakages and 139 survived: default secrets, PINs and catch-all spellings that no test named one by one, finding texts no test required, limits the tests read from the tool's own constants, and a helper nothing called (deleted). After tests for each, and the tables written out in the tests instead of read from the tool, the third pass made 575 breakages and every one was caught (572 by a failing test, 2 by a crash at import, 1 by the timeout of a loop it made endless). Five lines are excluded with a reason (annotations and help strings). The run is in [`test-runs/2026-11-29-pbx-mutation.txt`](test-runs/2026-11-29-pbx-mutation.txt) and [`pbx_mutation_report.json`](pbx_mutation_report.json).

## Defects the first real runs found

- **Docker dropped the frames to the NAT router.** The office network was `internal`; Docker discards frames from an internal network to a gateway that is bound for another subnet. The office network is no longer internal.
- **The private network was not private.** The Docker host routed the PBX's packets to the office LAN, so the phone behind the router had audio in both directions even with `rtp_symmetric=no`. A blackhole route for that network on the PBX fixed it.
- **SIPp could not both register and answer.** A scenario that sends REGISTER first only maps replies for its own Call-ID, so the PBX's INVITE (a new Call-ID) was discarded, and a custom Call-ID prefix made even the 401 unmappable. Each phone now registers in one SIPp run and answers in a second run on the same port, which the NAT keeps open.
- **An INVITE went to voicemail while the phone was registered.** A contact stays Unavail until the first OPTIONS qualify is answered, and Asterisk logged `Could not create dialog to invalid URI`. Qualify runs every 5 s here and the harness waits for Avail.
- **The CDR lost who called.** The caller ID rule rewrites the number, so `src` shows the company number. The extension is kept in `accountcode`.
- **Voicemail recorded nothing.** `maxsilence=10` ended the message before the caller's audio began. It is 3 seconds now, with `minsecs=2` as Asterisk warns it must exceed it.
- **Asterisk could not write the CDR.** The harness truncated `Master.csv` as root and Asterisk, running as its own user, got `Permission denied`. The harness deletes the file instead.
- **The image build failed on `/var/run`.** In Debian it is a symlink and the staged install had a directory there.
- **A capture missed the first packets.** One fault run diagnosed the wrong secret as unknown: the capture had not started yet when the first REGISTER went out (the machine was busy). The harness now waits for tcpdump's `listening on` line, and for it to exit before reading the file.
- **The router was not captured at all.** Its container had no capture folder mounted, so the firewall fault could only be told from the NAT fault by guessing; with the router's capture the diagnosis says the router received the audio and did not forward it.
- **A fixture lost the digit.** Keeping 40 RTP packets per flow cut the capture before the keypad tone at 1.6 s, so the DTMF fault was no longer diagnosable offline. Fixtures keep 140 packets per flow now.
- **A two core runner found timing gaps.** The Docker run on a GitHub Linux runner (workflow `pbx-lab.yml`) failed four times before it passed (the first of those left no readable log, the next three named the cause): a call placed before SIPp had bound its port was refused at once and went to voicemail; a status line read right after a new REGISTER belonged to the contact it replaced; and four captures at once slowed the runner enough to miss a qualify, so a ring group found its NAT phone unreachable. The harness now waits for the socket, qualifies the contact on demand and confirms every phone that may ring, the baseline captures only the PBX, and each contact has eight seconds to answer a qualify. The fifth run passed on a fresh runner: 16 of 16 runs, 90 of 90 checks and 7 of 7 faults.
- **The clock decided the baseline.** The runs happened on a Sunday, so the menu correctly took the after-hours branch; the baseline forces the hours open and a separate run checks the clock.

## Limits

- **Built and tested on one machine.** Asterisk, a second Asterisk and SIPp in Docker Desktop on Windows, with a Linux masquerade rule as the NAT. The carrier side is a second Asterisk and SIPp scripts that place and answer generated calls. A carrier phone number, where caller ID services and carrier quirks begin, is the next step.
- **The phones are SIPp scripts.** They register, answer and send generated audio (a 440 Hz tone and keypad digits). No person listened to a call: audio is shown by RTP packet counts, a recording that holds the tone and a tone detector. No softphone with a screen, no headset, no desk phone.
- **No encryption.** UDP signalling and plain RTP. No TLS and no SRTP; the review tool reports that as information.
- **The rate limit is a file.** The fail2ban jail is generated and reviewed; fail2ban itself was not run against a real attack.
- **One call at a time.** The ring group and the queue ring several legs at once, but no load test was run.
- **FreePBX and 3CX were not run.** Asterisk is the PBX; the lab is configured by files, not through a web interface.
- **The hours rule uses the container's clock** (UTC). The clock branch was run on one day of the week; the other branch was forced.

# sipclerk

[![CI](https://github.com/Exalt24/sipclerk/actions/workflows/ci.yml/badge.svg)](https://github.com/Exalt24/sipclerk/actions/workflows/ci.yml)

A voice intake line for sample law firms: a real SIP call comes in, the dialled number picks the firm, and the intake rules run in code. On the same SIP stack: an [outbound dialer](#outbound-dialer) and an [appointment setter](#appointment-setter) that books on a calendar during the call.

![A SIPp container places an INVITE with G.711 audio and keypad digits at the line, which answers, takes the intake and saves the record](docs/demo.gif)

*A separate SIP client (SIPp, in Docker) places an INVITE with G.711 audio and keypad digits. This is the logged run replayed at 4x. Full quality: [`docs/demo.mp4`](docs/demo.mp4).*

**Proof, run here 2026-10-25 and 26:** 4,008 tests pass (4,005 and 3 skipped without the sibling bridge checkout). 101 of 255 deliberate breaks were rerun after the third review round (89 not saved), plus 26 rows after the last change. A failing test catches every one of them.

The 25 spoken tests over 20 scenarios (real SIP and RTP through Whisper, a local language model and Kokoro) passed 25 of 25. They ran on the final code with the pinned versions (Pipecat 1.13.0). That run took 24 min 40 s and is saved in `docs/voice_suite_run_pins_2026-10-26.json`. In the earlier run on a shared machine, the first audio of the answer arrived after the caller stopped talking. The median was 619 ms and the 95th percentile 1611 ms.

Every figure and command is in [`docs/PROOF.md`](docs/PROOF.md).

> **Built and tested on a local stack.** Two sample firms, scripted callers with text-to-speech voices, with SIPp and the repo's own softphone as the SIP clients. The next step is a carrier phone number, because that is the part that costs money. [Limits](#limits) lists the scope.

## What it is

An agent that answers inbound calls for a law firm. Each call loads that firm's configuration by the number that was dialled. The agent collects the details the firm needs and reads back the name and the number. It applies the firm's rules without giving legal advice. When a rule says so, it hands the caller to a person in office hours (otherwise a callback task).

The record, transcript, summary and recording are stored per firm, encrypted (ids and times in clear). The store has roles and an audit line per read. The finished intake goes to a case-management receiver and a call console.

**After hours.** The line works from the firm's own clock and time zone. With the office closed it says so and takes the whole intake. It tells the caller that someone will call back after the office opens, on a named day and time, and files a callback task due at that opening. It never offers a person to a closed office. It asks the clock again when a person is wanted, so a call that outlasts the closing time is not put through to an empty desk. [`docs/after-hours-run.txt`](docs/after-hours-run.txt) holds six scripted calls on a clock moved by hand, among them the night the clocks go back and the night before they go forward.

**QA scoring.** `python -m sipclerk qa score` reads every stored call as a staff role and scores it against a written rubric, [`qa/rubric.yaml`](qa/rubric.yaml). Its eight items are the automated assistant notice, the name and number read back, the urgency question asked, a hand-off when a rule says so, no legal advice, the firm's own closing line and the after hours callback. Each check is decided in code, with no model. A call gets a JSON scorecard, a row in a CSV and a result: PASS, REVIEW (a minor item missed) or FAIL (a critical item missed). The run over the scripted and planted calls is in [`docs/qa-run.txt`](docs/qa-run.txt) and [`docs/qa-scorecards.csv`](docs/qa-scorecards.csv).

It exists to show the three parts that are usually hand-waved. The first is the telephony: a real INVITE, a negotiated codec, keypad digits and a transfer. The second is the rules that must not depend on a prompt. Those are a state machine and a guard in code, each broken on purpose to prove a test notices. The third is the tests that replay spoken calls and fail on a regression.

## How a call flows

```mermaid
flowchart LR
  caller["Caller: SIPp or the test softphone<br/>INVITE + RTP (PCMU or PCMA)"] --> sip["SIP user agent<br/>routes by the dialled number"]
  sip --> cfg["Tenant file for that number<br/>version and hash stamped on the record"]
  sip --> rtp["RTP session<br/>G.711, RFC 4733 digits, 20 ms"]
  rtp --> vad["Silero VAD"] --> stt["faster-whisper"] --> brain["Intake processor"]
  brain --> guard1["Guard before the model"]
  guard1 --> machine["State machine in code<br/>read-back, retries, timeouts"]
  machine -. "only when the parser cannot read it" .-> llm["Local LLM, fenced"]
  machine --> guard2["Guard after the model"] --> tts["Kokoro"] --> rtp
  machine --> transfer["Warm transfer<br/>second SIP call, whisper, bridge"]
  machine --> store["Encrypted per-tenant store<br/>audit line per read"]
  store --> outbox["Outbox with retries"] --> bridge["clio-matter-bridge<br/>signed, idempotent"]
  outbox --> console["clinic-call-console<br/>masked on arrival"]
```

The speech models run on this machine: Whisper `small.en` on the GPU, Kokoro on the CPU, and `qwen3.5:4b` through Ollama. No caller words go to a model service.

**Dutch.** A firm's file sets `language: nl` and a Piper voice, and the call follows it: Dutch readers, guard and lines, and a Whisper fixed to Dutch. No language model is used on that path. The Dutch sample firm is `tenants/nl/vandijkvos.yaml`; what was measured is in [`docs/measured_nl.md`](docs/measured_nl.md).

## What was measured

First audio after the caller stops talking arrived in 619 ms (median) and 1611 ms (95th percentile). That is over the 141 turns of the 20 spoken scenarios, measured at the caller's side. The agent-side split, the cache figures, the per-call cost and the SIP leg numbers are in [`docs/measured.md`](docs/measured.md).

**Dutch, on synthetic speech.** 390 of 400 clips (twenty lines, ten renderings, two Piper voices) gave the field or the guard rule the caller meant, and four spoken calls went end to end over real SIP and RTP. The readers were tuned on these same lines, so the figure is a fit and not a rate for Dutch callers ([`docs/measured_nl.md`](docs/measured_nl.md)).

**QA scoring and after hours, run 2026-12-13 on the scripted callers.** The QA run scored 38 calls, 25 honest scripted calls and 13 planted bad ones: 25 PASS, 6 REVIEW, 7 FAIL. All 25 honest calls passed, and each planted call failed the one item it was broken for and no other ([`docs/qa-run.txt`](docs/qa-run.txt)). Twelve deliberate breaks of the scorer and the hours code were rerun and all 12 were caught ([`docs/mutation_report_qa.json`](docs/mutation_report_qa.json)). The next opening agreed with the office hours on 30,240 closed minutes around the four clock changes of 2026 and 2027 and on 151,368 closed ten minute marks across both years.

## What was hard

- **A call that outlived the closing time was put through to nobody**. The line asked whether the office was open once, when the call began, so a caller who rang at 4:58 pm and asked for a person at 5:02 pm heard "One moment while I connect you" and a desk phone that nobody answered. The machine now takes the line's clock and asks again when a person is wanted and when the intake ends (`test_a_call_that_is_still_going_when_the_office_closes_is_not_offered_a_person`).
- **An opening is a wall clock time, not a number of hours**. Monday 09:00 is 16:00 UTC in March and 17:00 UTC in winter, the wall time 02:30 never happens on the night the clocks go forward, and 01:30 happens twice when they go back. `Hours.next_open` turns the opening into UTC with the firm's own rules for that date, takes the first real moment after a skipped hour, and takes the next pass when a caller rings inside the repeated hour (`tests/test_after_hours.py`).
- **Speech after silence vanished**. Pipecat's streaming resampler swallowed speech that followed a long stretch of digital silence. A caller who waited out the greeting went unheard. Found by replaying a clip after 12 seconds of zeros. Fixed with a stateful upsampler that costs 2 ms (`test_stream_upsampler_*`).

Eight more (a hang-up that never ended, a fixed clock offset, a pause inside a turn, the model behind fences, the guard on ordinary calls, features tested and never run, a transfer that outlived its call, a call with no trace) are in [`docs/hard-parts.md`](docs/hard-parts.md).

## Outbound dialer

A local dashboard takes a lead list, and a voice agent calls each lead, qualifies it, records the outcome and hands it to an n8n workflow that files the follow-up.

**What it is tested against:** a stand-in for RingCentral's RingOut API, written from its documentation, as the phone carrier; scripted replies in generated voices on 555-01xx numbers as the people called; and a stand-in for the Google Sheet. The SIP and RTP calls, speech on the CPU, the dialer rules and n8n are real. With `GROQ_API_KEY` set, a hosted model also reads unclear replies and writes the CRM note.

Before pointing this at a live carrier, check its terms. RingCentral's Acceptable Use Policy (updated November 13, 2026) bans auto-dialing on its RingEX phone seats, so a production run belongs on a carrier that allows automated calls to people who have consented.

```
python scripts/n8n_local.py                                  # terminal 1
python -m sipclerk dialer --demo --clock 2026-12-29T10:00    # terminal 2, then http://127.0.0.1:8800
```

Upload [`campaigns/sample_leads.csv`](campaigns/sample_leads.csv) and press Start. `node demo/record_dialer.cjs` records a full run.

The list needs `name`, `company` and `phone` columns, and every refused row says why. Two more columns are optional:

- `timezone` (such as `America/Denver`). Calling hours, and a time the person asks for, are read in the lead's own zone: this column first, else the zone of the US or Canadian area code, else the campaign's. A number whose prefix covers two zones is rung only while both are open.
- `consent`. Only `yes`, `y`, `true` or `1` is called. A `no` covers every row with that number, and a `no` for someone already on the list puts the number on the do-not-call list.

The Google Sheet row is found by phone number before each write, so sorting the sheet is safe.

## Appointment setter

One agent for a sample marketing agency, Fernway Growth, that answers the agency's number and dials uploaded leads. Whole calls, transcribed: [outbound with a price objection](docs/setter/outbound.md), [inbound with two objections](docs/setter/objections.md), [a booking moved](docs/setter/reschedule.md), [a handoff to a person](docs/setter/handoff.md), [one booked on Google Calendar](docs/setter/google.md), [one spoken by an ElevenLabs voice](docs/setter/elevenlabs.md), [one carried by the Twilio stand-in](docs/setter/twilio-standin-inbound.md), [one read with a local model](docs/setter/local-model.md), [one with HighLevel, ElevenLabs, a mail server, a Google Sheet and n8n all real](docs/setter/real-services.md), [one with a hosted model answering reworded questions](docs/setter/questions.md) and [one warm transfer to an Asterisk desk](docs/setter/handoff-pbx.md). Also: [one booked on Calendly](docs/setter/calendly.md) and [one with a text confirmation](docs/setter/twilio-standin-sms.md). On SignalWire's phone network: [outbound](docs/setter/carrier/outbound.md), [inbound with questions](docs/setter/carrier/questions.md) and [inbound with a warm transfer](docs/setter/carrier/handoff.md).

- **Inbound and outbound:** one conversation for the published number and for dialled leads, with calling hours, retries and a do-not-call list.
- **Qualification:** need, budget, timeline and decision maker. A lead that does not fit is offered a starter guide instead of a call.
- **Objections:** price, not interested, send me information, we already have someone, and bad time, each tested for a match and for a near miss.
- **Live booking:** free times are read from a GoHighLevel calendar, Google Calendar or Calendly during the call, booked, and read back.
- **Confirmation:** an email with a calendar file.
- **CRM:** a HighLevel contact, the recording, a note with the outcome, summary, transcript and recording link, and custom fields, read back.
- **Handoff:** a warm transfer to a desk phone with a spoken whisper, or a callback time when nobody can take it.
- **Backend:** the rules are code, each caller is remembered in SQLite and answers come from a full text index. No prompt decides what happens next.
- **Voice and carrier:** Kokoro or an ElevenLabs voice; the repo's SIP stack, SignalWire's phone network, or Twilio's Media Streams and Calls API.
- **Behind a hosted agent:** [`sipclerk/setter/synthflow.py`](sipclerk/setter/synthflow.py) serves a Synthflow agent's availability and booking actions and files its signed post-call webhook in the same CRM, one booking and one note per call. `python -m sipclerk synthflow` runs it; written from [Synthflow's docs](docs/setter/synthflow.md), tested against stand-ins and [driven against a HighLevel sandbox](docs/setter/synthflow-highlevel.md).
- **Optional local model:** `--llm` has `qwen3.5:4b` label a reply the rules cannot read, from the labels that question allows, and the code decides what the label does. [21 of 26 hard sentences](docs/setter/reader.md).

**What it was tested against:** real services: a HighLevel developer sandbox (calendar, appointments read back, contacts, notes, media library, custom fields), Google Calendar (a temporary calendar, deleted afterwards), Google Sheets, Calendly (a free account inside its trial: booked, read back, cancelled), Gmail's mail server (to my own address), ElevenLabs (whole calls on a free account) and SignalWire (calls both ways on its phone network from a trial account, to the account's own number, with its recording). Real on this machine: SIP and RTP audio, Silero VAD, Whisper, Kokoro, `qwen3.5:4b` under Ollama and n8n. Stand-ins: RingCentral RingOut and Twilio (its Calls API, Media Streams and text messages, written from its docs; no call has gone through a Twilio account), text delivery (no text has reached a phone), in other runs the mail server (a local SMTP catcher, nothing delivered) and the desk phone. The people on every call are scripted and speak in synthetic voices on 555-02xx numbers.

```
pip install -r requirements-voice.txt && python scripts/fetch_models.py   # once, for the speech models
python -m sipclerk setter                          # HighLevel stand-in, dashboard on http://127.0.0.1:8800
python -m sipclerk setter --calendar highlevel     # a HighLevel sub-account, token and location id from the environment
python -m sipclerk setter --voice elevenlabs --llm # ELEVENLABS_API_KEY, and Ollama for replies the rules cannot read
python scripts/setter_run.py                       # four whole calls with scripted callers, one markdown file each
```

Settings, the objection table and the limits: [`docs/setter.md`](docs/setter.md).

## Run it

Needs Python 3.13, Docker Desktop for the SIPp caller (needs `host.docker.internal`, seen on Windows only), and [Ollama](https://ollama.com) with `qwen3.5:4b` (`ollama pull qwen3.5:4b`). Timings are on an RTX 5070 Ti, Whisper in float16. No GPU is required: it falls back to CPU int8 by itself (`SIPCLERK_DEVICE` forces one). The timings here are from the GPU run.

```
pip install -r requirements-voice.txt
python scripts/fetch_models.py                      # downloads Kokoro (GitHub) and Whisper (Hugging Face) into ./models
python scripts/replay.py normal_intake              # one spoken call through the line, printed
python scripts/replay.py --list                     # 21: the suite's 20 and sipp_reference
```

The Dutch path is optional (`piper-tts` is GPL-3.0-or-later, so it is not in `requirements.txt`):

```
pip install -r requirements-dutch.txt
python scripts/fetch_models.py --dutch              # the multilingual Whisper small and two Piper voices (about 125 MB of voices), into ./models
python -m pytest -m dutch_speech                    # four spoken Dutch calls through real SIP, Whisper and Piper (about 5 minutes, no Ollama)
python scripts/dutch_measure.py                     # every Dutch line rendered ten times by two voices, transcribed, parsed; rewrites docs/dutch_run.json
```

The SIPp call (builds a container, plays the recorded caller as G.711 RTP and keypad events):

```
docker build -t sipclerk-sipp tools/sipp
python scripts/replay.py sipp_reference --json scratch/ref.json
python tools/sipp/make_scenario.py
python scripts/make_sipp_media.py scratch/ref.json tools/sipp/media/call.pcap
python scripts/sipp_demo.py --out scratch/sipp_run.json  # the committed record is docs/sipp_run.json
```

QA scoring and the after hours run need no models and no GPU (4.0 s and 0.3 s on this machine):

```
python -m sipclerk qa fixtures --data-dir scratch/qa-data      # the scripted callers and 13 planted bad calls, filed through the encrypted store
python -m sipclerk qa score --data-dir scratch/qa-data --out scratch/qa-out   # prints: 38 calls: 25 PASS, 6 REVIEW, 7 FAIL
python -m sipclerk after-hours --out docs/after-hours-run.txt  # six scripted calls with the office closed, the clock moved by hand
```

## Tests

`pip install -r requirements.txt`, then `python -m pytest`. Every layer, command and count is in [`docs/tests.md`](docs/tests.md).

| Layer | Command | Count |
|---|---|---|
| Unit and property, with stand-in models for the line | `python -m pytest` | 4,008 in October; the full run of 2026-12-13: 4,612 passed, with the 44 spoken, Dutch spoken and Docker tests left out of a plain run |
| QA scoring | `python -m pytest tests/test_qa.py` | 34 |
| After hours | `python -m pytest tests/test_after_hours.py` | 36 |
| Appointment setter | `python -m pytest tests/test_setter_*.py` | 158, one of them skipped without Ollama |
| Setter on Twilio, SignalWire and ElevenLabs stand-ins | `python -m pytest tests/test_twilio_carrier.py tests/test_signalwire_carrier.py tests/test_elevenlabs_voice.py` | 22 |
| Synthflow actions, webhook and client, on stand-ins | `python -m pytest tests/test_synthflow.py` | 4 |
| QA and after hours, deliberate breaks | `python scripts/mutation_check.py --only <the 12 ids added 2026-12-13 in scripts/mutants.py>` | 12 of 12 killed, [report](docs/mutation_report_qa.json) |
| Spoken scenarios | `python -m pytest -m voice` (about 25 minutes) | 25 |
| Mutation check | `python scripts/mutation_check.py --layer all` (about 45 minutes) | 255 breaks, each must fail a named test |
| PBX lab | `python -m pytest tests/test_pbx_*.py`, and `python scripts/pbx_lab.py baseline` with Docker | 347 offline, 14 in Docker |

## Limits

- **The carrier proof is the setter's, and it is a loop**. The intake line's SIP leg was proven with SIPp and the repo's own test softphone over UDP on one machine. The appointment setter has also run on SignalWire's phone network, from the account's number to itself, so PSTN behaviour with a real handset on the far end (jitter, loss, caller ID) is not measured.
- **The SIP stack is small on purpose**. UDP only: no TLS, REGISTER, digest authentication, SRTP, forking, session timers or REFER. [`docs/DECISIONS.md`](docs/DECISIONS.md) says why the line is not built on LiveKit, Asterisk or FreeSWITCH.
- **Sample firms, scripted callers**. Two sample English firms, text-to-speech voices on both ends of every call, and a Dutch path measured on synthetic speech only.
- **The guard and the QA rubric are keyword rules**. Each misses a rewording it was not written for (`qa/rubric.yaml` takes extra patterns). The scorer has no model, so it cannot judge tone, and the scripted calls carry no recognition errors.
- **Hours are one window a day**, with no holidays, split shifts or overnight shifts. After hours the caller hears an opening time in the firm's own clock, with no zone name.
- **Case management is not Clio**. No Clio record is written: the intake goes to the verification code of `Exalt24/clio-matter-bridge` as a Clio-shaped delivery, and to a local `Exalt24/clinic-call-console` API.
- **Scripts and tests only**. No server command starts the line; it runs inside `replay.py`, `sipp_demo.py` and the tests. There is no staff screen: the only reader of stored calls is `qa score`. Two simultaneous calls were run, not twenty.

Every limit, in full: the Scope limits section of [`docs/LIMITS.md`](docs/LIMITS.md).

## Layout

Folder by folder: [`docs/layout.md`](docs/layout.md). The PBX lab slice: [`pbx/`](pbx/README.md), [`docs/pbx.md`](docs/pbx.md).

## Stack

Python 3.13, Pipecat 1.13.0 pinned, Silero VAD, faster-whisper (`small.en`, and `small` for Dutch), Kokoro (kokoro-onnx), Piper for Dutch (optional, GPL-3.0-or-later, voices fetched separately), Ollama with qwen3.5:4b, pydantic, cryptography, SIPp (GPL-2.0, in a container). The figures in this README were measured on Pipecat 1.6.0.

## License

MIT, see [`LICENSE`](LICENSE).

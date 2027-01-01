# Layout

What is where, file by file at folder level.

```
sipclerk/sip/        SIP messages and SDP, the user agent, RTP with G.711 and RFC 4733, the softphone
sipclerk/intake/     the state machine, the English and Dutch field parsers (parsers.py, parsers_nl.py) and the per-language lines (lines.py)
sipclerk/voice/      Pipecat processors, shared Whisper, Kokoro and (Dutch) Piper, the ElevenLabs voice, the language model fences
sipclerk/guard.py    the guard, before and after the model; guard_nl.py is the same rules in Dutch words
sipclerk/tenants.py  tenant files, schema, hash, lookup by dialled number
sipclerk/store.py    encrypted per-tenant storage, roles, audit chain, retention
sipclerk/delivery.py signed deliveries with an outbox
sipclerk/server.py   the listener, retention and outbox loops
sipclerk/call.py     one call from INVITE to hang-up, the transfer leg
sipclerk/qa.py       QA scoring: the rubric loader, the deterministic checks, scorecards, the CSV and text reports
sipclerk/qa_fixtures.py   scripted callers played through the state machine, the 13 planted bad calls, the fixture filer
sipclerk/after_hours_demo.py   the after hours cases on a clock moved by hand, and what the line did
sipclerk/__main__.py   `python -m sipclerk qa fixtures|score`, `after-hours`, `dialer` and `setter`
sipclerk/outbound/   the outbound dialer: rules (policy, conversation), CRM, RingCentral, Twilio (and SignalWire) and Sheets adapters, dashboard, and standin/ (carriers, people, sheet)
sipclerk/setter/     the appointment setter on the dialer's line: conversation and objection rules, calendars (HighLevel, Google, Calendly), CRM filing, mail, memory, and standin/ (those services, a mail catcher, the callers)
campaigns/, n8n/     the sample campaigns and lead lists, and the n8n workflow that files follow-ups
qa/                  rubric.yaml, the written rubric `qa score` reads
sipclerk/harness.py, labrun.py  the test caller and the lab runner used by replay.py and the tests
tenants/             the two invented English firms and the JSON schema; tenants/nl/ holds the invented Dutch firm (its own folder, so an English-only install never loads it)
tests/               the suite, its class tables and the replayed corpus in tests/corpus
demo/, brand/        the demo recording builds (record_dialer.cjs records a dialer run), and the brand file (no icon)
.github/             CI and Dependabot
requirements.txt, requirements-voice.txt, requirements-dutch.txt   what CI installs, what the spoken suite adds, and the optional Dutch voice (piper-tts, GPL-3.0-or-later)
voice_scripts/       the spoken scenarios and the rendered WAV clips; scenarios_nl.py is the Dutch four, spoken by Piper at run time
scripts/             replay, setter_run.py (whole setter calls), setter_reader_check.py (the local model on hard replies), setter_sheet.py, desk_pbx.py (the warm transfer's Asterisk desk), setter_carrier_loop.py (setter calls on a real carrier, to its own number), mutation check, SIPp media, integration checks, requeue of dead deliveries, pbx_lab.py and pbx_mutation_check.py
tools/               SIPp in Docker, the bridge receiver
pbx/                 the PBX lab slice: Asterisk in Docker, generated configuration, SIPp softphones, the review tool, the runbook (pbx/README.md)
docs/                PROOF.md, DECISIONS.md, LIMITS.md, the run logs; setter.md and the setter call transcripts in setter/
```

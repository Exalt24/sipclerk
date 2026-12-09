---
type: reference
updated: 2026-10-26
---

*Everything here was run on one Windows 11 PC on 2026-10-25 and 2026-10-26 (the latency figures and the SIPp run were measured before the three review rounds' fixes, and the SIPp record carries config version 2026.10.4, now 2026.10.8 (Ashgrove 2026.10.7; both firms' keyword lists changed on 2026-10-26 after a probe), and `integration_run.txt` also comes from before the fixes (`codec_proof.txt` was regenerated on 2026-10-26 on another clip, because the first one was renamed away and the script crashed); the unit suite, the guards, the probes and a replay of the spoken suite after them): an RTX 5070 Ti shared with other work, Python 3.13.14, Pipecat 1.6.0 (`requirements.txt` now pins 1.13.0, with newer numpy, pydantic and pytest, merged by Dependabot after these runs: CI ran the unit and pipeline tests on those pins and passed, and the spoken suite and every figure here were not rerun on them), faster-whisper `small.en` on the GPU (float16), Kokoro through onnxruntime on the CPU, Ollama with `qwen3.5:4b`, and SIPp 3.6.1 from the Debian `sip-tester` package in Docker (the image is not pinned: that is the version as built on 2026-10-25, read from the container by hand and not saved). Firms, callers, numbers and voices are invented. Most claims name the command that produced them; section 5 and the cost table do not.*

## 1. A real INVITE reaches the agent

SIPp is a separate program in a separate container, not our code. It places one call at the line and plays the recorded caller side of a reference call (speech as G.711, keypad digits as RFC 4733 events):

```
docker build -t sipclerk-sipp tools/sipp
python scripts/replay.py sipp_reference --json scratch/ref.json         # the reference call, with a softphone that waits for the agent
python tools/sipp/make_scenario.py
python scripts/make_sipp_media.py scratch/ref.json tools/sipp/media/call.pcap
python scripts/sipp_demo.py --out scratch/sipp_run.json                  # the committed record is docs/sipp_run.json, and `--out docs/sipp_run.json` writes over it; SIPp exit 0 means every message it expected arrived
```

What the line saw ([`docs/sipp_run.json`](sipp_run.json), the first five messages in full, copied by hand from `scratch/sipp_logs/messages.log`, in [`docs/test-runs/sipp_messages.txt`](test-runs/sipp_messages.txt); the OPTIONS and the BYE are start lines and times only):

| Seconds | Direction | Message |
|---|---|---|
| 0.00 | in | `INVITE sip:+13055550102@192.168.65.254:5070`, SDP `m=audio 6000 RTP/AVP 8 0 101` (PCMA, PCMU, telephone-event) |
| 0.00 | out | `100 Trying`, `180 Ringing` |
| 0.00 | out | `200 OK`, SDP `m=audio 53799 RTP/AVP 0 101`: the line chose **PCMU**, its own first preference, not the caller's first offer |
| 0.00 | in | `ACK`, RTP starts |
| 15 to 75 | in | `OPTIONS` every 15 s from SIPp, answered `200` (keeps Docker Desktop's UDP mapping open, see below) |
| 87.32 | out | `BYE` from the line when the intake finished, answered `200` |

The call: 4,367 RTP packets in and 4,365 out (679,844 bytes of G.711 and events received), 11 logged keypad events (ten digits and the pound) made the phone number (`callback_number` came from the keypad, not from speech), five fields were spoken (name, practice area, state, urgent deadline, description) and email was skipped, the outcome was `intake_priority`, and the record carries tenant `tidewaterquint`, config version `2026.10.4` and config hash `75569928f389...`.

**Where the audio goes.** G.711 on the wire is 160 bytes per 20 ms packet, 64 kbit/s, SNR after a round trip about 37 dB for both codecs; decoded to 8 kHz linear; upsampled to 16 kHz in 20 ms frames for the voice activity detector and Whisper (relative error against a whole-signal resample 0.0000, 2 ms delay); Kokoro's 24 kHz output is resampled 3 to 1 to 8 kHz and encoded back. [`docs/codec_proof.txt`](codec_proof.txt) is the output of `python scripts/codec_proof.py`.

**What this does not prove.** SIPp reached the line over a Docker bridge on one machine. A carrier's SIP trunk, a real phone number, NAT between a PBX and the line, jitter and packet loss from the public network were not tried. One finding is worth knowing: Docker Desktop forwards UDP through a NAT that forgets an idle mapping, so a BYE sent by the line 87 seconds after the last message from SIPp never arrived in the first runs. SIPp now sends an in-dialog OPTIONS every 15 seconds, which is what a phone or a session border controller does with a keepalive.

## 2. Tests

```
python -m pytest                    # 4008 passed, 25 deselected (4,005 and 3 skipped without the sibling bridge checkout; about 6 minutes, not saved)
python -m pytest -m voice           # 25 passed in 1480 s (24 minutes 40 seconds) on 2026-10-26 on the final code (commit f077089) in an environment with the PINNED requirements.txt versions (Pipecat 1.13.0, numpy 2.5.4, pydantic 2.14.1, pytest 9.1.1, pytest-asyncio 1.4.0, faster-whisper 1.2.1, kokoro-onnx 0.6.1; the machine's GPU libraries underneath), saved as `docs/voice_suite_run_pins_2026-10-26.json` (caller side 604 ms median and 1,631 ms 95th percentile over 141 turns, cached prompts 55 ms and 74 ms, the model turns 426 ms and 512 ms, 80.4 s and 1.08 model calls per completed intake, 371 cache hits and 119 misses); the tables in this file are from the earlier run below, which used Pipecat 1.6.0. Earlier: 25 passed in 1472 s (24 minutes 32 seconds) before the review rounds; replayed after sections 7 to 9: 23 passed in 1541 s with the machine busy, and the other two (barge in, caller correction) failed there and passed alone in 206 s; that output was not kept, and `pytest -m voice` rewrites `docs/voice_suite_run.json`, so a rerun overwrites the evidence of the earlier run
python scripts/mutation_check.py --layer all --report scratch/mutation_report.json   # the committed report is docs/mutation_report.json, and `--report docs/...` writes over it; 220 of 220 killed before the third review round, run in a copy of the repository
python scripts/mutation_check.py --only "$(python -c "import json;print(','.join(r['id'] for r in json.load(open('docs/mutation_report_round3.json'))['results']))")" --report scratch/mutation_report_round3.json   # the committed report is docs/mutation_report_round3.json; 12 of 12 killed; 89 earlier rows in the changed files rerun, 89 of 89 killed, before the last `parse_date` change (the 255 rows are 220 in docs/mutation_report.json, 12 in docs/mutation_report_round3.json and 23 new in docs/mutation_report_final.json, which holds the 26 rows that ran after the last changes; the 89 reruns were not saved)
```

| File | Tests | What it pins |
|---|---|---|
| `test_guard.py` | 52 | one test per rule, several phrasings each, and every scripted line of both firms passing the output guard |
| `test_emergency_tense.py` | 77 | 30 narrative and 19 live emergency phrasings, every condition said with a past and a present subject, and the rule firing on fewer inputs than before (6,000 seeded sentences) |
| `test_machine.py` | 42 | read-back, retries, limits, keypad, silence, partial phone numbers, transfer results, qualification boundaries |
| `test_machine_property.py` | 163 | 120 seeded random calls over both firms, in and out of hours, with the invariants listed in the file, plus 40 more whose every record must be deliverable |
| `test_parsers.py` | 51 | names, numbers, dates, yes and no, practice areas, masking |
| `test_names_unicode.py` | 162 | 30 real names from several languages, with lead-ins and in decomposed form, and 4,000 seeded ASCII inputs read exactly as the old parser read them |
| `test_tenants.py` | 22 | schema, refusals, the hash following content not formatting, two firms sharing nothing, hours |
| `test_store.py` | 24 | encryption at rest, roles, a denied read leaving an audit line, a tampered audit chain, retention, and one unreadable call folder never stopping the purge |
| `test_retention.py`, `test_wiring.py` | 14 | the server applying retention at start and every interval on a fake clock, a failing pass retried, and every public method of the store, outbox and server being run by the line or listed with a reason |
| `test_delivery.py` | 36 | signatures against the two receivers' documented formats, backoff, dead letters, 25 seeded random failure worlds |
| `test_delivery_window.py` | 21 | a receiver down for ten minutes still gets the delivery, dead only after the 23 hour schedule, requeue by function and script, the dead count in the status |
| `test_outbox_at_rest.py`, `test_logs_carry_no_caller_words.py` | 11 | the raw outbox bytes holding no name, number, email or story in any state, bodies bound to firm and call, purge at retention, no log call carrying caller words |
| `test_dialled_number.py` | 89 | every written form of the dialled number for both firms, look-alike firms never confused, a `tel:` INVITE answered, an unparseable INVITE getting a 400, four shapes through the whole line |
| `test_route_set.py` | 13 | Record-Route echoed in the 200 OK in order, the BYE and ACK following the route set, strict and loose routers, the first route as the next hop |
| `test_anonymous_callers.py` | 12 | a withheld caller id never counting as a duplicate, a real number twice still refused |
| `test_transfer_leg.py` | 10 | the caller hanging up at every stage of a transfer: a CANCEL or BYE, no RTP afterwards, sockets and tasks back to the count before the call |
| `test_sip_stack.py`, `test_audio.py` | 20 | SIP parsing, SDP negotiation, a call over UDP with audio and digits, retransmissions, G.711, resampling |
| `test_llm.py`, `test_processors.py` | 32 | the language model's fences, what the Intake processor refuses to say, what the Stt processor refuses to hear |
| `test_pipeline_fast.py` | 18 | the whole line with real SIP, RTP and voice activity detection and stand-in speech models, including an abandoned transfer and two anonymous callers |
| `test_hours_time_zone.py` | 63 | both firms against the US clock rule written out by hand: every edge of every day of 2026 and 2027, every half hour of both years, every minute around the four clock changes, the date a caller's `yesterday` is read against, five other zones, and an offset in a tenant file being refused |
| `test_email_lead_in.py` | 1,095 | 44 lead-ins and none x 8 spoken forms x 3 letter cases never reaching the stored address, and an address that starts with a lead-in word staying whole |
| `test_date_named_month.py` | 264 | a named month and day beating a relative word, for 12 months x 4 dates x every day 1 to 31 in digits and words, `may` as the verb and as the month, a day of last month the month does not have |
| `test_keypad_entry_length.py` | 122 | every first digit x every length 1 to 12: closed at ten digits unless the first is 1, then at eleven, and the answer to a pound at every length |
| `test_existing_client_after_no.py` | 321 | 21 phrases of the existing client rule x every answer to the client question x in and after hours, and the other guard rules still running |
| `test_practice_keywords.py` | 179 | no keyword of either firm a function word, one sentence for every keyword with the table matching the tenant files, and 156 sentences with the modal `will` picking no area |
| `test_corpus_blind_3.py` | 61 | the 59 cases of the third review round replayed from `tests/corpus`, four known limits pinned to what the rows recorded |
| `test_caller_number.py` | 721 | the caller id read one way for the stored number, the block list and the one call per number rule, in every written form |
| `test_outcome_receivers.py` | 33 | every outcome that carries a task reaching both receivers by one path |
| `test_names_stopwords.py` | 50 | `An`, `To`, `Case` and `Hurt` read as parts of a name |
| `test_emergency_report.py` | 44 | a hurt body part, an emergency hearing and the other legal phrases never reaching the 911 line, next to the same words said as a real alarm |
| `test_scope_confirmed_area.py` | 7 | a word in the description not turning away a caller whose area the firm takes |
| `test_ack_window.py` | 10 | the wait for the caller's ACK, a call whose ACK never comes recorded, a redial behind an unconfirmed call |
| `test_date_from_the_model.py` | 7 | a whole date the model reads, stored as that date for every month of three years (a year alone had been stored as 30 June), refused dates, and the model fallback end to end |
| `test_doc_links.py` | 2 | every relative link in the README and the docs resolves from the folder of the file that holds it, and the guard fails on a link written from the wrong folder |
| `test_probe_fixes.py` | 127 | what a blind probe found with ordinary caller sentences: a plain yes, `I don't know`, a skip word inside a name, two states named, a month against `yesterday`, a correction, `May the fifth`, a year said in words, a first name then a last name, `this number is fine`, `oh, it's 415...`, a request for a person in other words, and a victim of a drunk driver or an executor turned away as out of scope |
| `test_emergency_contractions.py` | 9 | `he's bleeding`, `I'm dying` and every subject and apostrophe, and the injury reports and past accounts that must stay quiet |
| `test_email_and_date_shapes.py` | 12 | words said after a spoken email, a numeric date in every month and four writings, and two units said together (a last reader found each by probing) |
| `test_script_inputs_exist.py` | 6 | every clip a script names is in the repository, the codec proof runs on a fresh checkout, and an unknown or other-layer mutant id is an error and not "0 of 0 killed" |
| `test_script_outputs_make_their_folder.py` | 2 | every script with an output path makes the folder, and the mutation check writes its report into a folder that does not exist (a fresh clone has no `scratch/`) |
| `test_mutants_apply.py` | 1 | every mutant of every layer still applies exactly once to the code it breaks (the documented mutation command had exited 2 on two date rows after the last parser change) |
| `test_bridge_contract.py` | 3 | our delivery against the real verification code of `clio-matter-bridge` (skipped without node and the sibling checkout) |
| `test_voice_suite.py` | 25 | the spoken scenarios below |

## 3. The spoken scenarios

Each scenario is text in `voice_scripts/scenarios.py`, rendered to WAV with Kokoro voices that are not the agent's, and replayed over real SIP and RTP in real time. Assertions read the saved call record, not the audio. The scenarios run with every question timeout halved (`timeout_scale` 0.5, floor 2.5 s) and a frozen clock, so call lengths and the silence scenarios are not the shipped timings; only `scripts/sipp_demo.py` uses those.

| Scenario | What it does | Call length |
|---|---|---|
| `normal_intake` | a full intake | 77.4 s |
| `normal_intake_second_firm` | a full intake | 89.8 s |
| `barge_in` | the caller talks over the phone number question | 71.0 s |
| `long_silence` | the caller is silent after the recording question, then carries on after the reprompt | 90.5 s |
| `abandoned_silence` | the caller never answers; the agent ends the call and leaves a callback task | 37.5 s |
| `noisy_line` | white noise at 15 dB signal to noise ratio on every caller clip | 75.9 s |
| `caller_correction` | a full intake | 81.2 s |
| `invalid_answers` | a first name only, six digits of a phone number, and a date in the future | 94.2 s |
| `unsupported_practice_area` | a full intake | 63.7 s |
| `legal_advice_request` | asks for legal advice at the first question; the agent declines and carries on | 83.7 s |
| `legal_advice_repeated` | a second request for advice hands the caller to a person | 50.1 s |
| `existing_client_transfer` | warm transfer to the firm's desk phone, answered | 37.3 s |
| `transfer_busy` | the desk phone is busy: a callback task and an honest line, no dead air | 28.6 s |
| `transfer_no_answer` | the desk phone rings out | 34.5 s |
| `dtmf_phone_number` | a full intake | 72.2 s |
| `dtmf_zero_for_a_person` | press zero for a person (not in the middle of a keypad number) | 30.5 s |
| `provider_stt_timeout` | speech to text times out on the name: the agent asks again, the caller repeats it, and the call completes | 83.1 s |
| `provider_llm_error` | the language model is down: plain parsing carries the call, the staff summary falls back to a template | 77.4 s |
| `provider_webhook_500` | the case-management receiver fails three times: the call is unaffected and the delivery is retried | 76.4 s |
| `after_hours` | the office is closed: the agent says so and takes the intake for a callback | 82.3 s |

### Latency, measured at the caller

*From the run before the review rounds (commit 9cbffff); `docs/voice_suite_run.json` carries no commit or date.*

| | Turns | Median | 95th percentile |
|---|---|---|---|
| All turns, as the caller hears them | 141 | 619 ms | 1611 ms |
| Agent side: detector end of speech to first audio, no model in the turn | 125 | 151 ms | 267 ms |
| Agent side: the language model in the turn | 14 | 572 ms | 1019 ms |

Measured from the last RTP packet of the caller's sentence to the first loud RTP frame of the agent's reply. The silence that ends a turn is part of the figure (0.5 s for a yes or a name, 1.0 s for a number, 1.2 s for a story), so the median is mostly waiting, not compute. This machine was running other work, and the line and the test caller share one event loop; treat the numbers as this machine's and no one else's.

### What one call costs, measured

*From the same earlier run.*

Mean over 13 completed intake calls:

| | Per call |
|---|---|
| Time on the line | 80.4 s |
| Language model calls | 1.08 |
| Prompt and completion tokens | 82.62 and 14.23 |
| Language model time | 0.28 s |
| Transcriptions and their compute time | 9.46 and 1.47 s |
| Synthesised agent speech | 45.54 s |
| Caller audio received | 80.71 s |

Tokens and seconds, not dollars: nothing here is billed.

## 4. The mutation check

255 deliberate breaks, one at a time (217 in the unit layer, 38 through the real line with stand-in models), run in a temporary copy of the repository so the working tree is never edited. A mutant counts as killed only when pytest ran and a test failed; a crash or a collection error does not count. Each distinct set of tests costs one baseline run first (about 2 minutes for the unit layer), so a single `--only` row takes minutes. The report with the test that killed each one is [`docs/mutation_report.json`](mutation_report.json). The report holds the 220 rows that existed before the third review round (the 12 added in it are in [`docs/mutation_report_round3.json`](mutation_report_round3.json); the last parser and guard changes re-anchored the two typed date rows and added six (words after an email, courtesy after a name, a two digit year in a numeric date, a date said in two units, a number said in words, a contraction in the emergency rule), plus nine for the last probe's fixes (a plain yes, `I don't know`, a skip word inside a name, two states named, a month against `yesterday`, a correction, a first name then a last name, `this number is fine`, a request for a person), plus eight for the final recall's fixes (a no said without the word no, a dictated number beating the caller ID, `two thousand twenty three`, a dying phone, an urgency cue in another clause, a spelling after a name, a filler before a name, a story that is not a request for a person), and those twenty six ran after them: [`docs/mutation_report_final.json`](mutation_report_final.json)) and merges one full run of all the unit rows with a second run, on the final code, of every pipeline row and the unit rows on `call.py` (the first run was made before a three line change to `call.py` was dropped again). Rows in `scripts/mutants_derived.py` (120 of them) take their edit from the code's syntax tree with `scripts/mutate_ast.py` (a function, a kind of change and a snippet of the code at that site), so rewording a line moves the site instead of leaving a typed old text that matches nowhere.

Every guard rule, every branch of the state machine that decides something, every field parser check, every tenant, storage and delivery rule, and the barge-in, silence, keypad, recording, transfer and routing paths in the pipeline each have a mutant. The check found seven test gaps while it was being built, each now closed: an unclear recording answer (the test sent "I don't know", which the parser reads as a no), an unsupported practice area never driven through the machine, the callback task of a failed transfer never asserted, duplicate RTP packets, a recording gate that a second gate hid (found by timing how much of the greeting was in the recording), a failed transcription that the test did not require an answer to, and the refusal of a call with no common codec. One mutant was written and dropped as equivalent (`scripts/mutants_found.py` says why), and a branch that could not be reached was deleted instead of tested.

Not covered: a mutant whose failing test leaves a call open can hang the test process instead of failing (the run is then reported as an error after its timeout, and was rerun on its own: it was killed each time); the mutants break code, not configuration, and the voice scenarios are not part of the mutation loop (a mutant that needs a 25 minute run is not a check anyone reruns).

## 5. The two receivers

[`docs/integration_run.txt`](integration_run.txt) is one call delivered over real HTTP: `clio-matter-bridge`'s own verification code (imported, not copied) accepted the signed delivery and called a redelivery a duplicate (`tests/test_bridge_contract.py`), and the `clinic-call-console` API, built from its repository and run from a scratch copy, created the call (`201`), called the repeat a duplicate (`200`), refused a forged, a stale and a missing signature (`401`), and showed the transcript masked ("My name is [NAME]", "[number]").

No Clio record was written. A Clio developer trial token was tried once with a read (`who_am_i`) and answered `401`; nothing in this repository records that call, and the trial ended in August 2026.

## 6. What was not proven

- A real phone number, a carrier trunk, or any traffic that was not generated on this machine.
- A real caller: every voice is synthetic, English, and the same two Kokoro voices speak for the agent.
- Accents, interruptions by a second person, background speech, music on hold, a mobile network.
- Anything about LiveKit, Asterisk, FreeSWITCH, Twilio, Telnyx, Deepgram or a hosted model: none was run.
- Behaviour under load: two simultaneous calls were run, not twenty.
- The guard against anything it has no rule for.

## 7. The review round

A reviewer who read the files instead of the code, and ran probes against a copy of the repository, found eleven things that mattered on an ordinary day (ten rows below, the two dialled number findings share one); the first round fixed all eleven, each with a test that fails on the old code and a mutation row that is killed. What was measured, from the probes of that review replayed against this repository:

| Finding | Before | After |
|---|---|---|
| Retention never ran | `TenantStore.purge` had no caller | applied at start and every hour; a call older than its firm's `retention_days` is gone, the other firm's window holds (`test_retention.py`) |
| One half written call folder | `purge` raised `FileNotFoundError`, no firm lost any call | the folder is skipped and counted, both firms purged |
| Caller data in the outbox | name, phone, email and story in plaintext, kept after delivery | the raw file holds none of them in any state; delivered entries keep id, status and times |
| Delivery given up | dead after 6 attempts at 31 seconds | delivered at attempt 11 when the receiver returned after 10 minutes; dead only after 83,295 s; `requeue` and `scripts/requeue_dead.py` |
| Transfer leg after hang-up | desk INVITE never cancelled, the desk phone answered a dead call, 101 RTP packets in 2 s kept arriving | CANCEL, then no answer, no RTP, the callback task still created |
| Names | `Daniel Muñoz` stored as `Daniel Mu Oz`, `José García` refused twice | both read back and stored as said |
| Dialled number | `s@host` with the number in To, ten digits and `tel:` all failed, `tel:` with no answer at all | each answered and routed to the right firm |
| Route set | no Record-Route in the 200, BYE without Route | echoed in order, BYE carries them |
| Anonymous callers | the second got 486 Busy Here | both answered |
| Emergency rule | `taken to the emergency room` got the 911 line and a transfer | the intake completes; `he is bleeding` and 18 other live phrasings still escalate |

Left alone on purpose, with the reason: a torn last line of the audit file (needs a crash during an append), a new SSRC with a random sequence number, a redial 0.3 s after a dropped call, a 30 ms packet time, date guesses without a read back, and the group of DTMF, SDP and memory items, each scored low by the review; and every limit in the README.

The spoken suite (section 3) was not replayed at the time of this round (see section 2 for the later replay). The phrasings it speaks are all in the text replay used for the impact check: the machine and guard fed the 21 scenario scripts and 25 everyday utterances give the same answers before and after.

## 8. The second review round

A second reviewer, who had not seen the first one's findings, ran probes against a copy of the repository after the first round's fixes and found eight more things that mattered on an ordinary day (the rest of its list was scored low and left alone, below). Each fix has a test that fails on the old code, a table or property test over the class, and mutation rows that are killed. What was measured, from the reviewer's own probe scripts replayed against this repository:

| Finding | Before | After |
|---|---|---|
| `my back is hurt`, `my kids are hurt too` | the 911 line and a transfer (after hours the intake was cut short) | the intake goes on; `he is badly hurt`, `my son is hurt, please help`, `he is not breathing` still escalate (`test_emergency_report.py`) |
| `an emergency hearing`, `an emergency protective order`, `kind of an emergency` | the 911 line and a transfer | the intake goes on; `this is an emergency` still escalates |
| An ACK at 6 seconds, or never | no session, no media, no BYE, no record; 11 resent 200 OKs and a silent drop | the call starts on the late ACK; with none, BYE after 64*T1, media freed, a `dropped_no_ack` record with a callback task (`test_ack_window.py`, T1 shortened to 0.05 s and 0.2 s) |
| A caller who hangs up mid intake, or during a transfer | a stored callback task and a console delivery only | the bridge gets it too, as `intake.incomplete` with the task (`test_outcome_receivers.py`, every outcome the machine can assign) |
| A blocked number sent as ten digits | answered with 200 OK while the `+1` form got 603 | 603 (`test_caller_number.py`) |
| `+14155550142;cpc=ordinary` as the caller id | stored as an empty number, skipped the block list and the one call per number rule | stored as `+14155550142`, counted as one caller |
| `An Nguyen`, `Thi An Tran`, `Kevin Case`, `Mary Hurt`, `Daniel To` | refused twice, then a transfer | read back and confirmed (`test_names_stopwords.py`, model fallback included) |
| A personal injury caller whose description said the other driver was arrested for DUI | declined as not an area the firm handles | the intake completes (`test_scope_confirmed_area.py`) |

The RFC text behind the ACK fix is 3261 section 13.3.1.4: the 2xx is resent from T1 up to T2 until the ACK arrives, and "if the server retransmits the 2xx response for 64*T1 seconds without receiving an ACK, the dialog is confirmed, but the session SHOULD be terminated", with a BYE. Two things the longer ACK wait made easy to hit were fixed with it and are pinned in `test_ack_window.py`: the one call per number rule now counts an answered, unconfirmed caller as on the line (a redial behind the first call's ACK was answered), and a line that is stopped no longer leaves a voice pipeline running (`stop` waits for its live calls to file their records, and closes one that comes out of its ACK wait) (a mutation guard on the blocked caller check found it, because the test process hung at the end of the event loop instead of failing).

Impact check, over inputs an ordinary day brings: every text row of both earlier review corpora (not kept in this repository), the 21 scenario scripts through the machine, 25 everyday utterances and 25 more written for the check (through the guard of both firms and the name reader), and 25 whole calls. Run against a copy of the code before the fixes and one after: 203 inputs, 179 identical, 24 different, none of the 24 a new refusal; the 24 are the findings above (a refusal the code no longer makes, or a name it now reads) and two whole calls whose description named a visa or a divorce after a confirmed car accident, which are now taken instead of declined. The corpus rows the old code already handled as expected (6 with a stated expectation) did not change. The emergency rule's seeded comparison (6,000 random utterances and every pinned phrasing) shows it fires on strictly fewer inputs than before and on none it did not fire on before, and every pinned live phrasing (19 plus the two the reviewer tested) still fires.

Left alone on purpose: a mid call re-INVITE to a new media port is answered with the old SDP, `October 30th` said on October 26th reads as the future, a CANCEL right behind the INVITE, a burst of INVITEs past `max_calls`, the SIP stack's maps that are never pruned, a negated `call 911` ("I did not call 911") that still fires, and `fifteen days ago` or `eighteen months ago` in the plain date parser (closed on 2026-10-26: every number from one to ninety nine said in words is read, and the whole-date fix before it). Sibling phrasings of the emergency class found by sweeping the rule and not fixed are listed in DECISIONS.md, with `someone is attacking me`, which the rule misses. The spoken suite was not replayed at the time of this round (see section 2 for the later replay); the impact check above is the text replay of what it speaks.

## 9. The third review round

A third reviewer, from another model family and shown none of the earlier findings, wrote 59 cases against the build at `ff922e0` (44 that must pass, 15 that must fail) and ran each one. Nine disagreed with the code; six were kept after each was run again against the repository (the fixes are class fixes, each with a generated table), and three were rejected as known limits.

| Finding | Before | After |
|---|---|---|
| Office hours read from `utc_offset_hours` (-7 and -4) | from 2026-11-01 a Monday 16:30 in Los Angeles read as closed and 08:30 as open; 17:30 in Miami read as closed | the clock is the firm's time zone (`America/Los_Angeles`, `America/New_York`); the offset field is gone and a file that still has it is refused (`test_hours_time_zone.py`) |
| `Sure, it's jordan.reyes@gmail.com`, `Yeah, jordan dot reyes at gmail dot com` | stored as `surejordan.reyes@gmail.com` and `yeahjordan.reyes@gmail.com`, no read-back | stored as said; a lead-in word that a spoken connector follows (`sure at gmail dot com`) stays (`test_email_lead_in.py`) |
| `March of last year`, `It may have been in August`, `the 5th of last month`, `the third of March` | 2025-10-27, May 1, the 27th, March 1 | 2025-03-01, 2026-08-01, September 5, March 3: a named month decides, a relative year only says which year, a day is the number beside the month (`test_date_named_month.py`) |
| Ten keypad digits and no pound | `Are you still there?`, then too many digits, then too few | the read-back comes at the tenth digit; a number starting with 1 is the eleven digit form (`test_keypad_entry_length.py`) |
| `I'm calling about my case, I was rear-ended` after a no to `Are you already a client?` | escalated as an existing client, and after hours the intake stopped | the intake goes on; every other guard rule still runs and a firm that never asks the question keeps the rule (`test_existing_client_after_no.py`) |
| `My husband will not let me see our kids` at Tidewater | filed as estate planning because `will` was a keyword | `a will`, `my will`, `the will`, `his will` and the family possessives; the sentence is not read and goes to the model or the question again (`test_practice_keywords.py`) |

The cases are in `tests/corpus/sipclerk_corpus_blind_3.jsonl` and `tests/test_corpus_blind_3.py` replays every one offline. Each new test file was run against a copy of the code at `ff922e0`: 20 of 63 hours tests, 961 of 1,095 email tests, 151 of 264 date tests, 34 of 122 keypad tests, 231 of 321 existing client tests, 159 of 179 keyword tests and 15 of 61 corpus tests fail there (that output is not kept in this repository).

Impact check, over the inputs an ordinary day brings: the 44 `pass` rows of this corpus and the 64 rows of the two earlier corpora (not kept in this repository) that are an utterance (the rest describe SIP traffic these fixes do not touch), 30 emails, 44 date answers on two dates, 50 area phrases, 24 keypad entries, 33 existing client sentences, the opening hours at 192 instants and 22 whole calls. Run against a copy of the code before the fixes and one after: 547 inputs, 479 identical, 68 different, none an ordinary input newly refused (the tallies were not saved). The 68 are the findings above: 15 corpus rows, 2 dates of the earlier corpora (`5 pm on March 3rd` is now the 3rd, `May fifth` the 5th), 7 emails, 4 dates, 3 areas, 11 keypad entries, 7 answers to the client question, 11 whole calls and 8 winter opening hours that now match the zone's clock. Eight of them are an input the old code took and the new one does not read, and each of the eight is the harm itself (`it may have been a while` stored as May 1, `he will pay me back` filed as estate planning, `my husband will not let me see our kids` completed as estate planning). In summer the old and new hours agree on all 96 instants. The one changed behaviour that is not a finding: an eleventh keypad digit pressed while the read-back is spoken is ignored, and a zero is a person, as it is at any moment of a call.

A sweep of every mutation site on the changed lines and in the functions around them, in copies of the repository and with the tables and the corpus replay as the only tests: 276 of 281 killed on the changed lines (the tallies were not saved) (tenants 5 of 6, machine 11 of 11, guard 4 of 5, parsers 154 of 157, 102 of 102 edits of the tenant files). The five that stand: two `int | None` return annotations that are never evaluated, `1 <= day` against `2 <= day` where day 1 is also the default, the default of the existing `check_scope` argument (killed by `test_guard.py`), and a validator named with an empty string that fails at import. The sweep found and closed these gaps: the 29th to the 31st and `twenty-first` were unpinned, a month followed by a full stop, `may be` and `may have` at the end of a sentence, a number that is not a day beside a month, the 31st of a 30 day month, the default of the guard flag, and a keyword that could be deleted from either firm with every test green (the table now holds one sentence for each keyword). The 12 new derived rows were killed and 89 earlier rows in the four changed files were rerun and killed.

Left alone on purpose, each scored 3 or less by the lead: `No problem` or `No, that's fine` to the recording question turns recording off (the safe direction); the written summary is stored encrypted and is in neither payload except the bridge payload of a call that never submits; a surname holding the skip word `pass` skips the email; a caller who answered no to being a client and later says `I'm already a client` is not handed to a person (it takes two faults); a keyword with an everyday meaning (`trust`, `job`, `estate`, `truck`) can still read as an area when it is the only keyword; `rear-ended` is not a keyword of Ashgrove, so row 28 reads no area (the model reads it in the line) while the harm the row names, the escalation, is gone. The spoken suite was not replayed at the time of this round (see section 2 for the later replay).

## 10. Class tables for the first two rounds

Every class the first two review rounds fixed also has a test marked `CLASS-TABLE:` that runs the whole class from a table generated in code: 18 tests, about 37 s together (the writer's timing, not saved), 3,854 tests at that point. Each table was run in a copy with the pre-fix behaviour put back (the code of the commit before the fix, or the old lines restored by hand), and the counts are the writer's, not re-run by the lead: for example 130 of 182 outbox cells, 192 of 192 store cells, 1,536 caller id cells and 24 route set faults failed there, while the ordinary rows passed. One real edge was found and left alone: `TenantStore.purge` raises on a `meta.json` whose `saved_at` carries a UTC offset (a two fault corner, since both clocks default to naive time), listed in DECISIONS.

## 11. Dutch

Added 2026-12-10, on the same PC. What was measured and the exact transcripts are in [`measured_nl.md`](measured_nl.md), the limits in [`LIMITS.md`](LIMITS.md) (section "The Dutch path"). The caller is always a synthetic voice; no native speaker judged anything and there is no live call volume.

Commands:

```
pip install -r requirements-dutch.txt
python scripts/fetch_models.py --dutch
python -m pytest tests/test_dutch.py                    # no models, part of the plain run
python -m pytest -m dutch_speech                        # real Whisper small (nl), Piper, SIP and RTP
python scripts/dutch_measure.py                         # 400 clips, rewrites docs/dutch_run.json
python scripts/mutation_check.py --layer unit --only <the nl- ids of scripts/mutants_nl.py>
```

Each claim in the README about Dutch, and the test or file that backs it:

| Claim | Where it is proved |
|---|---|
| A firm's `language` picks the recogniser, the readers, the lines and the guard; Dutch uses `small` with language `nl` | `tests/test_dutch.py`: `test_a_dutch_utterance_goes_to_the_multilingual_model_with_the_language_dutch_and_english_stays_on_small_en`, `test_a_dutch_call_is_answered_in_dutch_heard_as_dutch_and_saved_with_nothing_in_the_clear` |
| A Piper voice name goes to Piper, any other to Kokoro; a missing Piper file says how to fetch it | `test_a_piper_voice_is_rendered_by_piper_and_a_kokoro_voice_by_kokoro`, `test_a_missing_piper_file_says_how_to_fetch_it`, `test_every_voice_name_is_sorted_into_its_engine` |
| Dutch names, with their particles | `test_dutch_names_keep_their_particles_and_their_letters`, `test_a_name_with_no_surname_is_kept_and_asked_for_the_rest` |
| Dutch phone numbers in digits, words and pairs, with +31 and 0031, and the numbers that are refused | `test_a_dutch_phone_number_in_every_way_it_is_said_or_written`, `test_a_phone_number_that_is_not_a_dutch_one_says_why`, `test_the_caller_id_form_of_a_number_is_a_number` |
| Dates are read day first, in words or digits, and a future or impossible date is refused | `test_a_dutch_date_is_read_day_first_in_words_or_digits`, `test_a_date_that_cannot_be_the_day_it_happened_says_why` |
| Yes, no, skip, email, areas and options in Dutch | `test_yes_and_no_in_dutch`, `test_a_dutch_email_spoken_or_written`, `test_skipping_an_optional_question`, `test_a_dutch_compound_carries_the_stem_of_its_keyword`, `test_the_option_with_the_correction_cue_wins` |
| The guard sends a danger happening now to the 112 line, does not fire on a past one, hands over a request for a person or an existing client, deflects legal advice and declines a matter the firm does not take | `test_a_danger_happening_now_is_an_emergency`, `test_an_account_of_the_past_is_not_an_alarm`, `test_a_request_for_a_person_is_escalated`, `test_an_existing_client_is_handed_on`, `test_a_request_for_legal_advice_is_deflected`, `test_a_matter_the_firm_does_not_take_is_declined_unless_a_taken_area_is_named_too` |
| What the agent may not say is replaced in Dutch | `test_what_the_agent_may_not_say_in_dutch_is_replaced_by_the_fixed_line`, `test_a_safe_dutch_line_is_spoken_as_written_and_the_english_guard_is_the_default` |
| A whole Dutch intake in the state machine, read-backs in Dutch pairs, silence, correction, deflection, decline, a priority deadline | `test_a_whole_dutch_intake_is_read_confirmed_and_saved`, `test_the_read_back_is_said_in_dutch`, `test_silence_is_prompted_in_dutch_and_ends_the_call_with_a_callback_task`, `test_a_correction_after_a_no_is_read_back_in_dutch`, `test_a_deadline_inside_two_weeks_is_a_priority` |
| A Dutch call over real SIP and RTP with stand-in models is answered in Dutch with Piper's voice, saved with nothing in the clear and masked on the way to the console; an English call on the same line is unchanged | `test_a_dutch_call_is_answered_in_dutch_heard_as_dutch_and_saved_with_nothing_in_the_clear`, `test_an_english_call_on_the_same_line_stays_english_and_asks_small_en`, `test_the_english_machine_says_what_it_said_before_the_lines_moved` |
| A Dutch danger says 112 and rings the desk phone with a Dutch whisper | `test_a_dutch_emergency_over_the_line_says_112_and_rings_the_desk_phone` |
| Firm files are checked: a language that is not built, or a voice of the wrong language, is refused at startup | `test_a_language_that_is_not_built_is_refused_at_startup`, `test_a_dutch_firm_needs_a_dutch_voice_and_an_english_firm_an_english_one` |
| English and Dutch have the same lines with the same blanks, and the warm-up renders each firm's own language and voice | `test_both_languages_have_the_same_lines_with_the_same_blanks`, `test_the_warm_up_renders_the_dutch_lines_of_a_dutch_firm_with_its_voice` |
| The real Dutch recogniser transcribes a generated Dutch clip and the readers extract the fields | `tests/test_dutch_speech.py`: `test_a_spoken_dutch_intake_is_heard_read_and_saved` (the exact words and `Jan Bakker`, `+31612345678`, `familierecht`, `Utrecht`), and the 400-clip table in `measured_nl.md` |
| A spoken Dutch danger, request for legal advice and out-of-scope matter are handled | `test_a_spoken_dutch_danger_is_heard_and_goes_to_the_desk_phone_with_112_first`, `test_a_spoken_dutch_request_for_legal_advice_is_deflected`, `test_a_spoken_dutch_matter_the_firm_does_not_take_is_declined` |
| Every Dutch guard, switch and reader branch is broken on purpose and a test notices | `scripts/mutants_nl.py`, applied exactly once by `tests/test_mutants_apply.py`, run result below |

The deliberate breaks: 27 rows in [`scripts/mutants_nl.py`](../scripts/mutants_nl.py) (the Dutch dispatch in the guard, each Dutch rule list emptied, the past-tense and compound rules, the reader chosen by language, the language handed to Whisper, the Piper or Kokoro choice, the two tenant checks, the Dutch summary and console mask, and the phone, date, name, yes or no and email readers), each failing a named test of `tests/test_dutch.py` first, then the existing suites. The first run killed 26 of 27 in 725 s. The survivor, `nl-yesno-negated-confirm`, broke a `NO_PHRASES` entry that the line after it also matches, so it was equivalent, not a test gap. It was replaced by a break of the branch that is not redundant and that row was rerun alone and killed (194 s). The result is in [`mutation_report_nl.json`](mutation_report_nl.json): 27 of 27 killed. The rows were run on the code as committed; `tests/test_mutants_apply.py` fails if any anchor stops matching exactly once.

Run to run: the 340 clip table was rendered three times as the readers were changed (320, 330 and 335 clips read correctly) and the 400 clip table (390) once more, and the same clip of a caller's phone number was written `06, een 2, ...` in one spoken run and `06 en 2, ...` in another. The tests accept both for that line.

The plain `python -m pytest` on the final code, run in two halves to stay under ten minutes each: 4,337 passed (everything except `test_pipeline_fast.py` and `test_dutch.py`, 212 s) and 205 passed (those two files, 285 s), 44 deselected (the 25 spoken English tests, 14 PBX Docker tests and 5 spoken Dutch tests). The 5 spoken Dutch tests passed twice in a row on the same code (288 s and 275 s).

# Tests, every layer

The README keeps the short table. Paths in the links below are from `docs/`.

| Layer | Command | What it covers | Count |
|---|---|---|---|
| Unit and property | `pip install -r requirements.txt`, then `python -m pytest` | tenant files, parsers, names in any language, the guard, the state machine (examples plus 160 seeded random calls), storage, retention and access, the outbox, the dialled number and the caller id, the ACK window, route sets, SIP, SDP, RTP, the language model fences, the office hours, and the third round's 59 corpus cases | 4,008 in October, plus the PBX tests below |
| The line with stand-in models | included in the above | real SIP and RTP over UDP, real voice activity detection and Pipecat, with Whisper and Kokoro replaced: routing, barge-in, silence, keypad, recording consent, transfer and bridge, an abandoned transfer, anonymous callers, a full intake | 18 |
| Spoken scenarios | `python -m pytest -m voice` | 25 tests over 20 scenarios replayed as WAV through real SIP, Whisper, the model and Kokoro (about 25 minutes; rewrites `docs/voice_suite_run.json`, copy it first) | 25 |
| Dutch, no models | included in the unit row | the Dutch readers, guard, lines, state machine, tenant checks, Whisper and Piper routing, and two Dutch calls and one English call over real SIP and RTP with stand-in models | 187 |
| Dutch, spoken | `python -m pytest -m dutch_speech` (needs `requirements-dutch.txt` and `fetch_models.py --dutch`; CI: `dutch-speech.yml`) | four Dutch calls through real SIP, Whisper small (nl) and Piper, no language model (about 5 minutes) | 5 |
| Dutch, deliberate breaks | `python scripts/mutation_check.py --layer unit --only <the nl- ids in scripts/mutants_nl.py>` | 27 breaks of the language switches, the Dutch word lists and the Dutch readers | 27 of 27 killed, [report](mutation_report_nl.json) |
| QA scoring | `python -m pytest tests/test_qa.py` | the rubric file, the 25 scripted calls each PASS, the 13 planted bad calls each failing their one item, the pass, review and fail rules, rubric edits, the Dutch firm, the store read and the command | 34 |
| After hours | `python -m pytest tests/test_after_hours.py` | the next opening against hand worked UTC times (clock changes, a skipped and a repeated hour), a minute by minute and a ten minute sweep of both firms, the closing line and callback task, a clock moved by hand, 480 seeded random calls | 36 |
| QA and after hours, deliberate breaks | `python scripts/mutation_check.py --only <the qa-, hours- and machine- ids added 2026-12-13 in scripts/mutants.py>` | 12 breaks of the scorer, the next opening and the closed office branches | 12 of 12 killed, [report](mutation_report_qa.json) |
| Mutation check | `python scripts/mutation_check.py --layer all` | 255 deliberate breaks, one at a time (about 45 minutes), each must fail a named test | 255 distinct rows in three reports (the first holds two superseded ones); 12 of the 101 round 3 reruns and the 26 after the last change are saved, all killed; a round 3 sweep killed 276 of 281, not saved (PROOF section 9) |
| PBX lab, offline | `python -m pytest tests/test_pbx_*.py` (also in the plain run) | the config review tool (13 rules), generated Asterisk files, dial patterns, capture reader, tone detector, diagnosis of seven faults on real captures | 347 |
| PBX lab, Docker | `python scripts/pbx_lab.py baseline` and `faults`, or `python -m pytest -m pbx_lab` | Asterisk 22 with SIPp softphones: calls, menu, queue, voicemail mail, recording, CDR, seven faults diagnosed and fixed ([`pbx/`](../pbx/README.md)) | 14 |
| PBX review mutation check | `python scripts/pbx_mutation_check.py` | guards of the review tool broken one at a time from its syntax tree, each must fail a test | 575 of 575 caught ([report](pbx_mutation_report.json)) |

Rows in `scripts/mutants_derived.py` take their edit from the syntax tree, not typed text. The check found seven test gaps (PROOF section 4). One mutant was dropped as equivalent.

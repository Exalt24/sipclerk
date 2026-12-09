# What was measured: Dutch

Moved out of the [README](../README.md), which links here. Run on 2026-12-10 on one Windows 11 PC, Whisper `small` (multilingual, language fixed to `nl`) in float16 on an RTX 5070 Ti, Piper 1.9.0 voices `nl_NL-pim-medium` (the agent) and `nl_BE-nathalie-medium` and `nl_NL-pim-medium` (the synthetic callers).

**What this measures and what it does not.** Every caller below is a text-to-speech voice, squeezed through G.711 (PCMU) and, in the spoken calls, white noise, then read by a speech recogniser. It shows that the Dutch path hears and acts on clean synthetic Dutch. It does not show how well a real Dutch caller is heard. No native speaker has judged the pronunciation of either voice or the Dutch of the agent's lines, and no real Dutch caller was recorded. There is no live call volume: four scripted calls in the spoken test and the clips below.

## One line, many renderings

`python scripts/dutch_measure.py` has Piper say each of 20 lines ten times with each of two voices (Piper's sampling is random, so no two renderings are the same), turns each into 8 kHz G.711 and back, transcribes it with Whisper `small` (nl) and gives the transcript to the Dutch reader the state machine would use. 400 clips, 82 seconds. Saved in [`dutch_run.json`](dutch_run.json), with every distinct transcript and how often it came.

| What the caller says | Clips | Transcribed word for word | Field or rule read correctly |
|---|---|---|---|
| a name (`Mijn naam is Jan Bakker.`, `... Pieter van der Berg.`) | 40 | 40 | 40 |
| yes (`Ja, dat klopt.`) | 20 | 20 | 20 |
| no (`Nee, dat klopt niet.`) | 20 | 20 | 20 |
| a phone number (`Nul zes, een twee, drie vier, vijf zes, zeven acht.`, and an 020 number) | 40 | 0 | 40 |
| a date (`... de derde maart tweeduizend vierentwintig`, `Ongeveer twee weken geleden.`) | 40 | 15 | 40 |
| an email address (`... jan punt bakker apenstaartje voorbeeld punt nl`) | 20 | 0 | 13 |
| skipping the email question (`Nee, bedankt.`, `Nee, dank u wel, dat hoeft niet.`, `Nee, liever niet.`) | 60 | 58 | 58 |
| the practice area (three sentences) | 60 | 38 | 59 |
| the province (`Wij wonen in Utrecht.`) | 20 | 7 | 20 |
| a deadline answer (`Nee, die is er niet.`) | 20 | 18 | 20 |
| the guard: an emergency (`Mijn vader is bewusteloos en hij ademt niet.`) | 20 | 7 | 20 |
| the guard: a request for a person | 20 | 11 | 20 |
| the guard: a request for legal advice | 20 | 20 | 20 |
| **All** | **400** | **254 (64%)** | **390 (98%)** |

"Word for word" counts a transcript equal to the sentence after lower-casing and dropping punctuation. It is low on purpose: Whisper writes digits as digits (`06, een 2, 3, 4, 5, 6, 7, 8`), `jan punt bakker apenstaartje` as an address (`Jan.bakkerapenstaartje`) and sometimes a different spelling, and the readers are written to take those. The right-hand column is the one that matters: the reader got the name, number, date, area, province, yes or no, skip, or the guard rule the caller meant.

The 10 clips that were read wrongly: seven email addresses (`jam.bakker` for `jan.bakker`, a letter changed, and `Jan Puntbakker Apenstaartje`, `Jan.bakker.staartje` where the words were cut or kept), two `Nee, liever niet.` by the Dutch-Netherlands voice (`Nee, liet er niet.`, `Nee, leave her neat.`) and one `verhuur der wilde vuur verhogen` for the tenancy sentence. A name is stored as Whisper spelled it (`Jan Bakkers` and `Jan Bukker` each came up in earlier passes). The spoken calls say `Nee, dank u wel, dat hoeft niet.` to skip the email question, not a shorter phrase: in two earlier spoken runs a short skip (`Nee, liever niet.` heard as `Lieve niet.`, and `Nee, bedankt.` not detected as speech at all) left the question unanswered, and the scripted caller's next answers landed on the wrong questions, so the call ended in a transfer. A caller who does not answer in step is exactly what the scripted tests cannot adapt to.

**The figure moves from run to run, and this table is one run.** Passes of freshly rendered clips read 320, 330 and 335 of 340 and then 366 of 380 and this one's 390 of 400 correctly, with the readers changed between the passes (an earlier pass of 102 clips read 84). The changes made from what the passes showed: the phone reader takes Whisper's `en` or `N` (also run together with the digits, `06 N2345678`) for the spoken `een`, `de derde maar 2024` is read as March, `medewerkers` (plural) is a request for a person, and an unknown lead-in before an email address (`Mijn e-meladus is ...`) is dropped. The readers were tuned on the same sentences that are measured, so 390 of 400 is a fit to these 20 lines and these two voices, not a rate for Dutch callers.

## Four spoken calls, end to end

`python -m pytest -m dutch_speech` ([`tests/test_dutch_speech.py`](../tests/test_dutch_speech.py)): 5 passed, twice in a row on the final code (288 s and 275 s). Each run rewrites [`dutch_speech_run.json`](dutch_speech_run.json) with everything said on each call; the lines below are from the second run. Piper speaks the caller (`nl_BE-nathalie-medium`, with Piper's noise set to zero so the clip is the same every run), the call goes over real SIP and RTP to the line, the line answers in `nl_NL-pim-medium`, and Whisper hears the caller. No language model is used.

- **A full intake** (`nl_normal_intake`): outcome `intake_complete`, ended by the agent, no turn without an answer. Whisper wrote `Mijn naam is Jan Bakker.`, `Ja, dat klopt.`, `06, een 2, 3, 4, 5, 6, 7, 8.`, `Ja?`, `Nee, dank u wel, dat hoeft niet.`, `Mijn man en ik willen scheiden en we moeten de omgangsregeling regelen.`, `Wij wonen in Utrecht.`, `Nee, die is er niet.` and `Mijn man en ik gaan schijden en we hebben twee kinderen.` (`schijden` for `scheiden`, stored as heard). The record holds `Jan Bakker`, `+31612345678`, `familierecht`, `Utrecht` and no deadline.
- **A danger** (`nl_emergency_transfer`): Whisper wrote `Mijn vader is bewusteloos en hij ademt niet.` exactly. The guard matched, the agent said `Is er direct gevaar, hang dan op en bel nu 112.` and `Een moment, ik verbind u door met de receptie.`, and the desk phone was rung (outcome `transferred`).
- **A request the agent may not answer** (`nl_legal_advice_request`): `Heb ik een goede zaak tegen mijn verhuurder?` was heard exactly and the agent deflected it and asked its first question again. The scripted caller says nothing more, so the call ends `caller_hung_up` after the line's `Bent u er nog?`.
- **A matter the firm does not take** (`nl_unsupported_area`): after the intake questions the caller said `Ik heb een strafzaak en ik heb een advocaat nodig.`, the agent said it does not take such matters and named the legal aid desk, and the call ended `declined_out_of_scope` with the phone number saved.

Timing, caller side, from the end of the caller's sentence to the first agent audio, in milliseconds. The intake in this run: 411, 328, 996, 483, 439, 1061, 371, 373, 1279 (median 439); in two earlier runs the median was 505 and 393, and one turn in one failed run took 5366 ms when the caller's short answer was not detected. No language model is in any of these turns. The English figures in [`measured.md`](measured.md) include the model and are not comparable.

## Run to run

Piper's noise is off for the spoken test's clips, so the audio is the same every time, and Whisper still wrote `06 en 2 ...` in one run and `06, een 2 ...` in another for the same clip. The test accepts either for that line and requires the name, the first yes, the province, the danger and the advice question word for word. Six runs of the spoken test over the day: the first four each failed (two on test expectations I had written from one earlier run, then the two skipped-answer runs above), the last two passed on the final code. A different machine (CPU int8 in CI instead of float16 here) can write other words; the Dutch CI job is [`dutch-speech.yml`](../.github/workflows/dutch-speech.yml).

## The Dutch tests that need no models

[`tests/test_dutch.py`](../tests/test_dutch.py) runs in the plain `python -m pytest`: the readers, the guard in Dutch, the lines, the state machine, the tenant file checks, the routing of Whisper and Piper by language and voice name, and two whole calls over real SIP and RTP with stand-in models (a full intake and a danger), plus an English call on the same line that must stay English. The deliberate breaks of the Dutch path are in [`scripts/mutants_nl.py`](../scripts/mutants_nl.py).

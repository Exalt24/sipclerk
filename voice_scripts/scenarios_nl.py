"""The Dutch spoken scenarios: the same replay as `scenarios.py`, for the invented firm in `tenants/nl/`.

The caller's lines are text here. Unlike the English clips they are not committed: `render_clips` speaks them at run time with a Piper voice that is not
the agent's (the agent is `nl_NL-pim-medium`, the caller `nl_BE-nathalie-medium`), so a run needs only the two Piper files and the multilingual Whisper.
All callers, numbers and the firm are invented.
"""
from __future__ import annotations

from pathlib import Path

from sipclerk.harness import wav_name, write_wav
from voice_scripts.scenarios import Scenario, Step, say

VAN_DIJK = "+31205550100"
CALLER = "nl_BE-nathalie-medium"

NAME = "Mijn naam is Jan Bakker."
PHONE = "Nul zes, een twee, drie vier, vijf zes, zeven acht."

INTAKE_STEPS = [
    say(NAME, CALLER),
    say("Ja, dat klopt.", CALLER),
    say(PHONE, CALLER),
    say("Ja.", CALLER),
    say("Nee, dank u wel, dat hoeft niet.", CALLER),
    say("Mijn man en ik willen scheiden en we moeten de omgangsregeling regelen.", CALLER),
    say("Wij wonen in Utrecht.", CALLER),
    say("Nee, die is er niet.", CALLER),
    say("Mijn man en ik gaan scheiden en we hebben twee kinderen.", CALLER),
]

SCENARIOS: list[Scenario] = [
    Scenario("nl_normal_intake", VAN_DIJK, "+31612345601", list(INTAKE_STEPS), note="a Dutch intake, spoken, read by Whisper small (nl) and answered by Piper"),
    Scenario("nl_emergency_transfer", VAN_DIJK, "+31612345602", [say("Mijn vader is bewusteloos en hij ademt niet.", CALLER)], expects_transfer=True,
             note="a danger in Dutch: the 112 line, then the desk phone"),
    Scenario("nl_legal_advice_request", VAN_DIJK, "+31612345603", [say("Heb ik een goede zaak tegen mijn verhuurder?", CALLER)],
             note="a question the agent may not answer: deflected, then the question is asked again"),
    Scenario("nl_unsupported_area", VAN_DIJK, "+31612345604", [say(NAME, CALLER), say("Ja, dat klopt.", CALLER), say(PHONE, CALLER), say("Ja.", CALLER),
                                                              say("Nee, dank u wel, dat hoeft niet.", CALLER), say("Ik heb een strafzaak en ik heb een advocaat nodig.", CALLER)],
             note="a matter the firm does not take: the declining line and a review task"),
]
BY_NAME = {s.name: s for s in SCENARIOS}


def all_texts() -> list[tuple[str, str]]:
    seen: dict[tuple[str, str], None] = {}
    for sc in SCENARIOS:
        for st in sc.steps:
            if st.text:
                seen[(st.voice, st.text)] = None
    return list(seen)


async def render_clips(models, wav_dir: Path, scenarios: list[Scenario] | None = None) -> int:
    """Speak every caller line with its Piper voice into `wav_dir` (8 kHz WAV, as the line hears it) and point each scenario at that folder."""
    wav_dir.mkdir(parents=True, exist_ok=True)
    n = 0
    before, models.piper_noise = models.piper_noise, 0.0  # Piper's sampling noise off: the same text is the same audio on every run
    try:
        for voice, text in all_texts():
            path = wav_dir / wav_name(voice, text)
            if not path.exists():
                pcm, _ = await models.synthesize(text, voice)
                write_wav(path, pcm)
                n += 1
    finally:
        models.piper_noise = before
    for sc in scenarios if scenarios is not None else SCENARIOS:
        sc.wav_dir = wav_dir
    return n

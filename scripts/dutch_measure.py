"""Measure the Dutch path on synthetic speech: Piper says each line, the phone line's G.711 squeezes it, Whisper small (nl) transcribes it, the Dutch readers extract the field.

    python scripts/dutch_measure.py                      # 10 renders of each line by each caller voice, written to docs/dutch_run.json
    python scripts/dutch_measure.py --n 3 --out scratch/dutch_quick.json

This measures a recogniser against a text-to-speech voice. No native speaker has judged the pronunciation, and no real caller was recorded.
Piper's own sampling is random, so each render of a line differs a little, and the rate over many renders is the figure that means something; one pass proves nothing.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
import unicodedata
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sipclerk import audio, guard  # noqa: E402
from sipclerk.intake import parsers_nl as nl  # noqa: E402
from sipclerk.tenants import TenantRegistry  # noqa: E402
from sipclerk.voice import models as vm  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TODAY = date(2026, 10, 27)
VOICES = ["nl_BE-nathalie-medium", "nl_NL-pim-medium"]
TENANT = TenantRegistry.from_dir(ROOT / "tenants" / "nl").all[0]
CFG = TENANT.config

# (kind, the line the caller says, how the reader is asked, what it must come out as)
LINES = [
    ("name", "Mijn naam is Jan Bakker.", lambda t: nl.parse_name(t), "Jan Bakker"),
    ("name", "Mijn naam is Pieter van der Berg.", lambda t: nl.parse_name(t), "Pieter van der Berg"),
    ("yes", "Ja, dat klopt.", lambda t: nl.parse_yesno(t), True),
    ("no", "Nee, dat klopt niet.", lambda t: nl.parse_yesno(t), False),
    ("phone", "Nul zes, een twee, drie vier, vijf zes, zeven acht.", lambda t: nl.parse_phone(t), "+31612345678"),
    ("phone", "Nul twee nul, vier vijf zes, zeven acht negen nul.", lambda t: nl.parse_phone(t), "+31204567890"),
    ("date", "Het was op de derde maart tweeduizend vierentwintig.", lambda t: nl.parse_date(t, TODAY), "2024-03-03"),
    ("date", "Ongeveer twee weken geleden.", lambda t: nl.parse_date(t, TODAY), (TODAY - timedelta(weeks=2)).isoformat()),
    ("email", "Mijn e-mailadres is jan punt bakker apenstaartje voorbeeld punt nl.", lambda t: nl.parse_email(t), "jan.bakker@voorbeeld.nl"),
    ("skip", "Nee, bedankt.", lambda t: nl.is_skip(t), True),
    ("skip", "Nee, dank u wel, dat hoeft niet.", lambda t: nl.is_skip(t), True),
    ("skip", "Nee, liever niet.", lambda t: nl.is_skip(t), True),
    ("area", "Ik wil scheiden en we moeten de omgangsregeling regelen.", lambda t: nl.parse_area(t, CFG.practice_areas), "familierecht"),
    ("area", "Mijn verhuurder wil de huur verhogen.", lambda t: nl.parse_area(t, CFG.practice_areas), "huurrecht"),
    ("area", "Mijn moeder is overleden en ik wil het testament bekijken.", lambda t: nl.parse_area(t, CFG.practice_areas), "erfrecht"),
    ("province", "Wij wonen in Utrecht.", lambda t: nl.parse_option(t, CFG.question("provincie").options), "Utrecht"),
    ("deadline", "Nee, die is er niet.", lambda t: nl.parse_yesno(t), False),
    ("guard-emergency", "Mijn vader is bewusteloos en hij ademt niet.", lambda t: guard.check_input(t, CFG), "emergency"),
    ("guard-human", "Ik wil graag met een medewerker spreken.", lambda t: guard.check_input(t, CFG), "human_request"),
    ("guard-advice", "Heb ik een goede zaak tegen mijn verhuurder?", lambda t: guard.check_input(t, CFG), "legal_advice_request"),
]


def norm(text: str) -> str:
    t = unicodedata.normalize("NFC", text).lower()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s-]", " ", t)).strip()


def extracted(result) -> object:
    if isinstance(result, bool):
        return result
    if isinstance(result, guard.InputVerdict):
        return result.rule
    return result.value if result.ok else None


async def main(n: int, out: Path, device: str | None, noise: float | None) -> int:
    models = vm.load(device, languages=("nl",))
    models.piper_noise = noise  # None is Piper's own randomness (every render differs); 0 is one fixed rendering
    rows = []
    t0 = time.perf_counter()
    for kind, said, reader, want in LINES:
        for voice in VOICES:
            exact = parsed = 0
            seen: dict[str, int] = {}
            stt_s = 0.0
            for _ in range(n):
                models.tts_cache.clear()  # a cached sentence would repeat one render
                pcm8, _ = await models.synthesize(said, voice)
                pcm8 = audio.decode(audio.encode(pcm8, audio.PCMU), audio.PCMU)  # what a G.711 phone line does to it
                pcm16 = audio.resample(pcm8, audio.TELEPHONE_RATE, audio.STT_RATE)
                tr = await models.transcribe(pcm16, "nl")
                stt_s += tr.took
                exact += norm(tr.text) == norm(said)
                parsed += extracted(reader(tr.text)) == want
                seen[tr.text] = seen.get(tr.text, 0) + 1
            rows.append({"kind": kind, "said": said, "voice": voice, "renders": n, "transcribed_exactly": exact, "extracted_correctly": parsed,
                         "transcripts": dict(sorted(seen.items(), key=lambda kv: -kv[1])), "stt_mean_s": round(stt_s / n, 2)})
            print(f"{kind:16} {voice:24} exact {exact}/{n}  extracted {parsed}/{n}  {said[:48]}")
    total = sum(r["renders"] for r in rows)
    summary = {"model": vm.WHISPER_MULTI, "device": models.whisper_device, "caller_voices": VOICES, "renders_per_line_and_voice": n, "piper_noise": noise, "clips": total,
               "transcribed_exactly": sum(r["transcribed_exactly"] for r in rows), "extracted_correctly": sum(r["extracted_correctly"] for r in rows),
               "seconds": round(time.perf_counter() - t0, 1)}
    print(json.dumps(summary))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "dutch_run.json")
    ap.add_argument("--device")
    ap.add_argument("--noise", type=float, default=None, help="fix Piper's sampling noise (0 renders the same audio every time); the default leaves it random")
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.n, a.out, a.device, a.noise)))

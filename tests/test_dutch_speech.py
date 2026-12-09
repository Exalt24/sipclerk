"""Dutch with the real speech models: Piper speaks the caller's Dutch, the phone line's G.711 squeezes it, Whisper small (nl) transcribes it, the Dutch readers
extract the fields, the agent answers in Piper's Dutch voice, all over real SIP and RTP.

Run it with `python -m pytest -m dutch_speech` (about five minutes on a GPU). It needs `python scripts/fetch_models.py --dutch` and `pip install -r requirements-dutch.txt`.
No Ollama is used: the Dutch path has no language model. The caller is a synthetic voice (`nl_BE-nathalie-medium`), so this measures the recogniser against a text-to-speech
voice, not against people; no native speaker has judged either voice, and no real caller was recorded (docs/LIMITS.md).
"""
import json
import re
import tempfile
import unicodedata
from pathlib import Path

import pytest

from sipclerk.intake import lines, parsers_nl
from sipclerk.voice.llm import Llm
from voice_scripts import scenarios_nl
from voice_support import Suite

pytestmark = pytest.mark.dutch_speech
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def suite():
    wav_dir = Path(tempfile.mkdtemp(prefix="nlclips-"))

    async def render(models, rig):
        await scenarios_nl.render_clips(models, wav_dir)

    s = Suite(languages=("nl",), tenants_dir=ROOT / "tenants" / "nl", scenarios=scenarios_nl.BY_NAME, llm_factory=lambda: Llm(fail=True), before=render).start()
    yield s
    (ROOT / "docs" / "dutch_speech_run.json").write_text(json.dumps(summary(s), indent=2, ensure_ascii=False), encoding="utf-8")
    s.stop()
    for f in wav_dir.glob("*"):
        f.unlink()
    wav_dir.rmdir()


def summary(s) -> dict:
    """What each call in this run said and heard, as the line saved it: the source of docs/measured_nl.md's transcripts. Rewritten by every run."""
    out = {}
    for name, (played, res) in s.cache.items():
        out[name] = {"onsets_ms": [round(x) for x in played.onsets_ms], "no_response": played.no_response,
                     "outcome": res.record["outcome"] if res else None, "escalation": res.record.get("escalation") if res else None,
                     "transcript": [[t["speaker"], t["text"]] for t in res.transcript] if res else []}
    return out


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s-]", " ", unicodedata.normalize("NFC", text).lower())).strip()


def caller_words(res) -> list[str]:
    return [t["text"] for t in res.transcript if t["speaker"] == "CALLER"]


def agent_words(res) -> list[str]:
    return [t["text"] for t in res.transcript if t["speaker"] == "AGENT"]


def fields(res) -> dict:
    return {k: v["value"] for k, v in res.record["fields"].items()}


def test_a_spoken_dutch_intake_is_heard_read_and_saved(suite):
    played, res = suite.get("nl_normal_intake")
    assert played.status == 200 and played.no_response == 0
    heard = [norm(w) for w in caller_words(res)]
    # What Whisper wrote for each thing the caller said, word for word (the second line is the confirmation, the fifth the skipped email).
    assert heard[0] == "mijn naam is jan bakker"
    assert heard[1] == "ja dat klopt"
    assert heard[2] in ("06 een 2 3 4 5 6 7 8", "06 en 2 3 4 5 6 7 8")  # two runs of the same clip gave each: Whisper writes the spoken `een` as `een` or `en`, and the reader takes both (test_dutch.py, the phone table)
    assert parsers_nl.is_skip(heard[4]), heard[4]  # the email question is skipped: whatever Whisper wrote for the longer polite no, the Dutch reader takes it as a skip
    assert heard[6] == "wij wonen in utrecht"
    f = fields(res)
    assert (f["full_name"], f["callback_number"], f["practice_area"], f["provincie"], f["urgent_deadline"]) == ("Jan Bakker", "+31612345678", "familierecht", "Utrecht", False)
    assert res.record["outcome"] == "intake_complete" and res.record["ended_by"] == "agent:complete"
    assert "Ik heb Jan Bakker. Klopt dat?" in agent_words(res)


def test_the_dutch_agent_speaks_piper_and_the_summary_is_dutch(suite):
    _, res = suite.get("nl_normal_intake")
    assert res.summary.startswith("Jan Bakker belde Van Dijk en Vos Advocaten over familierecht.")
    assert res.record["latency_agent_side_ms"] and not any(m["llm_used"] for m in res.record["latency_agent_side_ms"])


def test_a_spoken_dutch_danger_is_heard_and_goes_to_the_desk_phone_with_112_first(suite):
    played, res = suite.get("nl_emergency_transfer")
    assert norm(caller_words(res)[0]) == "mijn vader is bewusteloos en hij ademt niet"
    assert res.record["escalation"] == "emergency" and res.record["outcome"] == "transferred" and res.record["transfer"]["result"] == "connected"
    assert agent_words(res)[-2:] == [lines.NL["danger"], "Een moment, ik verbind u door met de receptie."]


def test_a_spoken_dutch_request_for_legal_advice_is_deflected(suite):
    _, res = suite.get("nl_legal_advice_request")
    assert norm(caller_words(res)[0]) == "heb ik een goede zaak tegen mijn verhuurder"
    said = agent_words(res)
    assert lines.NL["advice"] in said and any(lines.NL["advice"] in a and "Met wie spreek ik" in b for a, b in zip(said, said[1:])) or lines.NL["advice"] in said
    assert any(g["rule"] == "legal_advice_request" for g in res.record["guard_events"] if g["side"] == "input")


def test_a_spoken_dutch_matter_the_firm_does_not_take_is_declined(suite):
    _, res = suite.get("nl_unsupported_area")
    assert res.record["outcome"] == "declined_out_of_scope" and fields(res)["callback_number"] == "+31612345678"
    assert any("strafzaak" in norm(w) for w in caller_words(res))

"""How well a local model reads the replies the setter's rules cannot, measured on the model itself.

    python scripts/setter_reader_check.py                      # qwen3.5:4b on the local Ollama, writes docs/setter/reader.md
    python scripts/setter_reader_check.py --model qwen3:8b --out -
    python scripts/setter_reader_check.py --groq --out docs/setter/reader-groq.md

Each case puts the conversation at one question, says one sentence, and keeps it only if the rules alone cannot read it. The model then picks a label
from the list that question allows, and the case passes when that label is one a person would accept. Needs Ollama running with the model pulled.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sipclerk.outbound import settings  # noqa: E402
from sipclerk.setter import conversation as sc  # noqa: E402
from sipclerk.outbound.groq import Groq  # noqa: E402
from sipclerk.setter import agent, intents  # noqa: E402
from sipclerk.voice.llm import Llm  # noqa: E402

CAMPAIGN = ROOT / "campaigns" / "fernway.yaml"
NOW = datetime(2027, 1, 4, 10, 0, tzinfo=ZoneInfo("America/Chicago"))  # a Monday
OFFERED = [NOW.replace(day=5, hour=10), NOW.replace(day=6, hour=14)]

# (the question the caller is answering, what they say, the labels that would be a right reading)
CASES = [
    ("opening", "Go on then, shoot.", {"yes"}),
    ("opening", "Fire away.", {"yes"}),
    ("opening", "I am just walking out the door.", {"bad_time", "no"}),
    ("opening", "Who gave you permission to ring this line? Do not ever contact me.", {"do_not_call"}),
    ("need", "Our phone has gone very quiet lately.", {"answer"}),
    ("need", "We have got a lad who sorts all that for us.", {"have_someone"}),
    ("need", "Is there somebody I can actually chat with?", {"person"}),
    ("budget", "Honestly that is more than we could ever swing.", {"price", "nothing"}),
    ("budget", "Not a single cent right now.", {"nothing"}),
    ("budget", "I would have to ask our bookkeeper.", {"unsure"}),
    ("timeline", "The sooner the better.", {"now"}),
    ("timeline", "Once the holidays are out of the way.", {"within_months"}),
    ("timeline", "When the second location opens, which is a long way off.", {"much_later"}),
    ("decider", "Buck stops here.", {"yes"}),
    ("decider", "The accountant gets a say in it as well.", {"shared"}),
    ("decider", "That call sits with head office.", {"no"}),
    ("offer", "I will pass on that one.", {"no", "not_interested"}),
    ("offer", "Could you drop me a line so I can look it over?", {"send_info"}),
    ("offer", "We are skint.", {"price", "not_interested", "no"}),
    ("slot", "Let us do the sooner of the two.", {"first"}),
    ("slot", "Wednesday week is out, make it the one before.", {"first"}),
    ("slot", "I am tied up both of those, sorry.", {"neither"}),
    ("email_check", "Spot on.", {"yes"}),
    ("email_check", "You have butchered it.", {"no"}),
    ("existing", "Something came up and I will not be able to make it at all.", {"cancel", "move"}),
    ("existing", "Can we push it back a bit?", {"move"}),
    ("existing", "We are good for that one.", {"keep"}),
]
# questions the text index does not match: the label is the stored answer asked for, by the first words of its question
QUESTIONS = [
    ("budget", "Am I going to be locked in if I sign up with you?", "Is there a long contract"),
    ("timeline", "How soon would the phone actually start ringing?", "How long does it take"),
    ("offer", "Are you lot actually over here in the States?", "Where are you based"),
    ("offer", "If we part ways, do the ads walk out with me?", "Who owns the ad account"),
    ("need", "Would a sparky like me be your sort of customer?", "Do you work with roofers"),
    ("offer", "What is the weather doing over there?", ""),
]


def at(state: str, reader: bool) -> sc.SetterConversation:
    """A conversation that has just asked the question belonging to `state`."""
    raw = yaml.safe_load(CAMPAIGN.read_text(encoding="utf-8"))
    c = sc.SetterConversation(settings.load(CAMPAIGN).script, "Maria Lopez", "Harbor Dental", NOW, rules=raw["qualification"],
                              phone="+13125550211", reader=reader, answers=[(k["ask"], k["answer"]) for k in raw["knowledge"]])
    c.state, c.offered, c.pending_email = state, list(OFFERED), "maria@example.com"
    c.held = {"id": "held-1", "start": OFFERED[0]}
    return c


def missed(state: str, text: str) -> sc.ReadReply | None:
    """What the model would be asked, or None when the rules read the sentence on their own."""
    actions = at(state, reader=True).on_text(text)
    return next((a for a in actions if isinstance(a, sc.ReadReply)), None)


async def label_for(llm, asked: sc.ReadReply) -> tuple[str | None, int]:
    """(label, milliseconds) as the agent would get it, through the same code the agent uses."""
    tools = agent.Tools(calendar=None, mailer=None, information=[], business="", booking={}, call_key="", conversation=None, reader=llm)
    for _ in range(8):
        t0 = time.perf_counter()
        label = await tools.read(asked)
        if not (isinstance(llm, Groq) and llm.log and llm.log[-1]["status"] == 429):
            return label, round((time.perf_counter() - t0) * 1000)
        await asyncio.sleep(12)  # the free tier's tokens per minute ran out; a call would leave this sentence to the rules
    raise SystemExit("Groq still answers 429 (rate limit): try again later")


async def read_all(llm) -> list[dict]:
    rows = []
    for state, text, right in CASES:
        asked = missed(state, text)
        if asked is None:
            rows.append({"state": state, "text": text, "right": right, "label": "", "ok": None, "ms": 0})
            continue
        label, ms = await label_for(llm, asked)
        rows.append({"state": state, "text": text, "right": right, "label": label or "no answer", "ok": label in right, "ms": ms})
    for state, text, starts in QUESTIONS:
        asked = missed(state, text)
        if asked is None:
            rows.append({"state": state, "text": text, "right": {starts}, "label": "", "ok": None, "ms": 0})
            continue
        label, ms = await label_for(llm, asked)
        picked = dict(asked.asks).get(label, label or "no answer")
        ok = picked.startswith(starts) if starts else label in ("unclear", None)
        rows.append({"state": state, "text": text, "right": {starts or "unclear"}, "label": picked.split("?")[0], "ok": ok, "ms": ms})
    return rows


def write_up(rows: list[dict], model: str) -> str:
    asked = [r for r in rows if r["ok"] is not None]
    times = sorted(r["ms"] for r in asked)
    lines = ["# What a language model makes of replies the rules cannot read", "",
             f"Run {datetime.now().date()} with `scripts/setter_reader_check.py` on `{model}`. "
             f"{sum(r['ok'] for r in asked)} of {len(asked)} sentences were given a label a person would accept. Median {times[len(times) // 2]} ms "
             f"per sentence, longest {times[-1]} ms. The sentences were written to get past the rules, so this is not the share of a real call "
             "that the model reads correctly. An unclear or unusable answer leaves the sentence to the rules, which ask again.", "",
             "| Question | Caller said | Model's label | Accepted |", "|---|---|---|---|"]
    lines += [f"| {r['state']} | {r['text']} | {r['label']} | {'yes' if r['ok'] else 'no, wanted ' + ' or '.join(sorted(r['right']))} |"
              for r in asked]
    ruled = [r for r in rows if r["ok"] is None]
    if ruled:
        lines += ["", "A rule already had an answer for these, rightly or wrongly, so the model was not asked (it cannot correct a rule): "
                  + "; ".join(f"\"{r['text']}\" ({r['state']} question)" for r in ruled) + "."]
    return "\n".join(lines) + "\n"


async def main(a: argparse.Namespace) -> int:
    llm = Groq() if a.groq else Llm(model=a.model)  # each with the time limit a call allows
    if not await llm.load():
        print("GROQ_API_KEY is not set" if a.groq else f"{a.model} did not load: is Ollama running with the model pulled?")
        return 1
    text = write_up(await read_all(llm), f"{llm.model} on Groq" if a.groq else f"{llm.model} under Ollama, on one desktop GPU")
    await llm.close()
    if a.out == "-":
        print(text)
    else:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(text, encoding="utf-8")
        print(text)
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model", default=Llm.model)
    p.add_argument("--groq", action="store_true", help="measure the hosted model (GROQ_API_KEY) instead of the local one")
    p.add_argument("--out", default=str(ROOT / "docs" / "setter" / "reader.md"))
    raise SystemExit(asyncio.run(main(p.parse_args())))

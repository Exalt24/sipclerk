"""What a prospect's sentence means, read by rules. A language model is asked only when these cannot tell (see `groq.py`), and a request not to be
called is always read here first, so it never depends on a model being up.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from sipclerk.intake.parsers import parse_yesno

_NOT_A_TIME = r"(?!\s+(?:tomorrow|today|tonight|in\b|before|after|until|till|on\b|at\b|during|this|next|so early))"

DO_NOT_CALL = [
    r"\bdo not (?:ever )?call (?:me|us|this number|here)\b" + _NOT_A_TIME,
    r"\bdo not (?:ever )?call(?: back)?(?: again| anymore| any more)\b",
    r"\bdo not (?:ever )?call back\b" + _NOT_A_TIME,
    r"\bstop calling\b",
    r"\bquit calling\b",
    r"\bnever call\b",
    r"\b(?:take|remove|delete|scratch) (?:me|us|my number|our number|this number)\b.{0,20}\b(?:off|from)\b",
    r"\b(?:remove|delete) (?:my|our|this) (?:number|name)\b",
    r"\b(?:do not|no) call list\b",
    r"\bunsubscribe\b",
]
VOICEMAIL = [
    r"\bleave (?:a |your |us a |me a )?(?:message|name)\b",
    r"\bafter the (?:tone|beep)\b",
    r"\byou(?:'ve| have) reached\b",
    r"\b(?:cannot|can't|can not) (?:take|answer) your call\b",
    r"\bvoice ?mail\b",
    r"\bnot available to take your call\b",
]
WRONG_NUMBER = [
    r"\bwrong number\b",
    r"\bno(?:body| one)(?: here)? (?:by|with) that name\b",
    r"\bthere(?: is|'s) no(?:body| one)? (?:called|named|here by)\b",
]
CALLBACK = [
    r"\bcall (?:me |us )?(?:back|later|again later|tomorrow|next week|another time|some other time)\b",
    r"\bcall (?:me |us )?(?:back )?(?:on )?(?:monday|tuesday|wednesday|thursday|friday)\b",
    r"\b(?:not a good|bad) time\b",
    r"\bin (?:a|the middle of a) meeting\b",
    r"\b(?:busy|tied up|swamped) (?:right now|at the moment|just now)\b",
    r"\btry (?:me |us )?(?:again )?(?:later|tomorrow|next week)\b",
]
NOT_INTERESTED = [
    r"\bnot interested\b",
    r"\bno,? thank(?:s| you)\b",
    r"\bwe(?: are|'re) (?:all )?(?:set|good|fine|covered)\b",
    r"\bnot for us\b",
]
QUESTIONS = {
    "price": [r"\bhow much\b", r"\bwhat(?:'s| is| does)?.{0,20}\b(?:price|cost|charge|rate)\b", r"\bwhat do you charge\b"],
    "robot": [r"\b(?:are you|is this) (?:a |an )?(?:robot|real person|real|human|recording|computer|machine|bot)\b"],
    "source": [r"\b(?:how|where) did you get (?:my|this|our) (?:number|name|details)\b"],
    "services": [r"\bwhat (?:do|does) (?:you|your company) (?:do|clean|offer)\b", r"\bwhat is this (?:about|regarding)\b", r"\bwho is (?:this|calling)\b"],
}
NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
                "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
                "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
                "a dozen": 12, "a couple": 2}


@dataclass(frozen=True)
class Intent:
    kind: str  # do_not_call, voicemail, wrong_number, callback, not_interested, question, yes, no, unclear
    topic: str = ""


def _norm(text: str) -> str:
    t = text.lower().replace("’", "'")
    t = re.sub(r"\bdon'?t\b", "do not", t)
    return re.sub(r"\s+", " ", t).strip()


def _hit(patterns: list[str], text: str) -> bool:
    return any(re.search(p, text) for p in patterns)


def asked_not_to_call(text: str) -> bool:
    return _hit(DO_NOT_CALL, _norm(text))


def read(text: str) -> Intent:
    """The order is the priority: a sentence that both declines and asks not to be called is a do-not-call."""
    t = _norm(text)
    if _hit(DO_NOT_CALL, t):
        return Intent("do_not_call")
    if _hit(VOICEMAIL, t):
        return Intent("voicemail")
    if _hit(WRONG_NUMBER, t):
        return Intent("wrong_number")
    if _hit(CALLBACK, t):
        return Intent("callback")
    if _hit(NOT_INTERESTED, t):
        return Intent("not_interested")
    for topic, patterns in QUESTIONS.items():
        if _hit(patterns, t):
            return Intent("question", topic)
    p = parse_yesno(text)
    if p.ok:
        return Intent("yes" if p.value in (True, "yes") else "no")
    return Intent("unclear")


def people_count(text: str) -> int | None:
    """"About twelve", "there are 25 of us", "twenty five"."""
    m = re.search(r"\b(\d{1,4})\b", text)
    if m:
        return int(m.group(1))
    t = _norm(text).replace("-", " ")
    for phrase in ("a dozen", "a couple"):
        if phrase in t:
            return NUMBER_WORDS[phrase]
    total, seen = 0, False
    for word in re.findall(r"[a-z]+", t):
        if word in NUMBER_WORDS:
            n = NUMBER_WORDS[word]
            total = max(total, 1) * n if n == 100 else total + n
            seen = True
        elif seen and word != "and":
            break
    return total if seen else None

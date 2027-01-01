"""What a caller said, read by rules: the five objections, a request for a person, and the four qualification answers.

The rules for not being called again, voicemail, wrong number and "call me back" are the dialer's own (`sipclerk.outbound.intents`), so both agents
honour them the same way.
"""
from __future__ import annotations

import re
from datetime import datetime

from sipclerk.intake.parsers import parse_yesno
from sipclerk.outbound import intents as base
from sipclerk.outbound.when import DAYS, _clock_time

OBJECTIONS = ("price", "not_interested", "send_info", "have_someone", "bad_time")

# what each label means, for the model that reads a sentence the rules cannot (sipclerk.setter.conversation.LABELS says which a state allows)
MEANINGS = {
    "yes": "they agree, accept or confirm",
    "no": "they decline or disagree",
    "answer": "they give a direct answer to the question, in their own words",
    "shared": "they decide together with another person",
    "unsure": "they do not know or have not made up their mind",
    "nothing": "they want nothing, or have no money for it at all",
    "now": "they want to start immediately or within a few weeks",
    "within_months": "they want to start in one to six months",
    "much_later": "they want to start more than six months from now, or are only looking",
    "first": "they choose the first of the two times offered",
    "second": "they choose the second, later of the two times offered",
    "neither": "neither of the offered times suits them",
    "keep": "they want to keep the time they already have",
    "move": "they want a different time for their existing booking",
    "cancel": "they want to drop their existing booking altogether",
    "refuses": "they will not give an email address",
    "price": "they worry that it costs too much, or ask what it costs",
    "not_interested": "they are turning the whole offer down, now and in general",
    "send_info": "they want something in writing or by email to look at first",
    "have_someone": "somebody else already does their marketing",
    "bad_time": "they are busy and cannot talk at this moment",
    "person": "they want to speak with a human being instead",
    "do_not_call": "they ask never to be contacted again",
    "unclear": "none of the other labels clearly fits",
}

_PRICE = [
    r"\btoo (?:expensive|pricey|much(?: money)?|costly)\b",
    r"\b(?:cannot|can't|can not) (?:really )?afford\b",
    r"\bhow much (?:do(?:es)?|is|would|will|are|for)\b",
    r"\bwhat(?:'s| is| are| does| do| would)\b.{0,30}\b(?:price|pricing|cost|costs|charge|fees?|rates?)\b",
    r"\bsounds (?:expensive|pricey)\b",
    r"\b(?:do not|don't) have (?:the |that kind of |a lot of )?money\b",
    r"\bwhat do you charge\b",
]
_PRICE_NOT = [
    r"\b(?:price|cost|money|budget)(?: really)? (?:is not|isn't|is no) (?:a |an |really a )?(?:problem|issue|concern|object)\b",
    r"\bnot (?:too |that )(?:expensive|pricey|much)\b",
]
_NOT_INTERESTED = [
    r"(?<!not )\bnot interested\b",
    r"\bno,? thank(?:s| you)\b",
    r"\bwe(?: are|'re) (?:all )?(?:set|covered)\b",
    r"\bnot for us\b",
    r"\b(?:do not|don't) (?:need|want) (?:it|this|that|any(?: of (?:it|this|that))?|help|marketing)\b",
]
_NOT_INTERESTED_NOT = [r"\bnot interested in (?:waiting|wasting|delaying|putting)\b"]
_SEND_INFO = [
    r"\b(?:send|email|mail|text) (?:me|us|over|it over to me)\b.{0,30}\b(?:info|information|details|something|brochure|deck|pricing)\b",
    r"\bsend (?:some |the |your |more )(?:info|information|details)\b",
    r"\b(?:just )?(?:send|email) (?:it|that|them) (?:over|to me|to us)\b",
    r"\b(?:just )?send (?:me|us) an email\b",
    r"\b(?:just )?email (?:me|us) (?:instead|first)\b",
    r"\bput (?:it|something) in (?:an email|writing)\b",
]
_SEND_NOT = [r"\b(?:confirmation|invite|invitation|calendar)\b"]
_HAVE_SOMEONE = [
    r"\b(?:we|i)(?: have| already have|'ve got| have got|'ve already got| already use| use| work with| already work with| hired)"
    r" (?:an? |our own |another )?(?:marketing |ad |ads )?(?:agency|someone|somebody|person|company|team|guy|freelancer|firm)\b",
    r"\b(?:we|i)(?: are|'re|'m| am) (?:already )?(?:working with|with) (?:an? |another )(?:marketing )?(?:agency|company|freelancer|firm|someone)\b",
    r"\b(?:someone|somebody) (?:already )?(?:does|handles|runs|manages) (?:that|it|this|our|all)\b",
    r"\balready (?:have|got) (?:someone|somebody|an agency)\b",
    r"\bour (?:nephew|niece|son|daughter) (?:does|handles|runs)\b",
]
_HAVE_NOT = [r"\b(?:do not|don't|never|no longer|used to) (?:currently |really )?(?:have|use|work|had|has)\b"]
_BAD_TIME = [
    r"\b(?:not a (?:good|great)|bad) time\b",
    r"\bin (?:a|the middle of a) (?:meeting|job)\b",
    r"\b(?:i'm|i am) (?:driving|busy|with a (?:customer|client|patient)|on (?:a|another) (?:call|job))\b",
    r"\b(?:busy|tied up|swamped) (?:right now|at the moment|just now)\b",
]
_BAD_TIME_NOT = [r"\bnot (?:a )?bad time\b"]
_HUMAN = [
    r"\b(?:speak|talk) (?:to|with) (?:a |an |some)?(?:real |actual |live )?(?:person|human|someone|somebody|agent|representative|manager|owner)\b",
    r"\b(?:get|give|put) me (?:a |through to (?:a )?|on with (?:a )?)(?:real |actual |live )?(?:person|human|someone|somebody|agent|representative|manager)\b",
    r"\b(?:transfer|connect) me\b",
    r"^(?:(?:a )?(?:human|real person|representative|operator))(?: please)?[.!]?$",
]
_RESCHEDULE = [r"\b(?:reschedule|move (?:it|that|the (?:call|appointment))|change (?:it|that|the (?:time|call|appointment))|another time|different (?:time|day))\b"]
_CANCEL = [r"\bcancel\b"]
_KEEP = [r"\b(?:keep (?:it|that|the (?:time|call|appointment))|that(?: time)? (?:still )?works|leave it|still good|no change)\b"]
_QUESTION_START = r"^(?:(?:so|and|well|um|uh|okay|ok)[, ]+)*(?:do|does|can|could|are|is|will|would|what|how|who|where|when|why|have you)\b"


def norm(text: str) -> str:
    return base._norm(text)


def _hit(patterns: list[str], text: str) -> bool:
    return any(re.search(p, text) for p in patterns)


def objection(text: str) -> str:
    """One of OBJECTIONS, or ''. Each rule has its way out ("the price is not a problem", "we do not have an agency", "not a bad time")."""
    t = norm(text)
    if _hit(_BAD_TIME, t) and not _hit(_BAD_TIME_NOT, t):
        return "bad_time"
    if _hit(_SEND_INFO, t) and not _hit(_SEND_NOT, t):
        return "send_info"
    if _hit(_HAVE_SOMEONE, t) and not _hit(_HAVE_NOT, t):
        return "have_someone"
    if _hit(_NOT_INTERESTED, t) and not _hit(_NOT_INTERESTED_NOT, t):
        return "not_interested"
    if _hit(_PRICE, t) and not _hit(_PRICE_NOT, t):
        return "price"
    return ""


def wants_human(text: str) -> bool:
    return _hit(_HUMAN, norm(text))


def wants_reschedule(text: str) -> bool:
    return _hit(_RESCHEDULE, norm(text))


def wants_cancel(text: str) -> bool:
    t = norm(text)
    return _hit(_CANCEL, t) and not re.search(r"\b(?:do not|don't) cancel\b", t)


def wants_keep(text: str) -> bool:
    return _hit(_KEEP, norm(text))


def looks_like_question(text: str) -> bool:
    return text.strip().endswith("?") or bool(re.search(_QUESTION_START, norm(text)))


def yes_no(text: str) -> str:
    """'yes', 'no' or ''."""
    if re.match(r"(?:(?:yeah|yes|sure|okay|ok|well|oh)[, ]+)*why not(?:[.!,]|$)", norm(text)):  # agreement, despite the "not"
        return "yes"
    p = parse_yesno(text)
    if not p.ok:
        return ""
    return "yes" if p.value in (True, "yes") else "no"


# ---------------------------------------------------------------- budget

_UNITS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
          "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
          "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "couple": 2, "few": 3}
_SCALES = {"hundred": 100, "thousand": 1000, "grand": 1000, "k": 1000}
_NO_BUDGET = [r"\bno (?:budget|money)\b", r"\bnothing\b", r"\bzero\b", r"\b(?:do not|don't) have a budget\b", r"\bnot spending (?:any|a)"]


def _amounts(text: str) -> list[float]:
    """Every amount named: "$1,500", "2.5k", "fifteen hundred", "a couple thousand", "two thousand five hundred"."""
    t = text.lower().replace("$", " ").replace("-", " ")
    t = re.sub(r"(?<=\d),(?=\d{3})", "", t)
    t = re.sub(r"(?<=\d)\s*k\b", " thousand", t)
    tokens = re.findall(r"\d+(?:\.\d+)?|[a-z]+", t)
    out: list[float] = []
    total, current, open_, half = 0.0, 0.0, False, False

    def close() -> None:
        nonlocal total, current, open_, half
        if open_:
            out.append(total + current)
        total, current, open_, half = 0.0, 0.0, False, False

    for i, w in enumerate(tokens):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if re.fullmatch(r"\d+(?:\.\d+)?", w):
            close()
            current, open_ = float(w), True
        elif w in _UNITS:
            if open_ and current and current % 100 and current < 100 and not (current >= 20 and _UNITS[w] < 10):
                close()
            current, open_ = current + _UNITS[w], True
        elif w in _SCALES:
            if not open_:  # "a thousand", "a hundred", "a grand"
                current, open_ = 1.0, True
            if _SCALES[w] == 100:
                current = (current or 1) * 100
            else:
                total, current = total + (current or 1) * _SCALES[w], 0.0
                if half:
                    total, half = total + _SCALES[w] / 2, False
        elif w == "half":
            if nxt in ("a", "grand", "thousand"):  # "half a grand"
                current, open_ = 0.5, True
            else:  # "two and a half thousand"
                half = True
                if "and" not in tokens[max(0, i - 2):i]:
                    current, open_ = current or 0.5, True
        elif w in ("and", "a", "an") and open_:
            continue
        else:
            close()
    close()
    return out


def parse_budget(text: str) -> int | None:
    """Dollars a month. 0 for "nothing", None when no amount was named."""
    t = norm(text)
    amounts = [a for a in _amounts(t) if a >= 100]
    if not amounts:
        return 0 if _hit(_NO_BUDGET, t) else None
    best = max(amounts)
    if re.search(r"\b(?:a|per|each) year\b|\byearly\b|\bannual", t):
        best /= 12
    return int(best)


# ---------------------------------------------------------------- timeline


def parse_timeline(text: str) -> int | None:
    """Months until they want to start: 0 is now. None when the sentence says nothing about when."""
    t = norm(text).replace("-", " ")
    if re.search(r"\b(?:no rush|just looking|just (?:curious|researching|browsing)|next year|someday|some day|not any time soon|down the road)\b", t):
        return 12
    m = re.search(r"\b(\d{1,2}|a|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|couple(?: of)?|few) (month|week|day|year)s?\b", t)
    if m:
        word = m.group(1)
        n = int(word) if word.isdigit() else (1 if word == "a" else _UNITS.get(word.split()[0], 1))
        return {"day": 0, "week": n // 5, "month": n, "year": n * 12}[m.group(2)]
    if re.search(r"\b(?:right away|right now|as soon as|asap|immediately|now|today|this week|next week|this month|yesterday|soon)\b", t):
        return 0
    if re.search(r"\bnext month\b", t):
        return 1
    if re.search(r"\b(?:next |this )?quarter\b|\bspring\b|\bsummer\b|\bfall\b|\bautumn\b", t):
        return 3
    if re.search(r"\bhalf a year\b", t):
        return 6
    return None


# ---------------------------------------------------------------- need and decision maker

NEEDS = {
    "more leads and bookings": r"\b(?:leads?|calls|bookings?|customers?|patients?|clients?|appointments?|jobs|sales|business coming)\b",
    "paid ads": r"\b(?:ads?|advertising|facebook ads|google ads|ppc|pay per click)\b",
    "website": r"\b(?:web ?site|web page|landing page)\b",
    "search ranking": r"\b(?:seo|search|google (?:ranking|maps)|rank(?:ing)?|find us)\b",
    "social media": r"\b(?:social(?: media)?|instagram|tiktok|posting|facebook page)\b",
    "reviews": r"\breviews?\b",
}


def parse_need(text: str) -> list[str]:
    t = norm(text)
    return [name for name, pattern in NEEDS.items() if re.search(pattern, t)]


def need_sentence(need: str) -> str:
    """The need as it goes into a summary: the categories above read as what they want, anything else as the caller's own words."""
    if all(part in NEEDS for part in need.split(", ")):
        return f"Wants {need}."
    return f'In their words: "{need}".'


def parse_decider(text: str) -> str:
    """'yes', 'no', 'shared' (with a partner) or ''."""
    t = norm(text)
    if re.search(r"\b(?:me and my|my|with my) (?:business )?(?:partner|wife|husband|co ?founder|brother|sister)\b|\bwe both\b|\btogether\b", t):
        return "shared"
    if re.search(r"\b(?:my (?:boss|manager)|the owner (?:decides|does)|not me|someone else|(?:i am|i'm) not)\b", t):
        return "no"
    if re.search(r"\b(?:i am|i'm) the (?:owner|boss|founder)\b|\bthat(?:'s| is) me\b|\bi (?:do|decide|make)\b|\bit(?:'s| is) me\b", t):
        return "yes"
    return yes_no(text)


# ---------------------------------------------------------------- choosing one of the times offered


def parse_slot_choice(text: str, offered: list[datetime]) -> int | None:
    """The index of the offered time the caller picked, -1 when they refuse them all, None when the sentence does not say."""
    t = norm(text)
    if re.search(r"\b(?:neither|none of (?:those|them)|(?:another|different|other) (?:time|day)|(?:does not|doesn't|won't|do not|don't) work)\b", t):
        return -1
    day = next((i for i, name in enumerate(DAYS) if re.search(rf"\b{name}\b", t)), None)
    clock = _clock_time(t)
    if clock is None:
        m = re.search(r"\b(?:the )?(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)(?::(\d\d))? one\b", t)
        if m and m.group(1) != "one":
            clock = _clock_time(f"at {m.group(1)}:{m.group(2) or '00'}")
    if day is not None or clock is not None:
        hits = [i for i, s in enumerate(offered)
                if (day is None or s.weekday() == day) and (clock is None or (s.hour, s.minute) == clock)]
        return hits[0] if len(hits) == 1 else None
    for pattern, index in ((r"\b(?:first|earlier|former)\b", 0), (r"\b(?:second|latter|later one|last one|other one)\b", 1)):
        m = re.search(pattern, t)
        if m and index < len(offered) and not re.search(r"\bnot (?:the )?$", t[:m.start()]):
            return index
    if len(offered) == 1 and yes_no(text) == "yes":
        return 0
    return None

"""The setter call as a state machine, for an inbound caller and a dialled lead alike: qualify on need, budget, timeline and decision maker, answer the
five objections, offer two free times, take the email and book, or hand the call to a person.

It never touches a calendar, a mail server or a phone line itself. It returns an action (`FindSlots`, `BookSlot`, `CancelBooking`, `SendInfo`,
`Handoff`, `ReadReply`), waits in the `busy` state, and is told the result (`on_slots`, `on_booked`, ...). So every branch is testable without a
network.

With `reader` on, a sentence the rules cannot read is handed out as `ReadReply`: a model picks one label from the short list that state allows, and
`on_reading` decides what that label does. A question the text index did not match also offers the model the agency's stored questions, so it can
say which one is being asked; the words spoken are the stored answer. The model never words a reply, never picks a state and cannot cancel a booking.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sipclerk.intake.parsers import parse_email, parse_name
from sipclerk.outbound import conversation as cv
from sipclerk.outbound import intents as base
from sipclerk.outbound.when import _clock_time, parse_when, spoken
from sipclerk.setter import intents

REASON, NAME, COMPANY, NEED, BUDGET, TIMELINE, DECIDER, JOIN = "reason", "name", "company", "need", "budget", "timeline", "decider", "join"
OFFER, SLOT, DAY, EMAIL, EMAIL_CHECK, EXISTING, NURTURE, BUSY, TRANSFER = (
    "offer", "slot", "day", "email", "email_check", "existing", "nurture", "busy", "transfer")

QUESTION_KEYS = {cv.OPEN: "ask_minute", REASON: "ask_reason", NAME: "ask_name", COMPANY: "ask_company", NEED: "ask_need", BUDGET: "ask_budget",
                 TIMELINE: "ask_timeline", DECIDER: "ask_decider", JOIN: "ask_join", OFFER: "ask_book", DAY: "ask_day", EMAIL: "ask_email",
                 NURTURE: "nurture", cv.CALLBACK_WHEN: "ask_callback"}
UNSURE = r"\b(?:not sure|do not know|don't know|no idea|depends|hard to say|have not decided|haven't decided)\b"


@dataclass(frozen=True)
class FindSlots:
    preferred: datetime | None = None
    exact: bool = False  # the caller named the clock time, so a free one is booked without asking again


@dataclass(frozen=True)
class BookSlot:
    start: datetime


@dataclass(frozen=True)
class CancelBooking:
    booking_id: str


@dataclass(frozen=True)
class SendInfo:
    email: str
    why: str  # "asked" for information, or "nurture" for a lead that is not ready for a call


@dataclass(frozen=True)
class Handoff:
    reason: str


@dataclass(frozen=True)
class ReadReply:
    """The rules could not read `reply`, the answer to `question`. Which of `labels` is it?"""
    question: str
    reply: str
    labels: tuple[str, ...]
    asks: tuple[tuple[str, str], ...] = ()  # (label, stored question) for each of the agency's answers the reply might be asking for


_ANY = ("person", "do_not_call", "unclear")
_PUSHBACK = (*intents.OBJECTIONS, *_ANY)
_YES_NO = ("yes", "no", *_PUSHBACK)
# what a model may answer in each state; a state that is not here is read by the rules alone
LABELS = {
    cv.OPEN: _YES_NO, REASON: ("answer", "unsure", *_PUSHBACK), NAME: ("answer", *_PUSHBACK), COMPANY: ("answer", *_PUSHBACK),
    NEED: ("answer", "unsure", "nothing", *_PUSHBACK), BUDGET: ("answer", "unsure", "nothing", *_PUSHBACK),
    TIMELINE: ("now", "within_months", "much_later", "unsure", *_PUSHBACK), DECIDER: ("shared", "unsure", *_YES_NO), JOIN: _YES_NO,
    NURTURE: _YES_NO, OFFER: _YES_NO, SLOT: ("first", "second", "neither", *_PUSHBACK), DAY: ("answer", "no", *_PUSHBACK),
    EMAIL: ("answer", "refuses", *_ANY), EMAIL_CHECK: ("yes", "no", *_ANY), EXISTING: ("keep", "move", "cancel", *_ANY),
}


def say_email(address: str) -> str:
    """An address as a person reads it out: "sam dot reed at example dot com"."""
    local, _, domain = address.partition("@")
    return f"{local.replace('.', ' dot ')} at {domain.replace('.', ' dot ')}"


class SetterConversation(cv.Conversation):
    def __init__(self, script: dict, lead_name: str, company: str, now_local: datetime, *, rules: dict, direction: str = "outbound",
                 known: dict | None = None, lookup: Callable[[str], str | None] | None = None, desk_open: Callable[[], bool] | None = None,
                 phone: str = "", reader: bool = False, answers: list[tuple[str, str]] | None = None):
        super().__init__(script, lead_name, company, now_local)
        self.reader = reader  # whether a model may be asked about a sentence the rules cannot read
        self._heard = ""
        self._pending: tuple[str, Callable[[], list]] | None = None  # the state that asked, and what the rules would have done
        self._asked = False  # this sentence has had its one reading
        self.answers = {f"answer_{n}": (ask, said) for n, (ask, said) in enumerate(answers or [], 1)}
        known = known or {}
        self.direction, self.rules = direction, rules
        self.lookup = lookup or (lambda text: None)
        self.desk_open = desk_open or (lambda: True)
        self.name, self.company = lead_name, company
        self.email: str = known.get("email", "")
        self.fields = dict(known.get("fields", {}))
        self.fields.pop("objections", None)
        held = known.get("booking") or {}
        start = datetime.fromisoformat(held["start"]) if held.get("start") else None
        self.held: dict | None = {"id": held["id"], "start": start.astimezone(now_local.tzinfo)} if start and start > now_local else None
        self.booking: dict | None = None  # made on this call
        self.objections: Counter = Counter()
        self.offered: list[datetime] = []
        self.chosen: datetime | None = None
        self._exact = False
        self.phone = phone
        self.pending_email = ""
        self.purpose = "book"  # why an email is being taken: book, asked or nurture
        self.rescheduling = ""
        self.info_sent = False
        self._declines = 0
        self._taken = 0
        self._skipped: set[str] = set()

    # ---- words

    @property
    def endpoint_s(self) -> float:
        return 1.2 if self.state in (SLOT, DAY, EMAIL, EMAIL_CHECK, cv.CALLBACK_WHEN) else 0.8

    def _when(self, at: datetime) -> str:
        return spoken(at, self.now)

    def _question(self) -> str:
        if self.state == SLOT:
            if len(self.offered) == 1:
                return self.line("ask_slot_one", first=self._when(self.offered[0]))
            return self.line("ask_slot_two", first=self._when(self.offered[0]), second=self._when(self.offered[1]))
        if self.state == EMAIL_CHECK:
            return self.line("ask_email_check", email=say_email(self.pending_email))
        if self.state == EXISTING:
            return self.line("ask_existing", when=self._when(self.held["start"]))
        key = QUESTION_KEYS.get(self.state)
        return self.line(key) if key else ""

    def _say(self, *parts: str) -> list:
        return [cv.Say(" ".join(p for p in parts if p).strip())]

    def _again(self, *prefix: str) -> list:
        return self._say(*prefix, self._question())

    def prewarm(self) -> list[str]:
        return [f"{self.line('intro')} {self.line('ask_minute')}", self.line("ask_need"), self.line("voicemail_message")]

    # ---- events

    def opening(self) -> list:
        if self.state != cv.HELLO:
            return []
        if self.direction == "outbound":
            self.state = cv.OPEN
            return self._say(self.line("intro"), self.line("ask_minute"))
        greeting = self.line("greeting_inbound")
        if self.held:
            return self._go(EXISTING, greeting, self.line("welcome_back"))
        if self.name:
            return self._go(REASON, greeting, self.line("welcome_back"))
        return self._go(REASON, greeting)

    def on_text(self, text: str, intent=None) -> list:
        if self.state in (cv.DONE, BUSY, TRANSFER):
            return []
        self.heard_anything = True
        self._silences = 0
        self._heard = text
        heard = base.read(text)
        if heard.kind == "do_not_call":
            self.asked_not_to_call = True
            return [cv.MarkDoNotCall(), *self._finish("do_not_call", "removed")]
        if self.state == cv.VOICEMAIL:
            return []
        if heard.kind == "voicemail" and self.direction == "outbound" and self.state in (cv.HELLO, cv.OPEN):
            self.state = cv.VOICEMAIL
            return []
        if heard.kind == "wrong_number":
            return self._finish("wrong_number", "wrong_number")
        if self.state == cv.HELLO:
            return self.opening()
        if intents.wants_human(text):
            return self._handoff("asked for a person")
        if self.state in (EMAIL, EMAIL_CHECK, cv.CALLBACK_WHEN):
            return getattr(self, f"_in_{self.state}")(text)
        if heard.kind == "question" and heard.topic in ("robot", "source"):
            return self._again(self.line(f"faq_{heard.topic}"))
        if self.state in (SLOT, DAY) and heard.kind != "callback" and (picked := self._pick_time(text)) is not None:
            return picked
        topic = intents.objection(text) or ("bad_time" if heard.kind == "callback" else "")
        if topic and self.state != EXISTING:
            return self._objection(topic, text)
        if intents.looks_like_question(text):
            answered = self._answer(text)
            if answered is not None:
                return answered
        return getattr(self, f"_in_{self.state}")(text)

    def _answer(self, text: str) -> list | None:
        """A question about the agency, answered from the knowledge table. None leaves the sentence to the state, which may read it as an answer."""
        if self.state == EXISTING and (intents.wants_cancel(text) or intents.wants_reschedule(text) or intents.wants_keep(text)):
            return None
        found = self.lookup(text)
        if self.state in (REASON, NEED) and (needs := intents.parse_need(text)):  # "can you get me more patients?" is a question and a need
            self.fields["need"] = ", ".join(needs)
            return self._next(found or "")
        if self.state in (OFFER, SLOT, DAY, EXISTING) and parse_when(text, self.now):
            return None
        if found:
            return self._again(found)
        if text.strip().endswith("?"):
            if self._can_ask():
                return self._ask_model(lambda: self._again(self.line("faq_unknown")))
            return self._again(self.line("faq_unknown"))
        return None

    def _objection(self, topic: str, text: str) -> list:
        self.objections[topic] += 1
        self.fields["objections"] = sorted(self.objections)
        count = self.objections[topic]
        if topic == "bad_time":
            return self._callback(text)
        if topic == "price":
            if count >= 3:
                return self._handoff("kept asking about price")
            return self._again(self.line("objection_price"))
        if topic == "send_info":
            if self.info_sent:
                return self._again(self.line("info_sent"))
            self.purpose = "asked"
            if self.email:
                self.state = BUSY
                return [cv.Say(self.line("objection_send_info")), SendInfo(self.email, "asked")]
            return self._go(EMAIL, self.line("objection_send_info"))
        if topic == "not_interested" and self.state == OFFER:
            return self._declined()
        if count >= 2 or self.state == NURTURE:
            return self._finish("not_qualified" if self.state == NURTURE else "not_interested",
                                "nurture_close" if self.state == NURTURE else "not_interested")
        rebuttal = self.line(f"objection_{topic}")
        if self.state == cv.OPEN:
            return self._next(rebuttal)
        return self._again(rebuttal)

    # ---- a sentence the rules cannot read

    def _can_ask(self) -> bool:
        return self.reader and not self._asked and self.state in LABELS

    def _labels(self) -> tuple[str, ...]:
        if self.state == SLOT and len(self.offered) == 1:  # "does that work for you?" is a yes or no question
            return _YES_NO
        return LABELS[self.state]

    def _ask_model(self, otherwise: Callable[[], list]) -> list:
        labels, question = self._labels(), self._question()
        asks = tuple((label, ask) for label, (ask, _) in self.answers.items()) if intents.looks_like_question(self._heard) else ()
        self._pending = (self.state, otherwise)
        self.state = BUSY
        return [ReadReply(question, self._heard, labels, asks)]

    def _miss(self, on_second) -> list:
        if self._can_ask():
            return self._ask_model(lambda: cv.Conversation._miss(self, on_second))
        return super()._miss(on_second)

    def on_reading(self, label: str | None) -> list:
        """What the model made of the sentence. No label, "unclear" or one this state did not offer leaves it to the rules."""
        if self.state != BUSY or self._pending is None:
            return []
        (self.state, otherwise), self._pending = self._pending, None
        self._asked = True
        try:
            if label in self.answers:
                return self._again(self.answers[label][1])
            actions = self._apply(label) if label in self._labels() else None
            return otherwise() if actions is None else actions
        finally:
            self._asked = False

    def _apply(self, label: str) -> list | None:
        state, text = self.state, self._heard
        if label == "do_not_call":
            self.asked_not_to_call = True
            return [cv.MarkDoNotCall(), *self._finish("do_not_call", "removed")]
        if label == "person":
            return self._handoff("asked for a person")
        if label in intents.OBJECTIONS:
            return self._objection(label, text)
        if label in ("yes", "no"):
            if state == cv.OPEN:
                if label == "yes":
                    return self._next(self.line("thanks"))
                return self._callback(text) if parse_when(text, self.now) else self._go(cv.CALLBACK_WHEN)
            if state == DAY:
                return self._declined()
            if state == SLOT:
                if label == "no":
                    return self._go(DAY)
                self.chosen = self.offered[0]
                return self._book()
            return getattr(self, f"_in_{state}")(label)  # the word itself, which the rules do read
        if label == "shared":
            self.fields["decision_maker"] = "shared"
            return self._next(self.line("thanks"))
        if label == "unsure":
            key = {REASON: "need", NEED: "need", BUDGET: "budget_usd_month", TIMELINE: "timeline_months", DECIDER: "decision_maker"}[state]
            return self._skip(key, "unsure")
        if label == "nothing":
            if state == NEED:
                self.fields["need"] = "none"
                return self._verdict()
            self.fields["budget_usd_month"] = 0
            return self._next(self.line("thanks"))
        if label in ("now", "within_months", "much_later"):
            self.fields["timeline_months"] = {"now": 0, "within_months": 3, "much_later": 12}[label]
            return self._next(self.line("thanks"))
        if label in ("first", "second"):
            index = 0 if label == "first" else 1
            if index >= len(self.offered):
                return None
            self.offered = [self.offered[index]]  # booking on a model's reading alone would be a guess: the time is said back first
            return self._go(SLOT)
        if label == "neither":
            return self._go(DAY)
        if label == "keep":
            return self._finish("kept", "kept")
        if label == "move":
            self.rescheduling = self.held["id"]
            return self._find(parse_when(text, self.now), said=text)
        if label == "cancel":  # a model's reading is not enough to cancel an appointment
            return self._handoff("seems to want their booking cancelled")
        if label == "refuses":
            return self._no_email()
        return None  # "answer" and "unclear": the rules' own way with the sentence

    # ---- qualification

    def _next(self, *say: str) -> list:
        """The next thing not yet known, and once all of it is known, the verdict."""
        missing = [(NEED, "need"), *([(NAME, "name"), (COMPANY, "company")] if self.direction == "inbound" else []),
                   (BUDGET, "budget_usd_month"), (TIMELINE, "timeline_months"), (DECIDER, "decision_maker")]
        for state, key in missing:
            known = {"name": self.name, "company": self.company}.get(key, self.fields.get(key))
            if known in (None, "") and key not in self._skipped:
                return self._go(state, *say)
        return self._verdict(*say)

    def _verdict(self, *say: str) -> list:
        f, why = self.fields, []
        budget, months = f.get("budget_usd_month"), f.get("timeline_months")
        if f.get("need") == "none":
            why.append("no need named")
        if isinstance(budget, int) and budget < self.rules["min_budget_usd_month"]:
            why.append(f"budget of ${budget} a month is under ${self.rules['min_budget_usd_month']}")
        if isinstance(months, int) and months > self.rules["max_months_to_start"]:
            why.append(f"would not start for {months} months")
        if f.get("decision_maker") == "no":
            why.append("the person who decides would not join")
        f["qualified"] = "no" if why else "yes"
        f["qualified_why"] = "; ".join(why) or "need, budget, timeline and decision maker all fit"
        if why:
            return self._go(NURTURE, *say)
        return self._go(OFFER, *say)

    def _skip(self, key: str, value=None) -> list:
        self._skipped.add(key)
        if value is not None:
            self.fields[key] = value
        return self._next()

    def _in_opening(self, text: str) -> list:
        answer = intents.yes_no(text)
        if answer == "yes":
            return self._next(self.line("thanks"))
        if answer == "no":
            return self._callback(text) if parse_when(text, self.now) else self._go(cv.CALLBACK_WHEN)
        return self._miss(lambda: self._finish("hung_up", "goodbye_quiet"))

    def _need_from(self, text: str) -> bool:
        needs = intents.parse_need(text)
        if needs:
            self.fields["need"] = ", ".join(needs)
        elif len(text.split()) >= 3 and intents.yes_no(text) != "no":
            self.fields["need"] = text.strip().rstrip(".")[:160]
        else:
            return False
        return True

    def _in_reason(self, text: str) -> list:
        if intents.wants_reschedule(text) or intents.wants_cancel(text):
            return self._handoff("asked about a booking this line does not hold")
        if not intents.parse_need(text) and self._can_ask():  # free text would be stored as the need, whatever it was
            return self._ask_model(lambda: self._in_reason(text))
        if self._need_from(text):
            return self._next(self.line("thanks"))
        return self._miss(lambda: self._next())

    def _in_need(self, text: str) -> list:
        if re.search(UNSURE, intents.norm(text)) and not intents.parse_need(text):
            return self._skip("need", "unsure")
        if re.search(r"\b(?:nothing|no need)\b", intents.norm(text)) or (intents.yes_no(text) == "no" and not intents.parse_need(text)):
            self.fields["need"] = "none"
            return self._verdict()
        if not intents.parse_need(text) and self._can_ask():
            return self._ask_model(lambda: self._in_need(text))
        if self._need_from(text):
            return self._next(self.line("thanks"))
        return self._miss(lambda: self._skip("need", "unsure"))

    def _in_name(self, text: str) -> list:
        parsed = parse_name(text)
        if parsed.ok or parsed.reason == "need_last_name":
            self.name = str(parsed.value)
            self.values.update(name=self.name, first_name=self.name.split()[0])
            return self._next(self.line("got_name"))
        return self._miss(lambda: self._skip("name"))

    def _in_company(self, text: str) -> list:
        said = re.sub(r"^(?:(?:uh|um|so|well|yes|yeah|sure)[, ]+)*(?:(?:it is|it's|we are|we're|i run|i own|(?:the|my) (?:business|company) is|called)\s+)?",
                      "", text.strip(), flags=re.I).strip(" .!?")
        if said and intents.yes_no(said) == "":
            self.company = said[:80]
            self.values["company"] = self.company
            return self._next(self.line("thanks"))
        return self._miss(lambda: self._skip("company"))

    def _in_budget(self, text: str) -> list:
        amount = intents.parse_budget(text)
        if amount is not None:
            self.fields["budget_usd_month"] = amount
            return self._next(self.line("thanks"))
        if re.search(UNSURE, intents.norm(text)):
            return self._skip("budget_usd_month", "unsure")
        return self._miss(lambda: self._skip("budget_usd_month", "unsure"))

    def _in_timeline(self, text: str) -> list:
        months = intents.parse_timeline(text)
        if months is not None:
            self.fields["timeline_months"] = months
            return self._next(self.line("thanks"))
        if re.search(UNSURE, intents.norm(text)):
            return self._skip("timeline_months", "unsure")
        return self._miss(lambda: self._skip("timeline_months", "unsure"))

    def _in_decider(self, text: str) -> list:
        if re.search(UNSURE, intents.norm(text)):
            return self._skip("decision_maker", "unsure")
        answer = intents.parse_decider(text)
        if answer in ("yes", "shared"):
            self.fields["decision_maker"] = answer
            return self._next(self.line("thanks"))
        if answer == "no":
            return self._go(JOIN)
        return self._miss(lambda: self._skip("decision_maker", "unsure"))

    def _in_join(self, text: str) -> list:
        answer = intents.yes_no(text)
        if answer:
            self.fields["decision_maker"] = "joins the call" if answer == "yes" else "no"
            return self._next(self.line("thanks"))
        return self._miss(lambda: self._skip("decision_maker", "unsure"))

    def _in_nurture(self, text: str) -> list:
        answer = intents.yes_no(text)
        if answer == "yes":
            self.purpose = "nurture"
            if self.email:
                self.state = BUSY
                return [SendInfo(self.email, "nurture")]
            return self._go(EMAIL)
        if answer == "no":
            return self._finish("not_qualified", "nurture_close")
        return self._miss(lambda: self._finish("not_qualified", "nurture_close"))

    # ---- the times

    def _find(self, preferred: datetime | None, *say: str, said: str = "") -> list:
        """`said` is the sentence `preferred` was read from: only a clock time in it makes the wish exact."""
        self.state = BUSY
        self._exact = bool(preferred) and _clock_time(said.lower()) is not None
        return [cv.Say(" ".join(p for p in (*say, self.line("checking")) if p)), FindSlots(preferred, self._exact)]

    def _declined(self) -> list:
        if self.info_sent:
            return self._finish("info_sent", "nurture_close")
        self._declines += 1
        if self._declines >= 2:
            return self._finish("not_interested", "not_interested")
        return self._again(self.line("objection_no_book"))

    def _in_offer(self, text: str) -> list:
        answer, when = intents.yes_no(text), parse_when(text, self.now)
        if when and answer != "no":
            return self._find(when, said=text)
        if answer == "yes":
            return self._find(None)
        if answer == "no":
            return self._declined()
        return self._miss(lambda: self._handoff("could not tell whether they want a time"))

    def _pick_time(self, text: str) -> list | None:
        """A time or a choice said while times are on the table. None when the sentence is about something else."""
        index = intents.parse_slot_choice(text, self.offered) if self.state == SLOT else None
        if index is not None and index >= 0:
            self.chosen = self.offered[index]
            return self._book()
        when = parse_when(text, self.now)
        if when:
            return self._find(when, said=text)
        if index == -1:
            return self._go(DAY)
        return None

    def _in_slot(self, text: str) -> list:
        if intents.yes_no(text) == "no":
            return self._go(DAY)
        return self._miss(lambda: self._handoff("could not tell which time they want"))

    def _in_day(self, text: str) -> list:
        if intents.yes_no(text) == "no":
            return self._declined()
        return self._miss(lambda: self._handoff("could not agree a time"))

    def on_slots(self, slots: list[datetime], preferred: datetime | None = None) -> list:
        if self.state != BUSY:
            return []
        if not slots:
            if preferred:
                return self._find(None, self.line("nothing_then"))
            return self._finish("booking_failed", "calendar_down")
        local = [s.astimezone(self.now.tzinfo) for s in slots]
        if preferred and self._exact and preferred in local:
            self.chosen = preferred
            return self._book()
        self.offered = local[:2]
        nothing = self.line("nothing_then") if preferred and all(s.date() != preferred.date() for s in self.offered) else ""
        return self._go(SLOT, nothing)

    # ---- email and booking

    def _book(self) -> list:
        if not self.email and "email" not in self._skipped:
            self.purpose = "book"
            return self._go(EMAIL)
        self.state = BUSY
        return [cv.Say(self.line("booking_now")), BookSlot(self.chosen)]

    def _no_email(self) -> list:
        self._skipped.add("email")
        if self.purpose == "book":
            return self._book()
        return self._finish("callback", "info_failed")

    def _in_email(self, text: str) -> list:
        parsed = parse_email(text)
        if parsed.ok:
            self.pending_email = str(parsed.value)
            return self._go(EMAIL_CHECK)
        if re.search(r"\b(?:no email|do not have|don't have|rather not|skip)\b", intents.norm(text)):
            return self._no_email()
        if self._can_ask():
            return self._ask_model(lambda: self._in_email(text))
        self._misses += 1
        if self._misses >= 2:
            return self._no_email()
        return self._again(self.line("email_unclear"))

    def _in_email_check(self, text: str) -> list:
        answer = intents.yes_no(text)
        corrected = parse_email(re.sub(r"^\s*no\b[\s,.]*", "", text, flags=re.I))
        if corrected.ok and str(corrected.value) != self.pending_email:
            self.pending_email = str(corrected.value)
            return self._again()
        if answer == "yes":
            self.email = self.pending_email
            if self.purpose == "book":
                return self._book()
            self.state = BUSY
            return [SendInfo(self.email, self.purpose)]
        if answer == "no":
            return self._go(EMAIL)
        return self._miss(self._no_email)

    def on_booked(self, booking_id: str, start: datetime, emailed: bool) -> list:
        self.booking = {"id": booking_id, "start": start.astimezone(self.now.tzinfo)}
        self.walkthrough_at = self.booking["start"]
        when = self._when(self.walkthrough_at)
        if self.rescheduling:
            return [CancelBooking(self.rescheduling), *self._finish("rescheduled", "moved", when=when)]
        return self._finish("booked", "booked" if emailed else "booked_no_email", when=when)

    def on_book_failed(self, taken: bool) -> list:
        self._taken += 1
        if taken and self._taken <= 2:
            return self._find(None, self.line("slot_taken"))
        return self._finish("booking_failed", "calendar_down")

    def on_calendar_error(self) -> list:
        return self._finish("booking_failed", "calendar_down")

    def on_cancelled(self, ok: bool) -> list:
        if self.state != BUSY:
            return []  # the old time of a moved call: the new one is already confirmed
        if ok:
            return self._finish("cancelled", "cancelled")
        return self._handoff("the booking could not be cancelled")

    def on_info_sent(self, ok: bool) -> list:
        self.info_sent = ok
        if self.purpose == "nurture":
            return self._finish("not_qualified", "nurture_sent" if ok else "info_failed")
        if self.chosen:
            return self._book()
        return self._next(self.line("info_sent" if ok else "info_failed"))  # back to the first question still open, then the offer

    # ---- an existing booking, a person, a callback

    def _in_existing(self, text: str) -> list:
        if intents.wants_cancel(text):
            self.state = BUSY
            return [CancelBooking(self.held["id"])]
        when = parse_when(text, self.now)
        if intents.wants_reschedule(text) or (when and not intents.wants_keep(text)):
            self.rescheduling = self.held["id"]
            return self._find(when, said=text)
        if intents.wants_keep(text) or intents.yes_no(text) == "yes":
            return self._finish("kept", "kept")
        if re.search(r"\bsomething else\b", intents.norm(text)):
            return self._go(REASON)
        return self._miss(lambda: self._handoff("unclear what to do with their booking"))

    def _handoff(self, reason: str) -> list:
        self.fields["handoff_reason"] = reason
        if not self.desk_open():
            return self._go(cv.CALLBACK_WHEN, self.line("closed_desk"))
        self.state = TRANSFER
        return [cv.Say(self.line("connecting")), Handoff(reason)]

    def on_handoff(self, ok: bool) -> list:
        if ok:
            self.disposition, self.state = "handed_off", cv.DONE  # the person has the line: no hang up
            return []
        return self._go(cv.CALLBACK_WHEN, self.line("nobody_free"))

    def _in_callback_time(self, text: str) -> list:
        if intents.yes_no(text) == "no" and parse_when(text, self.now) is None:
            return self._finish("not_interested", "not_interested")
        return self._callback(text)

    # ---- the ends

    def on_silence(self) -> list:
        if self.state in (BUSY, TRANSFER):
            return []
        return super().on_silence()

    def _if_cut_off(self) -> str:
        if self._pending is not None:  # hung up while a sentence was still being read
            self.state = self._pending[0]
        if self.state == TRANSFER:
            return "handed_off"
        if self.booking:
            return "booked"
        if self.chosen or self.state == cv.CALLBACK_WHEN:
            return "callback"
        if self.state == NURTURE:
            return "not_qualified"
        return "hung_up" if self.heard_anything else "no_response"

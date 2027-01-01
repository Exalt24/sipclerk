"""The qualification call as a state machine: the words the agent says come from the campaign file, and the branching is here in code.

The pipeline feeds it what was heard (`on_text`), silences (`on_silence`) and hang-ups, and performs the actions it returns. A request not to be
called is honoured in every state, before anything else is considered.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sipclerk.outbound import intents
from sipclerk.outbound.intents import Intent
from sipclerk.outbound.when import parse_when, spoken

HELLO, OPEN, DECIDER, PROVIDER, SIZE, WALKTHROUGH, WHEN, CALLBACK_WHEN, REFERRAL, VOICEMAIL, DONE = (
    "hello", "opening", "decision_maker", "provider", "size", "walkthrough", "walkthrough_time", "callback_time", "referral", "voicemail", "done")


@dataclass(frozen=True)
class Say:
    text: str


@dataclass(frozen=True)
class Hangup:
    reason: str


@dataclass(frozen=True)
class MarkDoNotCall:
    """Recorded the moment it is heard, so a call that drops right after still leaves the number suppressed."""


@dataclass
class Outcome:
    disposition: str
    fields: dict = field(default_factory=dict)
    asked_not_to_call: bool = False
    callback_at: datetime | None = None  # local time of the campaign
    walkthrough_at: datetime | None = None


class Conversation:
    def __init__(self, script: dict, lead_name: str, company: str, now_local: datetime):
        self.script = script
        self.now = now_local
        self.values = {"first_name": lead_name.split()[0] if lead_name else "there", "name": lead_name, "company": company,
                       "business": script["business"]}
        self.state = HELLO
        self.disposition = ""
        self.fields: dict = {}
        self.asked_not_to_call = False
        self.callback_at: datetime | None = None
        self.walkthrough_at: datetime | None = None
        self.heard_anything = False
        self._misses = 0
        self._silences = 0

    # ---- helpers

    def line(self, key: str, **extra) -> str:
        return self.script["lines"][key].format(**self.values, **extra)

    @property
    def done(self) -> bool:
        return self.state == DONE

    @property
    def endpoint_s(self) -> float:
        """How long a silence ends the prospect's turn: longer while they are choosing a time."""
        return 1.0 if self.state in (WHEN, CALLBACK_WHEN) else 0.7

    def _question(self) -> str:
        key = {OPEN: "ask_minute", DECIDER: "ask_decider", PROVIDER: "ask_provider", SIZE: "ask_size", WALKTHROUGH: "ask_walkthrough",
               WHEN: "ask_when", CALLBACK_WHEN: "ask_callback", REFERRAL: "ask_referral"}.get(self.state)
        return self.line(key) if key else ""

    def _go(self, state: str, *say: str) -> list:
        self.state = state
        self._misses = 0
        question = self._question()
        return [Say(" ".join([*say, question]).strip())]

    def _finish(self, disposition: str, closing: str | None = None, **extra) -> list:
        self.disposition, self.state = disposition, DONE
        out: list = [Say(self.line(closing, **extra))] if closing else []
        return [*out, Hangup(disposition)]

    def prewarm(self) -> list[str]:
        """The lines worth rendering before the phone rings."""
        return [f"{self.line('intro')} {self.line('ask_minute')}", self.line("ask_decider"), self.line("voicemail_message")]

    # ---- events

    def opening(self) -> list:
        if self.state != HELLO:
            return []
        self.state = OPEN
        return [Say(f"{self.line('intro')} {self.line('ask_minute')}")]

    def on_text(self, text: str, intent: Intent | None = None) -> list:
        if self.state == DONE:
            return []
        intent = intent or intents.read(text)
        self.heard_anything = True
        self._silences = 0
        if intents.asked_not_to_call(text) or intent.kind == "do_not_call":
            self.asked_not_to_call = True
            return [MarkDoNotCall(), *self._finish("do_not_call", "removed")]
        if self.state == VOICEMAIL:
            return []  # the rest of the greeting
        if intent.kind == "voicemail" and self.state in (HELLO, OPEN):
            self.state = VOICEMAIL
            return []
        if intent.kind == "wrong_number":
            return self._finish("wrong_number", "wrong_number")
        if self.state == HELLO:
            return self.opening()
        if intent.kind == "not_interested" and self.state != REFERRAL:
            return self._finish("not_interested", "not_interested")
        if intent.kind == "callback":
            return self._callback(text)
        if intent.kind == "question":
            answer = self.line(f"faq_{intent.topic}")
            return [Say(f"{answer} {self._question()}".strip())]
        return getattr(self, f"_in_{self.state}")(text, intent)

    def on_voicemail_greeting_over(self) -> list:
        if self.state != VOICEMAIL:
            return []
        return self._finish("voicemail", "voicemail_message")

    def on_silence(self) -> list:
        if self.state in (DONE, VOICEMAIL):
            return []
        if self.state == HELLO:
            return self.opening()
        self._silences += 1
        if self._silences >= 2:
            return self._finish(self._if_cut_off(), "goodbye_quiet")
        return [Say(f"{self.line('still_there')} {self._question()}")]

    def on_hangup(self) -> None:
        if self.state != DONE:
            self.disposition = "voicemail" if self.state == VOICEMAIL else self._if_cut_off()
            self.state = DONE

    def _if_cut_off(self) -> str:
        """A call that ends mid way: someone who already said yes to the walkthrough stays interested; a callback asked for stays a callback."""
        if self.state == WHEN:
            return "interested"
        if self.state == CALLBACK_WHEN:
            return "callback"
        if self.state == REFERRAL:
            return "referral"
        return "hung_up" if self.heard_anything else "no_response"

    def outcome(self) -> Outcome:
        return Outcome(self.disposition or "failed", dict(self.fields), self.asked_not_to_call, self.callback_at, self.walkthrough_at)

    # ---- states

    def _miss(self, on_second) -> list:
        self._misses += 1
        if self._misses >= 2:
            return on_second()
        return [Say(f"{self.line('not_caught')} {self._question()}")]

    def _callback(self, text: str) -> list:
        when = parse_when(text, self.now)
        if when is None:
            if self.state == CALLBACK_WHEN:
                return self._miss(lambda: self._finish("callback", "callback_unset"))
            return self._go(CALLBACK_WHEN)
        self.callback_at = when
        return self._finish("callback", "callback_set", when=spoken(when, self.now))

    def _in_opening(self, text: str, intent: Intent) -> list:
        if intent.kind == "yes":
            return self._go(DECIDER)
        if intent.kind == "no":
            return self._go(CALLBACK_WHEN)
        return self._miss(lambda: self._finish("hung_up", "goodbye_quiet"))

    def _in_decision_maker(self, text: str, intent: Intent) -> list:
        if intent.kind == "yes":
            self.fields["decision_maker"] = "yes"
            return self._go(PROVIDER)
        if intent.kind == "no":
            self.fields["decision_maker"] = "no"
            return self._go(REFERRAL)
        return self._miss(lambda: self._go(PROVIDER))

    def _in_provider(self, text: str, intent: Intent) -> list:
        if intent.kind in ("yes", "no"):
            self.fields["has_cleaner"] = intent.kind
            return self._go(SIZE, self.line("thanks"))
        return self._miss(lambda: self._go(SIZE))

    def _in_size(self, text: str, intent: Intent) -> list:
        n = intents.people_count(text)
        if n is None:
            return self._miss(lambda: self._go(WALKTHROUGH))
        self.fields["people"] = n
        return self._go(WALKTHROUGH, self.line("got_size", people=n))

    def _in_walkthrough(self, text: str, intent: Intent) -> list:
        if intent.kind == "yes":
            self.fields["wants_walkthrough"] = "yes"
            if parse_when(text, self.now):
                return self._in_walkthrough_time(text, intent)
            return self._go(WHEN, self.line("great"))
        if intent.kind == "no":
            self.fields["wants_walkthrough"] = "no"
            return self._finish("not_interested", "not_interested")
        return self._miss(lambda: self._finish("hung_up", "goodbye_quiet"))

    def _in_walkthrough_time(self, text: str, intent: Intent) -> list:
        when = parse_when(text, self.now)
        if when is None:
            return self._miss(lambda: self._finish("interested", "close_no_time"))
        self.walkthrough_at = when
        return self._finish("interested", "close_interested", when=spoken(when, self.now))

    def _in_callback_time(self, text: str, intent: Intent) -> list:
        if intent.kind == "no" and parse_when(text, self.now) is None:
            return self._finish("not_interested", "not_interested")
        return self._callback(text)

    def _in_referral(self, text: str, intent: Intent) -> list:
        self.fields["referred_to"] = text.strip().rstrip(".")[:80]
        return self._finish("referral", "close_referral")

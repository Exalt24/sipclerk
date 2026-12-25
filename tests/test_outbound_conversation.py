"""The qualification call as words in and actions out: each way a call can end, and what a rule-based reader makes of a sentence."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from sipclerk.outbound import conversation as cv
from sipclerk.outbound import intents, settings
from sipclerk.outbound.when import parse_when, spoken

NOW = datetime(2026, 12, 29, 10, 0, tzinfo=ZoneInfo("America/Chicago"))  # a Tuesday
SCRIPT = settings.load().script


def talk(*heard: str) -> tuple[cv.Conversation, list]:
    c = cv.Conversation(SCRIPT, "Maria Lopez", "Harbor Dental", NOW)
    actions: list = []
    for text in heard:
        actions += c.on_text(text)
    return c, actions


def said(actions) -> str:
    return " ".join(a.text for a in actions if isinstance(a, cv.Say))


def hung_up(actions) -> bool:
    return any(isinstance(a, cv.Hangup) for a in actions)


def test_the_opening_says_it_is_an_automated_assistant_and_names_the_business():
    _, actions = talk("Harbor Dental, this is Maria.")
    assert "automated assistant" in said(actions) and "Lakeside Office Cleaning" in said(actions) and "Maria" in said(actions)


def test_a_full_yes_path_qualifies_and_keeps_the_answers():
    c, actions = talk("Hello?", "Sure, go ahead.", "Yes, that's me.", "Yes we do.", "About twelve people.", "Yes, that would be great.",
                      "Thursday at ten in the morning works.")
    o = c.outcome()
    assert o.disposition == "interested" and hung_up(actions)
    assert o.fields == {"decision_maker": "yes", "has_cleaner": "yes", "people": 12, "wants_walkthrough": "yes"}
    assert o.walkthrough_at == NOW.replace(day=31, hour=10)
    assert "Thursday at 10 AM" in said(actions)


@pytest.mark.parametrize("opening", [[], ["Hello?"], ["Hello?", "Sure."], ["Hello?", "Sure.", "Yes."], ["Hello?", "Sure.", "Yes.", "No."],
                                     ["Hello?", "Sure.", "Yes.", "No.", "Six."], ["Hello?", "Sure.", "Yes.", "No.", "Six.", "Yes."],
                                     ["Hello?", "Not right now."]])
def test_do_not_call_is_honoured_in_every_state(opening):
    c, actions = talk(*opening, "Please take me off your list.")
    assert c.outcome().disposition == "do_not_call" and c.outcome().asked_not_to_call
    assert any(isinstance(a, cv.MarkDoNotCall) for a in actions) and hung_up(actions)
    assert "will not call you again" in said(actions)


def test_the_suppression_is_recorded_before_the_goodbye_is_spoken():
    _, actions = talk("Hello?", "Stop calling me.")
    kinds = [type(a) for a in actions[-3:]]
    assert kinds == [cv.MarkDoNotCall, cv.Say, cv.Hangup]


@pytest.mark.parametrize("text", [
    "Do not call me again.", "Don't call here again.", "Stop calling.", "Take my number off your list.", "Remove us from your list please.",
    "Never call this number.", "Please don't call back.", "Put me on your do not call list.", "Take me off.  Your list, off of it.",
    "I said do not call me.", "Delete my number.",
])
def test_the_many_ways_to_ask_not_to_be_called(text):
    assert intents.asked_not_to_call(text), text


@pytest.mark.parametrize("text", [
    "Don't call me tomorrow, call me Friday.", "Don't call back before two.", "Do not call me in the morning, call after lunch.",
    "I'm on a call right now.", "Call me back tomorrow.", "Who should I call?", "We do not have a cleaner.",
])
def test_a_time_preference_is_not_a_do_not_call(text):
    assert not intents.asked_not_to_call(text), text


def test_a_callback_with_a_time_in_one_sentence():
    c, actions = talk("Hello?", "I'm in a meeting right now. Can you call me back tomorrow at 2?")
    assert c.outcome().disposition == "callback"
    assert c.outcome().callback_at == NOW.replace(day=30, hour=14)
    assert "tomorrow at 2 PM" in said(actions)


def test_a_callback_without_a_time_asks_for_one():
    c, actions = talk("Hello?", "No, not a good time.")
    assert c.state == cv.CALLBACK_WHEN and "better time" in said(actions)
    more = c.on_text("Friday at three thirty.")
    assert c.outcome().callback_at == NOW.replace(month=1, day=1, year=2027, hour=15, minute=30) and hung_up(more)


def test_voicemail_gets_one_message_after_the_greeting():
    c, actions = talk("You have reached Sam Carter at Carter Realty.")
    assert not actions and c.state == cv.VOICEMAIL
    assert not c.on_text("Please leave a message after the tone.")
    message = c.on_voicemail_greeting_over()
    assert "automated assistant" in said(message) and hung_up(message) and c.outcome().disposition == "voicemail"


def test_hanging_up_after_saying_yes_to_the_walkthrough_stays_interested():
    c, _ = talk("Hello?", "Sure.", "Yes.", "Yes.", "Ten.", "Yes please.")
    c.on_hangup()
    assert c.outcome().disposition == "interested"


def test_hanging_up_early_is_not_an_answer():
    c, _ = talk("Hello?", "Sure.")
    c.on_hangup()
    assert c.outcome().disposition == "hung_up"


def test_silence_asks_once_then_ends_the_call():
    c = cv.Conversation(SCRIPT, "Maria Lopez", "Harbor Dental", NOW)
    assert "automated assistant" in said(c.on_silence())
    assert "still there" in said(c.on_silence())
    last = c.on_silence()
    assert hung_up(last) and c.outcome().disposition == "no_response"


def test_an_unreadable_reply_is_asked_again_and_a_question_is_answered():
    c, actions = talk("Hello?", "Sure.", "Purple elephants.")
    assert "did not catch that" in said(actions[-1:])
    price = c.on_text("How much does it cost?")
    assert "free" in said(price) and "decides about office cleaning" in said(price)
    assert c.state == cv.DECIDER


def test_a_person_who_is_not_the_decision_maker_gives_a_name():
    c, _ = talk("Hello?", "Sure.", "No.", "Ask for Priya, our office manager.")
    assert c.outcome().disposition == "referral" and "Priya" in c.outcome().fields["referred_to"]


def test_a_wrong_number_and_a_refusal():
    assert talk("Hello?", "I think you have the wrong number.")[0].outcome().disposition == "wrong_number"
    assert talk("Hello?", "No thanks, we're not interested.")[0].outcome().disposition == "not_interested"
    assert talk("Hello?", "Sure.", "Yes.", "No.", "Five.", "No thank you, we are all set.")[0].outcome().disposition == "not_interested"


def test_nothing_more_happens_after_the_call_is_decided():
    c, _ = talk("Hello?", "Stop calling me.")
    assert c.on_text("Yes, sure, that sounds great.") == [] and c.on_silence() == []


@pytest.mark.parametrize(("text", "expected"), [
    ("tomorrow at two", "tomorrow at 2 PM"), ("Call tomorrow at 9:30 am", "tomorrow at 9:30 AM"), ("in an hour", "today at 11 AM"),
    ("in 20 minutes", "today at 10:20 AM"), ("Thursday morning", "Thursday at 10 AM"), ("Friday afternoon is good", "Friday at 2 PM"),
    ("next week", "Monday at 10 AM"), ("at 4 p.m.", "today at 4 PM"), ("at nine", "tomorrow at 9 AM"), ("tomorrow", "tomorrow at 10 AM"),
    ("Tuesday at 1", "Tuesday, January 5 at 1 PM"), ("around 3 o'clock", "today at 3 PM"), ("in three minutes", "today at 10:03 AM"),
    ("in a few minutes", "today at 10:10 AM"), ("in a couple of minutes", "today at 10:02 AM"), ("in about two hours", "today at 12 PM"),
])
def test_the_times_people_ask_for(text, expected):
    assert spoken(parse_when(text, NOW), NOW) == expected


@pytest.mark.parametrize("text", ["sometime", "we have 12 people", "yes please", "I am not sure", "one moment"])
def test_a_sentence_without_a_time_gives_none(text):
    assert parse_when(text, NOW) is None


@pytest.mark.parametrize(("text", "n"), [("About twelve people.", 12), ("There are 25 of us", 25), ("Twenty-five or so", 25),
                                         ("a dozen", 12), ("just the two of us", 2), ("one hundred", 100), ("not many", None)])
def test_counting_people(text, n):
    assert intents.people_count(text) == n

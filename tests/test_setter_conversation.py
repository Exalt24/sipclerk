"""The appointment setter as words in and actions out: qualifying, the five objections in both directions, booking, moving, handing over."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

from sipclerk.outbound import conversation as cv
from sipclerk.outbound import settings
from sipclerk.setter import conversation as sc
from sipclerk.setter import intents

CAMPAIGN = Path(__file__).resolve().parent.parent / "campaigns" / "fernway.yaml"
RAW = yaml.safe_load(CAMPAIGN.read_text(encoding="utf-8"))
SCRIPT = settings.load(CAMPAIGN).script
NOW = datetime(2027, 1, 4, 10, 0, tzinfo=ZoneInfo("America/Chicago"))  # a Monday
SLOTS = [NOW.replace(day=5, hour=10, minute=0), NOW.replace(day=6, hour=14, minute=0)]
DIRECTIONS = ("inbound", "outbound")
QUALIFIED = ("We want more leads.", "About two thousand dollars a month.", "Next month.", "Yes, that is me.")


def make(direction="outbound", **kw) -> sc.SetterConversation:
    name, company = ("Maria Lopez", "Harbor Dental") if direction == "outbound" else ("", "")
    return sc.SetterConversation(SCRIPT, kw.pop("name", name), kw.pop("company", company), NOW, rules=RAW["qualification"],
                                 direction=direction, phone="+13125550211", **kw)


def started(direction="outbound", **kw) -> sc.SetterConversation:
    c = make(direction, **kw)
    c.opening()
    return c


def say(c, *heard) -> list:
    actions: list = []
    for text in heard:
        actions = c.on_text(text)
    return actions


def said(actions) -> str:
    return " ".join(a.text for a in actions if isinstance(a, cv.Say))


def only(actions, kind):
    found = [a for a in actions if isinstance(a, kind)]
    assert len(found) == 1, actions
    return found[0]


def at_offer(direction="outbound") -> sc.SetterConversation:
    c = started(direction)
    if direction == "outbound":
        say(c, "Sure, go ahead.", *QUALIFIED)
    else:
        say(c, "I want more leads.", "Devon Reed.", "Reed Roofing.", *QUALIFIED[1:])
    assert c.state == sc.OFFER, c.state
    return c


def at_slot(direction="outbound") -> sc.SetterConversation:
    c = at_offer(direction)
    only(say(c, "Yes, that would be great."), sc.FindSlots)
    c.on_slots(SLOTS)
    assert c.state == sc.SLOT
    return c


# ---- the opening and qualification


def test_outbound_says_who_is_calling_and_that_it_is_automated():
    assert "automated assistant" in said(make().opening()) and "Fernway Growth" in said(make().opening())


def test_inbound_greets_and_asks_what_the_caller_needs():
    text = said(make("inbound").opening())
    assert "Thank you for calling Fernway Growth" in text and "help you with" in text


def test_outbound_asks_need_budget_timeline_and_decision_maker_in_turn():
    c = started()
    assert "more of" in said(say(c, "Sure."))
    assert "in a month" in said(say(c, "More new patients."))
    assert "get started" in said(say(c, "Two thousand dollars."))
    assert "makes the decision" in said(say(c, "As soon as possible."))
    assert "strategy call" in said(say(c, "Yes, that is me."))
    assert c.fields["qualified"] == "yes" and c.fields["budget_usd_month"] == 2000 and c.fields["timeline_months"] == 0


def test_inbound_also_takes_the_name_and_the_business():
    c = started("inbound")
    assert "first and last name" in said(say(c, "I run a roofing company and want more leads."))
    assert "name of your business" in said(say(c, "Devon Reed."))
    assert "in a month" in said(say(c, "Reed Roofing."))
    assert (c.name, c.company) == ("Devon Reed", "Reed Roofing")


@pytest.mark.parametrize("answers, why", [
    (("We want more leads.", "About three hundred dollars.", "Next month.", "Yes."), "budget"),
    (("We want more leads.", "Two thousand.", "Maybe next year.", "Yes."), "not start"),
    (("We want more leads.", "Two thousand.", "Next month.", "No, my boss does.", "No, they cannot."), "decides"),
    (("Nothing really.",), "no need"),
])
def test_a_lead_that_does_not_fit_is_offered_the_guide_and_no_strategy_call(answers, why):
    c = started()
    say(c, "Sure.")
    actions = say(c, *answers)
    assert c.state == sc.NURTURE and c.fields["qualified"] == "no" and why in c.fields["qualified_why"]
    assert "strategy call is not the right step" in said(actions)


def test_a_lead_that_is_not_ready_gets_the_guide_by_email_and_is_filed_as_not_qualified():
    c = started()
    say(c, "Sure.", "We want more leads.", "Nothing, we have no budget.", "Next month.", "Yes.")
    say(c, "Yes please.", "maria at example dot com")
    assert only(say(c, "Yes, that is right."), sc.SendInfo) == sc.SendInfo("maria@example.com", "nurture")
    c.on_info_sent(True)
    assert c.outcome().disposition == "not_qualified"


def test_not_sure_is_kept_as_unsure_and_does_not_disqualify():
    c = started()
    say(c, "Sure.", "Not sure yet.", "No idea.", "It depends.", "Not sure.")
    assert c.state == sc.OFFER and c.fields["budget_usd_month"] == "unsure"


# ---- the five objections, both ways


@pytest.mark.parametrize("topic, heard", [
    ("price", "How much do you charge?"), ("price", "That is too expensive for us."), ("price", "We cannot afford that."),
    ("not_interested", "I am not interested."), ("not_interested", "No thank you, we are all set."),
    ("send_info", "Can you just send me some information?"), ("send_info", "Just email me instead."),
    ("have_someone", "We already have an agency."), ("have_someone", "Someone already handles that for us."),
    ("bad_time", "This is not a good time."), ("bad_time", "I am with a customer."),
])
def test_each_objection_is_recognised(topic, heard):
    assert intents.objection(heard) == topic


@pytest.mark.parametrize("heard", [
    "The price is not a problem.", "It is not too expensive.", "We do not have an agency.", "We used to use an agency.", "Not a bad time at all.",
    "Did you send the confirmation?", "I am interested.", "We are not interested in waiting, we want to start now.", "Yes, that works.",
])
def test_what_only_sounds_like_an_objection_is_not_one(heard):
    assert intents.objection(heard) == ""


@pytest.mark.parametrize("direction", DIRECTIONS)
def test_price_is_answered_and_the_open_question_is_asked_again(direction):
    c = at_offer(direction)
    actions = say(c, "How much do you charge?")
    assert "monthly fee depends" in said(actions) and "strategy call" in said(actions)
    assert c.state == sc.OFFER and c.fields["objections"] == ["price"]


@pytest.mark.parametrize("direction", DIRECTIONS)
def test_price_asked_a_third_time_goes_to_a_person(direction):
    c = at_offer(direction)
    actions = say(c, "How much is it?", "But what does it cost?", "What is the price?")
    assert only(actions, sc.Handoff)


@pytest.mark.parametrize("direction", DIRECTIONS)
@pytest.mark.parametrize("heard, answer", [("We already have an agency.", "second look"), ("I am not interested.", "Most owners")])
def test_have_someone_and_not_interested_get_one_answer_then_are_believed(direction, heard, answer):
    c = started(direction)
    say(c, "Sure." if direction == "outbound" else "I want more leads.")
    first = say(c, heard)
    assert answer in said(first) or "cost per lead" in said(first)
    assert c.state != cv.DONE
    again = say(c, heard)
    assert c.outcome().disposition == "not_interested" and any(isinstance(a, cv.Hangup) for a in again)


@pytest.mark.parametrize("direction", DIRECTIONS)
def test_send_me_information_takes_an_email_sends_it_and_carries_on(direction):
    c = at_offer(direction)
    assert "email address" in said(say(c, "Can you send me some information first?"))
    say(c, "devon at example dot com")
    assert only(say(c, "Yes."), sc.SendInfo) == sc.SendInfo("devon@example.com", "asked")
    actions = c.on_info_sent(True)
    assert "just sent it" in said(actions) and c.state == sc.OFFER
    say(c, "No thanks.")
    assert c.outcome().disposition == "info_sent"


@pytest.mark.parametrize("direction", DIRECTIONS)
def test_bad_time_asks_when_and_records_the_callback(direction):
    c = started(direction)
    actions = say(c, "This is not a good time.")
    assert "call you back" in said(actions)
    say(c, "Tomorrow at two in the afternoon.")
    assert c.outcome().disposition == "callback" and c.outcome().callback_at == NOW.replace(day=5, hour=14)


def test_a_no_to_the_call_is_asked_once_more_then_accepted():
    c = at_offer()
    assert "cost per lead" in said(say(c, "No."))
    say(c, "No.")
    assert c.outcome().disposition == "not_interested"


# ---- times, email, booking


@pytest.mark.parametrize("direction", DIRECTIONS)
def test_yes_reads_the_calendar_offers_two_times_and_books_the_one_chosen(direction):
    c = at_offer(direction)
    assert only(say(c, "Yes, that would be great."), sc.FindSlots) == sc.FindSlots(None, False)
    offer = said(c.on_slots(SLOTS))
    assert "tomorrow at 10 AM" in offer.replace("Tuesday", "tomorrow") and "or" in offer
    assert "email address" in said(say(c, "The first one."))
    say(c, "sam dot reed at example dot com")
    assert only(say(c, "Yes, that is right."), sc.BookSlot) == sc.BookSlot(SLOTS[0])
    done = c.on_booked("appt1", SLOTS[0], emailed=True)
    assert "confirmation" in said(done) and c.outcome().disposition == "booked" and c.email == "sam.reed@example.com"


def test_a_named_clock_time_that_is_free_is_booked_without_asking_again():
    c = at_offer()
    wanted = NOW.replace(day=7, hour=15, minute=0)
    assert only(say(c, "Thursday at three in the afternoon would be good."), sc.FindSlots) == sc.FindSlots(wanted, True)
    c.on_slots([wanted], wanted)
    assert c.chosen == wanted and c.state == sc.EMAIL


def test_a_day_without_a_time_is_offered_times_not_booked():
    c = at_offer()
    wish = only(say(c, "How about Thursday?"), sc.FindSlots)
    assert not wish.exact
    c.on_slots([NOW.replace(day=7, hour=9), NOW.replace(day=7, hour=10)], wish.preferred)
    assert c.state == sc.SLOT and c.chosen is None


def test_a_caller_with_no_email_is_still_booked():
    c = at_slot()
    say(c, "The second one.")
    assert only(say(c, "I do not have email."), sc.BookSlot) == sc.BookSlot(SLOTS[1])
    assert "send you the details" in said(c.on_booked("appt2", SLOTS[1], emailed=False))


def test_a_time_taken_while_they_talked_is_looked_for_again():
    c = at_slot()
    say(c, "The first one.", "maria at example dot com", "Yes.")
    actions = c.on_book_failed(taken=True)
    assert "just taken" in said(actions) and only(actions, sc.FindSlots)


@pytest.mark.parametrize("failure", ["on_calendar_error", "no_slots"])
def test_a_calendar_that_cannot_be_read_is_admitted_and_left_for_a_person(failure):
    c = at_offer()
    say(c, "Yes.")
    actions = c.on_calendar_error() if failure == "on_calendar_error" else c.on_slots([])
    assert "cannot reach the calendar" in said(actions) and c.outcome().disposition == "booking_failed"


# ---- a returning caller, a person, not being called


def returning(**kw):
    held = {"id": "appt1", "start": (NOW + timedelta(days=2)).isoformat()}
    return started("inbound", known={"name": "Maria Lopez", "company": "Harbor Dental", "email": "maria@example.com", "booking": held}, **kw)


def test_a_returning_caller_is_greeted_by_name_and_told_their_time():
    c = make("inbound", name="Maria Lopez", known={"booking": {"id": "a", "start": (NOW + timedelta(days=2)).isoformat()}})
    text = said(c.opening())
    assert "Welcome back, Maria" in text and "I have you down for" in text


def test_moving_books_the_new_time_before_cancelling_the_old_one():
    c = returning()
    only(say(c, "Can we move it to a different time?"), sc.FindSlots)
    c.on_slots(SLOTS)
    assert only(say(c, "The second one."), sc.BookSlot)
    done = c.on_booked("appt2", SLOTS[1], emailed=True)
    assert only(done, sc.CancelBooking).booking_id == "appt1" and c.outcome().disposition == "rescheduled"


def test_cancelling_and_keeping():
    c = returning()
    assert only(say(c, "I need to cancel."), sc.CancelBooking).booking_id == "appt1"
    c.on_cancelled(True)
    assert c.outcome().disposition == "cancelled"
    c = returning()
    say(c, "No, keep it.")
    assert c.outcome().disposition == "kept"


@pytest.mark.parametrize("direction", DIRECTIONS)
def test_asking_for_a_person_transfers_and_the_call_is_not_hung_up(direction):
    c = started(direction)
    assert only(say(c, "Can I talk to a real person, please?"), sc.Handoff)
    assert c.on_handoff(True) == [] and c.outcome().disposition == "handed_off" and c.state == cv.DONE


def test_outside_desk_hours_or_with_nobody_free_a_callback_is_taken():
    c = started("inbound", desk_open=lambda: False)
    actions = say(c, "Can I talk to a person?")
    assert "not at the desk" in said(actions) and not [a for a in actions if isinstance(a, sc.Handoff)]
    c = started("inbound")
    say(c, "Transfer me.")
    assert "Nobody is free" in said(c.on_handoff(False)) and c.state == cv.CALLBACK_WHEN


@pytest.mark.parametrize("direction", DIRECTIONS)
def test_do_not_call_is_honoured_from_the_offer(direction):
    c = at_offer(direction)
    actions = say(c, "Please take me off your list.")
    assert any(isinstance(a, cv.MarkDoNotCall) for a in actions) and c.outcome().asked_not_to_call


def test_a_question_about_the_agency_is_answered_from_what_it_was_told():
    c = started("inbound", lookup=lambda q: "Yes, we work with dental practices." if "dentist" in q else None)
    assert "dental practices" in said(say(c, "Do you work with dentists?"))
    assert "not a person" in said(say(c, "Is this a robot?"))
    assert "do not have that to hand" in said(say(c, "Do you sponsor football teams?"))


def test_a_caller_who_goes_quiet_after_being_booked_stays_booked():
    c = at_slot()
    say(c, "The first one.", "maria at example dot com", "Yes.")
    c.booking = {"id": "x", "start": SLOTS[0]}
    assert c._if_cut_off() == "booked"

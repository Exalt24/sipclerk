"""The optional local model that reads what the setter's rules cannot: when it is asked, what each label may do, and that the rules stay in charge.

The model is a stand-in here, so the whole file runs without Ollama except the last test, which asks the real model and is skipped where it is not
installed. `scripts/setter_reader_check.py` measures the real model over a longer list.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest
from test_setter_calls import MONDAY, PORTS, pair, start_listening
from test_setter_conversation import SLOTS, make, only, said, say, started

from sipclerk.outbound import conversation as cv
from sipclerk.setter import agent, app, intents
from sipclerk.setter import conversation as sc
from sipclerk.setter.standin import callers
from sipclerk.voice import llm as llm_module
from sipclerk.voice.llm import Llm

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from setter_reader_check import CASES, at, missed  # noqa: E402


def stand_in(labels: dict[str, str], seen: list | None = None) -> Llm:
    """A model that answers with the label listed for the caller's sentence, and "unclear" for any other."""
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/generate":  # loading the model
            return httpx.Response(200, json={"done": True})
        body = json.loads(request.content)
        if seen is not None:
            seen.append((body, request.extensions["timeout"]))
        reply = body["messages"][1]["content"].split("Caller replied: ", 1)[1]
        return httpx.Response(200, json={"message": {"content": json.dumps({"label": labels.get(reply, "unclear")})}})

    llm = Llm(model="stand-in", timeout_s=2.0)
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://ollama.test")
    return llm


def tools(llm: Llm, conversation) -> agent.Tools:
    return agent.Tools(calendar=None, mailer=None, information=[], business="Fernway Growth", booking={}, call_key="k",
                       conversation=conversation, reader=llm)


async def hear(c, reading: agent.Tools, text: str) -> list:
    """What the agent does with one sentence: ask the model when the conversation says so, then go on."""
    actions = c.on_text(text)
    while asked := next((a for a in actions if isinstance(a, sc.ReadReply)), None):
        actions = c.on_reading(await reading.read(asked))
    return actions


def test_every_label_a_question_allows_is_explained_to_the_model():
    assert {label for labels in sc.LABELS.values() for label in labels} == set(intents.MEANINGS)


@pytest.mark.parametrize(("state", "text", "right"), CASES)
def test_the_model_is_only_asked_when_it_is_on_and_the_rules_cannot_read(state, text, right):
    assert not any(isinstance(a, sc.ReadReply) for a in at(state, reader=False).on_text(text)), "off means off"
    asked = missed(state, text)
    assert asked is None or bool(asked.asks) == intents.looks_like_question(text), "stored answers are offered for questions only"
    if asked is not None:
        assert asked.labels == sc.LABELS[state] and right <= set(asked.labels) and asked.reply == text


def test_most_of_the_hard_sentences_really_are_ones_the_rules_cannot_read():
    assert sum(missed(state, text) is not None for state, text, _ in CASES) >= len(CASES) - 2


@pytest.mark.parametrize("text", ["About two thousand dollars a month.", "How much do you charge?", "Please stop calling me.",
                                  "Can I talk to a real person?", "Send me some information first."])
def test_what_the_rules_read_never_goes_to_the_model(text):
    c = at("budget", reader=True)
    assert not any(isinstance(a, sc.ReadReply) for a in c.on_text(text))


HARD_CALL = {"Go on then, shoot.": "yes", "The phone has gone very quiet.": "answer", "Not a single cent right now.": "nothing"}
HARD_LINES = ("Go on then, shoot.", "The phone has gone very quiet.", "Two thousand dollars a month.", "The sooner the better.",
              "Buck stops here.", "Fire away.")
HARD_LABELS = {"Go on then, shoot.": "yes", "The sooner the better.": "now", "Buck stops here.": "yes", "Fire away.": "yes",
               "Let us do the sooner of the two.": "first", "Spot on.": "yes"}


async def test_a_call_in_the_callers_own_words_reaches_a_booking_only_with_the_model():
    plain = started()
    for line in HARD_LINES:
        plain.on_text(line)
        if plain.done:
            break
    assert plain.state not in (sc.OFFER, sc.SLOT, sc.BUSY), "the rules alone must not get this far, or this test proves nothing"

    c = started(reader=True)
    reading = tools(stand_in(HARD_LABELS), c)
    for line in HARD_LINES:
        actions = await hear(c, reading, line)
    only(actions, sc.FindSlots)
    assert (c.fields["need"], c.fields["budget_usd_month"], c.fields["timeline_months"], c.fields["decision_maker"]) == (
        "The phone has gone very quiet", 2000, 0, "yes")
    c.on_slots(SLOTS)
    c.email = "maria@example.com"
    actions = await hear(c, reading, "Let us do the sooner of the two.")
    assert c.state == sc.SLOT and "Does that work for you?" in said(actions), "a time read by a model is said back before it is booked"
    only(await hear(c, reading, "Spot on."), sc.BookSlot)
    assert c.chosen == SLOTS[0]


@pytest.mark.parametrize("state", sorted(sc.LABELS))
def test_no_reading_can_cancel_pick_a_time_or_break_a_state(state):
    for label in sorted(intents.MEANINGS):  # every label, whether or not this question offers it
        c = at(state, reader=True)
        c.state, c._heard, c._pending, c.chosen = sc.BUSY, "hmm", (state, lambda: []), SLOTS[1]
        actions = c.on_reading(label)
        assert not any(isinstance(a, sc.CancelBooking) for a in actions), f"{label}: only a sentence the rules read cancels"
        booked = [a.start for a in actions if isinstance(a, sc.BookSlot)]
        # the email step of a booking finishes it: the time in it was settled before, never by this reading
        assert not booked or (booked == [SLOTS[1]] and state in (sc.EMAIL, sc.EMAIL_CHECK)), f"{label}: booked a time"
        waiting = any(isinstance(a, (sc.FindSlots, sc.SendInfo, sc.BookSlot)) for a in actions)
        assert c.state != sc.BUSY or waiting, f"{label}: left waiting for nothing"


def test_a_summary_quotes_a_need_that_is_the_callers_own_sentence():
    assert intents.need_sentence("more leads and bookings, website") == "Wants more leads and bookings, website."
    assert intents.need_sentence("the chairs are half empty") == 'In their words: "the chairs are half empty".'


async def test_a_question_the_text_index_missed_is_answered_from_the_stored_answers():
    seen: list = []
    c = at("budget", reader=True)
    text = "Am I going to be locked in if I sign up with you?"
    asked = only(c.on_text(text), sc.ReadReply)
    contract = next(label for label, ask in asked.asks if ask.startswith("Is there a long contract"))
    assert await tools(stand_in({text: contract}, seen), c).read(asked) == contract
    assert seen[0][0]["format"]["properties"]["label"]["enum"][-1] == "unclear"
    answer = said(c.on_reading(contract))
    assert answer.startswith("The first term is three months") and answer.endswith(c.line("ask_budget")) and c.state == sc.BUDGET


def test_what_a_label_does():
    c = at("budget", reader=True)
    asked = only(c.on_text("That is more than we could ever swing."), sc.ReadReply)
    assert c.state == sc.BUSY and asked.question == c.line("ask_budget")
    assert c.line("objection_price") in said(c.on_reading("price")) and c.state == sc.BUDGET

    c = at("opening", reader=True)
    only(c.on_text("Lose this number, pal."), sc.ReadReply)
    only(c.on_reading("do_not_call"), cv.MarkDoNotCall)
    assert c.asked_not_to_call and c.disposition == "do_not_call"

    c = at("existing", reader=True)
    only(c.on_text("Something came up and I will not be able to make it at all."), sc.ReadReply)
    only(c.on_reading("cancel"), sc.Handoff)  # a person confirms a cancellation the rules did not hear


@pytest.mark.parametrize("label", [None, "unclear", "cancel", "first", "not a label"])
def test_no_usable_reading_leaves_it_to_the_rules(label):
    ruled = at("budget", reader=False)
    expected = said(ruled.on_text("Well, you know how it is."))
    c = at("budget", reader=True)
    only(c.on_text("Well, you know how it is."), sc.ReadReply)
    assert said(c.on_reading(label)) == expected and c.state == sc.BUDGET and c._misses == ruled._misses == 1


def test_a_hang_up_while_the_model_is_reading_is_filed_from_where_the_call_was():
    c = at("slot", reader=True)
    c.chosen = SLOTS[0]
    only(c.on_text("Hmm, the thing is."), sc.ReadReply)
    c.on_hangup()
    assert c.disposition == "callback"


@pytest.mark.parametrize(("text", "answer"), [("Why not.", "yes"), ("Why not, let us see it.", "yes"), ("Yeah, why not.", "yes"),
                                              ("Why not today?", "no"), ("Not really, why not ask someone else.", "no")])
def test_why_not_is_agreement(text, answer):
    assert intents.yes_no(text) == answer


async def test_the_model_is_given_only_that_questions_labels_and_the_whole_time_limit():
    seen: list = []
    c = make(reader=True)
    llm = stand_in({}, seen)
    llm.timeout_s = 90.0
    labels = sc.LABELS[sc.TIMELINE]
    await tools(llm, c).read(sc.ReadReply("When would you like to get started?", "Soonish.", labels))
    (body, timeout), = seen
    assert body["format"]["properties"]["label"]["enum"] == list(labels) and body["think"] is False
    # the HTTP client's own limit is 5 s, and Ollama abandons a model load when the request goes away
    assert timeout["read"] == 90.0
    assert c.state == cv.HELLO


@pytest.mark.parametrize("content", ['{"label": "cancel"}', '{"label": 3}', "[1]", "not json"])
async def test_an_answer_outside_the_list_is_no_answer(content):
    llm = Llm(timeout_s=2.0)
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"message": {"content": content}})),
                                    base_url="http://ollama.test")
    assert await llm.classify_reply("q", "r", {"yes": "agree", "no": "decline"}) is None


async def test_a_whole_call_in_the_callers_own_words_is_booked_with_the_model_on(tmp_path, monkeypatch):
    """The wiring from the option to the booking: real SIP, RTP and voice activity detection, with the speech models and Ollama replaced."""
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("SIPCLERK_SMTP_HOST", raising=False)
    labels = {"The sooner the better.": "now", "Buck stops here.": "yes", "Go on then, shoot.": "yes",
              "Let us do the sooner of the two.": "first", "Spot on.": "yes"}
    seen: list = []
    ears, people = pair()
    async with app.running(data_dir=tmp_path, clock=MONDAY, models=ears, people_models=people, ports=PORTS, dashboard=False,
                           reader=stand_in(labels, seen)) as line:
        start_listening(ears, people)
        number = "+13125550233"
        await asyncio.wait_for(line.ring_in(number, callers.CALLERS[number]), 150)
        call = line.setter.records[-1]
        assert call["disposition"] == "booked", call["transcript"]
        assert call["email"] == "info@example.com" and call["fields"]["timeline_months"] == 0 and len(seen) >= 6
        assert "language model, on a reply the rules could not read: first" in call["actions"]


async def test_loading_the_model_asks_for_no_answer_and_waits_for_it():
    asked: list = []

    def take(request: httpx.Request) -> httpx.Response:
        asked.append((request.url.path, json.loads(request.content), request.extensions["timeout"]["read"]))
        return httpx.Response(200 if len(asked) == 1 else 404, json={})

    llm = Llm(model="stand-in")
    llm._client = httpx.AsyncClient(transport=httpx.MockTransport(take), base_url="http://ollama.test")
    assert await llm.load() is True and await llm.load() is False
    assert asked[0] == ("/api/generate", {"model": "stand-in", "keep_alive": "30m"}, 90.0)
    await llm.close()
    assert await Llm(fail=True).load() is False


def installed() -> bool:
    try:
        models = httpx.get(f"{llm_module.OLLAMA_URL}/api/tags", timeout=1.0).json()["models"]
    except (httpx.HTTPError, ValueError, KeyError):
        return False
    return any(m["name"] == llm_module.MODEL for m in models)


@pytest.mark.skipif(not installed(), reason="needs Ollama with the model pulled")
async def test_the_real_model_reads_plain_sentences_the_rules_miss():
    llm = Llm(timeout_s=180.0)  # the first request loads the model
    read = {}
    for state, text in (("budget", "Not a single cent right now."), ("timeline", "The sooner the better."), ("email_check", "Spot on."),
                        ("existing", "Can we push it back a bit?"), ("offer", "Could you drop me a line so I can look it over?")):
        asked = missed(state, text)
        read[text] = await llm.classify_reply(asked.question, asked.reply, {k: intents.MEANINGS[k] for k in asked.labels})
    await llm.close()
    assert list(read.values()) == ["nothing", "now", "yes", "move", "send_info"], read

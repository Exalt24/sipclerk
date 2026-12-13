"""After hours: with the office closed the line takes the intake, says a person will call back, and files a callback due at the next opening.

The clock is a `ManualClock` the tests set and move by hand. The expected openings are worked out here by hand from the United States rule (daylight time
starts at 02:00 standard time on the second Sunday of March and ends at 02:00 daylight time on the first Sunday of November), so nothing is shared with the
code under test. The daylight saving cases: the night the clocks go back, the night before they go forward, an opening the spring change skips, and an
opening the autumn change repeats.
"""
from datetime import datetime, timedelta

import pytest

from sipclerk import qa_fixtures
from sipclerk.after_hours_demo import ManualClock
from sipclerk.intake import lines
from sipclerk.intake.machine import IntakeMachine, Say, StartTransfer
from sipclerk.tenants import Hours
from voice_scripts.scenarios import BY_NAME

from conftest import AFTER_HOURS, IN_HOURS


def spoken(actions):
    return [a.text for a in actions if isinstance(a, Say)]


def begin(firm, at, **kw):
    clock = ManualClock(at)
    m = IntakeMachine(firm, "c1", "+14155550142", at, now_fn=clock, **kw)
    m.begin()
    return m, clock


def due(m):
    return [t for t in m.tasks if t.get("due_at")]


# ---- the next opening, by hand

LA_FIRM = ("ashgrovepell", "mon-fri 09:00 in Los Angeles")
OPENINGS = [
    # (firm, the moment of the call in UTC, the next opening in UTC, why)
    ("ashgrovepell", datetime(2026, 11, 1, 3, 0), datetime(2026, 11, 2, 17, 0), "Saturday 20:00 PDT, the clocks go back that night: Monday 09:00 is PST, UTC-8"),
    ("ashgrovepell", datetime(2026, 3, 8, 7, 0), datetime(2026, 3, 9, 16, 0), "Saturday 23:00 PST, the clocks go forward that night: Monday 09:00 is PDT, UTC-7"),
    ("ashgrovepell", datetime(2026, 3, 8, 20, 0), datetime(2026, 3, 9, 16, 0), "Sunday 13:00 PDT, the day of the change itself"),
    ("ashgrovepell", datetime(2026, 11, 1, 20, 0), datetime(2026, 11, 2, 17, 0), "Sunday 12:00 PST, the day the clocks went back"),
    ("ashgrovepell", datetime(2026, 10, 28, 15, 59), datetime(2026, 10, 28, 16, 0), "Wednesday 08:59 PDT, a minute before it opens"),
    ("ashgrovepell", datetime(2026, 10, 28, 16, 0), datetime(2026, 10, 29, 16, 0), "Wednesday 09:00 PDT exactly: it is open, so the next opening is tomorrow's"),
    ("ashgrovepell", datetime(2026, 10, 31, 0, 0), datetime(2026, 11, 2, 17, 0), "Friday 17:00 PDT exactly: closed, the weekend is skipped, and the clocks have changed by Monday"),
    ("tidewaterquint", datetime(2026, 10, 30, 22, 0), datetime(2026, 10, 31, 13, 0), "Friday 18:00 EDT: Saturday 09:00 is open for this firm"),
    ("tidewaterquint", datetime(2026, 10, 31, 17, 0), datetime(2026, 11, 2, 13, 0), "Saturday 13:00 EDT: closed until Monday 08:00, which is EST after the change"),
    ("tidewaterquint", datetime(2026, 11, 3, 5, 0), datetime(2026, 11, 3, 13, 0), "Tuesday 00:00 EST: opens at 08:00 EST the same day"),
]


@pytest.mark.parametrize("firm_id,call,opens,why", OPENINGS)
def test_the_next_opening_is_the_firms_wall_clock_turned_into_utc_for_that_date(registry, firm_id, call, opens, why):
    assert registry.by_id(firm_id).config.hours.next_open(call) == opens, why


def test_an_office_with_no_hours_has_no_next_opening():
    assert Hours(timezone="America/Chicago", weekly={}).next_open(datetime(2026, 1, 5, 12, 0)) is None


def test_an_opening_the_spring_change_skips_opens_at_the_first_moment_after_the_gap():
    h = Hours(timezone="America/Los_Angeles", weekly={"sun": ("02:30", "05:00")})
    # Sunday 2026-03-08: 02:00 PST becomes 03:00 PDT at 10:00 UTC, so 02:30 never shows on the wall clock
    assert h.next_open(datetime(2026, 3, 8, 8, 0)) == datetime(2026, 3, 8, 10, 0)


def test_an_opening_the_autumn_change_repeats_is_taken_at_its_next_pass():
    h = Hours(timezone="America/Los_Angeles", weekly={"sun": ("01:30", "05:00")})
    # Sunday 2026-11-01: 01:30 PDT is 08:30 UTC and 01:30 PST is 09:30 UTC
    assert h.next_open(datetime(2026, 11, 1, 7, 0)) == datetime(2026, 11, 1, 8, 30)
    assert h.next_open(datetime(2026, 11, 1, 9, 10)) == datetime(2026, 11, 1, 9, 30)  # the caller rings in the repeated hour, before the second pass
    assert h.next_open(datetime(2026, 11, 1, 9, 30)) == datetime(2026, 11, 8, 9, 30)  # the next Sunday, all standard time


def test_next_open_agrees_with_is_open_minute_by_minute_around_every_clock_change_in_two_years(registry):
    """Whenever the office is closed, the next opening is later than now, the office is open at it, and it was closed the minute before."""
    changes = [datetime(2026, 3, 8, 10, 0), datetime(2026, 11, 1, 9, 0), datetime(2027, 3, 14, 10, 0), datetime(2027, 11, 7, 9, 0)]
    for firm in registry.all:
        cfg = firm.config
        for change in changes:
            t = change - timedelta(hours=40)
            while t < change + timedelta(hours=40):
                if not cfg.is_open(t):
                    n = cfg.hours.next_open(t)
                    assert n > t and cfg.is_open(n) and not cfg.is_open(n - timedelta(minutes=1)), (cfg.tenant_id, t, n)
                t += timedelta(minutes=1)


def test_next_open_agrees_with_is_open_every_ten_minutes_over_two_years(registry):
    for firm in registry.all:
        cfg = firm.config
        t = datetime(2026, 1, 1)
        while t < datetime(2028, 1, 1):
            if not cfg.is_open(t):
                n = cfg.hours.next_open(t)
                assert n > t and cfg.is_open(n) and not cfg.is_open(n - timedelta(minutes=1)), (cfg.tenant_id, t, n)
            t += timedelta(minutes=10)


# ---- what the line does with the office closed

def test_a_complete_intake_after_hours_ends_on_the_opening_time_and_files_a_callback_due_then(ashgrove):
    rec, transcript, _ = qa_fixtures.play_scripted(ashgrove, BY_NAME["after_hours"], AFTER_HOURS)
    agent = [t["text"] for t in transcript if t["speaker"] == "AGENT"]
    assert ashgrove.config.after_hours_message in agent  # the notice, near the start
    assert agent[-1] == lines.say("en", "after_hours_closing", when="Monday at 9:00 AM")
    assert rec["in_hours"] is False and rec["outcome"] == "intake_complete" and rec["transfer"] == {"attempted": False}
    kinds = {t["kind"]: t for t in rec["tasks"]}
    assert set(kinds) == {"follow_up", "callback"}
    for t in kinds.values():
        assert t["due_at"] == "2026-11-02T17:00:00Z" and t["due_local"] == "2026-11-02T09:00:00-08:00"
    assert rec["after_hours"] == {"next_open_utc": "2026-11-02T17:00:00Z", "next_open_local": "2026-11-02T09:00:00-08:00", "timezone": "America/Los_Angeles"}


def test_an_intake_in_office_hours_is_unchanged_no_due_time_and_the_firms_own_closing(ashgrove):
    rec, transcript, _ = qa_fixtures.play_scripted(ashgrove, BY_NAME["normal_intake"], IN_HOURS)
    assert transcript[-1]["text"] == ashgrove.config.closing
    assert [t["kind"] for t in rec["tasks"]] == ["follow_up"] and not any("due_at" in t for t in rec["tasks"]) and rec["after_hours"] == {}


def test_the_closed_line_never_offers_a_person_even_when_the_caller_asks_for_one(ashgrove):
    m, _ = begin(ashgrove, AFTER_HOURS)
    m.handle_text("Yes, that is fine.")
    acts = m.handle_text("I want to talk to a person please.")
    said = spoken(acts)
    assert not any(isinstance(a, StartTransfer) for a in acts)
    assert ashgrove.config.transfer.announce not in said
    assert said == [lines.say("en", "after_hours_closing", when="Monday at 9:00 AM")]
    assert m.outcome == "callback_requested" and due(m)[0]["due_at"] == "2026-11-02T17:00:00Z"


def test_a_danger_after_hours_still_says_911_and_leaves_a_callback(ashgrove):
    m, _ = begin(ashgrove, AFTER_HOURS)
    m.handle_text("Yes, that is fine.")
    said = spoken(m.handle_text("My father is not breathing"))
    assert said[0] == lines.EN["danger"] and "connect you" not in " ".join(said) and due(m)


def test_a_caller_who_goes_silent_after_hours_leaves_a_callback_due_at_the_opening(ashgrove):
    m, _ = begin(ashgrove, AFTER_HOURS)
    for _ in range(3):
        m.on_silence_timeout()
    assert m.outcome == "abandoned_silent" and due(m)[0]["kind"] == "callback" and due(m)[0]["due_at"] == "2026-11-02T17:00:00Z"


def test_a_caller_who_hangs_up_after_hours_leaves_a_callback_due_at_the_opening(ashgrove):
    m, _ = begin(ashgrove, AFTER_HOURS)
    m.on_caller_hangup()
    assert m.outcome == "caller_hung_up" and due(m)[0]["due_at"] == "2026-11-02T17:00:00Z"


def test_a_decline_after_hours_has_no_callback_due(ashgrove):
    rec, _, _ = qa_fixtures.play_scripted(ashgrove, BY_NAME["unsupported_practice_area"], AFTER_HOURS)
    assert rec["outcome"] == "declined_out_of_scope" and not any("due_at" in t for t in rec["tasks"])


def test_the_dutch_firm_is_told_in_dutch(registry):
    from pathlib import Path

    from sipclerk.tenants import load_file

    firm = load_file(Path(__file__).resolve().parent.parent / "tenants" / "nl" / "vandijkvos.yaml")
    m, _ = begin(firm, AFTER_HOURS)  # Sunday 04:00 in Amsterdam; the office opens Monday 08:30 CET, 07:30 UTC
    acts = m.handle_text("Mijn vader is bewusteloos")
    assert spoken(acts) == [lines.NL["danger"], lines.say("nl", "after_hours_closing", when="maandag om 08:30 uur")]
    assert m.outcome == "callback_requested" and due(m)[0]["due_at"] == "2026-11-02T07:30:00Z"


# ---- a clock moved by hand

def test_a_call_placed_before_the_opening_and_one_after_it_are_handled_by_the_hours_of_their_own_moment(ashgrove):
    clock = ManualClock(datetime(2026, 10, 28, 15, 59))  # Wednesday 08:59 in Los Angeles
    first = IntakeMachine(ashgrove, "a", "+14155550101", clock(), now_fn=clock)
    first.begin()
    assert not first.in_hours
    clock.advance(minutes=2)  # 09:01
    second = IntakeMachine(ashgrove, "b", "+14155550102", clock(), now_fn=clock)
    second.begin()
    assert second.in_hours
    second.handle_text("Yes, that is fine.")
    assert any(isinstance(a, StartTransfer) for a in second.handle_text("I want to talk to a person please."))


def test_a_call_that_is_still_going_when_the_office_closes_is_not_offered_a_person(ashgrove):
    m, clock = begin(ashgrove, datetime(2026, 10, 30, 23, 58))  # Friday 16:58 PDT
    assert m.in_hours
    m.handle_text("Yes, that is fine.")
    clock.advance(minutes=4)  # 17:02: closed
    acts = m.handle_text("I want to talk to a person please.")
    assert not any(isinstance(a, StartTransfer) for a in acts)
    assert spoken(acts) == [lines.say("en", "after_hours_closing", when="Monday at 9:00 AM")]
    assert due(m)[0]["due_at"] == "2026-11-02T17:00:00Z"


def test_a_call_that_began_closed_and_is_still_going_when_the_office_opens_is_handed_to_a_person(ashgrove):
    m, clock = begin(ashgrove, datetime(2026, 10, 28, 15, 58))  # Wednesday 08:58 PDT
    assert not m.in_hours
    m.handle_text("Yes, that is fine.")
    clock.advance(minutes=3)  # 09:01
    acts = m.handle_text("I want to talk to a person please.")
    assert any(isinstance(a, StartTransfer) for a in acts) and not due(m)


def test_the_task_due_time_follows_the_clock_across_the_change_not_a_fixed_number_of_hours(ashgrove):
    """Two calls the same distance (63 hours) from a Monday 09:00 opening: the one that spans the November change is due an hour later on the UTC clock."""
    summer = IntakeMachine(ashgrove, "s", "+14155550101", datetime(2026, 10, 24, 2, 0)); summer.begin()  # Fri 19:00 PDT, no change before Monday
    winter = IntakeMachine(ashgrove, "w", "+14155550102", datetime(2026, 10, 31, 2, 0)); winter.begin()  # Fri Oct 30 19:00 PDT, change on Sunday
    summer._add_task("callback", "x"); winter._add_task("callback", "x")
    assert summer.tasks[0]["due_at"] == "2026-10-26T16:00:00Z" and winter.tasks[0]["due_at"] == "2026-11-02T17:00:00Z"


SCENARIOS_DRAWN = ["normal_intake", "normal_intake_second_firm", "existing_client_transfer", "legal_advice_repeated", "dtmf_zero_for_a_person",
                   "abandoned_silence", "unsupported_practice_area", "transfer_busy", "invalid_answers"]


@pytest.mark.parametrize("seed", range(8))
def test_property_every_call_at_a_random_moment_is_handled_by_the_hours_of_that_moment(registry, seed):
    """Random scripted calls at random minutes over two years (clock changes included). The rules: a call taken with the office closed never starts a transfer,
    never says the transfer line, and every callback or follow-up it files is due at exactly the firm's next opening, after the call; a call taken in hours files no due time."""
    import random

    rng = random.Random(seed)
    for _ in range(60):
        sc = BY_NAME[rng.choice(SCENARIOS_DRAWN)]
        firm = registry.by_did(sc.did)
        at = datetime(2026, 1, 1) + timedelta(minutes=rng.randrange(0, 60 * 24 * 730))
        rec, transcript, _ = qa_fixtures.play_scripted(firm, sc, at)
        cfg = firm.config
        agent = [t["text"] for t in transcript if t["speaker"] == "AGENT"]
        where = (seed, sc.name, at)
        if cfg.is_open(at):
            assert rec["in_hours"] and not any("due_at" in t for t in rec["tasks"]) and rec["after_hours"] == {}, where
            continue
        opens = cfg.hours.next_open(at)
        assert opens > at and not rec["in_hours"] and rec["transfer"].get("attempted") is not True, where
        assert cfg.transfer.announce not in agent, where
        for t in rec["tasks"]:
            if t["kind"] in ("callback", "follow_up"):
                assert t["due_at"] == opens.isoformat() + "Z", where
        assert rec["after_hours"]["next_open_utc"] == opens.isoformat() + "Z", where


def test_the_fixed_closed_moment_of_the_suite_gives_the_same_answer_as_a_moved_clock(ashgrove):
    a = IntakeMachine(ashgrove, "c", "+14155550101", AFTER_HOURS)
    b = IntakeMachine(ashgrove, "c", "+14155550101", AFTER_HOURS, now_fn=ManualClock(AFTER_HOURS))
    for m in (a, b):
        m.begin()
        m.handle_text("Yes, that is fine.")
        m.handle_text("I want to talk to a person please.")
    assert a.record() == b.record()

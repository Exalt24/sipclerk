"""The dialer's rules: who may be dialled, retries, callbacks, calling hours and the do-not-call list.

The last test runs many random campaigns and checks the rules as invariants over every dial, so two features crossing (a callback after the last
attempt, a number suppressed while a retry waits, a retry falling after closing time) are covered, not only one at a time.
"""
from __future__ import annotations

import random
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from sipclerk.outbound import leads as leadfile
from sipclerk.outbound import settings
from sipclerk.outbound.crm import Crm
from sipclerk.outbound.policy import (
    FINAL_DISPOSITIONS,
    RETRY_DISPOSITIONS,
    Lead,
    Policy,
    decide,
    is_open,
    next_open,
    next_wake,
    pick_next,
    started,
    why_not,
)

UTC = timezone.utc
POLICY = Policy()  # Chicago, 09:00 to 17:00, Monday to Friday
TUESDAY_10 = datetime(2026, 12, 29, 16, 0, tzinfo=UTC)  # 10:00 in Chicago
SATURDAY = datetime(2027, 1, 2, 18, 0, tzinfo=UTC)
PHONE = "+13125550111"


def lead(**kw) -> Lead:
    return replace(Lead(1, "Maria Lopez", "Harbor Dental", PHONE), **kw)


def test_a_number_on_the_do_not_call_list_is_never_dialled_whatever_its_status():
    for status in ("new", "retry", "callback"):
        assert why_not(POLICY, lead(status=status), {PHONE}, TUESDAY_10) == "on the do-not-call list"
        assert pick_next(POLICY, [lead(status=status)], {PHONE}, TUESDAY_10) is None
        assert next_wake(POLICY, [lead(status=status)], {PHONE}, TUESDAY_10) is None


@pytest.mark.parametrize("status", [*FINAL_DISPOSITIONS, "exhausted", "calling"])
def test_a_finished_or_running_lead_is_not_dialled_again(status):
    assert why_not(POLICY, lead(status=status), set(), TUESDAY_10) == f"status is {status}"


def test_nothing_is_dialled_outside_calling_hours():
    evening = datetime(2026, 12, 29, 23, 30, tzinfo=UTC)  # 17:30 in Chicago
    before = datetime(2026, 12, 29, 14, 59, tzinfo=UTC)  # 08:59
    for at in (evening, before, SATURDAY):
        assert why_not(POLICY, lead(), set(), at) == "outside calling hours"
    assert why_not(POLICY, lead(), set(), datetime(2026, 12, 29, 15, 0, tzinfo=UTC)) is None


def test_the_next_opening_skips_the_weekend():
    assert next_open(POLICY, SATURDAY) == datetime(2027, 1, 4, 15, 0, tzinfo=UTC)


def test_a_retry_waits_for_its_time():
    waiting = lead(status="retry", attempts=1, next_attempt_at=TUESDAY_10 + timedelta(minutes=5))
    assert why_not(POLICY, waiting, set(), TUESDAY_10) == "not due yet"
    assert why_not(POLICY, waiting, set(), TUESDAY_10 + timedelta(minutes=5)) is None


def test_attempts_run_out():
    assert why_not(POLICY, lead(status="retry", attempts=3), set(), TUESDAY_10) == "attempts used up"
    d = decide(POLICY, lead(attempts=3), "no_answer", TUESDAY_10)
    assert (d.status, d.next_attempt_at) == ("exhausted", None)


@pytest.mark.parametrize("disposition", RETRY_DISPOSITIONS)
def test_an_unfinished_call_is_retried_after_its_delay(disposition):
    d = decide(POLICY, lead(attempts=1), disposition, TUESDAY_10)
    assert d.status == "retry"
    assert d.next_attempt_at == next_open(POLICY, TUESDAY_10 + timedelta(seconds=POLICY.delay(disposition)))


@pytest.mark.parametrize("disposition", FINAL_DISPOSITIONS)
def test_an_answer_ends_the_lead(disposition):
    d = decide(POLICY, lead(attempts=1), disposition, TUESDAY_10)
    assert (d.status, d.next_attempt_at) == (disposition, None)


def test_asking_not_to_be_called_outranks_every_other_result():
    for disposition in (*RETRY_DISPOSITIONS, *FINAL_DISPOSITIONS, "callback"):
        d = decide(POLICY, lead(attempts=1), disposition, TUESDAY_10, asked_not_to_call=True,
                   callback_at=TUESDAY_10 + timedelta(days=1))
        assert (d.status, d.next_attempt_at) == ("do_not_call", None), disposition


def test_a_requested_callback_keeps_its_time_and_starts_the_attempts_again():
    wanted = TUESDAY_10 + timedelta(days=1, hours=4)  # Wednesday 14:00 local
    d = decide(POLICY, lead(attempts=3), "callback", TUESDAY_10, callback_at=wanted)
    assert (d.status, d.next_attempt_at, d.attempts) == ("callback", wanted, 0)
    assert why_not(POLICY, lead(status=d.status, attempts=d.attempts, next_attempt_at=wanted), set(), wanted) is None


def test_a_callback_asked_for_outside_hours_moves_to_the_next_opening():
    evening = datetime(2026, 12, 30, 2, 0, tzinfo=UTC)  # 20:00 Tuesday local
    d = decide(POLICY, lead(attempts=1), "callback", TUESDAY_10, callback_at=evening)
    assert d.next_attempt_at == datetime(2026, 12, 30, 15, 0, tzinfo=UTC)
    assert d.why == "moved into calling hours"


def test_a_callback_time_in_the_past_is_not_dialled_before_now():
    d = decide(POLICY, lead(attempts=1), "callback", TUESDAY_10, callback_at=TUESDAY_10 - timedelta(hours=1))
    assert d.next_attempt_at == TUESDAY_10


def test_due_callbacks_go_first_then_retries_then_new_leads_in_list_order():
    rows = [lead(id=1), lead(id=2, phone="+13125550112", status="retry", attempts=1, next_attempt_at=TUESDAY_10),
            lead(id=3, phone="+13125550113", status="callback", next_attempt_at=TUESDAY_10), lead(id=4, phone="+13125550114")]
    order = []
    while x := pick_next(POLICY, rows, set(), TUESDAY_10):
        order.append(x.id)
        rows = [r for r in rows if r.id != x.id]
    assert order == [3, 2, 1, 4]


def test_the_attempt_counts_from_the_moment_of_dialling():
    s = started(lead())
    assert (s.status, s.attempts) == ("calling", 1)


def test_a_run_that_died_mid_call_keeps_the_attempt_counted(tmp_path):
    crm = Crm(tmp_path / "c.sqlite")
    crm.add_upload(leadfile.parse_csv("name,company,phone\nA B,C,3125550111\n", dnc=set(), known=set()), TUESDAY_10)
    crm.save_started(started(crm.lead(1)), TUESDAY_10)
    crm.close()
    again = Crm(tmp_path / "c.sqlite").lead(1)
    assert (again.status, again.attempts) == ("retry", 1)


def test_suppressing_a_number_closes_the_lead_that_carries_it():
    crm = Crm()
    crm.add_upload(leadfile.parse_csv("name,company,phone\nA B,C,3125550111\n", dnc=set(), known=set()), TUESDAY_10)
    crm.add_dnc(PHONE, "asked", TUESDAY_10)
    assert crm.lead(1).status == "do_not_call" and crm.dnc() == {PHONE}


def test_the_upload_refuses_bad_rows_and_keeps_suppressed_numbers_undialled():
    text = ("Name,Company,Phone\nMaria,H,(312) 555-0111\nNo Phone,X,\nShort,X,555-12\nLetters,X,1-800-FLOWERS\n"
            "Again,H,+1 312 555 0111\nKnown,K,312-555-0112\nStop,S,312-555-0113\n")
    up = leadfile.parse_csv(text, dnc={"+13125550113"}, known={"+13125550112"})
    assert [(x.name, x.suppressed) for x in up.accepted] == [("Maria", False), ("Stop", True)]
    assert [r["reason"] for r in up.rejected] == ["not a phone number", "not a phone number", "not a phone number",
                                                  "the same number is higher up in the file", "already on the list"]
    crm = Crm()
    crm.add_upload(up, TUESDAY_10)
    assert [x.status for x in crm.leads()] == ["new", "do_not_call"]
    assert pick_next(POLICY, crm.leads(), {"+13125550113"}, TUESDAY_10).name == "Maria"


def test_the_campaign_file_carries_numbers_that_are_suppressed_from_the_start():
    listed = settings.load().do_not_call
    assert listed == ("+13125550118",)
    up = leadfile.parse_csv((settings.ROOT / "campaigns" / "sample_leads.csv").read_text(encoding="utf-8"), dnc=set(listed), known=set())
    assert [x.name for x in up.accepted if x.suppressed] == ["Nora Kim"]


def test_a_file_without_the_columns_is_refused():
    with pytest.raises(ValueError, match="columns"):
        leadfile.parse_csv("first,last\nA,B\n", dnc=set(), known=set())


def test_the_demo_delays_are_read_from_the_campaign_file_and_the_normal_ones_are_longer():
    normal, demo = settings.load(), settings.load(demo=True)
    assert normal.policy.delay("busy") > demo.policy.delay("busy")
    assert demo.demo_delays and not normal.demo_delays
    assert demo.policy.opens == normal.policy.opens


def test_the_calling_window_is_read_in_the_leads_own_zone():
    early = datetime(2026, 12, 29, 15, 30, tzinfo=UTC)  # 09:30 in Chicago, 07:30 in Los Angeles
    late = datetime(2026, 12, 29, 22, 30, tzinfo=UTC)  # 16:30 in Chicago, 17:30 in New York
    los_angeles, new_york = lead(phone="+14155550111"), lead(phone="+12125550111")
    assert why_not(POLICY, los_angeles, set(), early) == "outside calling hours"
    assert why_not(POLICY, new_york, set(), late) == "outside calling hours"
    assert why_not(POLICY, new_york, set(), datetime(2026, 12, 29, 14, 30, tzinfo=UTC)) is None  # 09:30 in New York
    assert next_wake(POLICY, [los_angeles], set(), early) == datetime(2026, 12, 29, 17, 0, tzinfo=UTC)
    d = decide(POLICY, replace(los_angeles, attempts=1), "busy", early)
    assert d.next_attempt_at == datetime(2026, 12, 29, 17, 0, tzinfo=UTC)


def test_a_zone_column_outranks_the_area_code_and_is_kept_in_the_crm(tmp_path):
    early = datetime(2026, 12, 29, 15, 30, tzinfo=UTC)
    up = leadfile.parse_csv("name,company,phone,Time Zone\nA,C,3125550111,america/los_angeles\nB,C,3125550112,\n"
                            "D,C,3125550113,EST\nE,C,3125550114,Pacific\n", dnc=set(), known=set())
    assert [r["reason"] for r in up.rejected] == ["unknown time zone", "unknown time zone"]
    crm = Crm(tmp_path / "c.sqlite")
    crm.add_upload(up, early)
    assert [x.tz for x in crm.leads()] == ["America/Los_Angeles", ""]
    assert [why_not(POLICY, x, set(), early) for x in crm.leads()] == ["outside calling hours", None]


def test_a_split_area_code_is_dialled_only_when_every_zone_it_covers_is_open():
    alaska = lead(phone="+19075550111")  # 907 covers Anchorage (UTC-9 in winter) and Adak (UTC-10)
    assert why_not(POLICY, alaska, set(), datetime(2026, 12, 29, 18, 30, tzinfo=UTC)) == "outside calling hours"
    assert why_not(POLICY, alaska, set(), datetime(2026, 12, 29, 19, 0, tzinfo=UTC)) is None
    one_hour = Policy(closes=POLICY.opens.replace(hour=10))  # the two zones share no minute of it
    assert next_wake(one_hour, [alaska], set(), TUESDAY_10) is None


def test_a_database_from_an_earlier_run_gains_the_zone_column(tmp_path):
    old = sqlite3.connect(tmp_path / "c.sqlite")
    old.execute("CREATE TABLE leads (id INTEGER PRIMARY KEY, name TEXT NOT NULL, company TEXT NOT NULL, phone TEXT NOT NULL UNIQUE, "
                "status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at TEXT, last_outcome TEXT NOT NULL DEFAULT '', "
                "note TEXT NOT NULL DEFAULT '', sheet_row INTEGER, updated_at TEXT NOT NULL)")
    old.commit()
    old.close()
    crm = Crm(tmp_path / "c.sqlite")
    crm.add_upload(leadfile.parse_csv("name,company,phone,tz\nA,C,3125550111,US/Pacific\n", dnc=set(), known=set()), TUESDAY_10)
    assert crm.lead(1).tz == "US/Pacific"


def test_a_row_without_consent_is_refused_with_the_reason():
    text = ("name,company,phone,Consent\nA,C,3125550111,yes\nB,C,3125550112,no\nD,C,3125550113, NO \nE,C,3125550114,\n"
            "F,C,3125550115,yes\nF2,C,312-555-0115,no\n")
    up = leadfile.parse_csv(text, dnc=set(), known=set())
    assert [x.name for x in up.accepted] == ["A"]
    assert [(r["name"], r["reason"]) for r in up.rejected] == [
        ("B", "consent is no"), ("D", "consent is no"), ("E", "consent is not yes"),
        ("F", "another row for this number says no consent"), ("F2", "consent is no")]


@pytest.mark.parametrize("seed", range(300))
def test_no_random_campaign_breaks_a_rule(seed):
    """Random leads, numbers that share a suppression, random outcomes and random gaps in time."""
    rng = random.Random(seed)
    policy = Policy(max_attempts=rng.randint(1, 4), retry_s=tuple((d, rng.choice([0, 45, 900, 30000])) for d in RETRY_DISPOSITIONS))
    rows = {i: Lead(i, f"P{i}", "C", f"+1312555{rng.randint(0, 6):04d}") for i in range(rng.randint(1, 8))}
    dnc: set[str] = {x.phone for x in rows.values() if rng.random() < 0.1}
    now = datetime(2026, 12, 25, 0, 0, tzinfo=UTC) + timedelta(minutes=rng.randint(0, 20000))
    since_callback = {i: 0 for i in rows}
    for _ in range(200):
        if rng.random() < 0.05 and rows:
            dnc.add(rng.choice(list(rows.values())).phone)  # someone asks on another call, or by mail
        x = pick_next(policy, list(rows.values()), dnc, now)
        if x is None:
            wake = next_wake(policy, list(rows.values()), dnc, now)
            if wake is None:
                break
            assert wake >= now and is_open(policy, wake), "a wake time in the past or outside hours would spin the dialer"
            now = max(wake, now + timedelta(seconds=1))
            continue
        assert x.phone not in dnc
        assert is_open(policy, now)
        assert x.next_attempt_at is None or x.next_attempt_at <= now
        since_callback[x.id] += 1
        assert since_callback[x.id] <= policy.max_attempts
        dialled = started(x)
        outcome = rng.choice([*FINAL_DISPOSITIONS, *RETRY_DISPOSITIONS, "callback", "nonsense"])
        asked = rng.random() < 0.05
        callback_at = now + timedelta(minutes=rng.randint(-600, 6000)) if rng.random() < 0.8 else None
        d = decide(policy, dialled, outcome, now, asked_not_to_call=asked, callback_at=callback_at)
        if asked or outcome == "do_not_call":
            dnc.add(x.phone)
            assert d.status == "do_not_call"
        if d.status == "callback":
            since_callback[x.id] = 0
        if d.next_attempt_at is not None:
            assert d.next_attempt_at >= now and is_open(policy, d.next_attempt_at)
        rows[x.id] = replace(dialled, status=d.status, attempts=d.attempts, next_attempt_at=d.next_attempt_at)
        now += timedelta(seconds=rng.randint(1, 4000))
    else:
        return
    assert not [x for x in rows.values() if x.status in ("new", "retry", "callback") and x.phone not in dnc and x.attempts < policy.max_attempts]

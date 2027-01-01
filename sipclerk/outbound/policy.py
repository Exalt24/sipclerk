"""The dialer's rules, in code and with no clock of their own: who may be called now, what a finished call turns into, and when the next try is.

Everything here is a function of its arguments, so a test can ask "may this number be dialled at this minute?" without a phone. Times are aware UTC
datetimes; the calling window is read in the lead's own time zone: the one named in the upload, else the one its number belongs to, else the
campaign's. A number whose area code covers more than one zone is dialled only while the window is open in all of them.

Guards, in the order `why_not` checks them:

* a number on the do-not-call list is never dialled, whatever its status says;
* only a new lead, a due retry or a due callback is open to dialling;
* nothing is dialled outside calling hours;
* a retry is not made before its time;
* a lead that used up its attempts is not dialled again. A callback the person asked for starts the count again.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sipclerk.outbound import zones

OPEN_STATUSES = ("new", "retry", "callback")
FINAL_DISPOSITIONS = ("interested", "referral", "not_interested", "do_not_call", "wrong_number",
                      "booked", "rescheduled", "kept", "cancelled", "not_qualified", "info_sent", "handed_off", "booking_failed")  # the setter's
RETRY_DISPOSITIONS = ("busy", "no_answer", "voicemail", "no_response", "hung_up", "failed")


@dataclass(frozen=True)
class Policy:
    tz: str = "America/Chicago"
    opens: time = time(9, 0)
    closes: time = time(17, 0)
    days: tuple[int, ...] = (0, 1, 2, 3, 4)  # Monday is 0
    max_attempts: int = 3
    retry_s: tuple[tuple[str, int], ...] = (("busy", 600), ("no_answer", 7200), ("voicemail", 14400), ("no_response", 7200),
                                            ("hung_up", 7200), ("failed", 600))

    def delay(self, disposition: str) -> int:
        return dict(self.retry_s).get(disposition, 7200)

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.tz)


@dataclass(frozen=True)
class Lead:
    id: int
    name: str
    company: str
    phone: str
    status: str = "new"
    attempts: int = 0
    next_attempt_at: datetime | None = None
    last_outcome: str = ""
    note: str = ""
    tz: str = ""  # from the upload; empty means the number decides


@dataclass(frozen=True)
class Decision:
    status: str
    attempts: int
    next_attempt_at: datetime | None
    why: str


def lead_zones(policy: Policy, lead: Lead) -> tuple[ZoneInfo, ...]:
    names = (lead.tz,) if lead.tz else zones.of_number(lead.phone)
    return tuple(ZoneInfo(n) for n in names) or (policy.zone,)


def is_open(policy: Policy, at: datetime, where: tuple[ZoneInfo, ...] = ()) -> bool:
    """True when `at` is inside calling hours in every zone of `where` (the campaign's zone when none is given)."""
    for zone in where or (policy.zone,):
        local = at.astimezone(zone)
        if not (local.weekday() in policy.days and policy.opens <= local.time() < policy.closes):
            return False
    return True


def _opening(policy: Policy, at: datetime, zone: ZoneInfo) -> datetime:
    if is_open(policy, at, (zone,)):
        return at
    local = at.astimezone(zone)
    for offset in range(0, 15):
        day = (local + timedelta(days=offset)).date()
        opening = datetime.combine(day, policy.opens, tzinfo=zone)
        if day.weekday() in policy.days and opening >= local:
            return opening.astimezone(timezone.utc)
    raise ValueError("the calling hours never open: check `days` and `opens`")


def next_open(policy: Policy, at: datetime, where: tuple[ZoneInfo, ...] = ()) -> datetime:
    """`at` itself when calling is allowed then, else the next opening."""
    where = where or (policy.zone,)
    for _ in range(40):
        if is_open(policy, at, where):
            return at
        for zone in where:
            at = _opening(policy, at, zone)
    raise ValueError("the calling hours never open in all of these zones at once")


def why_not(policy: Policy, lead: Lead, dnc: set[str], now: datetime) -> str | None:
    """None when this lead may be dialled right now, else the reason it may not."""
    if lead.phone in dnc:
        return "on the do-not-call list"
    if lead.status not in OPEN_STATUSES:
        return f"status is {lead.status}"
    if not is_open(policy, now, lead_zones(policy, lead)):
        return "outside calling hours"
    if lead.next_attempt_at is not None and lead.next_attempt_at > now:
        return "not due yet"
    if lead.attempts >= policy.max_attempts:
        return "attempts used up"
    return None


def pick_next(policy: Policy, leads: list[Lead], dnc: set[str], now: datetime) -> Lead | None:
    """Due callbacks first (someone asked for that time), then due retries, then new leads in the order of the list."""
    open_now = [x for x in leads if why_not(policy, x, dnc, now) is None]
    order = {"callback": 0, "retry": 1, "new": 2}
    open_now.sort(key=lambda x: (order[x.status], x.next_attempt_at or now, x.id))
    return open_now[0] if open_now else None


def next_wake(policy: Policy, leads: list[Lead], dnc: set[str], now: datetime) -> datetime | None:
    """When the next lead becomes dialable, or None when nothing is left to do."""
    times = []
    for x in leads:
        if x.status in OPEN_STATUSES and x.phone not in dnc and x.attempts < policy.max_attempts:
            try:
                times.append(next_open(policy, max(x.next_attempt_at or now, now), lead_zones(policy, x)))
            except ValueError:  # a short window and a split area code: its zones share no calling minute
                continue
    return min(times) if times else None


def started(lead: Lead) -> Lead:
    """The attempt counts from the moment the dial starts, so a crash during the call cannot make a lead dialable forever."""
    return replace(lead, status="calling", attempts=lead.attempts + 1, next_attempt_at=None)


def decide(policy: Policy, lead: Lead, disposition: str, now: datetime, *, asked_not_to_call: bool = False,
           callback_at: datetime | None = None) -> Decision:
    """What a finished call turns the lead into. `lead` is the lead as dialled (its attempt already counted)."""
    if asked_not_to_call or disposition == "do_not_call":  # this outranks anything else the call produced
        return Decision("do_not_call", lead.attempts, None, "asked not to be called again")
    if disposition in FINAL_DISPOSITIONS:
        return Decision(disposition, lead.attempts, None, "the call reached an answer")
    if disposition == "callback":
        wanted = callback_at or now + timedelta(days=1)
        due = next_open(policy, max(wanted, now), lead_zones(policy, lead))
        why = "the time they asked for" if due == wanted else "moved into calling hours"
        return Decision("callback", 0, due, why if callback_at else "no time given, tried the next day")
    if lead.attempts >= policy.max_attempts:
        return Decision("exhausted", lead.attempts, None, f"{disposition.replace('_', ' ')} on attempt {lead.attempts} of {policy.max_attempts}")
    due = next_open(policy, now + timedelta(seconds=policy.delay(disposition)), lead_zones(policy, lead))
    return Decision("retry", lead.attempts, due, f"{disposition.replace('_', ' ')}, attempt {lead.attempts} of {policy.max_attempts}")

"""The time a person asks for ("tomorrow at two", "Thursday morning", "in an hour"), read by rules.

`parse_when` returns a local datetime or None when the sentence names no time. A bare hour is read the way an office means it: 8 to 11 is the
morning, 12 to 7 is the afternoon.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
         "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "forty five": 45, "a": 1, "an": 1}
MINUTES = {"thirty": 30, "fifteen": 15, "forty five": 45, "forty-five": 45}
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
PART_OF_DAY = {"morning": 10, "noon": 12, "lunch": 12, "afternoon": 14, "evening": 16}
_NUM = r"(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
_CLOCK = re.compile(rf"\b(?:at|around|about|by|after)\s+({_NUM})(?:[:.\s]\s?(\d{{2}}|thirty|fifteen|forty[- ]five))?\s*(a\.?\s?m\.?|p\.?\s?m\.?|o'?clock)?(?!\d)")
_SUFFIXED = re.compile(rf"\b({_NUM})(?:[:.\s]\s?(\d{{2}}|thirty|fifteen|forty[- ]five))?\s*(a\.m\.|p\.m\.|am\b|pm\b|o'?clock)")
_IN = re.compile(r"\bin\s+(?:about\s+)?(a few|a couple(?: of)?|an?|\d{1,3}|one|two|three|four|five|ten|fifteen|twenty|thirty|forty five)\s+(minute|hour|day|week)s?\b")


def _count(word: str, unit: str) -> int:
    if word.startswith("a couple"):
        return 2
    if word == "a few":
        return 10 if unit == "minute" else 3
    return _number(word)


def _number(word: str) -> int:
    return int(word) if word.isdigit() else WORDS[word]


def _clock_time(text: str) -> tuple[int, int] | None:
    m = _CLOCK.search(text) or _SUFFIXED.search(text)
    if not m:
        return None
    hour = _number(m.group(1))
    minute = 0
    if m.group(2):
        minute = MINUTES.get(m.group(2), int(m.group(2)) if m.group(2).isdigit() else 0)
    suffix = (m.group(3) or "").replace(".", "").replace(" ", "")
    if hour > 23 or minute > 59:
        return None
    if suffix == "pm" and hour < 12:
        hour += 12
    elif suffix == "am" and hour == 12:
        hour = 0
    elif suffix not in ("am", "pm") and 1 <= hour <= 7:
        hour += 12
    return hour, minute


def parse_when(text: str, now: datetime) -> datetime | None:
    """`now` is the local time the words were said."""
    t = text.lower().replace(",", " ")
    m = _IN.search(t)
    if m:
        unit = m.group(2)
        n = _count(m.group(1), unit)
        step = {"minute": timedelta(minutes=n), "hour": timedelta(hours=n), "day": timedelta(days=n), "week": timedelta(weeks=n)}[unit]
        return (now + step).replace(second=0, microsecond=0)

    day = None
    if "day after tomorrow" in t:
        day = now.date() + timedelta(days=2)
    elif "tomorrow" in t:
        day = now.date() + timedelta(days=1)
    elif "today" in t or "this afternoon" in t or "later today" in t:
        day = now.date()
    else:
        for i, name in enumerate(DAYS):
            if re.search(rf"\b{name}\b", t):
                ahead = (i - now.weekday()) % 7 or 7
                day = now.date() + timedelta(days=ahead)
                break
        else:
            if "next week" in t:
                day = now.date() + timedelta(days=7 - now.weekday())

    clock = _clock_time(t)
    if clock is None:
        for word, hour in PART_OF_DAY.items():
            if re.search(rf"\b{word}\b", t):
                clock = (hour, 0)
                break
    if day is None and clock is None:
        return None
    hour, minute = clock or (10, 0)
    target = datetime.combine(day or now.date(), datetime.min.time(), tzinfo=now.tzinfo).replace(hour=hour, minute=minute)
    if day is None and target <= now:
        target += timedelta(days=1)
    return target


def spoken(target: datetime, now: datetime) -> str:
    """"today at 2 PM", "tomorrow at 10:30 AM", "Thursday at 9 AM"."""
    hour = target.hour % 12 or 12
    clock = f"{hour}{f':{target.minute:02d}' if target.minute else ''} {'PM' if target.hour >= 12 else 'AM'}"
    days = (target.date() - now.date()).days
    if days == 0:
        day = "today"
    elif days == 1:
        day = "tomorrow"
    elif 1 < days < 7:
        day = target.strftime("%A")
    else:
        day = f"{target.strftime('%A')}, {target.strftime('%B')} {target.day}"
    return f"{day} at {clock}"

"""Which time zone a lead is in: the one named in the upload, else the ones its US or Canadian number belongs to."""
from __future__ import annotations

from zoneinfo import available_timezones

from phonenumbers.tzdata import TIMEZONE_DATA

NAMES = {name.lower(): name for name in available_timezones() if "/" in name}


def named(text: str) -> str:
    """The IANA name for `text`, such as "America/Denver", or "" when it is not one.

    Short forms such as EST are refused: they are fixed offsets that ignore daylight saving.
    """
    return NAMES.get(text.strip().lower(), "")


def of_number(phone: str) -> tuple[str, ...]:
    """The zones of a +1 number, from its longest known prefix (area code, or area code and exchange). () when the number does not say."""
    if not phone.startswith("+1"):
        return ()
    digits = phone[1:]
    for size in range(len(digits), 3, -1):  # "1" alone is every North American zone, which says nothing
        if zones := TIMEZONE_DATA.get(digits[:size]):
            return zones
    return ()

"""The lead list as uploaded: a CSV with name, company and phone. Every row is accepted or refused with a reason."""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

from sipclerk.sip import message as sm

MAX_BYTES = 512 * 1024
MAX_ROWS = 2000
PHONE_HEADERS = ("phone", "phone_number", "phone number", "number", "mobile")
E164 = re.compile(r"\+[1-9]\d{7,14}")


@dataclass(frozen=True)
class NewLead:
    name: str
    company: str
    phone: str
    suppressed: bool = False  # on the do-not-call list: kept on record, never dialled


@dataclass
class Upload:
    accepted: list[NewLead] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)  # {"row": line number, "name": ..., "reason": ...}


def normalise_phone(raw: str) -> str:
    """E.164, or '' when the text is not a whole phone number. Ten digits are read as a US or Canadian number."""
    text = raw.strip()
    if not text or re.search(r"[A-Za-z]", text):
        return ""
    digits = re.sub(r"\D", "", text)
    if not text.startswith("+") and len(digits) == 10:
        digits = "1" + digits
    number = "+" + digits
    if number.startswith("+1") and len(number) != 12:
        return ""
    return sm.caller_number(number) if E164.fullmatch(number) else ""


def parse_csv(text: str, *, dnc: set[str], known: set[str]) -> Upload:
    if len(text.encode()) > MAX_BYTES:
        raise ValueError("the file is larger than 512 KB")
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    headers = {(h or "").strip().lower(): h for h in reader.fieldnames or []}
    phone_header = next((headers[h] for h in PHONE_HEADERS if h in headers), None)
    if "name" not in headers or phone_header is None:
        raise ValueError("the first line must name the columns: name, company, phone")
    out, seen = Upload(), set()
    for number, row in enumerate(reader, start=2):
        if number > MAX_ROWS + 1:
            raise ValueError(f"more than {MAX_ROWS} rows")
        name = (row.get(headers["name"]) or "").strip()[:80]
        company = (row.get(headers.get("company", ""), "") or "").strip()[:80]
        phone = normalise_phone(row.get(phone_header) or "")
        reason = None
        if not name:
            reason = "no name"
        elif not phone:
            reason = "not a phone number"
        elif phone in seen:
            reason = "the same number is higher up in the file"
        elif phone in known:
            reason = "already on the list"
        if reason:
            out.rejected.append({"row": number, "name": name or "(blank)", "reason": reason})
            continue
        seen.add(phone)
        out.accepted.append(NewLead(name, company, phone, suppressed=phone in dnc))
    return out

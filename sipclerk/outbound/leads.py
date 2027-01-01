"""The lead list as uploaded: a CSV with name, company and phone, and optionally an email, a time zone and consent. Every row is accepted or refused with a
reason. With a consent column only a yes is called, and a no on any row covers every row with that number."""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

from sipclerk.intake.parsers import EMAIL_RE
from sipclerk.outbound import zones
from sipclerk.sip import message as sm

MAX_BYTES = 512 * 1024
MAX_ROWS = 2000
PHONE_HEADERS = ("phone", "phone_number", "phone number", "number", "mobile")
ZONE_HEADERS = ("timezone", "time zone", "time_zone", "tz")
CONSENT_YES = ("yes", "y", "true", "1")
CONSENT_NO = ("no", "n", "false", "0")
E164 = re.compile(r"\+[1-9]\d{7,14}")


@dataclass(frozen=True)
class NewLead:
    name: str
    company: str
    phone: str
    suppressed: bool = False  # on the do-not-call list: kept on record, never dialled
    tz: str = ""
    email: str = ""  # optional column, used by the appointment setter for its confirmation


@dataclass
class Upload:
    accepted: list[NewLead] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)  # {"row": line number, "name": ..., "reason": ...}
    withdrawn: set[str] = field(default_factory=set)  # numbers already on the list that this file says no consent for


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
    zone_header = next((headers[h] for h in ZONE_HEADERS if h in headers), None)
    consent_header = headers.get("consent")
    rows = []
    for number, row in enumerate(reader, start=2):
        if number > MAX_ROWS + 1:
            raise ValueError(f"more than {MAX_ROWS} rows")
        consent = None if consent_header is None else (row.get(consent_header) or "").strip().lower()
        rows.append((number, row, normalise_phone(row.get(phone_header) or ""), consent))
    said_no = {phone for _, _, phone, consent in rows if phone and consent in CONSENT_NO}
    out, seen = Upload(withdrawn=said_no & known), set()
    for number, row, phone, consent in rows:
        name = (row.get(headers["name"]) or "").strip()[:80]
        company = (row.get(headers.get("company", ""), "") or "").strip()[:80]
        zone_text = (row.get(zone_header) or "").strip() if zone_header is not None else ""
        tz = zones.named(zone_text)
        reason = None
        if not name:
            reason = "no name"
        elif not phone:
            reason = "not a phone number"
        elif consent in CONSENT_NO:
            reason = "consent is no"
        elif phone in said_no:
            reason = "another row for this number says no consent"
        elif consent is not None and consent not in CONSENT_YES:
            reason = "consent is not yes"
        elif zone_text and not tz:
            reason = "unknown time zone"
        elif phone in seen:
            reason = "the same number is higher up in the file"
        elif phone in known:
            reason = "already on the list"
        if reason:
            out.rejected.append({"row": number, "name": name or "(blank)", "reason": reason})
            continue
        seen.add(phone)
        email = (row.get(headers.get("email", ""), "") or "").strip().lower()[:120]
        out.accepted.append(NewLead(name, company, phone, suppressed=phone in dnc, tz=tz, email=email if EMAIL_RE.match(email) else ""))
    return out

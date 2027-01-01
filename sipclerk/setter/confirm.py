"""The email after a booking, with a calendar file attached, and the "send me information" email. Sent over SMTP.

Unless SIPCLERK_SMTP_HOST is set, the running setter starts a mail catcher on this machine and sends there, so nothing leaves it. A deployment sets
SIPCLERK_SMTP_HOST, _PORT, _USER, _PASSWORD and _FROM for a real mail server. SIPCLERK_MAIL_ONLY_TO limits mail to that one address, for a
trial run on a real server.
"""
from __future__ import annotations

import asyncio
import logging
import os
import smtplib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

log = logging.getLogger("sipclerk.setter.confirm")


@dataclass(frozen=True)
class Mailer:
    host: str = "127.0.0.1"
    port: int = 1025
    sender: str = "setter@fernway.example"
    user: str = ""
    password: str = ""
    only_to: str = ""  # when set, nothing is sent to any other address

    @classmethod
    def from_env(cls) -> "Mailer":
        return cls(os.environ.get("SIPCLERK_SMTP_HOST", "127.0.0.1"), int(os.environ.get("SIPCLERK_SMTP_PORT", "1025")),
                   os.environ.get("SIPCLERK_SMTP_FROM", "setter@fernway.example"), os.environ.get("SIPCLERK_SMTP_USER", ""),
                   os.environ.get("SIPCLERK_SMTP_PASSWORD", ""), os.environ.get("SIPCLERK_MAIL_ONLY_TO", "").strip())

    def _send(self, message: EmailMessage) -> None:
        with smtplib.SMTP(self.host, self.port, timeout=15) as server:
            if self.user:  # a signed-in server is a real one: never send the password in clear
                server.starttls()
                server.login(self.user, self.password)
            server.send_message(message)

    async def send(self, message: EmailMessage) -> bool:
        """False when the mail server refused or could not be reached: the call says a person will send it instead."""
        if self.only_to and str(message["To"]).strip().lower() != self.only_to.lower():
            log.warning("mail not sent: the address is outside SIPCLERK_MAIL_ONLY_TO")
            return False
        del message["From"]
        message["From"] = self.sender
        try:
            await asyncio.get_running_loop().run_in_executor(None, self._send, message)
            return True
        except (OSError, smtplib.SMTPException) as e:
            log.warning("mail not sent: %s", type(e).__name__)
            return False


def _stamp(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def ics(uid: str, title: str, start: datetime, minutes: int, now: datetime) -> str:
    rows = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//sipclerk//appointment setter//EN", "METHOD:PUBLISH", "BEGIN:VEVENT",
            f"UID:{uid}@sipclerk", f"DTSTAMP:{_stamp(now)}", f"DTSTART:{_stamp(start)}", f"DTEND:{_stamp(start + timedelta(minutes=minutes))}",
            f"SUMMARY:{_escape(title)}", "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(rows) + "\r\n"


def confirmation(*, to: str, name: str, business: str, title: str, start: datetime, minutes: int, uid: str, now: datetime,
                 moved: bool = False) -> EmailMessage:
    when = f"{start:%A, %B} {start.day} at {start:%I:%M %p} {start.tzname()}".replace(" 0", " ")
    m = EmailMessage()
    m["To"] = to
    m["From"] = "setter@fernway.example"
    m["Subject"] = f"{'Moved' if moved else 'Confirmed'}: {title}, {when}"
    m.set_content(f"Hi {name.split()[0] if name else 'there'},\n\n"
                  f"Your {minutes} minute call with {business} is {'now' if moved else 'booked for'} {when}.\n"
                  f"The attached file adds it to your calendar.\n\n"
                  f"To change the time, call us back on the same number.\n\n{business}\n")
    m.add_attachment(ics(uid, title, start, minutes, now).encode(), maintype="text", subtype="calendar", filename="invite.ics")
    return m


def information(*, to: str, name: str, business: str, answers: list[str]) -> EmailMessage:
    m = EmailMessage()
    m["To"] = to
    m["From"] = "setter@fernway.example"
    m["Subject"] = f"What {business} does"
    points = "\n".join(f"- {a}" for a in answers)
    m.set_content(f"Hi {name.split()[0] if name else 'there'},\n\nYou asked for some information about {business}.\n\n{points}\n\n"
                  f"Call us back whenever you want to set up a time.\n\n{business}\n")
    return m

"""The email after a booking, with a calendar file attached, and the "send me information" email. Sent over SMTP. With a Twilio account and
SIPCLERK_SMS=on the booking is confirmed by text message too (Twilio's Messages resource); SIPCLERK_SMS_ONLY_TO limits texts to one number.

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

import httpx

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


class Texter:
    """The booking confirmation as a text message, from the account's Twilio number."""

    def __init__(self, account_sid: str, auth_token: str, number: str, *, base_url: str, only_to: str = "",
                 client: httpx.AsyncClient | None = None):
        self.sid, self.number, self.only_to = account_sid, number, only_to
        self.http = client or httpx.AsyncClient(base_url=base_url, timeout=10, auth=(account_sid, auth_token))

    @classmethod
    def from_env(cls, base_url: str, account: tuple[str, str, str] | None = None) -> "Texter | None":
        """None unless texts were asked for (SIPCLERK_SMS=on) and the account's three settings are there. `account` is the id, token and number of
        a carrier already chosen; without one they are Twilio's."""
        sid, token, number = account or tuple(os.environ.get(n, "") for n in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_NUMBER"))
        if os.environ.get("SIPCLERK_SMS", "").lower() != "on" or not (sid and token and number):
            return None
        return cls(sid, token, number, base_url=base_url, only_to=os.environ.get("SIPCLERK_SMS_ONLY_TO", "").strip())

    async def send(self, to: str, body: str) -> bool:
        """False when the text was not accepted: the email stays the confirmation."""
        if self.only_to and to != self.only_to:
            log.warning("text not sent: the number is outside SIPCLERK_SMS_ONLY_TO")
            return False
        try:
            r = await self.http.post(f"/2010-04-01/Accounts/{self.sid}/Messages.json", data={"To": to, "From": self.number, "Body": body})
        except httpx.HTTPError as e:
            log.warning("text not sent: %s", type(e).__name__)
            return False
        if r.status_code >= 300:
            log.warning("text not sent: HTTP %s", r.status_code)
            return False
        return True

    async def close(self) -> None:
        await self.http.aclose()


def spoken_when(start: datetime) -> str:
    return f"{start:%A, %B} {start.day} at {start:%I:%M %p} {start.tzname()}".replace(" 0", " ")


def text_confirmation(business: str, start: datetime, minutes: int, moved: bool = False) -> str:
    return (f"{business}: your {minutes} minute call is {'now' if moved else 'booked for'} {spoken_when(start)}. "
            "To change the time, call us back on this number.")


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
    when = spoken_when(start)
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

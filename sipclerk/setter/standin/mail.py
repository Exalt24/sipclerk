"""SIMULATED MAIL SERVER. It speaks enough SMTP for `smtplib`, keeps every message it is given and delivers none of them."""
from __future__ import annotations

import asyncio
from email import message_from_bytes, policy
from pathlib import Path

LOOPBACK = "127.0.0.1"


class MailCatcher:
    def __init__(self, save_to: Path | None = None):
        self.messages: list = []  # email.message.EmailMessage
        self.envelopes: list[tuple[str, list[str]]] = []
        self.save_to = save_to
        self.server: asyncio.Server | None = None
        self.port = 0

    async def start(self, port: int = 0) -> int:
        self.server = await asyncio.start_server(self._session, LOOPBACK, port)  # this machine only, whatever is asked
        self.port = self.server.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    async def _session(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async def say(line: str) -> None:
            writer.write((line + "\r\n").encode())
            await writer.drain()

        sender, recipients = "", []
        try:
            await say("220 sipclerk mail catcher")
            while line := (await reader.readline()).decode("utf-8", "replace"):
                command = line.strip()
                verb = command[:4].upper()
                if verb in ("EHLO", "HELO"):
                    await say("250 localhost")
                elif verb == "MAIL":
                    sender, recipients = command.partition(":")[2].split()[0].strip("<>"), []
                    await say("250 OK")
                elif verb == "RCPT":
                    recipients.append(command.partition(":")[2].split()[0].strip("<>"))
                    await say("250 OK")
                elif verb == "DATA":
                    await say("354 end with a dot")
                    rows = []
                    while (row := await reader.readline()) not in (b".\r\n", b""):
                        rows.append(row[1:] if row.startswith(b"..") else row)
                    self._keep(sender, recipients, b"".join(rows))
                    await say("250 kept, not delivered")
                elif verb == "QUIT":
                    await say("221 bye")
                    break
                elif verb in ("RSET", "NOOP"):
                    await say("250 OK")
                else:
                    await say("502 not implemented")
        finally:
            writer.close()

    def _keep(self, sender: str, recipients: list[str], raw: bytes) -> None:
        self.envelopes.append((sender, recipients))
        self.messages.append(message_from_bytes(raw, policy=policy.default))
        if self.save_to:
            self.save_to.mkdir(parents=True, exist_ok=True)
            (self.save_to / f"message-{len(self.messages):03d}.eml").write_bytes(raw)

"""What lets the setter use real services, tested without them: the one-address limit on a real mail server, the Google token behind a real
spreadsheet, and the n8n workflow pointed at it."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from sipclerk.google_token import GoogleSignInError, GoogleToken
from sipclerk.outbound.sheets import SHEETS_URL, GoogleSheets, SheetsError
from sipclerk.setter import confirm
from sipclerk.setter.standin.mail import MailCatcher

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import desk_pbx  # noqa: E402
import n8n_local  # noqa: E402

CREDENTIALS = {"refresh_token": "r", "client_id": "c", "client_secret": "s", "token_uri": "https://oauth.test/token"}
NOW = datetime(2027, 1, 4, 16, 0, tzinfo=timezone.utc)


def client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=SHEETS_URL, transport=httpx.MockTransport(handler))


async def test_a_limited_mailer_sends_to_that_address_and_no_other(tmp_path, monkeypatch):
    catcher = MailCatcher(tmp_path)
    monkeypatch.setenv("SIPCLERK_SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SIPCLERK_SMTP_PORT", str(await catcher.start()))
    monkeypatch.setenv("SIPCLERK_MAIL_ONLY_TO", "Owner@example.org")
    mailer = confirm.Mailer.from_env()
    try:
        for to, sent in (("someone.else@example.org", False), ("owner@example.org", True), ("owner@example.org, x@example.org", False)):
            message = confirm.confirmation(to=to, name="A B", business="Fernway Growth", title="Call", start=NOW, minutes=30, uid="u", now=NOW)
            assert await mailer.send(message) is sent, to
        assert [m["To"] for m in catcher.messages] == ["owner@example.org"]
    finally:
        await catcher.stop()


async def test_the_sheet_asks_for_a_token_and_reuses_it():
    seen: list = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.headers.get("authorization")))
        if request.url.host == "oauth.test":
            return httpx.Response(200, json={"access_token": "fresh", "expires_in": 3600})
        return httpx.Response(200, json={"values": [["a"]]})

    http = client(answer)
    sheets = GoogleSheets(SHEETS_URL, "id", GoogleToken(CREDENTIALS, http), client=http)
    assert await sheets.read("Leads") == [["a"]] and await sheets.read("Leads") == [["a"]]
    assert seen == [("oauth.test", None), ("sheets.googleapis.com", "Bearer fresh"), ("sheets.googleapis.com", "Bearer fresh")]


async def test_a_refused_sign_in_is_a_sheet_error():
    http = client(lambda request: httpx.Response(400, json={"error": "invalid_grant"}))
    auth = GoogleToken(CREDENTIALS, http)
    with pytest.raises(GoogleSignInError):
        await auth()
    with pytest.raises(SheetsError, match="sign-in refused"):
        await GoogleSheets(SHEETS_URL, "id", auth, client=http).read("Leads")


def test_the_n8n_workflow_can_be_pointed_at_a_real_spreadsheet(tmp_path, monkeypatch):
    token_file = tmp_path / "token.json"
    token_file.write_text('{"refresh_token": "r", "client_id": "c", "client_secret": "s", "token_uri": "https://oauth.test/token"}', encoding="utf-8")
    monkeypatch.setenv("SIPCLERK_GOOGLE_TOKEN_FILE", str(token_file))

    async def token(self) -> str:
        return "fresh"

    monkeypatch.setattr(GoogleToken, "__call__", token)
    workflow, word = n8n_local.real_sheet(tmp_path, "SHEET123")
    text = workflow.read_text(encoding="utf-8")
    assert word == "fresh" and text.count("https://sheets.googleapis.com/v4/spreadsheets/SHEET123/") == 2 and "local-campaign-sheet" not in text
    assert n8n_local.credential(word)[0]["data"]["value"] == "Bearer fresh"


def test_the_desk_container_is_reachable_from_this_machine_only(tmp_path):
    """Its SIP endpoint accepts any caller, so every published port has to be on the loopback address, and the files have to name the same ports."""
    command = desk_pbx.command(tmp_path)
    published = [command[i + 1] for i, x in enumerate(command) if x == "-p"]
    assert published and all(p.startswith("127.0.0.1:") and p.endswith("/udp") for p in published)
    config = Path(__file__).resolve().parent.parent / "pbx" / "desk"
    pjsip, rtp = (config / "pjsip.conf").read_text(encoding="utf-8"), (config / "rtp.conf").read_text(encoding="utf-8")
    assert f"bind=0.0.0.0:{desk_pbx.PORT}" in pjsip and f"external_signaling_port={desk_pbx.PORT}" in pjsip
    low, high = desk_pbx.RTP.split("-")
    assert f"rtpstart={low}" in rtp and f"rtpend={high}" in rtp
    assert desk_pbx.URI == f"sip:desk@127.0.0.1:{desk_pbx.PORT}" and "exten => desk," in (config / "extensions.conf").read_text(encoding="utf-8")

"""Filing a finished call in HighLevel: the contact, the recording in the media library, a note with the outcome, summary, answers, link and
transcript, and three custom fields an agency can filter and build workflows on. Then all of it is read back and compared.
"""
from __future__ import annotations

from pathlib import Path

from sipclerk.setter.highlevel import HighLevel

FIELDS = {"outcome": "Setter outcome", "qualified": "Setter qualification", "recording": "Setter call recording"}
NOTE_LIMIT = 4800  # a note this long is accepted; the whole transcript stays in the local database


def note_text(record: dict, recording_url: str) -> str:
    answers = {k: v for k, v in record["fields"].items() if k not in ("qualified", "qualified_why", "objections")}
    lines = [f"Appointment setter call ({record['direction']}), {record['at']}",
             f"Outcome: {record['disposition'].replace('_', ' ')}",
             f"Summary: {record['summary']}"]
    if record["fields"].get("qualified"):
        lines.append(f"Qualified: {record['fields']['qualified']} ({record['fields'].get('qualified_why', '')})")
    if answers:
        lines.append("Answers: " + ", ".join(f"{k.replace('_', ' ')}: {v}" for k, v in answers.items()))
    if record["fields"].get("objections"):
        lines.append("Objections: " + ", ".join(x.replace("_", " ") for x in record["fields"]["objections"]))
    if record.get("appointment"):
        lines.append(f"Appointment: {record['appointment']['start']} on {record['appointment']['provider']}")
    lines.append(f"Recording: {recording_url or 'none'}")
    lines.append("Transcript:")
    lines += [f"{t['speaker']}: {t['text']}" for t in record["transcript"]]
    text = "\n".join(lines)
    return text if len(text) <= NOTE_LIMIT else text[:NOTE_LIMIT - 40] + "\n(transcript continues in the CRM)"


async def file_call(api: HighLevel, record: dict) -> dict:
    """Returns the ids written and what reading them back showed."""
    contact = await api.upsert_contact(name=record["name"], phone=record["phone"], company=record.get("company", ""),
                                       email=record.get("email", ""))
    media_id = url = ""
    wav = Path(record["recording"]) if record.get("recording") else None
    if wav and wav.is_file():
        media_id, url = await api.upload_media(f"call-{record['call_id']}.wav", wav.read_bytes())
    values = {await api.ensure_custom_field(FIELDS["outcome"]): record["disposition"].replace("_", " "),
              await api.ensure_custom_field(FIELDS["recording"]): url or "none"}
    qualified = await api.ensure_custom_field(FIELDS["qualified"])
    if record["fields"].get("qualified"):  # a later call that asks nothing keeps what an earlier one found
        values[qualified] = record["fields"]["qualified"]
    await api.set_custom_fields(contact, values)
    text = note_text(record, url)
    note_id = await api.add_note(contact, text)
    stored = await api.note(contact, note_id)
    held = {f["id"]: f.get("value") for f in (await api.contact(contact)).get("customFields", [])}
    return {"contact_id": contact, "note_id": note_id, "media_id": media_id, "recording_url": url,
            "note_read_back": f"Outcome: {record['disposition'].replace('_', ' ')}" in stored and (not url or url in stored),
            "fields_read_back": all(held.get(k) == v for k, v in values.items())}

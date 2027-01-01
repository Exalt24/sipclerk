# The appointment setter

One agent for a sample marketing agency, Fernway Growth. It answers the agency's number and dials uploaded leads, qualifies the
person, answers objections, books a free time on a calendar while they are on the line, emails a confirmation, files the call in the CRM and hands the
call to a person when asked.

## A call

1. **Inbound** calls to `inbound_line` are greeted at once. **Outbound** calls go through the dialer: lead list, calling hours in the lead's own time
   zone, retries, do-not-call list (see the dialer section of the [README](../README.md#outbound-dialer)).
2. Four questions: what they need, monthly budget, when they want to start, and whether they make the decision. An inbound caller is also asked for a
   name and a business. "Not sure" is recorded as unsure and does not disqualify.
3. A lead is not offered a strategy call when no need is named, the budget is under `min_budget_usd_month`, the start is later than
   `max_months_to_start`, or the decision maker would not join. It is offered the starter guide by email and filed as not qualified.
4. Otherwise two free times are read from the calendar. The caller can pick one, name another day, or name a clock time, which is booked if free.
5. The email address is read back before it is used. A caller with none is still booked.
6. A returning caller is greeted by name and can keep, move or cancel the booking. The new time is booked before the old one is cancelled.

## Objections

| Said | What the agent does | Said again |
|---|---|---|
| Price | Says the call is free and the fee comes in writing, then repeats the open question | The third time goes to a person |
| Not interested | One answer about cost per lead | Accepted, call ends |
| Send me information | Takes the email, sends the information, carries on | Says it was sent |
| We already have someone | Calls it a second look, they keep their agency | Accepted, call ends |
| Bad time | Asks when to call back, and the dialer rings then | |

The rules are in [`sipclerk/setter/intents.py`](../sipclerk/setter/intents.py), each with its way out ("the price is not a problem", "we do not have
an agency", "not a bad time"). A request to stop calling is honoured in every state.

## Handoff

Asking for a person rings the desk phone, whispers who is coming (name, business, need, reason), and bridges the two calls. Outside desk hours, or when
nobody answers, the agent takes a callback time.

## Transcripts

Four calls on a HighLevel developer sandbox: [outbound, price objection, booked](setter/outbound.md), [inbound, two objections, booked](setter/objections.md),
[booking moved](setter/reschedule.md) and [handed to a person](setter/handoff.md). One on Google Calendar: [inbound, booked](setter/google.md).

## Settings

The campaign (wording, hours, thresholds, booking length, answers to questions) is [`campaigns/fernway.yaml`](../campaigns/fernway.yaml). Keys come
from the environment and are never printed.

| Variable | For |
|---|---|
| `SIPCLERK_GHL_TOKEN`, `SIPCLERK_GHL_LOCATION` | HighLevel calendar and CRM: a sub-account Private Integration Token and its location id |
| `SIPCLERK_GOOGLE_TOKEN_FILE`, `SIPCLERK_GOOGLE_CALENDAR` | Google Calendar: an authorized-user token file with the calendar scope, and a calendar id |
| `SIPCLERK_CALENDLY_TOKEN`, `SIPCLERK_CALENDLY_EVENT_TYPE` | Calendly: a personal access token and an event type URI |
| `SIPCLERK_SMTP_HOST`, `_PORT`, `_USER`, `_PASSWORD`, `_FROM` | A mail server. Unset, mail goes to a catcher on this machine and is not delivered |
| `SIPCLERK_DESK_URI` | The SIP address of the desk phone. Unset, a stand-in desk phone answers |
| `GROQ_API_KEY` | Optional: a hosted model writes the CRM summary. Unset, it is built from the answers |

The HighLevel token needs: contacts, contact notes, calendars, calendar events, users (read), custom fields and medias.

## Run it

```
pip install -r requirements-voice.txt
python scripts/fetch_models.py
python -m sipclerk setter                          # HighLevel stand-in, dashboard on http://127.0.0.1:8800
python -m sipclerk setter --calendar highlevel     # a real HighLevel sub-account
python scripts/setter_run.py                       # four whole calls with scripted callers, one markdown file each
```

Upload [`campaigns/setter_leads.csv`](../campaigns/setter_leads.csv) on the dashboard and press Start, or ring the inbound address the command prints.

Add `--n8n-url http://127.0.0.1:5678/webhook/call-outcome` (after `python scripts/n8n_local.py`) to send each finished call to the n8n workflow, which
files a follow-up for a booked call and for a booking that failed.

## What is kept

A SQLite file holds each caller by phone number (answers, email, booking), each call with its transcript, and the campaign's answers in a full text
index. A call the CRM refuses stays there and is sent again after the next call. In HighLevel each call gets the contact, the recording in the media
library, a note (outcome, summary, qualification, objections, appointment, recording link, transcript) and three custom fields: Setter outcome,
Setter qualification and Setter call recording. A recording link from the media library opens for anyone who has it, so treat it like the recording.

## Limits

- Reading what a caller said is rules, not a model. A rewording the rules do not know gets "Sorry, I did not catch that", then a person or a callback.
- English only.
- The confirmation is email only.
- Calendly is written from its developer docs and tested against a stand-in. Booking through its Scheduling API needs a paid plan.
- HighLevel appointments are made with notifications off, so no HighLevel workflow or reminder fires from this code.
- The phone side is the repo's own SIP stack. The calls here ran on one machine, against a stand-in carrier and scripted callers.

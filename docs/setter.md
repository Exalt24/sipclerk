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

The next four ran against the local HighLevel stand-in: [outbound with an ElevenLabs voice](setter/elevenlabs.md),
[outbound](setter/twilio-standin-outbound.md) and [inbound](setter/twilio-standin-inbound.md) carried by the Twilio stand-in through a public tunnel, and
[a caller who answers in her own words](setter/local-model.md), read with the local model.

Three ran on a real phone network, SignalWire's: [outbound](setter/carrier/outbound.md), [inbound with questions](setter/carrier/questions.md) and
[inbound with a warm transfer](setter/carrier/handoff.md) (see [SignalWire as the carrier](#signalwire-as-the-carrier)).

One run with every service that can be real at once: [HighLevel, ElevenLabs, a mail server, a Google Sheet and n8n](setter/real-services.md). The
confirmation arrived at my own address, n8n recorded a successful execution and appended the follow-up row to the sheet, and HighLevel returned the
appointment, the note and the custom fields when read back.

## The desk phone as a PBX

The warm transfer was run against an Asterisk 22 in Docker (`pbx/desk`) in place of the repo's own desk phone: [the run](setter/handoff-pbx.md).
Asterisk answered, recorded what reached it, and Whisper on that recording reads the agent's briefing followed by the caller's own words once the
two legs were joined. Both ends are on one machine; no telephone network is involved.

```
docker build -t sipclerk-pbx-asterisk pbx/docker/asterisk      # once, about ten minutes
python scripts/setter_run.py --only handoff --desk-pbx         # starts the container, runs the call, reads the recording, removes it
```

## Calendly

`--calendar calendly` with a personal access token (scopes `event_types:read`, `availability:read`, `scheduled_events:read`,
`scheduled_events:write`, `users:read`) and the event type's URI. [A call run on a real account](setter/calendly.md): free times read, booked through
`POST /invitees`, read back and cancelled, and Calendly sent its own invitation. The account was free and inside its 14 day Teams Plus trial;
Calendly's [release notes](https://developer.calendly.com/release-notes) of November 3, 2026 put the Scheduling API on all plans.
Calendly offers the times of the event type's own schedule, so set that schedule to the hours and time zone the campaign books in.

## A hosted model

`--llm groq` (with `GROQ_API_KEY`) sends the same question to Groq in place of the local model. It also picks which of the agency's stored answers a
reworded question is asking for; the words spoken are still the stored answer. [A call run with it](setter/questions.md) and
[both models on the same hard sentences](setter/reader-groq.md). The free tier allows 8,000 tokens a minute; past that a reply is left to the rules.

## A Google Sheet, a mail server and n8n

```
python scripts/setter_sheet.py create                  # prints a spreadsheet id; needs SIPCLERK_GOOGLE_TOKEN_FILE
set SIPCLERK_SHEET_ID=<id>                             # the lead table is kept there
python scripts/n8n_local.py --sheet-id <id>            # n8n writes its follow-up rows to the same spreadsheet
python scripts/setter_run.py --calendar highlevel --only outbound --email-to <your address> --n8n-url http://127.0.0.1:5678/webhook/call-outcome
```

`--sheet-id` gives n8n a Google access token that lasts an hour, which covers a trial run. A deployment uses n8n's own Google credential.
`SIPCLERK_MAIL_ONLY_TO` stops mail to any other address, and `setter_run.py` refuses to use a real mail server for any other call.

## An ElevenLabs voice

`--voice elevenlabs` (or `elevenlabs:<voice id>`, also as `voice:` in the campaign file) has ElevenLabs say the agent's lines, as 8 kHz PCM. Each
sentence is rendered once and kept in `models/tts-cache/elevenlabs`, and a budget of characters caps what one run can spend. When the service is down,
refuses or the budget is used up, the local voice says the line and the call goes on. The sentences sent there include what the agent reads back, such
as a name or an email address.

## Twilio as the carrier

`--carrier twilio --public-url https://<address that reaches port 8803>` dials leads through Twilio's Calls API and answers a Twilio number over
Media Streams. Set the number's voice webhook to `<public url>/twilio/voice`. Only port 8803 needs to be reachable. The webhook is refused without a
valid `X-Twilio-Signature`, and the media socket without a one time token. The bridge places a SIP call to the setter's own line and relays audio both
ways, so the conversation and the warm transfer are the same as on SIP.

It is written from Twilio's documentation and tested against a stand-in of the Calls API and Media Streams
([`sipclerk/outbound/standin/twilio.py`](../sipclerk/outbound/standin/twilio.py)). The signature code gives the same result as Twilio's Python library.
No call has gone through a Twilio account; the same bridge has run on SignalWire.

With the three `TWILIO_` settings and `SIPCLERK_SMS=on`, a booking is also confirmed by text message through Twilio's Messages resource;
`SIPCLERK_SMS_ONLY_TO` limits texts to one number. [A run where the stand-in accepted the text](setter/twilio-standin-sms.md). No text has been
delivered through a real account.

## SignalWire as the carrier

`--carrier signalwire --public-url https://<address that reaches port 8803>` uses SignalWire's Twilio-compatible API: the same dialer and bridge, with
the webhook checked against the project's signing key on `X-SignalWire-Signature`. With `SIPCLERK_CARRIER_RECORDING=on` SignalWire also records the
setter's leg of each call and the WAV is fetched into `carrier-recordings/` in the data folder. Say so on the call where the law there asks for it.

It has run on SignalWire's phone network from a trial account. The number dialled was the account's own, so each call left on one leg and came back on
another and nobody's phone rang. The person at the other end was scripted, on a second media stream.

- [Outbound](setter/carrier/outbound.md): the setter dialled, answered a price objection, booked on HighLevel, mailed the confirmation, wrote the
  Google Sheet and sent n8n the finished call.
- [Inbound with questions](setter/carrier/questions.md): a hosted model labelled the replies the rules could not read, and the call was booked.
- [Inbound with a warm transfer](setter/carrier/handoff.md) to an Asterisk desk, which recorded the whisper and the caller.

`python scripts/setter_carrier_loop.py outbound` (or `questions`, `handoff`, `objections`) repeats them. It opens Cloudflare quick tunnels and points
the number's voice webhook at them for the length of the run.

The trial sets the limits of this proof. It calls only the account's own and verified numbers, and leaving trial mode needs a card
([trial mode](https://signalwire.com/docs/platform/trial-mode)). The trial number cannot send texts: SignalWire refused the confirmation text with code
21717, "From must belong to an active campaign".

## A local model for what the rules cannot read

`--llm` asks `qwen3.5:4b` (or `SIPCLERK_LLM`) under Ollama about a reply the rules could not read. The model is given the question, the reply and the
few labels that question allows, and answers with one of them. It never words a line or picks the next step:

- A sentence the rules do read never reaches it, including a request to stop calling.
- The model is loaded when the setter starts and again as a call begins, since Ollama drops an idle one.
- No answer, "unclear" or a label the question does not offer leaves the sentence to the rules, which ask again.
- A time it picked out is said back ("I have today at 12:30 PM. Does that work for you?") before anything is booked.
- If it reads a wish to cancel, the call goes to a person. Only the rules cancel an appointment.

On 26 sentences written to get past the rules it gave an acceptable label to 21, in a median 131 ms each on one desktop GPU:
[the sentences and what it said](setter/reader.md). `python scripts/setter_reader_check.py` measures another model the same way.
In [the whole call](setter/local-model.md) it was asked seven times and the call ended booked; without `--llm` the same scripted caller is handed to a
person at the offer.

## Settings

The campaign (wording, hours, thresholds, booking length, answers to questions) is [`campaigns/fernway.yaml`](../campaigns/fernway.yaml). Keys come
from the environment and are never printed.

| Variable | For |
|---|---|
| `SIPCLERK_GHL_TOKEN`, `SIPCLERK_GHL_LOCATION` | HighLevel calendar and CRM: a sub-account Private Integration Token and its location id |
| `SIPCLERK_GOOGLE_TOKEN_FILE`, `SIPCLERK_GOOGLE_CALENDAR` | Google Calendar: an authorized-user token file with the calendar scope, and a calendar id |
| `SIPCLERK_CALENDLY_TOKEN`, `SIPCLERK_CALENDLY_EVENT_TYPE` | Calendly: a personal access token and an event type URI |
| `SIPCLERK_SMTP_HOST`, `_PORT`, `_USER`, `_PASSWORD`, `_FROM` | A mail server. Unset, mail goes to a catcher on this machine and is not delivered |
| `SIPCLERK_SHEET_ID` | A real Google Sheet for the lead table, with `SIPCLERK_GOOGLE_TOKEN_FILE` (spreadsheets scope). Unset, a local stand-in |
| `SIPCLERK_MAIL_ONLY_TO` | Send mail to this address and no other |
| `SIPCLERK_DESK_URI` | The SIP address of the desk phone. Unset, a stand-in desk phone answers |
| `GROQ_API_KEY` | Optional: a hosted model writes the CRM summary. Unset, it is built from the answers |
| `ELEVENLABS_API_KEY` | For `--voice elevenlabs`. `SIPCLERK_ELEVENLABS_MAX_CHARS` (3000), `SIPCLERK_ELEVENLABS_MODEL`, `SIPCLERK_TTS_CACHE` |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_NUMBER` | For `--carrier twilio` |
| `SIGNALWIRE_SPACE`, `SIGNALWIRE_PROJECT`, `SIGNALWIRE_TOKEN`, `SIGNALWIRE_SIGNING_KEY`, `SIGNALWIRE_NUMBER` | For `--carrier signalwire` |
| `SIPCLERK_CARRIER_RECORDING` | `on` has a real carrier record each call and keeps the WAV |
| `SIPCLERK_SMS`, `SIPCLERK_SMS_ONLY_TO` | `on` confirms bookings by text too; the second limits texts to one number |
| `OLLAMA_URL`, `SIPCLERK_LLM` | For `--llm`: where Ollama listens and which model |

The HighLevel token needs: contacts, contact notes, calendars, calendar events, users (read), custom fields and medias.

## Run it

```
pip install -r requirements-voice.txt
python scripts/fetch_models.py
python -m sipclerk setter                          # HighLevel stand-in, dashboard on http://127.0.0.1:8800
python -m sipclerk setter --calendar highlevel     # a real HighLevel sub-account
python -m sipclerk setter --voice elevenlabs --llm # an ElevenLabs voice, and a local model for what the rules miss
python scripts/setter_run.py                       # four whole calls with scripted callers, one markdown file each
python scripts/setter_run.py --only plain --llm    # a caller the rules alone cannot follow
python scripts/setter_run.py --only outbound --twilio-standin     # carried over Media Streams by the Twilio stand-in
python scripts/setter_carrier_loop.py outbound    # on SignalWire's network, calling the account's own number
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

- Caller speech is read by rules. Without `--llm`, a rewording they do not know gets "Sorry, I did not catch that", then a person or a callback.
- The model is asked only when no rule has an answer, so it cannot correct a rule that reads a sentence wrongly ("Wednesday is out" offers Wednesday),
  and any words are still taken as a business name.
- English only.
- The email is the confirmation. A text goes only from a carrier account that may send texts, and none has been delivered.
- HighLevel appointments are made with notifications off, so no HighLevel workflow or reminder fires from this code.
- The people on every call are scripted. The carrier calls went from the account's number to itself, so no handset, human voice or noisy line has been
  on one.

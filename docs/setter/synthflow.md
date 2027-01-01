# The setter behind a Synthflow agent

Synthflow runs the conversation; this repository keeps the logic and the records. `sipclerk/setter/synthflow.py` is written from docs.synthflow.ai and tested with `tests/test_synthflow.py` against stand-ins. No call has gone through a Synthflow account.

| Synthflow setting | Route | What it does |
| --- | --- | --- |
| Custom action before offering a time | `POST /synthflow/availability` | reads the free times from the calendar and returns the first three |
| Custom action to book | `POST /synthflow/book` | books only a time the calendar offers, once per call, and gives other times when it is taken |
| `external_webhook_url` on the call or agent | `POST /synthflow/post-call` | checks the signature, then files the contact, note, outcome and answers in HighLevel, once |

Both actions send `{"call_id": "<call_id>", ...}` and an `Authorization: Bearer <token>` header set on the action, since Synthflow signs only its webhooks. The post-call signature is an HMAC-SHA256 of the `call_id` with the workspace's webhook signing secret, base64 encoded.

`SynthflowClient` makes an agent (`POST /v2/assistants`) and starts an outbound call (`POST /v2/calls`).

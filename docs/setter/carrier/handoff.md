# Inbound call: handed to a person with a warm transfer, with an ElevenLabs voice, on SignalWire's phone network

Run 2027-01-02 with `scripts/setter_run.py`, campaign clock starting Monday 2027-01-04 10:00 CST. Calendar: a local stand-in for HighLevel, which is also the CRM. Audio: real SIP and RTP, Silero VAD, Whisper `small.en` and Kokoro for the other side. The agent speaks with ElevenLabs (model `eleven_flash_v2_5`, voice `EXAVITQu4vr4xnSDxMaL`, 8 kHz PCM): 0 sentences rendered (0 characters, billed as 0), 8 played from the disk cache, 0 said by the local voice instead. The agent speaks first on this call because it answers it. The call went through SignalWire (a trial account) and came back to the account's own number, so nobody's phone rang: one leg to the setter and one to the scripted person, each over its own media stream through a public tunnel. The lead table is a real Google Sheet. The person on the other end is scripted and speaks in a synthetic voice, so their lines below are what Whisper heard.

Outcome: **handed off**. Prospect asked to talk to a real person; call handed off.

## Transcript

    00:00  Agent   Thank you for calling Fernway Growth. This is the automated assistant. What can I help you with today?
    00:11  Caller  Do you work with dentists?
    00:11  Agent   Yes, we work with dental practices and other local clinics. What can I help you with today?
    00:23  Caller  Can I talk to a real person, please?
    00:23  Agent   One moment, I will connect you with a person.

## What the setter did

- warm transfer (asked for a person): connected to the desk

Recording of both sides: 67 seconds of WAV.

## Filed in the CRM and read back

- contact `6h8VWHE4DqkVcoUz`, note `nVjO6sHh_oclC2h4`
- note read back with the outcome and the recording link: yes
- the three custom fields read back with the values written: yes
- recording link stored on the contact: yes

## What SignalWire reports

- outbound-api: completed, 68 seconds, call `7db26f54-63f9-4c72-9531-cf732e327928`
- inbound: completed, 68 seconds, call `28cf81df-e926-4c8e-9c49-8c5390e2d3c0`

## The carrier's recording of the setter's leg

- `28cf81df-e926-4c8e-9c49-8c5390e2d3c0-bda40cfd-8ff9-414d-a723-dec98cc04f52.wav`: 65 seconds, 1 channel, 8000 Hz

## What the desk phone heard

The desk was Asterisk 22 in Docker on this machine (`pbx/desk`). It answered the transfer and recorded 40 seconds of what reached it. Whisper `small.en` on that recording:

> handing you a caller from the appointment center, name not given, reason asked for a person. Thanks, I have a question about my invoice. You

# Inbound call: handed to a person with a warm transfer, with an ElevenLabs voice

Run 2027-01-02 with `scripts/setter_run.py`, campaign clock starting Monday 2027-01-04 10:00 CST. Calendar: a real HighLevel developer sandbox, which is also the CRM. Audio: real SIP and RTP, Silero VAD, Whisper `small.en` and Kokoro for the other side. The agent speaks with ElevenLabs (model `eleven_flash_v2_5`, voice `EXAVITQu4vr4xnSDxMaL`, 8 kHz PCM): 0 sentences rendered (0 characters, billed as 0), 8 played from the disk cache, 0 said by the local voice instead. The lead table is a real Google Sheet. The person on the other end is scripted and speaks in a synthetic voice, so their lines below are what Whisper heard.

Outcome: **handed off**. Prospect asked to talk to a real person; call handed off.

## Transcript

    00:00  Agent   Thank you for calling Fernway Growth. This is the automated assistant. What can I help you with today?
    00:11  Caller  Do you work with dentists?
    00:11  Agent   Yes, we work with dental practices and other local clinics. What can I help you with today?
    00:22  Caller  Can I talk to a real person, please?
    00:22  Agent   One moment, I will connect you with a person.

## What the setter did

- warm transfer (asked for a person): connected to the desk

Recording of both sides: 65 seconds of WAV.

## Filed in the CRM and read back

- contact `MQUeNvmOCAkEQ0yqJPGF`, note `oBrw62fYdzjjvwJayv4M`
- note read back with the outcome and the recording link: yes
- the three custom fields read back with the values written: yes
- recording link stored on the contact: yes

## What the desk phone heard

The desk was Asterisk 22 in Docker (`pbx/desk`), not this repo's own SIP code. It answered the transfer and recorded 40 seconds of what reached it. Whisper `small.en` on that recording:

> handing you a caller from the appointment center, name not given, reason asked for a person. Thanks, I have a question about my invoice. You

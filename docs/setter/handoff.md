# Inbound call: handed to a person with a warm transfer

Run 2027-01-02 with `scripts/setter_run.py`, campaign clock starting Monday 2027-01-04 10:00 CST. Calendar: a real HighLevel developer sandbox, which is also the CRM. Audio: real SIP and RTP, Silero VAD, Whisper `small.en` and Kokoro on the CPU. The person on the other end is scripted and speaks in a synthetic voice, so their lines below are what Whisper heard.

Outcome: **handed off**. Caller: handed off.

## Transcript

    00:00  Agent   Thank you for calling Fernway Growth. This is the automated assistant. What can I help you with today?
    00:11  Caller  Do you work with dentists?
    00:11  Agent   Yes, we work with dental practices and other local clinics. What can I help you with today?
    00:23  Caller  Can I talk to a real person, please?
    00:23  Agent   One moment, I will connect you with a person.

## What the setter did

- warm transfer (asked for a person): connected to the desk

Recording of both sides: 74 seconds of WAV.

## What the desk phone heard

Transcribed from the audio received on the desk phone: "Handing you a caller from the appointment center. Name not given. Reason asked for a person. Thanks. I have a question about my invoice. you"

## Filed in the CRM and read back

- contact `MQUeNvmOCAkEQ0yqJPGF`, note `S9VfjUa1MCfS4zfE9UQh`
- note read back with the outcome and the recording link: yes
- the three custom fields read back with the values written: yes
- recording link stored on the contact: yes

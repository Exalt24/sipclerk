# Inbound call from someone already booked: moved to another time

Run 2027-01-02 with `scripts/setter_run.py`, campaign clock starting Monday 2027-01-04 10:00 CST. Calendar: a real HighLevel developer sandbox, which is also the CRM. Audio: real SIP and RTP, Silero VAD, Whisper `small.en` and Kokoro on the CPU. The person on the other end is scripted and speaks in a synthetic voice, so their lines below are what Whisper heard.

Outcome: **rescheduled**. Maria Lopez: rescheduled. Wants more leads and bookings. Budget $2000 a month. Wants to start now. Decision maker: yes. Time: tomorrow at 2:30 PM.

## Transcript

    00:00  Agent   Thank you for calling Fernway Growth. This is the automated assistant. Welcome back, Maria. I have you down for today at 12:30 PM. Do you want to keep that time, move it, or is it something else?
    00:17  Caller  Can we move it to a different time?
    00:17  Agent   Let me check the calendar.
    00:17  Agent   I have today at 1 PM or tomorrow at 2:30 PM. Which one works for you?
    00:29  Caller  The second one please.
    00:29  Agent   One moment while I book that.
    00:30  Agent   Done. Your call is now tomorrow at 2:30 PM. I sent a new confirmation. Talk to you then.

## What the setter did

- GoHighLevel: 154 free times read, offering 2027-01-04T13:00:00-06:00, 2027-01-05T14:30:00-06:00
- GoHighLevel: booked knvKJojxAuMYGURqT63c at 2027-01-05T14:30:00-06:00
- confirmation email to maria.lopez@example.com: sent
- GoHighLevel: cancelled 5nc7Mr2toZIKurYFFpAF

Recording of both sides: 38 seconds of WAV.

## The appointment, read back from GoHighLevel

- id: `knvKJojxAuMYGURqT63c`
- start: 2027-01-05T14:30:00-06:00
- end: 2027-01-05T15:00:00-06:00
- status: confirmed

## Filed in the CRM and read back

- contact `x65IsF5M7mHxlBPgNnr0`, note `UGtwyJYvJ7doEnNDsnHn`
- note read back with the outcome and the recording link: yes
- the three custom fields read back with the values written: yes
- recording link stored on the contact: yes

## Email caught on this machine: Moved: Strategy call with Fernway Growth, Tuesday, January 5 at 2:30 PM CST

To: maria.lopez@example.com (attached: invite.ics)

    Hi Maria,
    
    Your 30 minute call with Fernway Growth is now Tuesday, January 5 at 2:30 PM CST.
    The attached file adds it to your calendar.
    
    To change the time, call us back on the same number.
    
    Fernway Growth

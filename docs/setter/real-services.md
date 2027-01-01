# Outbound call to an uploaded lead: a price objection, then booked, with an ElevenLabs voice, read with a local language model

Run 2027-01-02 with `scripts/setter_run.py`, campaign clock starting Monday 2027-01-04 10:00 CST. Calendar: a real HighLevel developer sandbox, which is also the CRM. Audio: real SIP and RTP, Silero VAD, Whisper `small.en` and Kokoro for the other side. The agent speaks with ElevenLabs (model `eleven_flash_v2_5`, voice `EXAVITQu4vr4xnSDxMaL`, 8 kHz PCM): 0 sentences rendered (0 characters, billed as 0), 18 played from the disk cache, 0 said by the local voice instead. Replies the rules cannot read were labelled by `qwen3.5:4b` under Ollama on this machine (0 replies so far, 0 requests failed); the code decided what each label does. The confirmation went through smtp.gmail.com to my own address, masked below. The lead table is a real Google Sheet. The finished call was sent to n8n running on this machine. The person on the other end is scripted and speaks in a synthetic voice, so their lines below are what Whisper heard.

Outcome: **booked**. Maria Lopez: booked. Wants more leads and bookings. Budget $2000 a month. Wants to start now. Decision maker: yes. Objections: price. Time: today at 12:30 PM.

## Transcript

    00:07  Caller  Harbor Dental, this is Maria.
    00:07  Agent   Hi Maria, this is the automated assistant calling for Fernway Growth. We help local businesses get more customers from online marketing. Do you have two minutes for a few quick questions?
    00:21  Caller  Sure, go ahead.
    00:21  Agent   Thanks. What would you like more of from your marketing right now?
    00:30  Caller  We would like more new patients.
    00:30  Agent   Thanks. About how much can you put into marketing in a month, including ad spend?
    00:40  Caller  How much do you charge?
    00:40  Agent   That is fair. The call is free, and the monthly fee depends on your area and your goal, so you get a number in writing before you decide anything. About how much can you put into marketing in a month, including ad spend?
    00:58  Caller  about $2,000 a month.
    00:58  Agent   Thanks. When would you like to get started?
    01:05  Caller  as soon as possible.
    01:05  Agent   Thanks. Are you the person who makes the decision on marketing?
    01:13  Caller  Yes, that is me.
    01:13  Agent   Thanks. Would you like a free thirty minute strategy call with our team lead?
    01:22  Caller  Yes, that would be great.
    01:22  Agent   Let me check the calendar.
    01:23  Agent   I have today at 12:30 PM or tomorrow at 2 PM. Which one works for you?
    01:33  Caller  The first one works.
    01:33  Agent   One moment while I book that.
    01:38  Agent   You are booked for today at 12:30 PM. I sent a confirmation to your email. Talk to you then.

## What the setter did

- GoHighLevel: 156 free times read, offering 2027-01-04T12:30:00-06:00, 2027-01-05T14:00:00-06:00
- GoHighLevel: booked EBifcuVmR2NY6ZUqE3pG at 2027-01-04T12:30:00-06:00
- confirmation email to <my own address>: sent

Recording of both sides: 105 seconds of WAV.

## The appointment, read back from GoHighLevel

- id: `EBifcuVmR2NY6ZUqE3pG`
- start: 2027-01-04T12:30:00-06:00
- end: 2027-01-04T13:00:00-06:00
- status: confirmed

## Filed in the CRM and read back

- contact `2F2gJIDyjVMPBxuIlECD`, note `slVhip58tkntRkVtFV7G`
- note read back with the outcome and the recording link: yes
- the three custom fields read back with the values written: yes
- recording link stored on the contact: yes

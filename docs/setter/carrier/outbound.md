# Outbound call to an uploaded lead: a price objection, then booked, with an ElevenLabs voice, on SignalWire's phone network

Run 2027-01-02 with `scripts/setter_carrier_loop.py`, campaign clock starting Monday 2027-01-04 10:00 CST. Calendar: a real HighLevel developer sandbox, which is also the CRM. Audio: real SIP and RTP, Silero VAD, Whisper `small.en` and Kokoro for the other side. The agent speaks with ElevenLabs (model `eleven_flash_v2_5`, voice `EXAVITQu4vr4xnSDxMaL`, 8 kHz PCM): 2 sentences rendered (80 characters, billed as 40), 16 played from the disk cache, 0 said by the local voice instead. The call went through SignalWire (a trial account) and came back to the account's own number, so nobody's phone rang: one leg to the setter and one to the scripted person, each over its own media stream through a public tunnel. Replies the rules cannot read were labelled by `openai/gpt-oss-20b` by Groq; the code decided what each label does. The confirmation went through smtp.gmail.com to my own address, masked below. The lead table is a real Google Sheet. The finished call was sent to n8n running on this machine. The person on the other end is scripted and speaks in a synthetic voice, so their lines below are what Whisper heard.

Outcome: **booked**. Maria Lopez from Harbor Dental booked a strategy call for today at 2:30 PM. She has a monthly marketing budget of $2,000 and is the decision maker.

## Transcript

    00:09  Caller  Harbor Dental, this is Maria.
    00:09  Agent   Hi Maria, this is the automated assistant calling for Fernway Growth. We help local businesses get more customers from online marketing. Do you have two minutes for a few quick questions?
    00:25  Caller  Sure, go ahead.
    00:25  Agent   Thanks. What would you like more of from your marketing right now?
    00:35  Caller  We would like more new patients.
    00:35  Agent   Thanks. About how much can you put into marketing in a month, including ad spend?
    00:46  Caller  How much do you charge?
    00:46  Agent   That is fair. The call is free, and the monthly fee depends on your area and your goal, so you get a number in writing before you decide anything. About how much can you put into marketing in a month, including ad spend?
    01:05  Caller  about $2,000 a month.
    01:05  Agent   Thanks. When would you like to get started?
    01:14  Caller  as soon as possible.
    01:14  Agent   Thanks. Are you the person who makes the decision on marketing?
    01:23  Caller  Yes, that is me.
    01:23  Agent   Thanks. Would you like a free thirty minute strategy call with our team lead?
    01:34  Caller  Yes, that would be great.
    01:34  Agent   Let me check the calendar.
    01:34  Agent   I have today at 2:30 PM or tomorrow at 2 PM. Which one works for you?
    01:46  Caller  The first one works.
    01:46  Agent   One moment while I book that.
    01:52  Agent   You are booked for today at 2:30 PM. I sent a confirmation to your email. Talk to you then.

## What the setter did

- GoHighLevel: 154 free times read, offering 2027-01-04T14:30:00-05:00, 2027-01-05T14:00:00-05:00
- GoHighLevel: booked n8vXeWWWaDvmgEYHVBcF at 2027-01-04T14:30:00-05:00
- confirmation text to <the account's own number>: not sent
- confirmation email to <my own address>: sent

Recording of both sides: 114 seconds of WAV.

## The appointment, read back from GoHighLevel

- id: `n8vXeWWWaDvmgEYHVBcF`
- start: 2027-01-04T13:30:00-06:00
- end: 2027-01-04T14:00:00-06:00
- status: confirmed

## Filed in the CRM and read back

- contact `2F2gJIDyjVMPBxuIlECD`, note `q6EnigOpDfrDPirAJdGc`
- note read back with the outcome and the recording link: yes
- the three custom fields read back with the values written: yes
- recording link stored on the contact: yes

## What SignalWire reports

- outbound-api: completed, 116 seconds, call `a7218386-4ccf-4b11-9bcb-cb0b416985cd`
- inbound: completed, 117 seconds, call `da2cafb7-0705-4cf3-a592-c715234dceca`

## The carrier's recording of the setter's leg

- `a7218386-4ccf-4b11-9bcb-cb0b416985cd-6c1f39b7-7e54-4d94-846f-2163374d9bc7.wav`: 113 seconds, 1 channel, 8000 Hz

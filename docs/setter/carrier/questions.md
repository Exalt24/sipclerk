# Inbound call from someone who asks her own questions and pushes back, with an ElevenLabs voice, on SignalWire's phone network

Run 2027-01-02 with `scripts/setter_carrier_loop.py`, campaign clock starting Monday 2027-01-04 10:00 CST. Calendar: a real HighLevel developer sandbox, which is also the CRM. Audio: real SIP and RTP, Silero VAD, Whisper `small.en` and Kokoro for the other side. The agent speaks with ElevenLabs (model `eleven_flash_v2_5`, voice `EXAVITQu4vr4xnSDxMaL`, 8 kHz PCM): 2 sentences rendered (74 characters, billed as 36), 23 played from the disk cache, 0 said by the local voice instead. The call went through SignalWire (a trial account) and came back to the account's own number, so nobody's phone rang: one leg to the setter and one to the scripted person, each over its own media stream through a public tunnel. Replies the rules cannot read were labelled by `openai/gpt-oss-20b` by Groq; the code decided what each label does. The lead table is a real Google Sheet. The person on the other end is scripted and speaks in a synthetic voice, so their lines below are what Whisper heard.

Outcome: **booked**. Nora Walsh from Walsh Physio booked a strategy call for today at 2 PM. She confirmed a monthly budget of $1,500 and is the decision maker.

## Transcript

    00:00  Agent   Thank you for calling Fernway Growth. This is the automated assistant. What can I help you with today?
    00:12  Caller  We need the phone to ring more at my physio practice.
    00:13  Agent   Thanks. Can I get your first and last name?
    00:21  Caller  Nora Walsh
    00:21  Agent   Thanks, Nora. What is the name of your business?
    00:29  Caller  Walsh Physio
    00:29  Agent   Thanks. About how much can you put into marketing in a month, including ad spend?
    00:42  Caller  Am I going to be locked in if I sign up with you?
    00:42  Agent   The first term is three months, and after that it runs month to month. About how much can you put into marketing in a month, including ad spend?
    00:57  Caller  about $1500 a month.
    00:57  Agent   Thanks. When would you like to get started?
    01:07  Caller  How soon would the phone actually start ringing?
    01:08  Agent   Ads usually bring the first leads within two weeks, and search ranking takes a few months. When would you like to get started?
    01:20  Caller  Right away.
    01:20  Agent   Thanks. Are you the person who makes the decision on marketing?
    01:30  Caller  Yes, that is me.
    01:30  Agent   Thanks. Would you like a free thirty minute strategy call with our team lead?
    01:41  Caller  Honestly, that is more than we could ever swing.
    01:41  Agent   That is fair. The call is free, and the monthly fee depends on your area and your goal, so you get a number in writing before you decide anything. Would you like a free thirty minute strategy call with our team lead?
    01:59  Caller  Go on then, shoot.
    02:00  Agent   Let me check the calendar.
    02:00  Agent   I have today at 2 PM or tomorrow at 2 PM. Which one works for you?
    02:14  Caller  The first one worksy.
    02:14  Agent   What email address should I send the details to?
    02:24  Caller  info at example.com
    02:24  Agent   I have info at example dot com. Is that right?
    02:34  Caller  Yes, that is right.
    02:34  Agent   One moment while I book that.
    02:35  Agent   You are booked for today at 2 PM. I sent a confirmation to your email. Talk to you then.

## What the setter did

- language model, on a reply the rules could not read: unclear
- language model, on a reply the rules could not read: answer_4
- language model, on a reply the rules could not read: answer_6
- language model, on a reply the rules could not read: price
- language model, on a reply the rules could not read: yes
- GoHighLevel: 153 free times read, offering 2027-01-04T14:00:00-06:00, 2027-01-05T14:00:00-06:00
- GoHighLevel: booked R6IsMt6IcWQOynBIOqIk at 2027-01-04T14:00:00-06:00
- confirmation text to <the account's own number>: not sent
- confirmation email to info@example.com: sent

Recording of both sides: 162 seconds of WAV.

## The appointment, read back from GoHighLevel

- id: `R6IsMt6IcWQOynBIOqIk`
- start: 2027-01-04T14:00:00-06:00
- end: 2027-01-04T14:30:00-06:00
- status: confirmed

## Filed in the CRM and read back

- contact `QJ9OGYjJfXINHBxlgIUO`, note `XxEzNShIUyplDwH55inI`
- note read back with the outcome and the recording link: yes
- the three custom fields read back with the values written: yes
- recording link stored on the contact: yes

## Email caught on this machine: Confirmed: Strategy call with Fernway Growth, Monday, January 4 at 2:00 PM CST

To: info@example.com (attached: invite.ics)

    Hi Nora,
    
    Your 30 minute call with Fernway Growth is booked for Monday, January 4 at 2:00 PM CST.
    The attached file adds it to your calendar.
    
    To change the time, call us back on the same number.
    
    Fernway Growth

## What SignalWire reports

- outbound-api: completed, 165 seconds, call `89b5bb40-c343-4428-82de-c60561d9e649`
- inbound: completed, 168 seconds, call `3c77041c-6beb-43e0-af00-d94b21344ba5`

## The carrier's recording of the setter's leg

- `3c77041c-6beb-43e0-af00-d94b21344ba5-11b799be-1f7f-4224-b77e-2eaa6b096567.wav`: 161 seconds, 1 channel, 8000 Hz

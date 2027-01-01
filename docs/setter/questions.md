# Inbound call from someone who asks her own questions and pushes back, with an ElevenLabs voice, read with a local language model

Run 2027-01-02 with `scripts/setter_run.py`, campaign clock starting Monday 2027-01-04 10:00 CST. Calendar: a real HighLevel developer sandbox, which is also the CRM. Audio: real SIP and RTP, Silero VAD, Whisper `small.en` and Kokoro for the other side. The agent speaks with ElevenLabs (model `eleven_flash_v2_5`, voice `EXAVITQu4vr4xnSDxMaL`, 8 kHz PCM): 13 sentences rendered (509 characters, billed as 254), 12 played from the disk cache, 0 said by the local voice instead. Replies the rules cannot read were labelled by `openai/gpt-oss-20b` by Groq; the code decided what each label does. The lead table is a real Google Sheet. The person on the other end is scripted and speaks in a synthetic voice, so their lines below are what Whisper heard.

Outcome: **booked**. Nora Walsh from Walsh Physio booked a strategy call for today at 1 PM. She confirmed a monthly marketing budget of $1,500 and is the decision maker.

## Transcript

    00:00  Agent   Thank you for calling Fernway Growth. This is the automated assistant. What can I help you with today?
    00:13  Caller  We need the phone to ring more at my physio practice.
    00:13  Agent   Thanks. Can I get your first and last name?
    00:21  Caller  Nora Walsh
    00:21  Agent   Thanks, Nora. What is the name of your business?
    00:29  Caller  Walsh Physio
    00:29  Agent   Thanks. About how much can you put into marketing in a month, including ad spend?
    00:40  Caller  Am I going to be locked in if I sign up with you?
    00:41  Agent   The first term is three months, and after that it runs month to month. About how much can you put into marketing in a month, including ad spend?
    00:56  Caller  about $1500 a month.
    00:56  Agent   Thanks. When would you like to get started?
    01:05  Caller  How soon would the phone actually start ringing?
    01:05  Agent   Ads usually bring the first leads within two weeks, and search ranking takes a few months. When would you like to get started?
    01:17  Caller  Right away.
    01:17  Agent   Thanks. Are you the person who makes the decision on marketing?
    01:26  Caller  Yes, that is me.
    01:26  Agent   Thanks. Would you like a free thirty minute strategy call with our team lead?
    01:37  Caller  Honestly, that is more than we could ever swing.
    01:37  Agent   That is fair. The call is free, and the monthly fee depends on your area and your goal, so you get a number in writing before you decide anything. Would you like a free thirty minute strategy call with our team lead?
    01:55  Caller  Go on then, shoot.
    01:55  Agent   Let me check the calendar.
    01:55  Agent   I have today at 1 PM or tomorrow at 2 PM. Which one works for you?
    02:06  Caller  The first one worksy.
    02:06  Agent   What email address should I send the details to?
    02:15  Caller  info at example.com
    02:15  Agent   I have info at example dot com. Is that right?
    02:24  Caller  Yes, that is right.
    02:24  Agent   One moment while I book that.
    02:25  Agent   You are booked for today at 1 PM. I sent a confirmation to your email. Talk to you then.

## What the setter did

- language model, on a reply the rules could not read: unclear
- language model, on a reply the rules could not read: answer_4
- language model, on a reply the rules could not read: answer_6
- language model, on a reply the rules could not read: price
- language model, on a reply the rules could not read: yes
- GoHighLevel: 155 free times read, offering 2027-01-04T13:00:00-06:00, 2027-01-05T14:00:00-06:00
- GoHighLevel: booked ustcHHoifG60Ln02GTwR at 2027-01-04T13:00:00-06:00
- confirmation email to info@example.com: sent

Recording of both sides: 152 seconds of WAV.

## The appointment, read back from GoHighLevel

- id: `ustcHHoifG60Ln02GTwR`
- start: 2027-01-04T13:00:00-06:00
- end: 2027-01-04T13:30:00-06:00
- status: confirmed

## Filed in the CRM and read back

- contact `QJ9OGYjJfXINHBxlgIUO`, note `GCcpTV26kurbtv9S8tZx`
- note read back with the outcome and the recording link: yes
- the three custom fields read back with the values written: yes
- recording link stored on the contact: yes

## Email caught on this machine: Confirmed: Strategy call with Fernway Growth, Monday, January 4 at 1:00 PM CST

To: info@example.com (attached: invite.ics)

    Hi Nora,
    
    Your 30 minute call with Fernway Growth is booked for Monday, January 4 at 1:00 PM CST.
    The attached file adds it to your calendar.
    
    To change the time, call us back on the same number.
    
    Fernway Growth

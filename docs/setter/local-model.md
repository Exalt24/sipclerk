# Inbound call from someone who answers in their own words, read with a local language model

Run 2027-01-02 with `scripts/setter_run.py`, campaign clock starting Monday 2027-01-04 10:00 CST. Calendar: a local stand-in for HighLevel, which is also the CRM. Audio: real SIP and RTP, Silero VAD, Whisper `small.en` and Kokoro on the CPU. Replies the rules cannot read were labelled by `qwen3.5:4b` under Ollama on this machine (7 replies so far, 0 requests failed); the code decided what each label does. The person on the other end is scripted and speaks in a synthetic voice, so their lines below are what Whisper heard.

Outcome: **booked**. Priya Shah: booked. In their words: "I run a dental practice and the chairs are half empty". Budget $2000 a month. Wants to start now. Decision maker: shared. Time: today at 12:30 PM.

## Transcript

    00:00  Agent   Thank you for calling Fernway Growth. This is the automated assistant. What can I help you with today?
    00:13  Caller  I run a dental practice and the chairs are half empty.
    00:13  Agent   Thanks. Can I get your first and last name?
    00:20  Caller  Priya Shah
    00:20  Agent   Thanks, Priya. What is the name of your business?
    00:28  Caller  Shawdental
    00:28  Agent   Thanks. About how much can you put into marketing in a month, including ad spend?
    00:39  Caller  Not a single cent, over $2,000 a month.
    00:39  Agent   Thanks. When would you like to get started?
    00:47  Caller  The sooner the better.
    00:48  Agent   Thanks. Are you the person who makes the decision on marketing?
    00:56  Caller  Buck stops here.
    00:57  Agent   Thanks. Would you like a free thirty minute strategy call with our team lead?
    01:06  Caller  Go on then, shoot.
    01:06  Agent   Let me check the calendar.
    01:06  Agent   I have today at 12:30 PM or tomorrow at 2 PM. Which one works for you?
    01:19  Caller  Let us do the sooner of the two.
    01:19  Agent   I have today at 12:30 PM. Does that work for you?
    01:28  Caller  Spot on.
    01:28  Agent   What email address should I send the details to?
    01:37  Caller  info at example.com
    01:37  Agent   I have info at example dot com. Is that right?
    01:45  Caller  Spot on.
    01:45  Agent   One moment while I book that.
    01:45  Agent   You are booked for today at 12:30 PM. I sent a confirmation to your email. Talk to you then.

## What the setter did

- language model, on a reply the rules could not read: unclear
- language model, on a reply the rules could not read: now
- language model, on a reply the rules could not read: shared
- language model, on a reply the rules could not read: yes
- GoHighLevel stand-in: 156 free times read, offering 2027-01-04T12:30:00-06:00, 2027-01-05T14:00:00-06:00
- language model, on a reply the rules could not read: first
- language model, on a reply the rules could not read: yes
- language model, on a reply the rules could not read: yes
- GoHighLevel stand-in: booked 04rtKCv4Hrw3D5gJ at 2027-01-04T12:30:00-06:00
- confirmation email to info@example.com: sent

Recording of both sides: 114 seconds of WAV.

## The appointment, read back from GoHighLevel stand-in

- id: `04rtKCv4Hrw3D5gJ`
- start: 2027-01-04T12:30:00-06:00
- end: 2027-01-04T13:00:00-06:00
- status: confirmed

## Filed in the CRM and read back

- contact `nLGl16gT30qQUslE`, note `q3j49KaMmJH9SpFV`
- note read back with the outcome and the recording link: yes
- the three custom fields read back with the values written: yes
- recording link stored on the contact: yes

## Email caught on this machine: Confirmed: Strategy call with Fernway Growth, Monday, January 4 at 12:30 PM CST

To: info@example.com (attached: invite.ics)

    Hi Priya,
    
    Your 30 minute call with Fernway Growth is booked for Monday, January 4 at 12:30 PM CST.
    The attached file adds it to your calendar.
    
    To change the time, call us back on the same number.
    
    Fernway Growth

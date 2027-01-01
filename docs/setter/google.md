# Inbound call booked on Google Calendar

Run 2027-01-02 with `scripts/setter_run.py`, campaign clock starting Monday 2027-01-04 10:00 CST. Calendar: a real Google Calendar (the CRM is HighLevel when its token is set). Audio: real SIP and RTP, Silero VAD, Whisper `small.en` and Kokoro on the CPU. The person on the other end is scripted and speaks in a synthetic voice, so their lines below are what Whisper heard.

Outcome: **booked**. Jordan Miller: booked. Wants more leads and bookings. Budget $3000 a month. Wants to start in 1 month. Decision maker: yes. Objections: have someone, send info. Time: tomorrow at 2 PM.

## Transcript

    00:00  Agent   Thank you for calling Fernway Growth. This is the automated assistant. What can I help you with today?
    00:12  Caller  I run a roofing company and I want more leads.
    00:12  Agent   Thanks. Can I get your first and last name?
    00:19  Caller  Jordan Miller
    00:19  Agent   Thanks, Jordan. What is the name of your business?
    00:27  Caller  Miller Roofing
    00:27  Agent   Thanks. About how much can you put into marketing in a month, including ad spend?
    00:37  Caller  We already have an agency.
    00:37  Agent   Good to hear you have help already. The call is a second look at what each lead costs you today, and you keep your agency if the numbers are good. About how much can you put into marketing in a month, including ad spend?
    00:55  Caller  about $3,000 a month.
    00:55  Agent   Thanks. When would you like to get started?
    01:02  Caller  next month.
    01:02  Agent   Thanks. Are you the person who makes the decision on marketing?
    01:10  Caller  Yes, I am.
    01:10  Agent   Thanks. Would you like a free thirty minute strategy call with our team lead?
    01:20  Caller  Can you send me some information first?
    01:20  Agent   Happy to. What email address should I send the details to?
    01:30  Caller  Jordan at example.com
    01:30  Agent   I have jordan at example dot com. Is that right?
    01:39  Caller  Yes, that is right.
    01:39  Agent   I just sent it to you. Would you like a free thirty minute strategy call with our team lead?
    01:49  Caller  Yes, let us do that.
    01:49  Agent   Let me check the calendar.
    01:50  Agent   I have today at 12:30 PM or tomorrow at 2 PM. Which one works for you?
    02:01  Caller  The second one please.
    02:01  Agent   One moment while I book that.
    02:02  Agent   You are booked for tomorrow at 2 PM. I sent a confirmation to your email. Talk to you then.

## What the setter did

- information email to jordan@example.com: sent
- Google Calendar: 156 free times read, offering 2027-01-04T12:30:00-06:00, 2027-01-05T14:00:00-06:00
- Google Calendar: booked 663352bd15dfb624f7de41b75837d48cd832fa7d at 2027-01-05T14:00:00-06:00
- confirmation email to jordan@example.com: sent

Recording of both sides: 130 seconds of WAV.

## The appointment, read back from Google Calendar

- id: `663352bd15dfb624f7de41b75837d48cd832fa7d`
- start: 2027-01-05T14:00:00-06:00
- end: 2027-01-05T14:30:00-06:00
- status: confirmed

## Filed in the CRM and read back

- contact `djQfY791LbPLhPUIKtwe`, note `ZTGFxQ6f3wwNAoH0TDbz`
- note read back with the outcome and the recording link: yes
- the three custom fields read back with the values written: yes
- recording link stored on the contact: yes

## Email caught on this machine: What Fernway Growth does

To: jordan@example.com

    Hi Jordan,
    
    You asked for some information about Fernway Growth.
    
    - We run Google and Meta ads, build landing pages and follow up new leads, mostly for local service businesses.
    - We work with dental practices, other local clinics and home service companies such as roofers and plumbers.
    - The first term is three months, and after that it runs month to month.
    - The ad account and the website stay in your name.
    
    Call us back whenever you want to set up a time.
    
    Fernway Growth

## Email caught on this machine: Confirmed: Strategy call with Fernway Growth, Tuesday, January 5 at 2:00 PM CST

To: jordan@example.com (attached: invite.ics)

    Hi Jordan,
    
    Your 30 minute call with Fernway Growth is booked for Tuesday, January 5 at 2:00 PM CST.
    The attached file adds it to your calendar.
    
    To change the time, call us back on the same number.
    
    Fernway Growth

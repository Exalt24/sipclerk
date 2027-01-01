"""SIMULATED PEOPLE for the appointment setter: the leads it dials and the people who ring the agency. Each listens to the agent over RTP,
transcribes what it heard and answers with a scripted line in a text to speech voice. Every name, business and number (555-02xx) is invented.
"""
from __future__ import annotations

from sipclerk.outbound.standin.prospects import HANG_UP, Persona, ProspectPhones
from sipclerk.sip.phone import SoftPhone

# which question was asked, read from what the caller heard; the first that matches wins
CUES = [
    ("again", r"still there|catch that|did not get that"),
    ("bye", r"good day|goodbye|talk to you then|talk then|will not call"),
    ("connecting", r"connect you"),
    ("desk", r"on the desk"),
    ("existing", r"have you down|keep that time"),
    ("email_check", r"is that right"),
    ("email", r"email address"),
    ("join", r"join the call"),
    ("day", r"what day and time"),
    ("slot", r"which one works|does that work"),
    ("guide", r"starter guide"),
    ("book", r"strategy call with|like a free|leave with your cost"),
    ("decider", r"makes the decision|person who"),
    ("timeline", r"get started"),
    ("budget", r"in a month|put into marketing"),
    ("company", r"name of your business"),
    ("name", r"first and last name"),
    ("need", r"like more of"),
    ("reason", r"help you with"),
    ("minute", r"two minutes|quick questions"),
    ("callback", r"call you back|good time to call|better time"),
]

# the leads on campaigns/setter_leads.csv
LEADS: dict[str, Persona] = {
    "+13125550211": Persona("af_bella", "Harbor Dental, this is Maria.", replies={
        "minute": ["Sure, go ahead."],
        "need": ["We would like more new patients."],
        "budget": ["How much do you charge?", "About two thousand dollars a month."],
        "timeline": ["As soon as possible."],
        "decider": ["Yes, that is me."],
        "book": ["Yes, that would be great."],
        "slot": ["The first one works."]}),
    "+13125550212": Persona("am_michael", "Carter Realty, Sam speaking.", replies={
        "minute": ["I am not interested."], "need": ["No thank you, we are all set."]}),
    "+13125550213": Persona("af_sarah", "Shah Physiotherapy, hello.", replies={
        "minute": ["This is not a good time. Can you call me back tomorrow at two?"]}),
}

# the people who ring the agency
CALLERS: dict[str, Persona] = {
    "+13125550231": Persona("am_adam", "", replies={  # two objections, then books
        "reason": ["I run a roofing company and I want more leads."],
        "name": ["Jordan Miller."],
        "company": ["Miller Roofing."],
        "budget": ["We already have an agency.", "About three thousand dollars a month."],
        "timeline": ["Next month."],
        "decider": ["Yes, I am."],
        "book": ["Can you send me some information first?", "Yes, let us do that."],
        "email": ["jordan at example dot com"],
        "email_check": ["Yes, that is right."],
        "slot": ["The second one, please."]}),
    "+13125550233": Persona("af_sarah", "", replies={  # answers in her own words, which the rules alone cannot follow (needs --llm)
        "reason": ["I run a dental practice and the chairs are half empty."],
        "name": ["Priya Shah."],
        "company": ["Shah Dental."],
        "budget": ["Not a single cent over two thousand dollars a month."],
        "timeline": ["The sooner the better."],
        "decider": ["Buck stops here."],
        "book": ["Go on then, shoot."],
        "slot": ["Let us do the sooner of the two.", "Spot on."],
        "email": ["info at example dot com"],
        "email_check": ["Spot on."]}),
    "+13125550234": Persona("bf_emma", "", replies={  # asks in her own words and pushes back (needs --llm)
        "reason": ["We need the phone to ring more at my physio practice."],
        "name": ["Nora Walsh."],
        "company": ["Walsh Physio."],
        "budget": ["Am I going to be locked in if I sign up with you?", "About fifteen hundred dollars a month."],
        "timeline": ["How soon would the phone actually start ringing?", "Right away."],
        "decider": ["Yes, that is me."],
        "book": ["Honestly, that is more than we could ever swing.", "Go on then, shoot."],
        "slot": ["The first one works."],
        "email": ["info at example dot com"],
        "email_check": ["Yes, that is right."]}),
    "+13125550232": Persona("bm_lewis", "", replies={  # wants a person
        "reason": ["Do you work with dentists?", "Can I talk to a real person, please?"],
        "desk": ["Thanks. I have a question about my invoice.", HANG_UP]}),
    "+13125550211": Persona("af_bella", "", replies={  # the dentist rings back to move her time
        "existing": ["Can we move it to a different time?"],
        "slot": ["The second one, please."]}),
}


async def ring_in(people: ProspectPhones, caller_stack, to_uri: str, number: str, persona: Persona, *, on_call=None) -> None:
    """Place a call to the agency as `persona` and talk until one side hangs up."""
    call, status = await SoftPhone(caller_stack).call(to_uri, from_user=number)
    if call is None:
        raise RuntimeError(f"the inbound line refused the call: {status}")
    if on_call:
        on_call(call)
    try:
        await people.converse(call, persona, persona.replies)
    finally:
        if not call.ended:
            await call.hangup()
        else:
            await call.rtp.close()

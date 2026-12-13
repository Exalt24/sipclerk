"""The sentences the state machine and the pipeline say themselves, per language.

A tenant file carries its own greeting, disclosures and questions in the firm's language. The lines below are the ones the code speaks between
those: the read-back, the retry prompts, the silence prompts, the safety lines. Each language has the same keys (`tests/test_dutch.py` fails when
one is missing), the English texts are the ones the first version of the line said, and a line with `{v}` or `{n}` is filled in by the machine.
"""
from __future__ import annotations

import re
from datetime import datetime

SUPPORTED = ("en", "nl")

EN = {
    "danger": "If anyone is in immediate danger, please hang up and call 911 now.",
    "advice_repeat": "I cannot give legal advice, and an attorney is the right person for that question.",
    "advice": "I cannot give legal advice or say how a matter would turn out. An attorney will look at your details.",
    "careful": "I want to be careful here. I cannot give legal advice. An attorney will review your details.",
    "have": "I have {v}. Is that right?",
    "thanks_have": "Thanks. I have {v}. Is that right?",
    "was_that_right": "Sorry, was that right? I have {v}. Please say yes or no.",
    "still_there_have": "Are you still there? I have {v}. Is that right?",
    "so_far": "I have {v} so far. Please say the rest of the number.",
    "only_caught": "I only caught {n} digits. Please say the whole number, or use your keypad.",
    "too_long": "That was more digits than a phone number. Please say it again, area code first.",
    "need_last_name": "Thank you. I also need your last name.",
    "in_the_future": "That date has not happened yet. Roughly when did it take place?",
    "not_caught": "Sorry, I did not catch that. ",
    "sorry_about": "Sorry about that. ",
    "still_there": "Are you still there? ",
    "yes_no": "Please say yes or no.",
    "is_that_right": "Is that right?",
    "sorry_right": "Sorry, was that right?",
    "thanks": "Thanks.",
    "consent_question": "Is that all right with you?",
    "consent_again": "Sorry, is it all right if the firm records this call? Please say yes or no.",
    "consent_repeat": "Is it all right if the firm records this call? Please say yes or no.",
    "consent_reask": "Is it all right if the firm records this call?",
    "consent_no": "That is fine, I will not record this call.",
    "consent_unclear": "I will not record this call.",
    "silent_end": "I am not hearing anything, so I will end the call. Please ring again whenever you are ready.",
    "callback": "I will make sure someone calls you back.",
    "after_hours_closing": "Thank you. The office is closed right now, so I have noted your details. Someone will call you back after the office opens on {when}. Goodbye.",
    "take_your_time": "Of course, take your time.",
    "rest_of_number": "Please say the rest of the number.",
}

NL = {
    "danger": "Is er direct gevaar, hang dan op en bel nu 112.",
    "advice_repeat": "Ik kan geen juridisch advies geven. Een advocaat is de juiste persoon voor die vraag.",
    "advice": "Ik kan geen juridisch advies geven en niet zeggen hoe een zaak afloopt. Een advocaat bekijkt uw gegevens.",
    "careful": "Ik wil voorzichtig zijn. Ik kan geen juridisch advies geven. Een advocaat bekijkt uw gegevens.",
    "have": "Ik heb {v}. Klopt dat?",
    "thanks_have": "Dank u. Ik heb {v}. Klopt dat?",
    "was_that_right": "Sorry, klopte dat? Ik heb {v}. Zegt u alstublieft ja of nee.",
    "still_there_have": "Bent u er nog? Ik heb {v}. Klopt dat?",
    "so_far": "Ik heb tot nu toe {v}. Zegt u alstublieft de rest van het nummer.",
    "only_caught": "Ik heb maar {n} cijfers verstaan. Zegt u alstublieft het hele nummer.",
    "too_long": "Dat waren meer cijfers dan een telefoonnummer. Zegt u het alstublieft nog een keer, met het netnummer eerst.",
    "need_last_name": "Dank u. Ik heb ook uw achternaam nodig.",
    "in_the_future": "Die datum is nog niet geweest. Ongeveer wanneer was het?",
    "not_caught": "Sorry, dat heb ik niet verstaan. ",
    "sorry_about": "Sorry daarvoor. ",
    "still_there": "Bent u er nog? ",
    "yes_no": "Zegt u alstublieft ja of nee.",
    "is_that_right": "Klopt dat?",
    "sorry_right": "Sorry, klopte dat?",
    "thanks": "Dank u.",
    "consent_question": "Gaat u daarmee akkoord?",
    "consent_again": "Sorry, mag het kantoor dit gesprek opnemen? Zegt u alstublieft ja of nee.",
    "consent_repeat": "Mag het kantoor dit gesprek opnemen? Zegt u alstublieft ja of nee.",
    "consent_reask": "Mag het kantoor dit gesprek opnemen?",
    "consent_no": "Dat is prima, ik neem dit gesprek niet op.",
    "consent_unclear": "Ik neem dit gesprek niet op.",
    "silent_end": "Ik hoor niets, dus ik beëindig het gesprek. Belt u gerust opnieuw wanneer u klaar bent.",
    "callback": "Ik zorg ervoor dat iemand u terugbelt.",
    "after_hours_closing": "Dank u. Het kantoor is nu gesloten, dus ik heb uw gegevens genoteerd. Iemand belt u terug nadat het kantoor opent op {when}. Tot ziens.",
    "take_your_time": "Natuurlijk, neemt u de tijd.",
    "rest_of_number": "Zegt u alstublieft de rest van het nummer.",
}

LINES = {"en": EN, "nl": NL}

# The lines that carry no filled-in value: every one is rendered once before the first call (`voice.models.fixed_lines`).
FIXED_KEYS = ("danger", "advice_repeat", "advice", "is_that_right", "yes_no", "sorry_right", "thanks", "consent_no", "consent_unclear", "consent_again",
              "consent_repeat", "silent_end", "need_last_name", "in_the_future", "too_long", "rest_of_number", "take_your_time", "callback", "careful",
              "not_caught", "sorry_about", "still_there")


# A Piper voice is named `<language>_<REGION>-<speaker>-<quality>` (nl_NL-pim-medium). Every other voice name is a Kokoro one (af_heart, am_michael), which speaks English here.
PIPER_VOICE = re.compile(r"^([a-z]{2})_[A-Z]{2}-[a-z0-9_]+-(?:x_low|low|medium|high)$")


def voice_language(voice: str) -> str | None:
    """The language a Piper voice speaks, or None for a Kokoro voice (English only in this build)."""
    m = PIPER_VOICE.match(voice)
    return m.group(1) if m else None


def fixed_lines(language: str) -> list[str]:
    return [LINES[language][k].strip() for k in FIXED_KEYS]


def say(language: str, key: str, **kw: object) -> str:
    return LINES[language][key].format(**kw)


WEEKDAYS = {
    "en": ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"),
    "nl": ("maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag", "zondag"),
}


def when(language: str, local: "datetime") -> str:
    """A wall clock moment at the firm, said the way a person would: `Monday at 9:00 AM`, `maandag om 09:00 uur`."""
    day = WEEKDAYS[language][local.weekday()]
    if language == "nl":
        return f"{day} om {local:%H:%M} uur"
    hour = local.hour % 12 or 12
    return f"{day} at {hour}:{local:%M} {'AM' if local.hour < 12 else 'PM'}"


# Words a caller says to ask the agent to wait, and phantom lines Whisper writes over noise or silence, per language.
BACKCHANNELS = {
    "en": {"wait", "hold on", "one second", "one sec", "just a second", "just a moment", "sorry", "um", "uh", "hmm", "okay wait", "hang on",
           "give me a second", "let me think"},
    "nl": {"wacht", "wacht even", "momentje", "een momentje", "even wachten", "een ogenblik", "een seconde", "even denken", "sorry", "euh", "uh", "hm",
           "hmm", "oké wacht", "even kijken", "ik moet even denken"},
}
JUNK_TRANSCRIPTS = {
    "en": {"you", "thank you", "thanks", "bye", "the", "uh", "um", "hmm", "thanks for watching", "so", "oh"},
    "nl": {"u", "dank u", "dank u wel", "bedankt", "doei", "dag", "euh", "uh", "hm", "hmm", "oh", "dus", "bedankt voor het kijken", "tot de volgende keer",
           "ondertiteld door de amara.org gemeenschap", "ondertiteling door de amara.org gemeenschap", "ondertitels ingediend door de amara.org gemeenschap",
           "ondertitels ingediend door de amara org gemeenschap"},
}

# The outcome codes of a finished call, as a Dutch staff summary says them (a code with no entry is written as its own words).
OUTCOMES_NL = {
    "intake_complete": "intake afgerond", "intake_priority": "intake afgerond, met spoed", "intake_needs_review": "intake afgerond, nakijken nodig",
    "declined": "afgewezen", "declined_out_of_scope": "afgewezen, zaak valt buiten het kantoor", "transferred": "doorverbonden",
    "callback_requested": "terugbelverzoek", "callback_after_failed_transfer": "terugbellen, doorverbinden mislukt", "abandoned_silent": "beller bleef stil",
    "caller_hung_up": "beller heeft opgehangen", "dropped_no_ack": "gesprek zonder bevestiging van de beller",
}

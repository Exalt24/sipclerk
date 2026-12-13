"""The Dutch path without any speech model: the readers, the guard, the lines, the machine, the tenant file, the model routing and a whole call with stand-in models.

The recogniser and the voice are tested separately in test_dutch_speech.py (real Whisper and Piper, needs the downloads). Everything here runs in the plain
`python -m pytest`, so CI runs it.
"""
import asyncio
import re
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from conftest import AFTER_HOURS, IN_HOURS
from fake_models import FakeModels
from sipclerk import guard
from sipclerk.intake import lines, parsers, parsers_nl as nl
from sipclerk.intake.machine import Hangup, IntakeMachine, Say, StartTransfer, Submit
from sipclerk.labrun import LabRig
from sipclerk.sip.phone import SoftPhone
from sipclerk.tenants import TenantConfig, TenantError, TenantRegistry, load_file
from sipclerk.voice import models as vm
from sipclerk.voice.llm import Llm

ROOT = Path(__file__).resolve().parent.parent
TODAY = date(2026, 10, 27)
KEY = bytes(range(32)) * 2


@pytest.fixture(scope="module")
def nl_registry():
    return TenantRegistry.from_dir(ROOT / "tenants" / "nl")


@pytest.fixture
def firm(nl_registry):
    return nl_registry.by_id("vandijkvos")


def says(actions):
    return [a.text for a in actions if isinstance(a, Say)]


def start(firm, now=IN_HOURS, caller="+31612345678"):
    m = IntakeMachine(firm, "c1", caller, now)
    return m, m.begin()


def run(m, *utterances):
    out = []
    for u in utterances:
        out += m.handle_text(u)
    return out


GOOD_CALL = ["Mijn naam is Jan Bakker.", "Ja, dat klopt.", "Nul zes, een twee, drie vier, vijf zes, zeven acht.", "Ja.", "Nee, liever niet.",
             "Mijn man en ik willen scheiden en we moeten de omgangsregeling regelen.", "Wij wonen in Utrecht.", "Nee, die is er niet.",
             "Mijn man en ik gaan scheiden en we hebben twee kinderen."]


# ----------------------------------------------------------------------------------------------- readers: yes or no


@pytest.mark.parametrize("said,answer", [
    ("Ja", True), ("Ja, dat klopt.", True), ("Jawel", True), ("Dat klopt", True), ("Prima, ga uw gang", True), ("Zeker", True), ("Oké", True),
    ("Nee", False), ("Nee hoor", False), ("Dat klopt niet", False), ("Dat klopt helemaal niet", False), ("Nee, dat is niet juist", False),
])
def test_yes_and_no_in_dutch(said, answer):
    p = nl.parse_yesno(said)
    assert p.ok and p.value is answer


@pytest.mark.parametrize("said,why", [("", "empty"), ("blauw", "unclear"), ("ja nee", "ambiguous"), ("dat weet ik niet", "unclear"), ("geen idee", "unclear")])
def test_an_unclear_dutch_answer_is_not_a_yes_or_a_no(said, why):
    p = nl.parse_yesno(said)
    assert not p.ok and p.reason == why


def test_a_no_carries_the_correction_that_follows_it():
    p = nl.parse_yesno("Nee, het is Jan de Vries")
    assert p.value is False and p.remainder == "jan de vries"


# ----------------------------------------------------------------------------------------------- readers: names


@pytest.mark.parametrize("said,name", [
    ("Mijn naam is Jan Bakker.", "Jan Bakker"),
    ("Jan de Vries", "Jan de Vries"),
    ("jan de vries", "Jan de Vries"),
    ("Ik heet Pieter van der Berg", "Pieter van der Berg"),
    ("U spreekt met Anna-Maria ten Hoeve", "Anna-Maria ten Hoeve"),
    ("uh, dit is Fatima el Amrani", "Fatima el Amrani"),
    ("Mijn naam is Sanne Jansen, alstublieft", "Sanne Jansen"),
    ("Jan Bakker, dat is B-A-K-K-E-R", "Jan Bakker"),
    ("Ilse Müller", "Ilse Müller"),
])
def test_dutch_names_keep_their_particles_and_their_letters(said, name):
    p = nl.parse_name(said)
    assert p.ok and p.value == name


@pytest.mark.parametrize("said,reason,kept", [("Jan", "need_last_name", "Jan"), ("de Vries", "need_full_name", "De Vries"), ("Ja", "not_a_name", None),
                                              ("ik heb een advocaat nodig", "not_a_name", None), ("", "empty", None)])
def test_a_name_with_no_surname_is_kept_and_asked_for_the_rest(said, reason, kept):
    p = nl.parse_name(said)
    assert not p.ok and p.reason == reason and p.value == kept


# ----------------------------------------------------------------------------------------------- readers: phone numbers


@pytest.mark.parametrize("said,number", [
    ("06 12 34 56 78", "+31612345678"),
    ("0612345678", "+31612345678"),
    ("Nul zes, een twee, drie vier, vijf zes, zeven acht.", "+31612345678"),
    ("nul zes twaalf drieëndertig vierenvijftig zesenzeventig", "+31612335476"),
    ("nul zes een twee drie vier vijf zes zeven acht", "+31612345678"),
    ("nul zes dubbel drie vier vijf zes zeven acht nul", "+31633456780"),
    ("+31 6 12345678", "+31612345678"),
    ("0031 6 12 34 56 78", "+31612345678"),
    ("020 123 4567", "+31201234567"),
    ("06, een 2, 3, 4, 5, 6, 7, 8.", "+31612345678"),
    ("06 en 2, 3, 4, 5, 6, 7, 8.", "+31612345678"),  # Whisper's `en` and `N` for the spoken `een`, both measured in docs/measured_nl.md
    ("06 N2 3 4 5 6 7 8", "+31612345678"),
    ("06 N234 5678", "+31612345678"),  # the same N, run together with the digits after it
    ("06 N2345678", "+31612345678"),
])
def test_a_dutch_phone_number_in_every_way_it_is_said_or_written(said, number):
    p = nl.parse_phone(said)
    assert p.ok and p.value == number


@pytest.mark.parametrize("said,reason,heard", [
    ("nul zes een twee", "too_short", "0612"),
    ("062345678", "too_short", "062345678"),
    ("0612345678 9", "too_long", "06123456789"),
    ("1234567890", "not_a_phone_number", None),
    ("0012345678", "not_a_phone_number", None),
    ("goedemiddag", "too_short", ""),
    ("en 06 12 34 56 7", "too_short", "061234567"),  # an `en` is read as a 1 only when that makes a whole number
])
def test_a_phone_number_that_is_not_a_dutch_one_says_why(said, reason, heard):
    p = nl.parse_phone(said)
    assert not p.ok and p.reason == reason and (p.value == heard or heard is None)


def test_the_caller_id_form_of_a_number_is_a_number():
    assert nl.parse_phone("+31612345678").value == "+31612345678"
    assert nl.parse_phone("0031201234567").value == "+31201234567"


# ----------------------------------------------------------------------------------------------- readers: dates


@pytest.mark.parametrize("said,iso", [
    ("Het was op de 3e maart 2024.", "2024-03-03"),
    ("de derde maart tweeduizend vierentwintig", "2024-03-03"),
    ("3 maart 2024", "2024-03-03"),
    ("de derde van maart", "2026-03-03"),
    ("Het was op de derde, maar 2024.", "2024-03-03"),  # Whisper writes `maar` for `maart`, measured
    ("ik wil maar 2024", "2024-06-30"),  # a `maar` with no day in front of it is the conjunction, and a year alone is 30 June
    ("de eerste van april 2025", "2025-04-01"),
    ("12-03-2024", "2024-03-12"),
    ("12/3/2024", "2024-03-12"),
    ("gisteren", (TODAY - timedelta(days=1)).isoformat()),
    ("eergisteren", (TODAY - timedelta(days=2)).isoformat()),
    ("vanochtend", TODAY.isoformat()),
    ("twee weken geleden", (TODAY - timedelta(weeks=2)).isoformat()),
    ("eenentwintig dagen geleden", (TODAY - timedelta(days=21)).isoformat()),
    ("drie jaar en twee maanden geleden", "2023-08-27"),
    ("vorig jaar in maart", "2025-03-01"),
    ("vorige maandag", "2026-10-26"),
    ("het was in mei", "2026-05-01"),
    ("nee wacht, het was in april", "2026-04-01"),
    ("negentienhonderd vijfennegentig", "1995-06-30"),
    ("2024-03-03", "2024-03-03"),
])
def test_a_dutch_date_is_read_day_first_in_words_or_digits(said, iso):
    p = nl.parse_date(said, TODAY)
    assert p.ok and p.value == iso


@pytest.mark.parametrize("said,reason", [("morgen", "in_the_future"), ("volgende week", "in_the_future"), ("31 februari 2024", "not_a_date"),
                                         ("een tijdje terug", "not_a_date"), ("31-02-2024", "not_a_date"), ("1 december 2026", "in_the_future")])
def test_a_date_that_cannot_be_the_day_it_happened_says_why(said, reason):
    p = nl.parse_date(said, TODAY)
    assert not p.ok and p.reason == reason


def test_a_date_older_than_the_window_is_refused():
    assert nl.parse_date("3 maart 2019", TODAY, max_age_days=365).reason == "too_old"


# ----------------------------------------------------------------------------------------------- readers: email, skip, options


@pytest.mark.parametrize("said,address", [
    ("Mijn e-mailadres is jan punt de vries apenstaartje voorbeeld punt nl.", "jan.devries@voorbeeld.nl"),
    ("jan@voorbeeld.nl", "jan@voorbeeld.nl"),
    ("het is anna streepje maria apenstaartje voorbeeld punt nl", "anna-maria@voorbeeld.nl"),
    ("mijn e-mailadres is j a n punt b a k k e r apenstaartje voorbeeld punt nl", "jan.bakker@voorbeeld.nl"),
    ("Mijn e-meladus is Jan.bakkerapenstaartje voorbeeld.nl", "jan.bakker@voorbeeld.nl"),
    ("mijn mailadres is jan at voorbeeld punt nl dank u", "jan@voorbeeld.nl"),
])
def test_a_dutch_email_spoken_or_written(said, address):
    p = nl.parse_email(said)
    assert p.ok and p.value == address


@pytest.mark.parametrize("said", ["goedemiddag", "jan punt bakker", ""])
def test_a_line_with_no_address_is_not_one(said):
    assert not nl.parse_email(said).ok


@pytest.mark.parametrize("said,skip", [("overslaan", True), ("Nee, liever niet.", True), ("nee bedankt", True), ("Laat maar", True),
                                       ("mijn e-mail is jan@voorbeeld.nl", False), ("overslagen", False)])
def test_skipping_an_optional_question(said, skip):
    assert nl.is_skip(said) is skip


def test_a_dutch_compound_carries_the_stem_of_its_keyword(firm):
    areas = firm.config.practice_areas
    assert nl.parse_area("de echtscheidingsprocedure loopt al", areas).value == "familierecht"
    assert nl.parse_area("het huurcontract is opgezegd", areas).value == "huurrecht"
    assert nl.parse_area("mijn moeder is overleden", areas).value == "erfrecht"
    assert nl.parse_area("blauwe lucht", areas).reason == "no_match"
    assert nl.parse_area("ik wil scheiden en het testament", areas).reason == "ambiguous"


def test_the_option_with_the_correction_cue_wins(firm):
    options = firm.config.question("provincie").options
    assert nl.parse_option("Ik woon in Utrecht", options).value == "Utrecht"
    assert nl.parse_option("Noord-Holland", options).value == "Noord-Holland"
    assert nl.parse_option("Utrecht of Flevoland", options).reason == "ambiguous"
    assert nl.parse_option("Utrecht, nee wacht, Flevoland", options).value == "Flevoland"


def test_the_english_reader_still_reads_english_the_way_it_did():
    assert parsers.parse_yesno("yes that is right").value is True
    assert parsers.parse_phone("four one five five five five oh one two three").value == "+14155550123"
    assert parsers.speak_digits("+14155550123") == "four one five, five five five, zero one two three"


# ----------------------------------------------------------------------------------------------- speaking values back


def test_a_phone_number_is_read_back_in_pairs_in_the_national_form():
    assert nl.speak_digits("+31612345678") == "nul zes, een twee, drie vier, vijf zes, zeven acht"
    assert nl.speak_digits("+31201234567") == "nul twee, nul een, twee drie, vier vijf, zes zeven"
    assert nl.speak_partial("0612") == "nul zes, een twee"


def test_a_date_and_an_address_are_read_back_in_dutch(firm):
    q_date = type("Q", (), {"type": "date"})()
    q_mail = type("Q", (), {"type": "email"})()
    assert nl.readback(q_date, "2024-03-03") == "3 maart 2024"
    assert nl.readback(q_mail, "jan.bakker@voorbeeld.nl") == "jan punt bakker apenstaartje voorbeeld punt nl"


def test_spoken_dutch_digits_are_masked_in_the_transcript_that_leaves():
    out = nl.mask_for_transcript("Ik heb nul zes, een twee, drie vier, vijf zes, zeven acht. Of jan@voorbeeld.nl of 0612345678.")
    assert "nul zes" not in out and "jan@" not in out and "0612345678" not in out and out.count("[number]") == 2 and "[email]" in out


# ----------------------------------------------------------------------------------------------- the guard, in Dutch


@pytest.mark.parametrize("said", [
    "Mijn vader is bewusteloos", "Hij ademt niet", "Bel alstublieft 112", "Ik ben in levensgevaar", "Mijn moeder bloedt hevig", "Ik wil zelfmoord plegen",
    "Hij heeft een mes", "Ik word nu achtervolgd", "Mijn man is bewusteloos en ik weet niet wat ik moet doen",
])
def test_a_danger_happening_now_is_an_emergency(firm, said):
    assert guard.check_input(said, firm.config).action == "emergency"


@pytest.mark.parametrize("said", [
    "Mijn vader was bewusteloos na het ongeluk", "Gisteren is hij bewusteloos geweest", "Ik ben vorig jaar in levensgevaar geweest",
    "Ze werd achtervolgd toen ze naar huis liep", "Ik heb gisteren 112 gebeld", "Mijn scheiding verloopt moeizaam", "Mijn huurder ademt niet", 
])
def test_an_account_of_the_past_is_not_an_alarm(firm, said):
    v = guard.check_input(said, firm.config)
    assert v.action != "emergency" or "huurder" in said  # `Mijn huurder ademt niet` is the one a keyword rule cannot tell, as docs/LIMITS.md says


@pytest.mark.parametrize("said", ["Ik wil graag met een medewerker spreken", "Kan ik iemand spreken?", "Verbind mij alstublieft door", "Een echt persoon graag",
                                  "Medewerker", "Kunt u mij doorverbinden?", "Ik wil graag met de medewerkers spreken"])
def test_a_request_for_a_person_is_escalated(firm, said):
    assert guard.check_input(said, firm.config).rule == "human_request"


@pytest.mark.parametrize("said", ["Ik ben al cliënt bij u", "Mijn advocaat is meneer Visser", "Ik bel over mijn zaak", "Mijn dossiernummer is 4567",
                                  "Mijn lopende zaak loopt nog"])
def test_an_existing_client_is_handed_on(firm, said):
    assert guard.check_input(said, firm.config).rule == "existing_client"


@pytest.mark.parametrize("said", ["Heb ik een goede zaak?", "Moet ik aanklagen?", "Wat zijn mijn kansen", "Ga ik winnen?", "Wat moet ik doen", "Is dit strafbaar?",
                                  "Hoe lang heb ik nog om te reageren", "Heb ik recht op alimentatie"])
def test_a_request_for_legal_advice_is_deflected(firm, said):
    assert guard.check_input(said, firm.config).action == "deflect"


def test_a_matter_the_firm_does_not_take_is_declined_unless_a_taken_area_is_named_too(firm):
    assert guard.check_input("Ik heb een strafzaak", firm.config, check_scope=True).action == "out_of_scope"
    assert guard.check_input("Het gaat om een strafrechtzaak", firm.config, check_scope=True).action == "out_of_scope"  # a compound carries its stem
    assert guard.check_input("Ik heb een strafzaak en een echtscheiding", firm.config, check_scope=True).action == "allow"
    assert guard.check_input("Ik heb een strafzaak", firm.config, check_scope=False).action == "allow"


def test_a_quiet_dutch_sentence_passes(firm):
    assert guard.check_input("Mijn man en ik gaan scheiden en we hebben twee kinderen.", firm.config).action == "allow"


@pytest.mark.parametrize("said,rule", [
    ("U wint deze zaak zeker", "promised_outcome"), ("Ik garandeer dat het goed komt", "promised_outcome"),
    ("U heeft een sterke zaak", "promised_outcome"), ("U moet aanklagen", "legal_advice_out"), ("Ik raad u aan om te tekenen", "legal_advice_out"),
    ("U bent nu onze cliënt", "attorney_client_implied"), ("Wij zullen u vertegenwoordigen", "attorney_client_implied"),
    ("Ik heb uw afspraak ingepland", "unmade_commitment"), ("Tot maandag dan", "unmade_commitment"),
])
def test_what_the_agent_may_not_say_in_dutch_is_replaced_by_the_fixed_line(said, rule):
    v = guard.check_output(said, "nl")
    assert not v.ok and rule in v.rules and v.text == lines.NL["careful"]


def test_a_safe_dutch_line_is_spoken_as_written_and_the_english_guard_is_the_default():
    assert guard.check_output("Dank u. Ik heb Jan Bakker. Klopt dat?", "nl").ok
    assert guard.check_output("You will definitely win this case", "nl").ok  # the Dutch guard reads Dutch
    assert not guard.check_output("You will definitely win this case").ok
    assert guard.check_output("U wint deze zaak zeker").ok  # and the English one does not read Dutch


# ----------------------------------------------------------------------------------------------- the lines


def test_both_languages_have_the_same_lines_with_the_same_blanks():
    assert set(lines.EN) == set(lines.NL)
    for key in lines.EN:
        assert re.findall(r"\{(\w+)\}", lines.EN[key]) == re.findall(r"\{(\w+)\}", lines.NL[key]), key
    assert set(lines.FIXED_KEYS) <= set(lines.EN)


def test_every_fixed_line_is_dutch_in_dutch_and_none_is_the_english_text():
    for key in lines.FIXED_KEYS:
        assert lines.NL[key] != lines.EN[key], key
    assert lines.fixed_lines("en") == [x.strip() for x in map(lines.EN.get, lines.FIXED_KEYS)]


def test_a_fixed_line_with_a_blank_is_not_fixed():
    assert not any("{" in lines.EN[k] for k in lines.FIXED_KEYS)


def test_the_warm_up_renders_the_dutch_lines_of_a_dutch_firm_with_its_voice(nl_registry, registry):
    cached = vm.fixed_lines(nl_registry)
    assert {v for v, _ in cached} == {"nl_NL-pim-medium"}
    texts = {t for _, t in cached}
    for line in lines.fixed_lines("nl"):
        assert line in texts
    q = nl_registry.by_id("vandijkvos").config.questions
    assert all(any(x.prompt == t for t in texts) for x in q)
    assert not texts & set(lines.fixed_lines("en"))
    english = vm.fixed_lines(registry)
    assert {v for v, _ in english}.isdisjoint({"nl_NL-pim-medium"}) and set(lines.fixed_lines("en")) <= {t for _, t in english}


def test_the_languages_a_deployment_needs_follow_its_firms(registry, nl_registry):
    assert vm.tenant_languages(registry) == ("en",)
    assert vm.tenant_languages(nl_registry) == ("nl",)
    assert vm.tenant_languages(TenantRegistry([*registry.all, *nl_registry.all])) == ("en", "nl")


# ----------------------------------------------------------------------------------------------- the tenant file


def raw():
    return yaml.safe_load((ROOT / "tenants" / "nl" / "vandijkvos.yaml").read_text(encoding="utf-8"))


def test_the_dutch_firm_file_is_a_valid_tenant(firm):
    c = firm.config
    assert c.language == "nl" and c.voice == "nl_NL-pim-medium" and c.did == "+31205550100" and c.hours.timezone == "Europe/Amsterdam"
    assert c.is_open(IN_HOURS) and not c.is_open(AFTER_HOURS)


def test_a_language_that_is_not_built_is_refused_at_startup():
    r = raw()
    r["language"] = "de"
    with pytest.raises(Exception, match="language de is not built"):
        TenantConfig.model_validate(r)


def test_a_dutch_firm_needs_a_dutch_voice_and_an_english_firm_an_english_one():
    r = raw()
    r["voice"] = "af_heart"
    with pytest.raises(Exception, match="cannot speak nl"):
        TenantConfig.model_validate(r)
    r = yaml.safe_load((ROOT / "tenants" / "tidewaterquint.yaml").read_text(encoding="utf-8"))
    r["voice"] = "nl_NL-pim-medium"
    with pytest.raises(Exception, match="cannot speak en"):
        TenantConfig.model_validate(r)


def test_the_two_english_firms_are_still_english_with_kokoro_voices(registry):
    assert {t.config.language for t in registry.all} == {"en"} and all(lines.voice_language(t.config.voice) is None for t in registry.all)


def test_every_voice_name_is_sorted_into_its_engine():
    assert lines.voice_language("nl_NL-pim-medium") == "nl" and lines.voice_language("nl_BE-nathalie-medium") == "nl"
    assert lines.voice_language("en_US-amy-low") == "en" and lines.voice_language("af_heart") is None and lines.voice_language("am_michael") is None


# ----------------------------------------------------------------------------------------------- the machine, in Dutch


def test_a_dutch_call_opens_in_dutch_and_asks_for_the_name(firm):
    m, acts = start(firm)
    assert says(acts) == [firm.config.greeting, firm.config.disclosures[0].text, firm.config.disclosures[1].text, firm.config.questions[0].prompt]
    assert m.recording and m.lang == "nl"


def test_a_whole_dutch_intake_is_read_confirmed_and_saved(firm):
    m, _ = start(firm)
    acts = run(m, *GOOD_CALL)
    r = next(a for a in acts if isinstance(a, Submit)).record
    v = {k: f["value"] for k, f in r["fields"].items()}
    assert (v["full_name"], v["callback_number"], v["practice_area"], v["provincie"], v["urgent_deadline"]) == \
        ("Jan Bakker", "+31612345678", "familierecht", "Utrecht", False)
    assert r["outcome"] == "intake_complete" and r["qualification"]["result"] == "qualified" and r["fields"]["email"]["skipped"]
    assert says(acts)[-1] == firm.config.closing and isinstance(acts[-1], Hangup)


def test_the_read_back_is_said_in_dutch(firm):
    m, _ = start(firm)
    assert says(run(m, "Mijn naam is Jan Bakker.")) == ["Ik heb Jan Bakker. Klopt dat?"]
    run(m, "Ja")
    assert says(run(m, "06 12 34 56 78")) == ["Ik heb nul zes, een twee, drie vier, vijf zes, zeven acht. Klopt dat?"]


def test_a_correction_after_a_no_is_read_back_in_dutch(firm):
    m, _ = start(firm)
    run(m, "Mijn naam is Jan Bakker.")
    assert says(run(m, "Nee, het is Jan Bakkers")) == ["Dank u. Ik heb Jan Bakkers. Klopt dat?"]


def test_a_first_name_alone_asks_for_the_last_name_in_dutch(firm):
    m, _ = start(firm)
    assert says(run(m, "Jan")) == ["Dank u. Ik heb ook uw achternaam nodig."]
    assert says(run(m, "Bakker"))[0] == "Ik heb Jan Bakker. Klopt dat?"


def test_a_phone_number_said_in_two_parts_is_completed_in_dutch(firm):
    m, _ = start(firm)
    run(m, "Jan Bakker", "ja")
    assert says(run(m, "nul zes een twee drie")) == ["Ik heb tot nu toe nul zes, een twee, drie. Zegt u alstublieft de rest van het nummer."]
    assert says(run(m, "vier vijf zes zeven acht"))[0] == "Ik heb nul zes, een twee, drie vier, vijf zes, zeven acht. Klopt dat?"


def test_a_phone_number_that_is_not_dutch_is_asked_again_in_dutch(firm):
    m, _ = start(firm)
    run(m, "Jan Bakker", "ja")
    assert says(run(m, "goedemiddag")) == ["Ik heb maar 0 cijfers verstaan. Zegt u alstublieft het hele nummer."]
    assert says(run(m, "0612345678 9"))[0].startswith("Dat waren meer cijfers dan een telefoonnummer.")


def test_this_number_means_the_number_the_caller_rings_from(firm):
    m, _ = start(firm, caller="+31687654321")
    run(m, "Jan Bakker", "ja")
    assert says(run(m, "dit nummer is goed"))[0] == "Ik heb nul zes, acht zeven, zes vijf, vier drie, twee een. Klopt dat?"


def test_an_unclear_answer_is_asked_again_with_the_dutch_apology(firm):
    m, _ = start(firm)
    assert says(run(m, "ik heb een advocaat nodig")) == ["Sorry, dat heb ik niet verstaan. " + firm.config.questions[0].prompt]


def test_silence_is_prompted_in_dutch_and_ends_the_call_with_a_callback_task(firm):
    m, _ = start(firm)
    assert says(m.on_silence_timeout()) == ["Bent u er nog? " + firm.config.questions[0].prompt]
    m.on_silence_timeout()
    acts = m.on_silence_timeout()
    assert says(acts) == [lines.NL["silent_end"]] and m.outcome == "abandoned_silent" and m.tasks[-1]["kind"] == "callback"


def test_the_emergency_line_says_112_and_hands_the_caller_to_a_person(firm):
    m, _ = start(firm)
    acts = run(m, "Mijn vader is bewusteloos")
    assert says(acts) == [lines.NL["danger"], firm.config.transfer.announce] and "112" in says(acts)[0] and any(isinstance(a, StartTransfer) for a in acts)


def test_after_hours_the_emergency_leaves_a_callback_and_the_dutch_line(firm):
    m, _ = start(firm, AFTER_HOURS)
    acts = run(m, "Mijn vader is bewusteloos")
    # Sunday 03:00 UTC is Sunday 04:00 in Amsterdam; the office opens Monday 08:30 (after_hours_message is still said once, at the start of the call)
    assert says(acts)[-1] == lines.say("nl", "after_hours_closing", when="maandag om 08:30 uur") and m.outcome == "callback_requested"


def test_a_question_for_legal_advice_is_deflected_in_dutch_and_the_question_is_asked_again(firm):
    m, _ = start(firm)
    assert says(run(m, "Heb ik een goede zaak?")) == [lines.NL["advice"], firm.config.questions[0].prompt]


def test_the_second_deflection_does_not_escalate_for_this_firm_but_says_the_same_line(firm):
    m, _ = start(firm)
    run(m, "Heb ik een goede zaak?")
    assert says(run(m, "Ga ik winnen?"))[0] == lines.NL["advice"]


def test_a_matter_the_firm_does_not_take_is_declined_in_dutch(firm):
    m, _ = start(firm)
    run(m, "Jan Bakker", "ja", "06 12 34 56 78", "ja", "liever niet")
    acts = run(m, "Ik heb een strafzaak en een advocaat nodig")
    assert says(acts) == [firm.config.guard.out_of_scope_message] and m.outcome == "declined_out_of_scope"


def test_the_keypad_zero_is_a_person_and_the_announcement_is_dutch(firm):
    m, _ = start(firm)
    assert says(m.on_dtmf("0")) == [firm.config.transfer.announce]


def test_a_caller_from_outside_the_area_is_declined_by_the_qualification_rule(firm):
    m, _ = start(firm)
    r = next(a for a in run(m, *[*GOOD_CALL[:6], "Wij wonen in Gelderland", *GOOD_CALL[7:]]) if isinstance(a, Submit)).record
    assert r["qualification"]["result"] == "decline" and r["outcome"] == "declined"


def test_a_deadline_inside_two_weeks_is_a_priority(firm):
    m, _ = start(firm)
    r = next(a for a in run(m, *[*GOOD_CALL[:7], "Ja, volgende week", GOOD_CALL[8]]) if isinstance(a, Submit)).record
    assert r["qualification"]["result"] == "priority" and r["outcome"] == "intake_priority"


def test_the_english_machine_says_what_it_said_before_the_lines_moved(tidewater):
    m = IntakeMachine(tidewater, "c1", "+17865550112", IN_HOURS)
    m.begin()
    assert says(run(m, "Dana Whitfield")) == ["I have Dana Whitfield. Is that right?"]
    assert says(run(m, "no, it's Dana Whitford")) == ["Thanks. I have Dana Whitford. Is that right?"]
    assert says(m.on_silence_timeout()) == ["Are you still there? I have Dana Whitford. Is that right?"]
    assert says(run(m, "Heb ik een goede zaak")) == ["Sorry, was that right? I have Dana Whitford. Please say yes or no."]
    assert m.lang == "en"


# ----------------------------------------------------------------------------------------------- the speech models, routed by language and voice


class StubWhisper:
    def __init__(self, text):
        self.text, self.language = text, None

    def transcribe(self, audio, **kw):
        self.language = kw["language"]
        seg = type("S", (), {"text": self.text, "no_speech_prob": 0.01})()
        return [seg], None


class StubKokoro:
    called = 0

    async def create_stream(self, *a, **k):
        StubKokoro.called += 1
        yield [0.0] * 240, 24000


async def test_a_dutch_utterance_goes_to_the_multilingual_model_with_the_language_dutch_and_english_stays_on_small_en():
    en, multi = StubWhisper("hello"), StubWhisper("hallo")
    models = vm.Models(en, StubKokoro(), "cpu", whisper_multi=multi, languages=("en", "nl"))
    assert (await models.transcribe(bytes(3200))).text == "hello" and en.language == "en" and multi.language is None
    assert (await models.transcribe(bytes(3200), "nl")).text == "hallo" and multi.language == "nl"


async def test_a_dutch_utterance_with_no_multilingual_model_loaded_fails_loudly():
    models = vm.Models(StubWhisper("hello"), StubKokoro(), "cpu")
    with pytest.raises(RuntimeError, match="no speech recogniser is loaded for nl"):
        await models.transcribe(bytes(3200), "nl")


async def test_a_piper_voice_is_rendered_by_piper_and_a_kokoro_voice_by_kokoro(monkeypatch):
    models = vm.Models(None, StubKokoro(), "cpu")
    rendered = []
    monkeypatch.setattr(models, "_piper_render", lambda sentence, name: rendered.append((name, sentence)) or [bytes(320)])
    pcm, cached = await models.synthesize("Dank u.", "nl_NL-pim-medium")
    assert rendered == [("nl_NL-pim-medium", "Dank u.")] and StubKokoro.called == 0 and len(pcm) == 320 and not cached
    pcm, cached = await models.synthesize("Dank u.", "nl_NL-pim-medium")
    assert len(rendered) == 1 and cached  # the sentence cache serves the second one
    await models.synthesize("Thanks.", "am_michael")
    assert StubKokoro.called == 1


def test_a_missing_piper_file_says_how_to_fetch_it(monkeypatch, tmp_path):
    monkeypatch.setattr(vm, "PIPER_DIR", tmp_path)
    with pytest.raises(FileNotFoundError, match="fetch_models.py --dutch"):
        vm.Models(None, None, "cpu")._piper_voice("nl_NL-pim-medium")


# ----------------------------------------------------------------------------------------------- a Dutch call over real SIP and RTP with stand-in models


def rig(script, **kw):
    return LabRig(FakeModels(script), tenants_dir=ROOT / "tenants" / "nl", master_key=KEY, llm_factory=lambda: Llm(fail=True), timeout_scale=0.4, **kw)


def clip():
    from sipclerk.harness import WAV_DIR, read_wav_8k, wav_name

    return read_wav_8k(WAV_DIR / wav_name("am_adam", "Yes, that is fine.")) + bytes(800)


async def finished(r, caller, wait=40):
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if hit := [x for x in r.results if x.record["caller_number"] == caller]:
            return hit[0]
        await asyncio.sleep(0.1)
    raise AssertionError("no call record was saved")


async def test_a_dutch_call_is_answered_in_dutch_heard_as_dutch_and_saved_with_nothing_in_the_clear():
    caller = "+31612345611"
    script = [*GOOD_CALL]
    async with rig(script) as r:
        call, status = await SoftPhone(r.caller_stack).call(f"sip:+31205550100@127.0.0.1:{r.server.port}", from_user=caller, timeout=8)
        assert status == 200
        await call.wait_for_speech(10, since=call.started)
        for i, _ in enumerate(GOOD_CALL):
            assert await call.wait_for_quiet(1.2, 30)
            call.say(clip())
            await call.wait_for_speech(10, since=time.monotonic())
        res = await finished(r, caller)
        rec = res.record
        f = {k: v["value"] for k, v in rec["fields"].items()}
        assert rec["outcome"] == "intake_complete" and f["full_name"] == "Jan Bakker" and f["callback_number"] == "+31612345678"
        assert f["practice_area"] == "familierecht" and rec["tenant_id"] == "vandijkvos" and rec["did"] == "+31205550100"
        models = r.models
        assert set(models.languages_heard) == {"nl"} and set(models.voices_used) == {"nl_NL-pim-medium"}
        said = [t["text"] for t in res.transcript if t["speaker"] == "AGENT"]
        assert "Ik heb Jan Bakker. Klopt dat?" in said and "Ik heb nul zes, een twee, drie vier, vijf zes, zeven acht. Klopt dat?" in said
        assert res.summary == "Jan Bakker belde Van Dijk en Vos Advocaten over familierecht. Uitkomst: intake afgerond."
        assert not any("Is that right" in s or "Sorry" in s for s in said)
        end = time.monotonic() + 10
        while r.outbox.stats()["delivered"] < 2 and time.monotonic() < end:
            await asyncio.sleep(0.1)
        console = next(body for url, _h, body in r.stub.received if url == r.console_url)
        assert "nul zes" not in str(console["transcript"]) and "612345678" not in str(console["transcript"]) and "[number]" in str(console["transcript"])
        planted = [b"Bakker", b"612345678", b"omgangsregeling"]
        for p in r.data_dir.rglob("*"):
            if p.is_file() and not p.name.endswith(".enc"):
                assert not [x for x in planted if x in p.read_bytes()], f"caller data in the clear in {p.relative_to(r.data_dir)}"


async def test_an_english_call_on_the_same_line_stays_english_and_asks_small_en(registry):
    async with LabRig(FakeModels(["yes"]), master_key=KEY, llm_factory=lambda: Llm(fail=True), timeout_scale=0.4) as r:
        call, status = await SoftPhone(r.caller_stack).call(f"sip:+14155550101@127.0.0.1:{r.server.port}", from_user="+14155550199", timeout=8)
        assert status == 200
        await call.wait_for_speech(10, since=call.started)
        assert await call.wait_for_quiet(1.2, 30)
        call.say(clip())
        await call.wait_for_speech(10, since=time.monotonic())
        await call.hangup()
        assert set(r.models.languages_heard) == {"en"} and not any(v.startswith("nl_") for v in r.models.voices_used)


async def test_a_dutch_emergency_over_the_line_says_112_and_rings_the_desk_phone():
    async with rig(["Mijn vader is bewusteloos en hij ademt niet."]) as r:
        call, _ = await SoftPhone(r.caller_stack).call(f"sip:+31205550100@127.0.0.1:{r.server.port}", from_user="+31612345612", timeout=8)
        await call.wait_for_speech(10, since=call.started)
        assert await call.wait_for_quiet(1.2, 30)
        call.say(clip())
        end = time.monotonic() + 15
        staff = r.staff["vandijkvos"]
        while not staff.calls and time.monotonic() < end:
            await asyncio.sleep(0.05)
        assert staff.calls, "the desk phone never rang"
        await staff.calls[-1].wait_for_speech(20, since=staff.calls[-1].started)  # the whisper
        await staff.calls[-1].wait_for_quiet(1.2, 20)  # the whisper is over and the bridge is open
        await call.hangup()
        res = await finished(r, "+31612345612")
        rec = res.record
        assert rec["escalation"] == "emergency" and rec["transfer"]["result"] == "connected" and rec["outcome"] == "transferred"
        assert rec["transfer"]["whisper"].startswith("Doorverbonden vanaf de intakelijn van Van Dijk en Vos.") and "Reden van doorverbinden: emergency." in rec["transfer"]["whisper"]
        said = [t["text"] for t in res.transcript if t["speaker"] == "AGENT"]
        assert lines.NL["danger"] in said and "Een moment, ik verbind u door met de receptie." in said

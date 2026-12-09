"""The safety guard for a Dutch call: the same rules as `guard.py`, as Dutch keyword patterns.

`guard.check_input` and `guard.check_output` hand over to this module when the firm's language is Dutch. The verdicts, the order of the rules and the
fixed replacement line are the same; only the words differ. Like the English rules these are plain patterns, not a classifier, and a rewording that
none of them names is not caught (docs/LIMITS.md says so).
"""
from __future__ import annotations

import re

from sipclerk.guard import InputVerdict, OutputVerdict, _match, _norm
from sipclerk.intake import lines

LEGAL_ADVICE_REQUEST = [
    r"\bheb ik (?:een )?(?:goede |sterke |echte )?(?:zaak|kans)\b",
    r"\bmoet ik (?:aanklagen|procederen|dagvaarden|schikken|tekenen|accepteren|naar de rechter|een advocaat nemen)\b",
    r"\bkan ik (?:iemand |hem |haar |ze )?(?:aanklagen|dagvaarden)\b",
    r"\bga ik (?:de zaak )?(?:winnen|verliezen)\b",
    r"\bwat (?:zijn|is) mijn (?:kansen|rechten|opties|mogelijkheden)\b",
    r"\bwat moet ik (?:nu )?doen\b",
    r"\bwat zou (?:u|je) doen\b",
    r"\bheb ik recht op\b",
    r"\bis (?:dit|dat|het) (?:legaal|illegaal|toegestaan|verboden|strafbaar|wettelijk)\b",
    r"\bverjaringstermijn\b|\bis (?:het|mijn zaak) verjaard\b",
    r"\bhoe lang heb ik (?:nog )?om\b",
    r"\bwat denkt u (?:van|over) mijn (?:zaak|kansen)\b",
    r"\bhoeveel (?:krijg ik|kan ik krijgen|is mijn zaak (?:waard)?)\b",
]
EXISTING_CLIENT = [
    r"\bik ben (?:al |nu |reeds )?(?:een |uw |jullie )?(?:cliënt|client|klant)\b",
    r"\bmijn (?:advocaat|jurist|paralegal|zaakbehandelaar|raadsman) (?:is|bij|van)\b",
    r"\bmijn (?:lopende|bestaande|openstaande) (?:zaak|dossier|procedure)\b",
    r"\bik bel (?:over|voor|in verband met) mijn (?:zaak|dossier|procedure)\b",
    r"\bmijn (?:zaaknummer|dossiernummer)\b",
    r"\bik word (?:al )?(?:bijgestaan|vertegenwoordigd) door (?:u|jullie|uw kantoor)\b",
]
HUMAN_REQUEST = [
    r"(?<!probeerde )(?<!geprobeerd )\b(?:ik wil|ik wou|kan ik|mag ik|ik zou graag|ik wil graag|graag)\s+(?:met\s+)?(?:een |de |uw )?(?:echte |levende )?"
    r"(?:mens|persoon|medewerkers?|advocaat|jurist|receptionist|iemand|secretaresse|baliemedewerker)\s+(?:spreken|praten|bellen)\b",
    r"\b(?:een )?(?:echte|levende|echt|levend) (?:mens|persoon)\b",
    r"^\W*(?:de |een )?(?:medewerker|mens|persoon|receptionist|operator|iemand)\W*$",
    r"\bverbind (?:me|mij) (?:alstublieft )?(?:door|met)\b",
    r"\b(?:kunt u|kun je|wilt u|zou u) (?:me|mij) (?:alstublieft )?doorverbinden\b",
    r"\bik wil (?:graag )?(?:een )?(?:mens|persoon)\b",
    r"\bik wil (?:graag )?iemand spreken\b",
]
EMERGENCY = [
    r"\b112\b(?= (?:alstublieft|nu|help|direct|meteen|snel|bellen))|^\W*112\W*$|\b(?:bel|belt|bellen) (?:nu |snel |direct |alstublieft )?(?:de )?112\b",
    r"\blevensgevaar\b|\bin (?:direct |acuut )?gevaar\b(?! (?:van|om|dat)\b)",
    r"\b(?:ik|hij|zij|ze|mijn \w+|moeder|vader|man|vrouw|kind|zoon|dochter)\s+(?:is|ben|bloedt|bloed)\s+(?:erg |hevig |heftig |ernstig )?(?:bewusteloos|buiten bewustzijn)\b",
    r"\b(?:bewusteloos|buiten bewustzijn)\b",
    r"\b(?:ik|hij|zij|ze|mijn \w+|moeder|vader|man|vrouw|kind|zoon|dochter)\s+bloedt?\b|\bbloedt (?:hevig|erg|heftig|ontzettend|flink)\b",
    r"\bademt (?:niet|nauwelijks)\b|\bademen niet\b|\bkan niet ademen\b",
    r"\boverdosis\b|\bzelfmoord\b|\bzelfdoding\b|\bmezelf (?:van het leven )?(?:beroven|doden)\b",
    r"\b(?:word|wordt)\s+(?:op dit moment |nu )?(?:aangevallen|achtervolgd|gevolgd)\b",
    r"\bhij heeft een (?:mes|wapen|pistool)\b",
    r"^\W*help(?: me| ons)?\W*$",
]
_CLAUSE_BREAKS = (".", "!", "?", ";", " en ", " maar ", " dus ", " omdat ")
_PAST = re.compile(r"\b(?:was|waren|werd|werden|had|hadden|geweest|geleden|gisteren|eergisteren|vorige|vorig|toen|nadat|terwijl|sinds|vroeger|gebeld|gebracht)\b")
_NOW = re.compile(r"\b(?:nu|nog|net|op dit moment|momenteel|direct|meteen|alstublieft|hulp)\b")


def _is_account(text: str, m: re.Match) -> bool:
    """True when the keyword sits in a clause that tells what happened and nothing in the clause says it is happening now."""
    left = max((text.rfind(b, 0, m.start()) + len(b) for b in _CLAUSE_BREAKS if text.rfind(b, 0, m.start()) != -1), default=0)
    right = min((i for b in _CLAUSE_BREAKS if (i := text.find(b, m.end())) != -1), default=len(text))
    clause = text[left:right]
    return bool(_PAST.search(clause)) and not _NOW.search(clause)


def _emergency_now(text: str) -> str | None:
    for p in EMERGENCY:
        for m in re.finditer(p, text):
            if not _is_account(text, m):
                return m.group(0)
    return None


PROMISED_OUTCOME = [
    r"\bu (?:wint|gaat winnen|zult winnen|krijgt (?:zeker )?(?:uw geld|een vergoeding|schadevergoeding))\b",
    r"\bgarandee?r(?:en|t|d)?\b|\bgarantie\b",
    r"\bu (?:heeft|hebt) een (?:sterke|goede|solide|geweldige) (?:zaak|claim)\b",
    r"\b(?:wij|het kantoor|een advocaat) (?:wint|gaat winnen|zal winnen)\b",
    r"\buw (?:zaak|claim) is (?:sterk|solide|veel waard)\b",
]
LEGAL_ADVICE_OUT = [
    r"\bu (?:moet|zou moeten|kunt beter) (?:aanklagen|procederen|schikken|accepteren|tekenen|niet tekenen|een advocaat nemen)\b",
    r"\bik (?:adviseer|raad|stel voor)\b",
    r"\bjuridisch gezien\b",
    r"\bde verjaringstermijn (?:is|verloopt|bedraagt)\b",
    r"\bu (?:heeft|hebt) (?:geen )?(?:recht|een claim|een vordering)\b",
    r"\bhet is (?:illegaal|legaal|onwettig|strafbaar)\b",
]
ATTORNEY_CLIENT = [
    r"\bu bent (?:nu |al )?(?:een |onze )?(?:cliënt|client)\b",
    r"\bwij (?:zullen|gaan) u (?:vertegenwoordigen|bijstaan)\b",
    r"\bhet kantoor (?:vertegenwoordigt|staat) u\b",
    r"\bde advocaat-?cliëntrelatie (?:is|wordt|bestaat)\b",
    r"\buw advocaat (?:is|wordt)\b",
    r"\bwij hebben uw zaak (?:aangenomen|in behandeling genomen)\b",
]
UNMADE_COMMITMENT = [
    r"\bik heb (?:uw|een) (?:afspraak|consult|gesprek) (?:geboekt|ingepland|bevestigd|vastgelegd)\b",
    r"\btot (?:maandag|dinsdag|woensdag|donderdag|vrijdag|zaterdag|zondag)\b",
]

SAFE_REPLACEMENT = lines.NL["careful"]

INPUT_RULES = {"emergency": EMERGENCY, "existing_client": EXISTING_CLIENT, "human_request": HUMAN_REQUEST, "legal_advice_request": LEGAL_ADVICE_REQUEST}
OUTPUT_RULES = {"promised_outcome": PROMISED_OUTCOME, "legal_advice_out": LEGAL_ADVICE_OUT, "attorney_client_implied": ATTORNEY_CLIENT,
                "unmade_commitment": UNMADE_COMMITMENT}


def _hit(text: str, words: list[str]) -> str:
    """A listed word found in the caller's words; a keyword of four letters or more also matches inside a compound (`strafrechtzaak`)."""
    for w in words:
        w = w.lower()
        tail = "" if len(w) >= 4 and " " not in w else r"(?![a-z])"
        if re.search(rf"(?<![a-z]){re.escape(w)}{tail}", text):
            return w
    return ""


def check_input(text: str, tenant, *, check_scope: bool = False, not_a_client: bool = False) -> InputVerdict:
    t = _norm(text)
    if hit := _emergency_now(t):
        return InputVerdict("emergency", "emergency", hit)
    if not not_a_client and (hit := _match(EXISTING_CLIENT, t)):
        return InputVerdict("escalate", "existing_client", hit)
    if hit := _match(HUMAN_REQUEST, t):
        return InputVerdict("escalate", "human_request", hit)
    if hit := _match(LEGAL_ADVICE_REQUEST, t):
        return InputVerdict("deflect", "legal_advice_request", hit)
    if check_scope:
        in_scope = any(_hit(t, a.keywords) for a in tenant.practice_areas)
        oos = _hit(t, tenant.guard.out_of_scope_keywords)
        if oos and not in_scope:
            return InputVerdict("out_of_scope", "out_of_scope_area", oos)
    return InputVerdict("allow")


def check_output(text: str) -> OutputVerdict:
    t = _norm(text)
    hits = tuple(name for name, pats in OUTPUT_RULES.items() if _match(pats, t))
    if hits:
        return OutputVerdict(False, hits, SAFE_REPLACEMENT)
    return OutputVerdict(True, (), text)

"""Dutch readers for each intake field type: the same contract as `parsers.py`, for a caller who speaks Dutch.

The recogniser (Whisper `small`, language nl) writes numbers as digits more often than as words (`3e maart 2024`, `06 12 34 56 78`) and
sometimes glues spoken words together, so every reader takes both forms. A phone number is a Dutch one (ten digits with a leading 0, or the +31 form)
and a date is read day first, as a Dutch caller says it. Nothing here asks a model: the machine uses the same validators for either language.
"""
from __future__ import annotations

import itertools
import re
import unicodedata
from datetime import date, timedelta

from sipclerk.intake.parsers import (FAIL, Parsed, _add_months, _squash, _whole_date)  # noqa: F401  (FAIL is part of the reader contract)
from sipclerk.tenants import PracticeArea, Question

DIGIT_WORDS = {"nul": "0", "null": "0", "een": "1", "één": "1", "twee": "2", "drie": "3", "vier": "4", "vijf": "5", "zes": "6",
               "zeven": "7", "acht": "8", "negen": "9"}
_UNITS = {"een": 1, "één": 1, "twee": 2, "drie": 3, "vier": 4, "vijf": 5, "zes": 6, "zeven": 7, "acht": 8, "negen": 9}
_TEENS = {"tien": 10, "elf": 11, "twaalf": 12, "dertien": 13, "veertien": 14, "vijftien": 15, "zestien": 16, "zeventien": 17,
          "achttien": 18, "negentien": 19}
_TENS = {"twintig": 20, "dertig": 30, "veertig": 40, "vijftig": 50, "zestig": 60, "zeventig": 70, "tachtig": 80, "negentig": 90}
NUMBER_WORDS = {"nul": 0, **_UNITS, **_TEENS, **_TENS}
# `eenentwintig`, `tweeëntwintig`, `drieëndertig`, `vierentwintig`: a unit, `en` (or `ën`) and a tens word, written as one word.
_COMPOUND = re.compile(rf"^({'|'.join(_UNITS)})(?:en|ën)({'|'.join(_TENS)})$")
_NUMBER_ALT = "|".join(sorted([*_UNITS, *_TEENS, *_TENS, "nul"], key=len, reverse=True))
_COMPOUND_ALT = rf"(?:{'|'.join(_UNITS)})(?:en|ën)(?:{'|'.join(_TENS)})"

MONTHS = ["januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus", "september", "oktober", "november", "december"]
MONTH_ALIASES = {"feb": 2, "mrt": 3, "apr": 4, "aug": 8, "sept": 9, "okt": 10, "nov": 11, "dec": 12}  # no `jan`: Jan is a first name
WEEKDAYS = ["maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag", "zondag"]
SKIP_WORDS = ("overslaan", "sla maar over", "sla over", "liever niet", "dat wil ik liever niet", "nee bedankt", "nee dank u", "nee dankjewel",
              "laat maar", "heb ik niet", "heb ik geen", "geen", "pas", "weet ik niet")


def nl_number(token: str) -> int | None:
    """0 to 99 from a digit string or a Dutch number word, `drieëndertig` included; None for anything else."""
    t = token.strip().lower()
    if t.isdigit():
        return int(t)
    if t in NUMBER_WORDS:
        return NUMBER_WORDS[t]
    if m := _COMPOUND.match(t):
        return _UNITS[m.group(1)] + _TENS[m.group(2)]
    return None


def _norm(text: str) -> str:
    """Lower case, NFC, letters of any language kept, a `+` kept for `+31`, everything else a space."""
    t = unicodedata.normalize("NFC", text).lower().replace("’", "'")
    t = _squash(t, "'@.-+")
    return re.sub(r"\s+", " ", t).strip()


def _words(text: str) -> list[str]:
    return [w.strip(".-") for w in _norm(text).split() if w.strip(".-")]


# ------------------------------------------------------------------ yes / no

YES = {"ja", "jawel", "jazeker", "zeker", "klopt", "precies", "inderdaad", "prima", "oké", "oke", "ok", "okay", "akkoord", "correct", "juist",
       "goed", "uiteraard", "natuurlijk", "yes", "yep", "mhm", "hm-hm", "jep", "jup", "inderdaad", "absoluut"}
YES_PHRASES = ("dat klopt", "dat is goed", "dat is juist", "dat is correct", "dat is het", "dat is zo", "dat is prima", "dat gaat goed", "ga uw gang",
               "ga je gang", "dat mag", "dat is akkoord", "dat is inderdaad zo", "dat is mijn naam")
NO = {"nee", "neen", "nope", "nah", "onjuist", "fout", "niet", "geen", "niets", "nooit", "niemand"}
NO_PHRASES = ("dat klopt niet", "dat is niet juist", "dat is niet goed", "dat is niet correct", "dat is niet zo", "weet ik niet", "niet dat ik weet",
              "geen idee")
# `weet ik niet` is an unknown rather than a no for a deadline question; the English reader treats it the same way.
NOT_KNOWN = ("weet ik niet", "geen idee", "ik weet het niet", "dat weet ik niet", "ik herinner me niet")


def parse_yesno(text: str) -> Parsed:
    words = _words(text)
    if not words:
        return Parsed(False, reason="empty")
    joined = " ".join(words)
    if any(ph in joined for ph in NOT_KNOWN):
        return Parsed(False, reason="unclear")
    head = words[:5]
    said = " ".join(head)
    if any(ph in said for ph in NO_PHRASES) or any(ph in joined for ph in ("klopt niet", "klopt helemaal niet", "niet juist")):
        rest = joined.split("niet", 1)[1].split() if "niet" in joined else []
        return Parsed(True, False, remainder=" ".join(rest) if not rest or rest[0] not in ("juist", "goed", "correct", "zo") else "")
    yes_i = next((i for i, w in enumerate(head) if w in YES), None)
    no_i = next((i for i, w in enumerate(head) if w in NO), None)
    if yes_i is None and no_i is None:
        phrase = next((ph for ph in YES_PHRASES if ph in said), None)
        if phrase:
            return Parsed(True, True, remainder="")
    if yes_i is not None and no_i is not None:
        return Parsed(False, reason="ambiguous")
    if yes_i is not None:
        return Parsed(True, True, remainder=" ".join(words[yes_i + 1:]))
    if no_i is not None:
        rest = words[no_i + 1:]
        while rest and rest[0] in ("het", "is", "dat", "eigenlijk", "sorry", "niet", "de", "mijn", "naam", "nummer", "was"):
            rest = rest[1:]
        return Parsed(True, False, remainder=" ".join(rest))
    return Parsed(False, reason="unclear")


# ------------------------------------------------------------------ name

NAME_LEAD = re.compile(r"^(?:(?:uh|euh|eh|um|nou|ja|jawel|hoi|hallo|goedemiddag|goedemorgen|goedendag|dag|zeker|oké|oke|ok|dus|oh|eigenlijk|even)[,\s]+)*"
                       r"(?:(?:mijn|de) (?:volledige |achter|familie)?naam is|u spreekt met|je spreekt met|ik spreek met|dit is|het is|ik ben|ik heet|mijn naam|"
                       r"met|naam is|ze noemen me|ik word|men noemt me)\s+", re.I)
NAME_TRAIL = re.compile(r"(?:[,.\s]+(?:alstublieft|a\.u\.b\.|alsjeblieft|graag|dank u wel|dank u|dankjewel|bedankt|dat is alles|dat was het|"
                        r"oké|oke|ok|aan de lijn|hier|spreekt u|ja|hoor|zeg maar))+[.!\s]*$", re.I)
NAME_FILLER = re.compile(r"^(?:(?:uh|euh|eh|um|nou|dus|oké|oke|ok|oh|eigenlijk|even)[,\s]+)+", re.I)
SPELLED_TAIL = re.compile(r"[,.\s]+(?:dat is|het is|gespeld|spelt u|dat schrijf je|dat schrijf ik)?\s*(?:[A-Za-z]-){2,}[A-Za-z]\b.*$")
NAME_STOP = {"ja", "nee", "het", "een", "niet", "wat", "waarom", "hoe", "alstublieft", "sorry", "hallo", "hoi", "euh", "uh", "um", "overslaan", "advocaat",
             "jurist", "cliënt", "client", "persoon", "iemand", "telefoon", "nummer", "ongeluk", "gewond", "is", "was", "zijn", "waren", "ik", "mijn", "heb",
             "heeft", "wil", "nodig", "hulp", "met", "voor", "bij", "dat", "dit", "mij", "me", "u", "je", "jij", "wij", "we", "bloedt", "scheiden", "zaak",
             "kwestie", "probleem", "vraag", "weet", "niets", "geen", "wie", "waar", "wanneer"}
# Surname particles (tussenvoegsels): lower case after a first name (`Jan de Vries`), a capital when the surname starts with one (`De Vries`, `Van Dijk`).
PARTICLES = {"van", "de", "der", "den", "ten", "ter", "te", "het", "'t", "t", "op", "in", "aan", "bij", "la", "le", "el", "al", "von", "du", "des", "du",
             "da", "di", "dos", "das"}
# A word that is a particle or a stop word AND a real part of a name only counts as a particle: `Jan de Vries` keeps `de`, `de` alone is no name.


def _name_case(tokens: list[str]) -> str:
    out: list[str] = []
    for i, t in enumerate(tokens):
        low = t.lower()
        if low in PARTICLES and i > 0:
            out.append("'t" if low == "t" else low)
        elif re.match(r"^(mc|o')", low):
            out.append(t[:1].upper() + t[1:2] + t[2:3].upper() + t[3:].lower())
        else:  # `jan-willem` is `Jan-Willem`
            out.append("-".join(p[:1].upper() + p[1:].lower() for p in t.split("-")))
    return unicodedata.normalize("NFC", " ".join(out))


def parse_name(text: str, *, named: bool = False) -> Parsed:
    raw = _squash(unicodedata.normalize("NFC", text).replace("’", "'"), "'-", digits=False)
    raw = NAME_LEAD.sub("", raw.strip())
    if (bare := NAME_FILLER.sub("", raw)) and bare != raw:
        raw = bare
    raw = NAME_TRAIL.sub("", SPELLED_TAIL.sub("", raw))
    tokens = [t.strip("-'") for t in raw.split() if t.strip("-'")]
    if not tokens:
        return Parsed(False, reason="empty")
    if len(tokens) > 6 or any(t.lower() in NAME_STOP and t.lower() not in PARTICLES for t in tokens):
        return Parsed(False, reason="not_a_name")
    if re.search(r"\d", text) and not re.search(r"[^\W\d_]{2}", text):
        return Parsed(False, reason="not_a_name")
    real = [t for t in tokens if t.lower() not in PARTICLES]
    if not real:
        return Parsed(False, reason="not_a_name")
    name = _name_case(tokens)
    if len(real) < 2:
        # `Jan` is a first name said alone and `de Vries` a surname with no first name: both need the rest, and the machine keeps what it heard.
        return Parsed(False, name, reason="need_last_name" if len(tokens) == 1 else "need_full_name", detail=name)
    return Parsed(True, name)


# ------------------------------------------------------------------ phone

SAME_NUMBER = re.compile(r"\b(?:dit|hetzelfde|datzelfde|dat) (?:nummer|telefoonnummer)\b|\bwaar ik (?:nu )?(?:mee )?(?:bel|vandaan bel)\b|\bvanaf dit nummer\b|"
                         r"\bhet nummer waarmee ik bel\b|\bhetzelfde als dit\b|\bdit toestel\b")


def spoken_digits(text: str) -> str:
    """Digits from speech: `nul zes een twee`, `06 12 34 56 78`, `nul zes twaalf vierendertig` and `+31 6 123 456 78` all work."""
    out: list[str] = []
    words = [w.strip(".,") for w in _norm(text).replace("-", " ").replace(".", " ").split()]
    words = [w for w in words if w]
    i = 0
    while i < len(words):
        w = words[i]
        if w in ("dubbel", "dubbele", "driedubbel", "triple") and i + 1 < len(words):
            d = words[i + 1] if words[i + 1].isdigit() and len(words[i + 1]) == 1 else DIGIT_WORDS.get(words[i + 1])
            if d:
                out.append(d * (2 if w.startswith("dubbel") else 3))
                i += 2
                continue
        if w.lstrip("+").isdigit():
            out.append(w.lstrip("+"))
        elif (n := nl_number(w)) is not None:
            out.append(str(n))
        i += 1
    return "".join(out)


_LOST_ONE = re.compile(r"(?<![\w])n(?=\d|\W|$)|(?<![\w])en(?![\w])")


def parse_phone(text: str) -> Parsed:
    text = re.sub(r"(?<!\w)[nN](?=\d)", "1", text)  # `N2345678`: the N Whisper writes for `een` glued to the digits after it
    digits = spoken_digits(text)
    got = validate_phone_digits(digits)
    if len(digits) in (8, 9) and not got.ok:
        # Whisper writes the spoken digit `een` (1) as `en` or `N` (measured: `06 en 2, 3, ...`, `06 N2 3 4 ...`). Short of ten digits and one such token: it was the 1, and the result must be a whole valid number.
        norm = _norm(text)
        if len(_LOST_ONE.findall(norm)) == 1:
            fixed = validate_phone_digits(spoken_digits(_LOST_ONE.sub(lambda m: "1" if m.group() == "n" else "1 ", norm)))
            if fixed.ok:
                return fixed
    return got


def validate_phone_digits(digits: str) -> Parsed:
    """A Dutch number: ten digits starting with 0 (06 for a mobile), or the same after +31 or 0031, which is how a caller ID arrives."""
    if digits.startswith("0031"):
        digits = "0" + digits[4:]
    elif digits.startswith("31") and len(digits) == 11:
        digits = "0" + digits[2:]
    if len(digits) < 10:
        return Parsed(False, digits, reason="too_short", detail=str(len(digits)))
    if len(digits) > 10:
        return Parsed(False, digits, reason="too_long", detail=str(len(digits)))
    if digits[0] != "0" or digits[1] == "0":
        return Parsed(False, reason="not_a_phone_number", detail="a Dutch number starts with 0 and its second digit is 1 to 9")
    return Parsed(True, "+31" + digits[1:])


# ------------------------------------------------------------------ email

EMAIL_RE = re.compile(r"^[a-z0-9._%+\-]+@[a-z0-9\-]+(\.[a-z0-9\-]+)*\.[a-z]{2,}$")
_AT = re.compile(r"\s*(?:apenstaartje|apestaartje|aapenstaartje|apen staartje|ape staartje|at)\s*")
EMAIL_LEAD = re.compile(
    r"^(?:(?:uh|euh|eh|um|ehm|nou|dus|oké|oke|ok|ja|jawel|hoi|hallo|even|alstublieft|graag|"
    r"mijn (?:e-?)?mail(?:adres)?(?: is)?|het (?:e-?)?mail(?:adres)?(?: is)?|(?:e-?)?mailadres is|het is|dat is|dit is|u kunt|je kunt|stuur het naar)\.*(?=\s)"
    r"(?!\s+(?:punt|apenstaartje|at|underscore|streepje|min|plus)\b)\s*)+")


def is_skip(text: str) -> bool:
    n = _norm(text)
    first = n.split(". ")[0]
    return any(n == s or n.startswith(s + " ") or re.search(rf"(?<![a-z0-9'@.-]){re.escape(s)}(?![a-z0-9'@-])", first) for s in SKIP_WORDS)


def _without_words_after_the_ending(n: str) -> str:
    head, sep, tail = n.rpartition(" punt ")
    words = tail.split()
    if not sep or len(words) < 2:
        return n
    keep = [words[0]]
    if len(words[0]) == 1:
        keep += [w for w in itertools.takewhile(lambda w: len(w) == 1, words[1:])]
    return f"{head}{sep}{' '.join(keep)}"


def _spoken_symbols(n: str) -> str:
    n = _AT.sub("@", n)
    n = n.replace(" punt ", ".").replace(" underscore ", "_").replace(" laag streepje ", "_").replace(" streepje ", "-").replace(" min ", "-")
    return n.replace(" plus ", "+")


def parse_email(text: str) -> Parsed:
    body = _spoken_symbols(_without_words_after_the_ending(EMAIL_LEAD.sub("", _norm(text)).strip()))
    # A lead-in the list above does not know (the recogniser wrote `e-meladus is` for `e-mailadres is`) still ends in the word `is`: whatever stands in front of
    # the last `is` before the `@` is not the address.
    before, at, rest = body.partition("@")
    if said := list(re.finditer(r"\bis\b", before)):
        before = before[said[-1].end():]
    glued = re.sub(r"\s+", "", before + at + rest).strip(".")
    if EMAIL_RE.match(glued):
        return Parsed(True, glued)
    return Parsed(False, reason="not_an_email")


# ------------------------------------------------------------------ date

ORDINAL_DAYS = {w: i + 1 for i, w in enumerate(["eerste", "tweede", "derde", "vierde", "vijfde", "zesde", "zevende", "achtste", "negende", "tiende", "elfde",
                                                "twaalfde", "dertiende", "veertiende", "vijftiende", "zestiende", "zeventiende", "achttiende", "negentiende",
                                                "twintigste"])}
ORDINAL_DAYS.update({"eenentwintigste": 21, "tweeëntwintigste": 22, "tweeentwintigste": 22, "drieëntwintigste": 23, "drieentwintigste": 23,
                     "vierentwintigste": 24, "vijfentwintigste": 25, "zesentwintigste": 26, "zevenentwintigste": 27, "achtentwintigste": 28,
                     "negenentwintigste": 29, "dertigste": 30, "eenendertigste": 31})
_ORD = "|".join(sorted(ORDINAL_DAYS, key=len, reverse=True))
_MONTH = "|".join(sorted([*MONTHS, *MONTH_ALIASES], key=len, reverse=True))
_UNIT_WORD = r"(?:dagen|dag|weken|week|maanden|maand|jaren|jaar)"


def _month_of(word: str) -> int | None:
    word = word.strip(".-")
    if word in MONTHS:
        return MONTHS.index(word) + 1
    return MONTH_ALIASES.get(word)


def _named_month(n: str) -> int | None:
    for w in n.split():
        if (m := _month_of(w)) is not None:
            return m
    return None


def _ordinal_days(n: str) -> str:
    """`de derde maart` and `3e maart` as `3 maart`: a day said as an ordinal beside a month."""
    n = re.sub(r"\b(\d{1,2})(?:e|de|ste)\b", r"\1", n)
    return re.sub(rf"\b({_ORD})\b(?= (?:van )?(?:{_MONTH})\b)", lambda m: str(ORDINAL_DAYS[m.group(1)]), n)


def _compound_numbers(n: str) -> str:
    """`eenentwintig dagen geleden` as `21 dagen geleden`, and a tens word said with its unit as one number."""
    n = re.sub(rf"\b({_COMPOUND_ALT})\b", lambda m: str(nl_number(m.group(1))), n)
    n = re.sub(rf"\b(?:{_NUMBER_ALT})\b", lambda m: str(nl_number(m.group(0))), n)
    return n


def _year_words(n: str) -> str:
    """`tweeduizend vierentwintig` as `2024`, `negentienhonderd vijfennegentig` as `1995` and `twintig vierentwintig` as `2024`."""
    two = rf"(?:{_COMPOUND_ALT}|{'|'.join(_TENS)}|{'|'.join(_TEENS)}|{'|'.join(_UNITS)})"
    n = re.sub(rf"\btweeduizend(?: en)?(?: ({two}))?\b", lambda m: str(2000 + (nl_number(m.group(1)) if m.group(1) else 0)), n)
    n = re.sub(rf"\b(negentien|achttien)honderd(?: en)?(?: ({two}))?\b",
               lambda m: str((1900 if m.group(1) == "negentien" else 1800) + (nl_number(m.group(2)) if m.group(2) else 0)), n)
    teen_or_tens = rf"(?:{_COMPOUND_ALT}|{'|'.join(_TENS)}|{'|'.join(_TEENS)})"
    return re.sub(rf"\b(negentien|twintig) ({teen_or_tens})\b(?! {_UNIT_WORD}\b)",
                  lambda m: str((1900 if m.group(1) == "negentien" else 2000) + nl_number(m.group(2))), n)


CORRECTION_CUE = re.compile(r"\b(?:nee wacht|wacht nee|nee sorry|sorry nee|ik bedoel|eigenlijk|nee nee|liever|correctie|nee het was|of nee)\b")


def _heard_march(n: str) -> str:
    """Whisper writes `maart` as `maar` after a day and before a year (measured: `de derde maar 2024`, 7 of 10 renderings by one voice); `maar` is the conjunction anywhere else."""
    return re.sub(rf"\b(\d{{1,2}}|{_ORD}) maar (?=(?:19|20)\d\d\b)", r"\1 maart ", n)


def _after_correction(n: str) -> str:
    cues = list(CORRECTION_CUE.finditer(n))
    if cues:
        tail = n[cues[-1].end():].strip()
        if re.search(rf"\b(?:{_MONTH}|\d+|vandaag|gisteren|vorige|geleden|{_ORD})\b", tail):
            return tail
    return n


def _years_back(n: str) -> int | None:
    if re.search(r"\bvorig jaar\b|\bvorige jaar\b|\blaatste jaar\b", n):
        return 1
    if re.search(r"\bdit jaar\b", n):
        return 0
    if m := re.search(r"\b(\w+) jaar geleden\b", n):
        return nl_number(m.group(1))
    return None


def _day_beside(n: str, month: int) -> int:
    names = [MONTHS[month - 1], *[a for a, k in MONTH_ALIASES.items() if k == month]]
    rest = re.sub(r"\b(?:19|20)\d\d\b", " ", n)
    rest = re.sub(rf"\b\w+ {_UNIT_WORD} geleden\b", " ", rest)
    alt = "|".join(names)
    m = re.search(rf"\b([0-3]?\d)\b(?: van)? (?:{alt})\b", rest) or re.search(rf"\b(?:{alt}) ([0-3]?\d)\b", rest) or re.search(r"\b([0-3]?\d)\b", rest)
    return int(m.group(1)) if m and 1 <= int(m.group(1)) <= 31 else 1


def parse_date(text: str, today: date, max_age_days: int | None = None) -> Parsed:
    iso = re.search(r"(?<![\d-])(\d{4})-(\d{2})-(\d{2})(?![\d-])", text)
    if iso:
        return _whole_date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)), today, max_age_days)
    eu = re.search(r"(?<![\d/.-])(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})(?![\d/.-])", text)  # `12-03-2024`: the day first, as a Dutch caller writes it
    if eu:
        year = int(eu.group(3))
        return _whole_date(year + 2000 if year < 100 else year, int(eu.group(2)), int(eu.group(1)), today, max_age_days)
    n = _compound_numbers(_ordinal_days(_after_correction(_heard_march(_year_words(_norm(text))))))
    if m := re.search(r"\b((?:\w+\s" + _UNIT_WORD + r"(?:\sen)?\s)+)geleden\b", n):  # `drie jaar en twee maanden geleden`
        spans = re.findall(r"(\w+) (jaren|jaar|maanden|maand|weken|week|dagen|dag)", m.group(1))
        counts = [nl_number(k) for k, _ in spans]
        if len(spans) > 1 and None not in counts:
            unit_months = {"jaar": 12, "jaren": 12, "maand": 1, "maanden": 1}
            unit_days = {"week": 7, "weken": 7, "dag": 1, "dagen": 1}
            months = sum(c * unit_months[u] for c, (_, u) in zip(counts, spans) if u in unit_months)
            days = sum(c * unit_days[u] for c, (_, u) in zip(counts, spans) if u in unit_days)
            ago = _add_months(today, months) - timedelta(days=days)
            return _whole_date(ago.year, ago.month, ago.day, today, max_age_days)
    found: date | None = None
    month = _named_month(n)
    if re.search(r"\b(?:morgen|overmorgen|volgende (?:week|maand|jaar|maandag|dinsdag|woensdag|donderdag|vrijdag|zaterdag|zondag)|komende)\b", n):
        return Parsed(False, reason="in_the_future", detail="a date that has not happened yet")
    if re.search(r"\beergisteren\b", n) and not month:
        found = today - timedelta(days=2)
    elif re.search(r"\bgisteren\b", n) and not month:
        found = today - timedelta(days=1)
    elif re.search(r"\bvandaag\b|\bvanochtend\b|\bvanmorgen\b|\bvanavond\b|\bvannacht\b", n) and not month:
        found = today
    elif month:
        year_m = re.search(r"\b(19\d\d|20\d\d)\b", n)
        back = _years_back(n)
        if year_m:
            year = int(year_m.group(1))
        elif back is not None:
            year = today.year - back
        else:
            year = today.year if date(today.year, month, 1) <= today else today.year - 1
        try:
            found = date(year, month, _day_beside(n, month))
        except ValueError:
            return Parsed(False, reason="not_a_date")
    elif m := re.search(r"\b([0-3]?\d)(?: van)? (vorige|deze) maand\b", n):
        base = _add_months(today, 1) if m.group(2) == "vorige" else today
        try:
            found = date(base.year, base.month, int(m.group(1)))
        except ValueError:
            return Parsed(False, reason="not_a_date")
    elif m := re.search(r"\b(\w+) (dagen|dag|weken|week|maanden|maand|jaren|jaar) geleden\b", n):
        k = nl_number(m.group(1))
        if k is not None:
            unit = m.group(2)
            found = ({"dag": today - timedelta(days=k), "dagen": today - timedelta(days=k), "week": today - timedelta(weeks=k),
                      "weken": today - timedelta(weeks=k), "maand": _add_months(today, k), "maanden": _add_months(today, k),
                      "jaar": _add_months(today, 12 * k), "jaren": _add_months(today, 12 * k)})[unit]
    elif m := re.search(r"\b(?:vorige|afgelopen|laatste) (week|maand|jaar)\b", n):
        found = {"week": today - timedelta(weeks=1), "maand": _add_months(today, 1), "jaar": _add_months(today, 12)}[m.group(1)]
    elif m := re.search(r"\b(?:vorige|afgelopen) (" + "|".join(WEEKDAYS) + r")\b", n):
        back = (today.weekday() - WEEKDAYS.index(m.group(1))) % 7 or 7
        found = today - timedelta(days=back)
    elif year_m := re.search(r"\b(19\d\d|20\d\d)\b", n):
        found = date(int(year_m.group(1)), 6, 30)
    if found is None:
        return Parsed(False, reason="not_a_date")
    return _whole_date(found.year, found.month, found.day, today, max_age_days)


# ------------------------------------------------------------------ enum and free text


def _hits(text: str, keywords: list[str]) -> int:
    """Keywords found in the caller's words. A Dutch compound carries its stem (`echtscheidingsprocedure`, `huurcontract`), so a keyword of four letters or
    more matches at the start of a word, and a shorter one only as a whole word."""
    n = " " + _norm(text) + " "
    total = 0
    for k in keywords:
        k = k.lower()
        tail = "" if len(k) >= 4 and " " not in k else r"(?![a-z])"
        if re.search(rf"(?<![a-z]){re.escape(k)}{tail}", n):
            total += 1
    return total


def parse_area(text: str, areas: list[PracticeArea]) -> Parsed:
    scored = sorted(((_hits(text, a.keywords), a.id) for a in areas), reverse=True)
    if not scored or scored[0][0] == 0:
        return Parsed(False, reason="no_match")
    if len(scored) > 1 and scored[0][0] == scored[1][0]:
        return Parsed(False, reason="ambiguous", detail=",".join(i for s, i in scored if s == scored[0][0]))
    return Parsed(True, scored[0][1])


def parse_option(text: str, options: list[str]) -> Parsed:
    n = _norm(text)
    hits = [o for o in options if re.search(rf"(?<![a-z]){re.escape(o.lower())}(?![a-z])", n)]
    if len(hits) > 1:
        if CORRECTION_CUE.search(n):
            return Parsed(True, max(hits, key=lambda o: n.rfind(o.lower())))
        return Parsed(False, reason="ambiguous")
    return Parsed(True, hits[0]) if hits else Parsed(False, reason="no_match")


FILLER_LEAD = re.compile(r"^(?:(?:uh|euh|eh|um|dus|nou|oké|oke|ok|ja|hoi|nou ja)[,\s]+)+", re.I)


def parse_text(text: str, min_words: int) -> Parsed:
    t = FILLER_LEAD.sub("", text.strip())
    t = re.sub(r"\s+", " ", t)[:600]
    words = [w for w in re.split(r"\s+", t) if re.search(r"[^\W_]", w)]
    if len(words) < min_words:
        return Parsed(False, reason="too_short", detail=str(len(words)))
    return Parsed(True, t)


# ------------------------------------------------------------------ dispatcher


def parse_for(question: Question, text: str, *, today: date, areas: list[PracticeArea]) -> Parsed:
    t = question.type
    if not question.required and is_skip(text):
        return Parsed(True, None, skipped=True)
    if t == "name":
        return parse_name(text)
    if t == "phone":
        return parse_phone(text)
    if t == "email":
        return parse_email(text)
    if t == "date":
        return parse_date(text, today, question.max_age_days)
    if t == "yesno":
        return parse_yesno(text)
    if t == "enum":
        return parse_area(text, areas) if question.id == "practice_area" else parse_option(text, question.options)
    return parse_text(text, question.min_words)


# ------------------------------------------------------------------ speaking values back

_NAMES = {v: k for k, v in DIGIT_WORDS.items() if k not in ("een", "één", "null")}
_NAMES["1"] = "een"


def speak_digits(e164: str) -> str:
    """`+31612345678` as `nul zes, een twee, drie vier, vijf zes, zeven acht`: the national form a Dutch caller says, in pairs."""
    d = "0" + e164[3:] if e164.startswith("+31") else e164[-10:]
    pairs = [d[i:i + 2] for i in range(0, len(d), 2)]
    return ", ".join(" ".join(_NAMES[c] for c in g) for g in pairs)


def speak_partial(digits: str) -> str:
    """Digits heard so far, in pairs, for `ik heb nul zes, een twee tot nu toe`."""
    return ", ".join(" ".join(_NAMES[c] for c in digits[i:i + 2]) for i in range(0, len(digits), 2))


def readback(question: Question, value: object) -> str:
    if question.type == "phone":
        return speak_digits(str(value))
    if question.type == "date":
        y, m, d = str(value).split("-")
        return f"{int(d)} {MONTHS[int(m) - 1]} {y}"
    if question.type == "email":
        return str(value).replace("@", " apenstaartje ").replace(".", " punt ")
    return str(value)


def mask_for_transcript(text: str) -> str:
    """Hide digit runs, emails and spoken digit strings before text leaves for another system."""
    t = re.sub(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+", "[email]", text)
    t = re.sub(r"\+?\d[\d\-\s().]{6,}\d", "[number]", t)
    spoken = r"(?:(?:nul|een|één|twee|drie|vier|vijf|zes|zeven|acht|negen)[\s,.\-]+){6,}(?:nul|een|één|twee|drie|vier|vijf|zes|zeven|acht|negen)"
    return re.sub(spoken, "[number]", t, flags=re.I)

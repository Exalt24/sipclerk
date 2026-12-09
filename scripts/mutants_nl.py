"""Mutants for the Dutch path: one deliberate break per language switch, Dutch rule list and Dutch reader branch. Each is pinned by an exact text anchor.

They are killed by tests/test_dutch.py (and the English suites for the places the English code was moved). The two rows that break what only a real recogniser or voice
does, the language passed to Whisper and the engine chosen by voice name, are killed by the stand-in model tests in tests/test_dutch.py."""
from mutants import FAST, Mutant

GU = "sipclerk/guard.py"
GN = "sipclerk/guard_nl.py"
PN = "sipclerk/intake/parsers_nl.py"
MA = "sipclerk/intake/machine.py"
VM = "sipclerk/voice/models.py"
PROC = "sipclerk/voice/processors.py"
TEN = "sipclerk/tenants.py"
CALL = "sipclerk/call.py"
DE = "sipclerk/delivery.py"
DUTCH = ["tests/test_dutch.py", *FAST]  # the Dutch tests first: most of these rows die there


def U(id, file, old, new, desc, kind="replace"):
    return Mutant(id, file, old, new, list(DUTCH), desc, kind, "unit")


NL_MUTANTS = [
    U("nl-guard-input-dispatch", GU, '    if tenant.language == "nl":  # the same rules', '    if False:  # the same rules', "a Dutch caller is checked with the English words, so a Dutch emergency passes"),
    U("nl-guard-output-dispatch", GU, '    if language == "nl":\n', '    if False:\n', "the agent's Dutch lines are checked with the English words"),
    U("nl-guard-emergency-rules", GN, "EMERGENCY", "EMERGENCY", "the Dutch danger words are emptied", "empty_list"),
    U("nl-guard-human-rules", GN, "HUMAN_REQUEST", "HUMAN_REQUEST", "the Dutch words for asking for a person are emptied", "empty_list"),
    U("nl-guard-advice-rules", GN, "LEGAL_ADVICE_REQUEST", "LEGAL_ADVICE_REQUEST", "the Dutch words for asking for legal advice are emptied", "empty_list"),
    U("nl-guard-client-rules", GN, "EXISTING_CLIENT", "EXISTING_CLIENT", "the Dutch words for an existing client are emptied", "empty_list"),
    U("nl-guard-promise-rules", GN, "PROMISED_OUTCOME", "PROMISED_OUTCOME", "the agent may promise an outcome in Dutch", "empty_list"),
    U("nl-guard-past-tense", GN, "    return bool(_PAST.search(clause)) and not _NOW.search(clause)", "    return False", "an account of a past danger is taken for one happening now"),
    U("nl-guard-compound", GN, 'tail = "" if len(w) >= 4 and " " not in w else r"(?![a-z])"', 'tail = r"(?![a-z])"', "a Dutch compound (`strafrechtzaak`) no longer carries its keyword"),
    U("nl-tenant-language-switch", MA, "        self.rd = READERS[self.lang]", "        self.rd = READERS['en']", "a Dutch call is read with the English readers"),
    U("nl-processor-language", PROC, 'self.ctx.models.transcribe(pcm) if lang == "en" else self.ctx.models.transcribe(pcm, language=lang)', "self.ctx.models.transcribe(pcm)",
      "a Dutch call is transcribed as English"),
    U("nl-models-recogniser", VM, '        model = self.whisper if language == "en" else self.whisper_multi', "        model = self.whisper", "a Dutch call goes to the English-only model"),
    U("nl-models-language-argument", VM, "        segments, _info = model.transcribe(x, language=language,", '        segments, _info = model.transcribe(x, language="en",',
      "the recogniser is told every call is English"),
    U("nl-models-voice-engine", VM, "        if lines.voice_language(voice):\n            async for chunk in self._piper_sentence", "        if False:\n            async for chunk in self._piper_sentence",
      "a Piper voice name is handed to Kokoro"),
    U("nl-tenant-voice-check", TEN, "        if lines.voice_language(self.voice) not in (None, self.language) or", "        if False and lines.voice_language(self.voice) not in (None, self.language) or",
      "a Dutch firm can be given a voice of another language"),
    U("nl-tenant-language-check", TEN, "        if v not in lines.SUPPORTED:", "        if False:", "a firm can name a language nothing is built for"),
    U("nl-summary", CALL, '        if self.cfg.language == "nl":  # the model\'s summary prompt', '        if False:  # the model\'s summary prompt', "a Dutch call is summarised by the English model prompt"),
    U("nl-delivery-mask", DE, '    mask = mask_for_transcript if language == "en" else parsers_nl.mask_for_transcript', "    mask = mask_for_transcript",
      "Dutch spoken digits go to the console in the clear"),
    U("nl-phone-plus31", PN, '    if digits.startswith("0031"):', '    if False:', "a number with 0031 in front is read as 11 or 12 digits and refused"),
    U("nl-phone-ten-digits", PN, "    if len(digits) < 10:", "    if len(digits) < 9:", "a nine digit number is accepted as a Dutch number"),
    U("nl-phone-lost-one", PN, "    if len(digits) in (8, 9) and not got.ok:", "    if False:", "the digit one that Whisper writes as `en` or `N` is lost, and the number is asked for again"),
    U("nl-phone-glued-n", PN, r'    text = re.sub(r"(?<!\w)[nN](?=\d)", "1", text)', "    pass", "an `N` run together with the digits after it (`06 N2345678`) swallows them"),
    U("nl-date-day-first", PN, "int(eu.group(2)), int(eu.group(1)), today, max_age_days)", "int(eu.group(1)), int(eu.group(2)), today, max_age_days)",
      "12-03-2024 is read month first, as an American would"),
    U("nl-date-heard-march", PN, "(_heard_march(_year_words(_norm(text))))", "(_year_words(_norm(text)))", "`de derde maar 2024`, how Whisper writes a spoken March, is not read as a date"),
    U("nl-name-particles", PN, "        if low in PARTICLES and i > 0:", "        if False:", "`Jan de Vries` is written `Jan De Vries`"),
    U("nl-yesno-negated-confirm", PN, "(\"klopt niet\", \"klopt helemaal niet\", \"niet juist\")", "(\"klopt niet\",)", "`dat klopt helemaal niet` is read as both a yes and a no"),
    U("nl-email-lead-in", PN, "    if said := list(re.finditer(r\"\\bis\\b\", before)):", "    if False:", "an unknown lead-in (`e-meladus is`) is glued onto the address"),
]

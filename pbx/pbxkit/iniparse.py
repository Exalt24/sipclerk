"""A reader for Asterisk's configuration dialect, enough for pjsip.conf, extensions.conf, voicemail.conf and queues.conf.

Differences from INI that matter here: a section name can repeat (PJSIP uses the same name for endpoint, auth, aor), a
section can be a template `[name](!)` or inherit `[name](tpl)`, and a line can be `key=value` or `key => value`. A
semicolon starts a comment.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

SECTION = re.compile(r"^\[([^\]]+)\](?:\(([^)]*)\))?\s*(?:;.*)?$")
LINE = re.compile(r"^([^=\s][^=]*?)\s*=>?\s*(.*)$")


@dataclass
class Section:
    name: str
    line: int
    templates: list[str] = field(default_factory=list)
    is_template: bool = False
    items: list[tuple[str, str, int]] = field(default_factory=list)   # key, value, line number

    def get(self, key: str, default: str | None = None) -> str | None:
        """The last value of a key set in this section itself."""
        for k, v, _ in reversed(self.items):
            if k == key:
                return v
        return default

    def all(self, key: str) -> list[str]:
        return [v for k, v, _ in self.items if k == key]


class Config:
    def __init__(self, sections: list[Section]):
        self.sections = sections
        self._templates: dict[str, Section] = {s.name: s for s in sections if s.is_template}

    def of_type(self, type_: str) -> list[Section]:
        return [s for s in self.sections if not s.is_template and self.value(s, "type") == type_]

    def named(self, name: str, type_: str | None = None) -> list[Section]:
        return [s for s in self.sections if s.name == name and not s.is_template and (type_ is None or self.value(s, "type") == type_)]

    def chain(self, s: Section) -> list[Section]:
        """The section and its templates, most specific last (so a later value overrides an earlier one)."""
        out: list[Section] = []
        for t in s.templates:
            tpl = self._templates.get(t)
            if tpl is not None:
                out += self.chain(tpl)
        out.append(s)
        return out

    def value(self, s: Section, key: str, default: str | None = None) -> str | None:
        for sec in reversed(self.chain(s)):
            v = sec.get(key)
            if v is not None:
                return v
        return default

    def values(self, s: Section, key: str) -> list[str]:
        out: list[str] = []
        for sec in self.chain(s):
            out += sec.all(key)
        return out


def parse(text: str) -> Config:
    sections: list[Section] = []
    current: Section | None = None
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith(";"):
            continue
        m = SECTION.match(line)
        if m:
            marks = [x.strip() for x in (m.group(2) or "").split(",") if x.strip()]
            current = Section(m.group(1).strip(), n, [x for x in marks if x != "!"], "!" in marks)
            sections.append(current)
            continue
        if current is None:
            continue
        line = re.sub(r"\s;.*$", "", line)
        lm = LINE.match(line)
        if lm:
            current.items.append((lm.group(1).strip(), lm.group(2).strip(), n))
    return Config(sections)

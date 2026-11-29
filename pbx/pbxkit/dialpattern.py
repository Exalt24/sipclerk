"""Asterisk dial plan pattern matching: which extension in a context answers a dialled string.

Rules (as the Asterisk documentation states them): a name that starts with `_` is a pattern, anything else is a literal
and an exact literal always wins. X is 0-9, Z is 1-9, N is 2-9, [abc] or [a-c] is a set, `.` is one or more of anything and
`!` is zero or more. Among patterns the more specific wins, position by position (a narrower set beats a wider one, `.`
is the widest).
"""
from __future__ import annotations

CLASSES = {"X": "0123456789", "Z": "123456789", "N": "23456789"}
WIDE = 1000


def _tokens(pattern: str) -> list[tuple[str, int | None]]:
    """(characters allowed, minimum count when the token swallows the rest, else None) for each position of a `_pattern` body."""
    body = pattern[1:]
    out: list[tuple[str, int | None]] = []
    i = 0
    while i < len(body):
        c = body[i]
        if c == "[":
            j = body.index("]", i)
            chars = ""
            inner = body[i + 1:j]
            k = 0
            while k < len(inner):
                if k + 2 < len(inner) and inner[k + 1] == "-":
                    chars += "".join(chr(x) for x in range(ord(inner[k]), ord(inner[k + 2]) + 1))
                    k += 3
                else:
                    chars += inner[k]
                    k += 1
            out.append((chars, None))
            i = j + 1
            continue
        if c == ".":
            out.append(("", 1))
        elif c == "!":
            out.append(("", 0))
        elif c in CLASSES:
            out.append((CLASSES[c], None))
        else:
            out.append((c, None))
        i += 1
    return out


def matches(name: str, digits: str) -> bool:
    if not name.startswith("_"):
        return name == digits
    toks = _tokens(name)
    pos = 0
    for chars, rep in toks:
        if rep is not None:
            # `.` needs at least one character, `!` none; either way it ends the pattern and takes the rest
            return len(digits) - pos >= rep
        if pos >= len(digits) or digits[pos] not in chars:
            return False
        pos += 1
    return pos == len(digits)


def _specificity(name: str) -> list[int]:
    return [WIDE if rep is not None else len(chars) for chars, rep in _tokens(name)]


def best_match(names: list[str], digits: str) -> str | None:
    """The extension name Asterisk would execute for `digits`, or None when nothing matches."""
    literals = [n for n in names if not n.startswith("_") and n == digits]
    if literals:
        return literals[0]
    hits = [n for n in names if n.startswith("_") and matches(n, digits)]
    if not hits:
        return None
    return min(hits, key=lambda n: (_specificity(n), -len(n)))

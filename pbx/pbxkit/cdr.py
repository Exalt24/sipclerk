"""Call detail records from the lab's cdr_custom file (see confgen.CDR_COLUMNS)."""
from __future__ import annotations

import csv
import io

from .confgen import CDR_COLUMNS


def parse_cdr(text: str) -> list[dict[str, str]]:
    rows = []
    for rec in csv.reader(io.StringIO(text)):
        if not rec:
            continue
        if len(rec) != len(CDR_COLUMNS):
            raise ValueError(f"CDR row has {len(rec)} fields, expected {len(CDR_COLUMNS)}: {rec!r}")
        rows.append(dict(zip(CDR_COLUMNS, rec)))
    return rows


def answered(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [r for r in rows if r["disposition"] == "ANSWERED"]


def find(rows: list[dict[str, str]], **want: str) -> list[dict[str, str]]:
    return [r for r in rows if all(r.get(k) == v for k, v in want.items())]

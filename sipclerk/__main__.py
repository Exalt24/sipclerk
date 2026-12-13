"""Command line for the stored calls.

    python -m sipclerk qa fixtures --data-dir scratch/qa-data        file the scripted callers and the planted bad calls through the encrypted store
    python -m sipclerk qa score --data-dir scratch/qa-data --out scratch/qa-out [--strict]
                                                                     score every stored call against qa/rubric.yaml: JSON per call, a CSV and a text report
    python -m sipclerk after-hours --out docs/after-hours-run.txt    take the scripted callers with the office closed and show what the line did

The at-rest key is the lab key (`SIPCLERK_MASTER_KEY`, or the one in `.secrets/`); it is never printed.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _open(data_dir: Path, tenants_dir: Path):
    from sipclerk.server import master_key_from_env
    from sipclerk.store import TenantStore
    from sipclerk.tenants import TenantRegistry

    registry = TenantRegistry.from_dir(tenants_dir)
    return registry, TenantStore(data_dir, registry, master_key_from_env())


def cmd_fixtures(a: argparse.Namespace) -> int:
    from sipclerk import qa_fixtures

    registry, store = _open(Path(a.data_dir), Path(a.tenants_dir))
    store.clock = lambda: qa_fixtures.STORED_AT
    n = qa_fixtures.build_fixtures(store, registry)
    print(f"filed {n['scripted']} scripted calls and {n['planted']} planted bad calls under {a.data_dir}")
    return 0


def cmd_score(a: argparse.Namespace) -> int:
    from sipclerk import qa

    rubric, digest = qa.load_rubric(Path(a.rubric))
    registry, store = _open(Path(a.data_dir), Path(a.tenants_dir))
    cards = qa.score_store(store, registry, rubric, digest, tenant=a.tenant, call=a.call)
    paths = qa.write_reports(cards, rubric, Path(a.out))
    sys.stdout.write(qa.report_text(cards, rubric))
    print(f"wrote {len(cards)} scorecards to {paths['scorecards']}, {paths['csv'].name} and {paths['text'].name} in {a.out}")
    return 1 if a.strict and any(c.result != "PASS" for c in cards) else 0


def cmd_after_hours(a: argparse.Namespace) -> int:
    from sipclerk import after_hours_demo

    text = after_hours_demo.run(Path(a.tenants_dir))
    sys.stdout.write(text)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(text, encoding="utf-8")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sipclerk")
    sub = ap.add_subparsers(dest="group", required=True)
    qa_p = sub.add_parser("qa", help="QA scoring of stored calls").add_subparsers(dest="cmd", required=True)
    for name, fn in (("fixtures", cmd_fixtures), ("score", cmd_score)):
        p = qa_p.add_parser(name)
        p.add_argument("--data-dir", required=True)
        p.add_argument("--tenants-dir", default=str(ROOT / "tenants"))
        p.set_defaults(fn=fn)
        if name == "score":
            p.add_argument("--rubric", default=str(ROOT / "qa" / "rubric.yaml"))
            p.add_argument("--out", required=True)
            p.add_argument("--tenant")
            p.add_argument("--call")
            p.add_argument("--strict", action="store_true", help="exit 1 when any call fails")
    p = sub.add_parser("after-hours", help="run the scripted callers with the office closed")
    p.add_argument("--tenants-dir", default=str(ROOT / "tenants"))
    p.add_argument("--out")
    p.set_defaults(fn=cmd_after_hours)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())

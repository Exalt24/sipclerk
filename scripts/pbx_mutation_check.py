"""Break the PBX configuration review one guard at a time and require a failing test for each break.

    python scripts/pbx_mutation_check.py                       # every derived mutant of pbx/pbxkit/review.py
    python scripts/pbx_mutation_check.py --max 80 --seed 1     # a seeded sample
    python scripts/pbx_mutation_check.py --list                # the mutation sites and exit
    python scripts/pbx_mutation_check.py --report docs/pbx_mutation_report.json

The breakages are derived from the file's own syntax tree (scripts/mutate_ast.py): flipped comparisons, `and` and `or`
swapped, a condition negated, a threshold moved by one, a string emptied, a call deleted, a returned value dropped. Each runs
in a throwaway copy of the repository, so the working tree is never edited. A mutant is KILLED when pytest runs and fails at
least one test in tests/test_pbx_review.py, SURVIVED when the suite stays green, ERROR when it could not run.
"""
from __future__ import annotations

import argparse
import ast
import concurrent.futures as cf
import importlib.util
import json
import os
import queue
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = "pbx/pbxkit/review.py"
TESTS = ["tests/test_pbx_review.py", "tests/test_pbx_review_guards.py"]
HEAVY = {".git", "models", "scratch", "demo", "__pycache__", ".pytest_cache", ".secrets", "tools", "docs", ".lab", "brand", "voice_scripts"}


def tool():
    spec = importlib.util.spec_from_file_location("mutate_ast", ROOT / "scripts" / "mutate_ast.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_tests(workdir: Path, timeout: int = 120) -> tuple[int, str]:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    try:
        p = subprocess.run([sys.executable, "-m", "pytest", *TESTS, "-x", "-q", "--tb=no", "-p", "no:cacheprovider"], cwd=workdir, env=env,
                           capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout + p.stderr
    except subprocess.TimeoutExpired:
        return 124, "timeout"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--max", type=int, default=0, help="run a seeded sample of this many sites (0 = all)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--jobs", type=int, default=max(2, (os.cpu_count() or 4) // 2))
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--report")
    a = ap.parse_args(argv)
    mut = tool()
    source = (ROOT / TARGET).read_text(encoding="utf-8")
    tree = ast.parse(source)
    sites = mut.sites(tree, source)
    if a.list:
        for index, line, desc in sites:
            print(f"line {line:4}  {desc}")
        print(f"{len(sites)} sites")
        return 0
    if a.max and a.max < len(sites):
        sites = sorted(random.Random(a.seed).sample(sites, a.max), key=lambda s: s[1])
    lines = source.splitlines()
    base = Path(tempfile.mkdtemp(prefix="pbx-mut-base-"))
    workdirs: queue.Queue[Path] = queue.Queue()
    try:
        shutil.copytree(ROOT, base / "repo", ignore=lambda d, names: [n for n in names if n in HEAVY or n.endswith((".mp4", ".gif", ".pcap"))])
        for i in range(a.jobs):
            d = base / f"w{i}"
            shutil.copytree(base / "repo", d)
            workdirs.put(d)
        # the unmutated source, round-tripped through ast.unparse as every mutant is, must pass or a red run proves nothing
        d = workdirs.get()
        (d / TARGET).write_text(ast.unparse(tree), encoding="utf-8", newline="")
        code, out = run_tests(d)
        workdirs.put(d)
        if code != 0:
            print("baseline is RED after unparse:\n" + out[-1200:])
            return 3
        print(f"baseline green; {len(sites)} mutants on {TARGET} with {a.jobs} workers")

        def one(site):
            index, line, desc = site
            d = workdirs.get()
            try:
                (d / TARGET).write_text(ast.unparse(mut.apply(tree, index)), encoding="utf-8", newline="")
                code, out = run_tests(d)
            finally:
                workdirs.put(d)
            # 1 = a test failed; 2, 3, 4 = pytest could not collect or run the broken module (caught at import); 124 = a hang stopped by the timeout
            status = {0: "SURVIVED", 1: "KILLED", 2: "CRASHED", 3: "CRASHED", 4: "CRASHED", 124: "TIMEOUT"}.get(code, f"ERROR({code})")
            failed = [x for x in out.splitlines() if x.startswith("FAILED")][:1]
            return {"line": line, "mutation": desc, "code": lines[line - 1].strip()[:110] if 0 < line <= len(lines) else "", "status": status,
                    "killed_by": failed[0].split(" - ")[0].replace("FAILED ", "") if failed else ""}

        t0 = time.time()
        results = []
        with cf.ThreadPoolExecutor(a.jobs) as ex:
            for r in ex.map(one, sites):
                results.append(r)
                if r["status"] not in ("KILLED", "CRASHED", "TIMEOUT"):
                    print(f"{r['status']:9} line {r['line']:4} {r['mutation'][:40]:40} {r['code']}")
    finally:
        shutil.rmtree(base, ignore_errors=True)
    count = {k: sum(r["status"] == k for r in results) for k in ("KILLED", "CRASHED", "TIMEOUT", "SURVIVED")}
    errors = sum(r["status"].startswith("ERROR") for r in results)
    caught = count["KILLED"] + count["CRASHED"] + count["TIMEOUT"]
    print(f"\n{caught} of {len(results)} mutants caught ({count['KILLED']} by a failing test, {count['CRASHED']} by a crash at import, {count['TIMEOUT']} by the timeout), "
          f"{count['SURVIVED']} survived, {errors} errors, in {time.time() - t0:.0f}s")
    if a.report:
        out_path = ROOT / a.report
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps({"target": TARGET, "tests": TESTS, "caught": caught, "by_status": count, "total": len(results), "errors": errors, "results": results}, indent=1) + "\n",
                            encoding="utf-8", newline="\n")
    return 0 if caught == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Check a retained efficiency result: hashes, and every summary recomputed from
the raw per-second samples. Standard library only, no network.

  python3 evaluations/efficiency/verify.py [RESULTS_DIR ...]
"""
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from measure import summarise  # noqa: E402


def check(folder: Path) -> list[str]:
    problems = []
    for line in (folder / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        if hashlib.sha256((folder / name).read_bytes()).hexdigest() != digest:
            problems.append(f"{folder.name}/{name}: hash mismatch")
    runs = [json.loads(line) for line in (folder / "runs.jsonl").read_text().splitlines()]
    recorded = json.loads((folder / "summary.json").read_text())["runs"]
    if len(runs) != len(recorded):
        problems.append(f"{folder.name}: {len(runs)} runs but {len(recorded)} summaries")
    for index, (run, summary) in enumerate(zip(runs, recorded)):
        if summarise(run) != summary:
            problems.append(f"{folder.name}: run {index} ({run['variant']}) does not recompute")
        if len(run["samples"]) < 30:
            problems.append(f"{folder.name}: run {index} has too few samples")
    return problems


def main(argv):
    folders = [Path(a) for a in argv] or sorted(p for p in (HERE / "results").iterdir()
                                                if (p / "runs.jsonl").exists())
    problems = [p for folder in folders for p in check(folder)]
    for problem in problems:
        print(problem)
    print(f"{len(folders)} result set(s): {'FAIL' if problems else 'ok'}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

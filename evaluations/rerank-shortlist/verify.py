#!/usr/bin/env python3
"""Check a rerank-shortlist result set: hashes, then every count recomputed from records.

  python3 evaluations/rerank-shortlist/verify.py evaluations/rerank-shortlist/results/DATE
"""
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare import bootstrap


def main(folder):
    out = Path(folder)
    for line in (out / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split()
        if hashlib.sha256((out / name).read_bytes()).hexdigest() != digest:
            raise SystemExit(f"{name}: hash mismatch")
    records = [json.loads(line) for line in (out / "records.jsonl").read_text().splitlines()]
    summary = json.loads((out / "summary.json").read_text())
    judged = [r["outcome"] for r in records if r.get("verdicts")]
    expected = {
        "queries": len(records),
        "agree": sum(1 for r in records if r.get("agree")),
        "disagree": sum(1 for r in records if r.get("agree") is False),
        "judged": len(judged),
        "ettin_wins": judged.count("ettin"),
        "provider_wins": judged.count("provider"),
        "ties": judged.count("tie"),
        "net_ettin_minus_provider_ci95": bootstrap(judged),
    }
    for key, value in expected.items():
        if summary.get(key) != value:
            raise SystemExit(f"summary {key} is {summary.get(key)}, records give {value}")
    for record in records:
        verdicts = record.get("verdicts")
        if verdicts:
            pick = {("A", "B"): "provider", ("B", "A"): "ettin"}.get(tuple(verdicts), "tie")
            if pick != record["outcome"]:
                raise SystemExit(f"{record['query']}: verdicts {verdicts} are not {pick}")
    print(f"{out}: ok ({len(records)} queries, {len(judged)} judged)")


if __name__ == "__main__":
    for folder in sys.argv[1:] or sys.exit(__doc__):
        main(folder)

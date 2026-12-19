#!/usr/bin/env python3
"""Check comparison results: hashes, each verdict re-derived, the summary recomputed.

  python3 evaluations/comparison-2026-12/verify.py evaluations/comparison-2026-12/results/DATE...
"""
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare import BLOCK_MARKERS, PAGES


def verdict(record):
    if not record["reported_ok"]:
        return "honest_fail"
    if record["block_markers"] or not record["expected_hits"]:
        return "false_ok"
    if len(record["expected_hits"]) < record["expected_total"]:
        return "partial"
    return "correct"


def main(folder):
    out = Path(folder)
    for line in (out / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split()
        if hashlib.sha256((out / name).read_bytes()).hexdigest() != digest:
            raise SystemExit(f"{out}/{name}: hash mismatch")
    records = [json.loads(line) for line in (out / "records.jsonl").read_text().splitlines()]
    expected = {page["id"]: page for page in PAGES}
    tally = {}
    for record in records:
        page = expected[record["page"]]
        if record["url"] != page["url"] or record["expected_total"] != len(page["expect"]):
            raise SystemExit(f"{record['tool']}/{record['page']}: page definition changed")
        if not set(record["expected_hits"]) <= set(page["expect"]):
            raise SystemExit(f"{record['tool']}/{record['page']}: unknown expected phrase")
        if not set(record["block_markers"]) <= set(BLOCK_MARKERS):
            raise SystemExit(f"{record['tool']}/{record['page']}: unknown block marker")
        if verdict(record) != record["verdict"]:
            raise SystemExit(f"{record['tool']}/{record['page']}: verdict does not follow")
        counts = tally.setdefault(record["tool"], {})
        counts[record["verdict"]] = counts.get(record["verdict"], 0) + 1
    summary = json.loads((out / "summary.json").read_text())
    if summary["by_tool"] != tally:
        raise SystemExit(f"{out}: summary differs from records")
    print(f"{out}: ok ({len(records)} records, {len(tally)} tools)")


if __name__ == "__main__":
    for folder in sys.argv[1:] or sys.exit(__doc__):
        main(folder)

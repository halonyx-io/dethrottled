#!/usr/bin/env python3
"""Check an mcp-tool-cost result set: hashes, then every total recomputed from its rows.

  python3 evaluations/mcp-tool-cost/verify.py evaluations/mcp-tool-cost/results/DATE
  python3 evaluations/mcp-tool-cost/verify.py RESULTS --current 1.12.0

--current also measures this checkout and fails unless it matches the named file, so
a figure quoted from the release's own file is the checkout's.
"""
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def check_totals(name, result):
    for profile, data in result.items():
        chars = sum(row["chars"] for row in data["rows"])
        expected = {"tools": len(data["rows"]), "chars": chars, "tokens_estimate": chars // 4,
                    "instructions_tokens_estimate": data["instructions_chars"] // 4,
                    "session_tokens_estimate": (chars + data["instructions_chars"]) // 4}
        for key, value in expected.items():
            if data[key] != value:
                raise SystemExit(f"{name} {profile} {key} is {data[key]}, rows give {value}")


def main(folder, current=None):
    out = Path(folder)
    for line in (out / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split()
        if hashlib.sha256((out / name).read_bytes()).hexdigest() != digest:
            raise SystemExit(f"{name}: hash mismatch")
    results = {path.stem: json.loads(path.read_text()) for path in sorted(out.glob("*.json"))}
    for name, result in results.items():
        check_totals(name, result)
    if current:
        sys.path.insert(0, str(ROOT / "scripts"))
        from mcp_tool_cost import PROFILES, in_process
        measured = {profile: in_process(profile) for profile in PROFILES}
        # A profile removed since the recording (legacy, in 1.13.0) is not compared.
        if measured != {profile: results[current].get(profile) for profile in PROFILES}:
            raise SystemExit(f"this checkout no longer matches {current}.json: re-record it "
                             "with scripts/mcp_tool_cost.py --json and update the figures")
    for name, result in results.items():
        print(name, {p: d["session_tokens_estimate"] for p, d in result.items()})
    print("verified")


if __name__ == "__main__":
    args = sys.argv[1:]
    current = args[args.index("--current") + 1] if "--current" in args else None
    main(args[0], current)

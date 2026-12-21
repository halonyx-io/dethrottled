#!/usr/bin/env python3
"""Claude Code with its own web tools against Claude Code with dethrottled, on legwork.

The first agent comparison (evaluations/benchmarks-2026-12) recorded totals only,
on mostly easy tasks. This one records every tool call from Claude Code's
stream-json output, so it can say where each arm's tokens went: pages read,
failed or empty reads, retries and workarounds. Its headline is the cost of a
correct answer, not of a run.

    python3 agent_legwork.py run --out results/DATE --runs 2 [--arms builtin,dethrottled]
    python3 agent_legwork.py judge --out results/DATE
    python3 agent_legwork.py score --out results/DATE

Tasks (tasks.json) were frozen before any run. Judging reuses the blind judge of
the first comparison: tool names are masked, each answer is graded twice.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.util
import json
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TASKS = json.loads((HERE / "tasks.json").read_text())["tasks"]
MODEL = "claude-opus-5-5"
SEED = 20261222
TIMEOUT = 900
# Claude Code's WebFetch names the local file it saved a download to; the published
# records say ~ instead of the maintainer's home folder.
HOME = str(Path.home()) + "/"


def redact(text: str) -> str:
    return text.replace(HOME, "~/")
BACKEND = os.environ.get("BENCH_DETHROTTLED", "http://127.0.0.1:8787")

_spec = importlib.util.spec_from_file_location(
    "first_comparison", ROOT / "evaluations" / "benchmarks-2026-12" / "agent.py")
first = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(first)
SYSTEM = first.SYSTEM  # the same instruction as the first comparison

# A tool result that says the read did not give the page.
FAILED_READ = re.compile(
    r"(unable to fetch|failed to fetch|could not (be )?(fetch|read|retrieve)|"
    r"\b(403|401|429|451)\b|forbidden|access denied|enable javascript|requires javascript|"
    r"just a moment|captcha|not supported|cannot read|error fetching|"
    r"\"failure_kind\":\s*\"(?!null))", re.I)


def arm_command(arm: str, prompt: str, folder: Path) -> list[str]:
    base = ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose",
            "--no-session-persistence", "--model", MODEL, "--append-system-prompt", SYSTEM,
            "--strict-mcp-config"]
    if arm == "builtin":
        return [*base, "--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch", "WebFetch"]
    config = folder / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {"dethrottled": {
        "type": "stdio", "command": sys.executable, "args": ["-m", "dethrottled", "mcp"],
        "env": {"MCP_BACKEND_URL": BACKEND, "PYTHONPATH": str(ROOT / "src"),
                "MCP_TOOL_PROFILE": "full"}}}}))
    # ToolSearch stays on, as in an ordinary Claude Code session: MCP schemas load
    # when the model needs them. Round 1 ran with --tools "", which also disabled
    # it and loaded every schema up front.
    return [*base, "--mcp-config", str(config), "--tools", "ToolSearch",
            "--allowedTools", "ToolSearch", "mcp__dethrottled"]


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(_text(c.get("text", "")) if isinstance(c, dict) else str(c) for c in content)
    return str(content or "")


def summarise(events: list[dict]) -> dict:
    """Tool calls, their result sizes and failures, from stream-json events."""
    calls, results = {}, {}
    final = {}
    for event in events:
        kind = event.get("type")
        message = event.get("message") or {}
        if kind == "assistant":
            for block in message.get("content") or []:
                if block.get("type") == "tool_use":
                    calls[block["id"]] = {"tool": block.get("name"), "input": block.get("input")}
        elif kind == "user":
            for block in message.get("content") or []:
                if block.get("type") == "tool_result":
                    text = _text(block.get("content"))
                    results[block.get("tool_use_id")] = {
                        "chars": len(text), "is_error": bool(block.get("is_error")),
                        "failed_read": bool(block.get("is_error"))
                        or bool(FAILED_READ.search(text[:4000])),
                        "head": text[:300]}
        elif kind == "result":
            final = event
    trace, seen = [], set()
    for call_id, call in calls.items():
        result = results.get(call_id, {})
        target = json.dumps(call["input"], sort_keys=True)
        trace.append({**call, **{k: v for k, v in result.items()}, "repeat": target in seen})
        seen.add(target)
    return {"final": final, "trace": trace}


def run(args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "traces").mkdir(exist_ok=True)
    path = out / "runs.jsonl"
    done = set()
    if path.exists():
        for line in path.read_text().splitlines():
            r = json.loads(line)
            done.add((r["task"], r["arm"], r["run"]))
    check = subprocess.run(["claude", "auth", "status"], capture_output=True, text=True)
    if '"loggedIn": true' not in check.stdout:
        raise SystemExit("claude is not signed in: run `claude auth login` first")
    arms = args.arms.split(",")
    jobs = [(t, a, n) for n in range(1, args.runs + 1) for t in TASKS for a in arms]
    random.Random(SEED).shuffle(jobs)
    with path.open("a") as sink:
        for task, arm, number in jobs:
            if (task["id"], arm, number) in done:
                continue
            folder = Path(tempfile.mkdtemp(prefix="agent-legwork-"))
            began = time.monotonic()
            events, error = [], None
            try:
                proc = subprocess.run(arm_command(arm, task["prompt"], folder), cwd=folder,
                                      capture_output=True, text=True, timeout=TIMEOUT)
                for line in proc.stdout.splitlines():
                    if line.startswith("{"):
                        events.append(json.loads(line))
                if proc.returncode and not events:
                    error = (proc.stderr or "failed")[-400:]
            except subprocess.TimeoutExpired:
                error = "timeout"
            finally:
                shutil.rmtree(folder, ignore_errors=True)
            name = f"{task['id']}--{arm}--{number}"
            # Gzipped: traces are large, and page text can hold strings that look
            # like private addresses (a run of version numbers, say).
            with gzip.open(out / "traces" / f"{name}.jsonl.gz", "wt", encoding="utf-8") as f:
                f.write(redact("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events)))
            summary = summarise(events)
            final = summary["final"]
            if final.get("is_error"):
                error = (final.get("result") or "failed")[-400:]
            usage = final.get("usage") or {}
            trace = summary["trace"]
            record = {
                "task": task["id"], "category": task["category"], "arm": arm, "run": number,
                "answer": "" if error else redact(final.get("result") or ""), "error": error,
                "wall_seconds": round(time.monotonic() - began, 1), "turns": final.get("num_turns"),
                "cost_usd": final.get("total_cost_usd"),
                "input_tokens": usage.get("input_tokens"),
                "cache_read_tokens": usage.get("cache_read_input_tokens"),
                "cache_write_tokens": usage.get("cache_creation_input_tokens"),
                "output_tokens": usage.get("output_tokens"),
                "tool_calls": len(trace),
                "failed_reads": sum(c.get("failed_read", False) for c in trace),
                "repeated_calls": sum(c["repeat"] for c in trace),
                "result_chars": sum(c.get("chars", 0) for c in trace),
                "tools": [{"tool": c["tool"], "chars": c.get("chars"),
                           "failed_read": c.get("failed_read"), "repeat": c["repeat"],
                           "input": c["input"]} for c in trace],
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            sink.write(redact(json.dumps(record, ensure_ascii=False)) + "\n")
            sink.flush()
            print(f"{task['id']:26} {arm:12} #{number} {record['wall_seconds']:6.1f}s "
                  f"calls={record['tool_calls']} failed={record['failed_reads']} "
                  f"cost={record['cost_usd']} err={bool(error)}", flush=True)


def judge(args):
    out = Path(args.out)
    tasks = {t["id"]: t for t in TASKS}
    runs = [json.loads(line) for line in (out / "runs.jsonl").read_text().splitlines()]
    random.Random(SEED + 1).shuffle(runs)
    path = out / "judgements.jsonl"
    done = set()
    if path.exists():
        for line in path.read_text().splitlines():
            j = json.loads(line)
            done.add((j["task"], j["answer_sha256"]))
    with path.open("a") as sink:
        for r in runs:
            if r.get("error"):
                continue
            answer = first.MASK.sub("[tool]", r["answer"])
            digest = hashlib.sha256(answer.encode()).hexdigest()
            if (r["task"], digest) in done:
                continue
            task = tasks[r["task"]]
            passes = [first.ask(first.ANSWER_PROMPT.format(
                question=task["prompt"], reference=task["reference"], notes="", answer=answer))
                for _ in range(2)]
            record = {"task": r["task"], "answer_sha256": digest, "model": first.JUDGE_MODEL,
                      "passes": passes}
            sink.write(json.dumps(record, ensure_ascii=False) + "\n")
            sink.flush()
            done.add((r["task"], digest))
            print(r["task"], digest[:10], [p["raw"] for p in passes], flush=True)


RANK = {"wrong": 0, "declined": 1, "partial": 2, "correct": 3}


def score(args):
    out = Path(args.out)
    runs = [json.loads(line) for line in (out / "runs.jsonl").read_text().splitlines()]
    verdicts = {}
    for line in (out / "judgements.jsonl").read_text().splitlines():
        j = json.loads(line)
        grades = [p["parsed"].get("grade", "wrong") for p in j["passes"]]
        verdicts[(j["task"], j["answer_sha256"])] = min(grades, key=RANK.get)  # the stricter pass
    rows = []
    for r in runs:
        digest = hashlib.sha256(first.MASK.sub("[tool]", r["answer"]).encode()).hexdigest()
        grade = "failed_run" if r.get("error") else verdicts.get((r["task"], digest), "ungraded")
        rows.append({**{k: r[k] for k in ("task", "category", "arm", "run", "cost_usd", "turns",
                                          "wall_seconds", "tool_calls", "failed_reads",
                                          "repeated_calls", "result_chars")},
                     "context_tokens": (r["input_tokens"] or 0) + (r["cache_read_tokens"] or 0)
                     + (r["cache_write_tokens"] or 0), "grade": grade})
    summary = {}
    for arm in sorted({r["arm"] for r in rows}):
        mine = [r for r in rows if r["arm"] == arm]
        correct = [r for r in mine if r["grade"] == "correct"]
        cost = sum(r["cost_usd"] or 0 for r in mine)
        summary[arm] = {
            "runs": len(mine), "correct": len(correct),
            "partial": sum(r["grade"] == "partial" for r in mine),
            "wrong": sum(r["grade"] == "wrong" for r in mine),
            "declined": sum(r["grade"] == "declined" for r in mine),
            "failed_runs": sum(r["grade"] == "failed_run" for r in mine),
            "total_cost_usd": round(cost, 3),
            "cost_per_correct_usd": round(cost / len(correct), 4) if correct else None,
            "context_tokens_per_correct": (
                round(sum(r["context_tokens"] for r in mine) / len(correct)) if correct else None),
            "median_wall_seconds": statistics.median(r["wall_seconds"] for r in mine),
            "tool_calls": sum(r["tool_calls"] for r in mine),
            "failed_reads": sum(r["failed_reads"] for r in mine),
            "repeated_calls": sum(r["repeated_calls"] for r in mine),
            "by_category": {
                c: {"runs": len(g := [r for r in mine if r["category"] == c]),
                    "correct": sum(r["grade"] == "correct" for r in g),
                    "cost_usd": round(sum(r["cost_usd"] or 0 for r in g), 3),
                    "failed_reads": sum(r["failed_reads"] for r in g)}
                for c in sorted({r["category"] for r in mine})},
        }
    (out / "scored.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "judge", "score"):
        p = sub.add_parser(name)
        p.add_argument("--out", required=True)
        if name == "run":
            p.add_argument("--runs", type=int, default=2)
            p.add_argument("--arms", default="builtin,dethrottled")
    args = parser.parse_args(argv)
    {"run": run, "judge": judge, "score": score}[args.command](args)


if __name__ == "__main__":
    main()

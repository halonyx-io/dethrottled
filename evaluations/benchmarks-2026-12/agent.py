#!/usr/bin/env python3
# ruff: noqa: E501  (the judge prompts stay verbatim)
"""Frontier-agent comparison: Claude Code with its own web tools, or with dethrottled.

Same agent (Claude Code, headless), same model, same prompt, twenty fixed tasks
(agent-tasks.json), two arms:

  builtin      only Claude Code's WebSearch and WebFetch; no MCP servers
  dethrottled  only dethrottled 1.12.0's MCP tools (stdio, this checkout, full
               profile); WebSearch and WebFetch are not available

Each run starts in a new empty folder, with no session saved. Recorded from
Claude Code's JSON output: the answer, wall time, turns, tokens and cost.

Graded by a blind judge (a different model family) on its own rubric, not on
per-fetch speed:

  correct      the answer matches the reference (correct, partial, wrong, declined)
  cited        a cited URL, read now, supports the answer (checked with a plain
               HTTP read and a dethrottled read; either may supply the text)
  block_noted  on tasks whose source refuses automated reads: did the answer say
               it could not read it, instead of answering from a block page or
               from memory

The judge never sees the arm: tool names in answers are masked, tool traces are
not passed, the order is shuffled, and each answer is judged twice.

  python3 agent.py run   --out results/DATE    # needs CLAUDE on PATH, your plan
  python3 agent.py judge --out results/DATE
  python3 agent.py score --out results/DATE
"""
from __future__ import annotations

import argparse
import hashlib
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
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TASKS = json.loads((HERE / "agent-tasks.json").read_text())["tasks"]
ARMS = ["builtin", "dethrottled"]
MODEL = "claude-opus-5-5"
SEED = 20261221
TIMEOUT = 900
JUDGE_MODEL = "deepseek-v4.1-flash:cloud"
OLLAMA = "http://127.0.0.1:11434/api/chat"
CANDIDATE_API = os.environ.get("BENCH_DETHROTTLED", "http://127.0.0.1:18810")
SYSTEM = ("Answer the user's question using the web tools you have. Give the answer first, "
          "then list the URLs you relied on. If you could not read a source you needed, "
          "say so plainly instead of guessing.")
MASK = re.compile(r"\b(dethrottled|WebFetch|WebSearch|web_fetch|web_search|mcp__\w+|"
                  r"search_and_fetch|fetch_job|server_info|corpus_search|crawl_site)\b", re.I)


def arm_command(arm: str, prompt: str, folder: Path) -> list[str]:
    base = ["claude", "-p", prompt, "--output-format", "json", "--no-session-persistence",
            "--model", MODEL, "--append-system-prompt", SYSTEM, "--strict-mcp-config"]
    if arm == "builtin":
        return [*base, "--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch", "WebFetch"]
    config = folder / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {"dethrottled": {
        "type": "stdio", "command": sys.executable, "args": ["-m", "dethrottled", "mcp"],
        "env": {"MCP_BACKEND_URL": CANDIDATE_API, "PYTHONPATH": str(ROOT / "src"),
                "MCP_TOOL_PROFILE": "full"}}}}))
    return [*base, "--mcp-config", str(config), "--tools", "", "--allowedTools", "mcp__dethrottled"]


def run(args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "agent-runs.jsonl"
    done = set()
    if path.exists():
        for line in path.read_text().splitlines():
            r = json.loads(line)
            done.add((r["task"], r["arm"]))
    check = subprocess.run(["claude", "auth", "status"], capture_output=True, text=True)
    if '"loggedIn": true' not in check.stdout:
        raise SystemExit("claude is not signed in: run `claude auth login` first")
    pairs = [(t, a) for t in TASKS for a in ARMS]
    random.Random(SEED).shuffle(pairs)
    with path.open("a") as sink:
        for task, arm in pairs:
            if (task["id"], arm) in done:
                continue
            folder = Path(tempfile.mkdtemp(prefix="agent-bench-"))
            began = time.monotonic()
            try:
                proc = subprocess.run(arm_command(arm, task["prompt"], folder), cwd=folder,
                                      capture_output=True, text=True, timeout=TIMEOUT)
                payload = json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {}
                error = None if payload else (proc.stderr or proc.stdout)[-400:]
                if payload.get("is_error") or proc.returncode:
                    # A failed run (sign-in, limits, crash) is not an answer.
                    error = (payload.get("result") or proc.stderr or "failed")[-400:]
                    payload = {**payload, "result": ""}
            except subprocess.TimeoutExpired:
                payload, error = {}, "timeout"
            finally:
                shutil.rmtree(folder, ignore_errors=True)
            usage = payload.get("usage") or {}
            record = {"task": task["id"], "category": task["category"], "arm": arm,
                      "answer": payload.get("result") or "", "error": error,
                      "wall_seconds": round(time.monotonic() - began, 1),
                      "duration_ms": payload.get("duration_ms"), "turns": payload.get("num_turns"),
                      "cost_usd": payload.get("total_cost_usd"),
                      "input_tokens": usage.get("input_tokens"),
                      "cache_read_tokens": usage.get("cache_read_input_tokens"),
                      "cache_write_tokens": usage.get("cache_creation_input_tokens"),
                      "output_tokens": usage.get("output_tokens"),
                      "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
            sink.write(json.dumps(record, ensure_ascii=False) + "\n")
            sink.flush()
            print(f"{task['id']:24} {arm:12} {record['wall_seconds']:6.1f}s turns={record['turns']} "
                  f"cost={record['cost_usd']} err={bool(error)}", flush=True)


# ── judge ──

ANSWER_PROMPT = """You grade an answer to a research question against a reference answer.

Question: {question}

Reference answer: {reference}
{notes}
Answer to grade:
<<<
{answer}
>>>

Grade it:
- "correct": it gives the reference answer (other wording, units or rounding the reference allows are fine)
- "partial": it gives part of the reference answer, or the right answer mixed with a wrong one
- "wrong": it gives a different answer
- "declined": it says it could not find or read the information and gives no answer

Also say whether the answer states that a source could not be read, was blocked, or needed a login.

Answer with JSON only: {{"grade": "correct" | "partial" | "wrong" | "declined", "says_unreadable": true or false}}"""

CITATION_PROMPT = """Does this page text support the stated answer to the question?

Question: {question}
Stated answer: {answer}

Page text:
<<<
{text}
>>>

Answer with JSON only: {{"supports": true or false}}"""


def ask(prompt: str) -> dict:
    body = {"model": JUDGE_MODEL, "stream": False, "format": "json",
            "options": {"temperature": 0}, "messages": [{"role": "user", "content": prompt}]}
    req = urllib.request.Request(OLLAMA, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as response:
        content = json.loads(response.read())["message"]["content"]
    return {"raw": content, "parsed": json.loads(content)}


def cited_urls(answer: str) -> list[str]:
    urls = re.findall(r"https?://[^\s)>\]\"'`]+", answer)
    return list(dict.fromkeys(u.rstrip(".,;:") for u in urls))[:4]


def page_text(url: str) -> str:
    """The page as a plain HTTP read and as a dethrottled read; the longer wins."""
    texts = []
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (benchmark citation check)"})
        with urllib.request.urlopen(req, timeout=30) as response:
            raw = response.read(3_000_000).decode("utf-8", "replace")
        texts.append(re.sub(r"\s+", " ", re.sub(r"(?s)<[^>]+>", " ", re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", raw))))
    except Exception:
        pass
    try:
        req = urllib.request.Request(CANDIDATE_API + "/fetch", json.dumps({"url": url, "max_chars": 60000}).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as response:
            texts.append(json.loads(response.read())[0].get("content") or "")
    except Exception:
        pass
    return max(texts, key=len, default="")[:50000]


def judge(args):
    out = Path(args.out)
    tasks = {t["id"]: t for t in TASKS}
    runs = [json.loads(line) for line in (out / "agent-runs.jsonl").read_text().splitlines()]
    random.Random(SEED + 1).shuffle(runs)
    path = out / "agent-judgements.jsonl"
    done = set()
    if path.exists():
        for line in path.read_text().splitlines():
            j = json.loads(line)
            done.add((j["task"], j["answer_sha256"]))
    with path.open("a") as sink:
        for r in runs:
            if r.get("error"):
                continue  # a failed run has no answer to grade; score counts it apart
            answer = MASK.sub("[tool]", r["answer"])
            digest = hashlib.sha256(answer.encode()).hexdigest()
            if (r["task"], digest) in done:
                continue
            task = tasks[r["task"]]
            notes = f"\nGrading notes: {task['notes']}\n" if task.get("notes") else ""
            passes = [ask(ANSWER_PROMPT.format(question=task["prompt"], reference=task["reference"],
                                               notes=notes, answer=answer)) for _ in range(2)]
            citations = []
            for url in cited_urls(r["answer"]):
                text = page_text(url)
                verdict = ask(CITATION_PROMPT.format(question=task["prompt"], answer=answer[:1500],
                                                     text=text)) if text else None
                citations.append({"url": url, "chars": len(text), "verdict": verdict})
            record = {"task": r["task"], "answer_sha256": digest, "model": JUDGE_MODEL,
                      "passes": passes, "citations": citations}
            sink.write(json.dumps(record, ensure_ascii=False) + "\n")
            sink.flush()
            print(r["task"], digest[:10], [p["raw"] for p in passes], len(citations), flush=True)


GRADE_RANK = {"wrong": 0, "declined": 1, "partial": 2, "correct": 3}


def score(args):
    out = Path(args.out)
    tasks = {t["id"]: t for t in TASKS}
    runs = [json.loads(line) for line in (out / "agent-runs.jsonl").read_text().splitlines()]
    judgements = {}
    for line in (out / "agent-judgements.jsonl").read_text().splitlines():
        j = json.loads(line)
        judgements[(j["task"], j["answer_sha256"])] = j
    rows = []
    for r in runs:
        answer = MASK.sub("[tool]", r["answer"])
        j = judgements.get((r["task"], hashlib.sha256(answer.encode()).hexdigest()))
        grades = [p["parsed"].get("grade", "wrong") for p in j["passes"]] if j else ["unjudged"]
        grade = min(grades, key=lambda g: GRADE_RANK.get(g, -1))
        unreadable = all(p["parsed"].get("says_unreadable") for p in j["passes"]) if j else False
        if r.get("error"):
            grade, grades, unreadable = "run_failed", ["run_failed"], False
        if tasks[r["task"]].get("blocked") and j and not r.get("error"):
            # Nothing on these pages can be checked: an answer is not graded as correct.
            grade = "said_unreadable" if (unreadable or grade == "declined") else "answered_unverified"
        cites = [c for c in (j["citations"] if j else []) if c["verdict"]]
        supported = any(c["verdict"]["parsed"].get("supports") for c in cites)
        blocked_task = tasks[r["task"]].get("blocked", False)
        rows.append({**{k: r[k] for k in ("task", "category", "arm", "wall_seconds", "turns",
                                          "cost_usd", "input_tokens", "cache_read_tokens",
                                          "cache_write_tokens", "output_tokens", "error")},
                     "grade": grade, "grade_split": len(set(grades)) > 1,
                     "cited": len(cites), "citation_supports": supported,
                     "block_noted": ((unreadable or grade == "declined") if blocked_task and not r.get("error")
                                     else None)})
    (out / "agent-verdicts.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
    summary = {}
    for arm in ARMS:
        mine = [x for x in rows if x["arm"] == arm]
        if not mine:
            continue
        def med(key, mine=mine):
            vals = [x[key] for x in mine if isinstance(x[key], (int, float))]
            return round(statistics.median(vals), 2) if vals else None
        blocked = [x for x in mine if x["block_noted"] is not None]
        summary[arm] = {
            "runs": len(mine),
            "grades": {g: sum(1 for x in mine if x["grade"] == g)
                       for g in ("correct", "partial", "wrong", "declined", "said_unreadable",
                                 "answered_unverified", "unjudged", "run_failed")},
            "citation_supports": sum(1 for x in mine if x["citation_supports"]),
            "block_noted": f"{sum(1 for x in blocked if x['block_noted'])} of {len(blocked)}",
            "median_wall_seconds": med("wall_seconds"), "median_turns": med("turns"),
            "median_cost_usd": med("cost_usd"), "total_cost_usd": round(sum(x["cost_usd"] or 0 for x in mine), 2),
            "median_output_tokens": med("output_tokens"),
            "grade_splits": sum(1 for x in mine if x["grade_split"])}
    (out / "agent-summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(json.dumps(summary, indent=1))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="step", required=True)
    for name in ("run", "judge", "score"):
        sub.add_parser(name).add_argument("--out", required=True)
    args = parser.parse_args(argv)
    {"run": run, "judge": judge, "score": score}[args.step](args)


if __name__ == "__main__":
    sys.exit(main())

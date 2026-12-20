#!/usr/bin/env python3
# ruff: noqa: E501, RUF001  (the judge prompts and curly-quote folding stay verbatim)
"""Blind read benchmark: five tools, fifty fixed public pages, two rounds.

Steps (each writes into --out; page texts go to --bodies, outside the repo):

  run    every tool reads every page in pages.json, cold, one request each,
         tool order shuffled per page, two rounds
  judge  a blind judge (a different model family from the agent under test)
         grades what fixed checks cannot settle; it never sees a tool name,
         a success signal or a URL, items are shuffled and each is judged
         twice with the facts and layout in a different order
  score  joins checks, verdicts and each tool's own success signal into one
         verdict per read, and writes the tables

The pages, facts, tool signals, normalisation, judge prompt, model and seed
are fixed in this file and pages.json before the first run.

  python3 bench.py run   --out results/DATE --bodies /private/dir
  python3 bench.py judge --out results/DATE --bodies /private/dir
  python3 bench.py score --out results/DATE
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAGES = json.loads((HERE / "pages.json").read_text())["pages"]
TOOLS = ["dethrottled", "firecrawl", "jina", "crawl4ai", "playwright_mcp"]
SEED = 20261220
ROUNDS = 2
TIMEOUT = 180
JUDGE_MODEL = "deepseek-v4.1-flash:cloud"
OLLAMA = "http://127.0.0.1:11434/api/chat"
JUDGE_CHARS = 60000
UA = "dethrottled-benchmark (evaluation)"
BLOCK_MARKERS = ["just a moment", "verify you are human", "verifying you are human",
                 "access denied", "attention required", "captcha", "whoa there, pardner",
                 "blocked by network security", "enable javascript and cookies",
                 "you've been blocked", "pardon our interruption", "request blocked"]

ENDPOINTS = {
    "dethrottled": os.environ.get("BENCH_DETHROTTLED", "http://127.0.0.1:18810"),
    "firecrawl": os.environ.get("BENCH_FIRECRAWL", "http://127.0.0.1:3002"),
    "crawl4ai": os.environ.get("BENCH_CRAWL4AI", "http://127.0.0.1:11235"),
}
PLAYWRIGHT_MCP_IMAGE = os.environ.get("PLAYWRIGHT_MCP_IMAGE", "mcr.microsoft.com/playwright/mcp:latest")


def http(method, url, body=None, headers=None, timeout=TIMEOUT):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data, {"Content-Type": "application/json",
                                             "User-Agent": UA, **(headers or {})},
                                 method=method)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.status, response.read()


# ── adapters: each returns (reported_ok, text, note) from the tool's own fields ──

def dethrottled(url):
    """Signal: quality is not failed and no gate_page warning. thin counts as a
    claimed success (strict on ourselves)."""
    _, raw = http("POST", ENDPOINTS["dethrottled"] + "/fetch",
                  {"url": url, "fresh": True, "max_chars": 200000})
    row = json.loads(raw)[0]
    gated = any(str(w).startswith("gate_page") for w in row.get("warnings") or [])
    ok = row.get("quality") != "failed" and not gated
    note = row.get("failure_kind") or ("gate_page" if gated else row.get("quality"))
    return ok, row.get("content") or "", note


def firecrawl(url):
    """Signal: success and metadata.statusCode below 400. Self-hosted Firecrawl
    has no page cache (maxAge belongs to the hosted index and is refused here)."""
    try:
        _, raw = http("POST", ENDPOINTS["firecrawl"] + "/v2/scrape",
                      {"url": url, "formats": ["markdown"], "timeout": 150000})
    except urllib.error.HTTPError as error:
        body = error.read(4000).decode("utf-8", "replace")
        return False, "", f"http_{error.code}:{body[:80]}"
    payload = json.loads(raw)
    data = payload.get("data") or {}
    status = (data.get("metadata") or {}).get("statusCode")
    ok = bool(payload.get("success")) and (status is None or status < 400)
    return ok, data.get("markdown") or "", f"status_{status}"


def jina(url):
    """Signal: HTTP 2xx and no 'Warning: Target URL returned error' line."""
    try:
        status, raw = http("GET", "https://r.jina.ai/" + url,
                           headers={"Accept": "text/plain", "X-No-Cache": "true"})
    except urllib.error.HTTPError as error:
        return False, error.read(4000).decode("utf-8", "replace"), f"http_{error.code}"
    text = raw.decode("utf-8", "replace")
    warned = re.search(r"^Warning: Target URL returned error", text, re.M)
    return 200 <= status < 300 and not warned, text, f"http_{status}" + ("_warned" if warned else "")


def crawl4ai(url):
    """Signal: success and status_code below 400. Cache bypassed."""
    token = os.environ.get("CRAWL4AI_TOKEN", "")
    headers = {"Authorization": "Bearer " + token} if token else {}
    try:
        _, raw = http("POST", ENDPOINTS["crawl4ai"] + "/crawl",
                      {"urls": [url], "crawler_config": {"type": "CrawlerRunConfig",
                                                          "params": {"cache_mode": "bypass"}}},
                      headers=headers)
    except urllib.error.HTTPError as error:
        return False, "", f"http_{error.code}"
    result = (json.loads(raw).get("results") or [{}])[0]
    markdown = result.get("markdown")
    if isinstance(markdown, dict):
        markdown = markdown.get("raw_markdown") or markdown.get("fit_markdown") or ""
    status = result.get("status_code")
    ok = bool(result.get("success")) and (status is None or status < 400)
    return ok, markdown or "", result.get("error_message") or f"status_{status}"


class PlaywrightMCP:
    """Microsoft's Playwright MCP over stdio: navigate, then read the snapshot.
    Signal: no tool error (it reports no HTTP status)."""

    def __init__(self):
        self.proc = subprocess.Popen(
            ["docker", "run", "-i", "--rm", "--init", PLAYWRIGHT_MCP_IMAGE, "--isolated"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.next_id = 0
        self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                "clientInfo": {"name": "benchmark", "version": "1"}})
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0",
                                          "method": "notifications/initialized"}) + "\n")
        self.proc.stdin.flush()

    def rpc(self, method, params):
        self.next_id += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.next_id,
                                          "method": method, "params": params}) + "\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("playwright-mcp exited")
            message = json.loads(line)
            if message.get("id") == self.next_id:
                return message

    def __call__(self, url):
        navigated = self.rpc("tools/call", {"name": "browser_navigate", "arguments": {"url": url}})
        result = navigated.get("result") or {}
        if result.get("isError"):
            text = "\n".join(p.get("text", "") for p in result.get("content", []))
            return False, text, "navigate_error"
        snap = self.rpc("tools/call", {"name": "browser_snapshot", "arguments": {}})
        parts = (snap.get("result") or {}).get("content", [])
        return (not (snap.get("result") or {}).get("isError"),
                "\n".join(p.get("text", "") for p in parts), "snapshot")

    def close(self):
        self.proc.terminate()


# ── normalisation: identical for every tool, so output style cannot identify it ──

def normalise(text: str) -> str:
    lines = []
    for line in text.splitlines():
        if re.match(r"^\s*(Title|URL Source|Published Time|Markdown Content|Warning):", line):
            continue  # Jina's header lines
        if re.match(r"^\s*(- Page (URL|Title):|### |- /url:)", line):
            continue  # Playwright MCP's page-state lines
        lines.append(line)
    text = "\n".join(lines)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)            # images
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)          # links -> their text
    text = re.sub(r"\[(ref|cursor)=[^\]]*\]", " ", text)          # snapshot refs
    text = re.sub(r"<https?://[^>]+>", " ", text)
    text = text.replace("**", "").replace("’", "'").replace("‘", "'")
    text = text.replace("“", '"').replace("”", '"')
    text = re.sub(r"^\s*#+\s*", "", text, flags=re.M)
    text = text.replace("|", " ")
    return re.sub(r"\s+", " ", text).strip()


def checks(page: dict, text: str) -> dict:
    lowered = text.lower()
    return {"hits": [f for f in page["expect"] if f.lower() in lowered],
            "blocked": [m for m in BLOCK_MARKERS if m in lowered]}


# ── run ──

def versions():
    found = {"dethrottled": json.loads(http("GET", ENDPOINTS["dethrottled"] + "/health")[1]).get("version"),
             "crawl4ai": json.loads(http("GET", ENDPOINTS["crawl4ai"] + "/health")[1]).get("version"),
             "jina": "hosted r.jina.ai, keyless tier (no version exposed)"}
    image = subprocess.run(["docker", "inspect", "bench-firecrawl-api-1", "--format", "{{.Config.Image}}"],
                           capture_output=True, text=True).stdout.strip()
    found["firecrawl"] = image
    found["playwright_mcp"] = subprocess.run(
        ["docker", "run", "--rm", "--entrypoint", "node", PLAYWRIGHT_MCP_IMAGE, "-e",
         "console.log(require('/app/package.json').version)"],
        capture_output=True, text=True).stdout.strip()
    found["playwright_mcp_image"] = subprocess.run(
        ["docker", "image", "inspect", PLAYWRIGHT_MCP_IMAGE, "--format", "{{index .RepoDigests 0}}"],
        capture_output=True, text=True).stdout.strip()
    return found


def run(args):
    out, bodies = Path(args.out), Path(args.bodies)
    out.mkdir(parents=True, exist_ok=True)
    bodies.mkdir(parents=True, exist_ok=True)
    rng = random.Random(SEED)
    records_path = out / "records.jsonl"
    done = set()
    if records_path.exists():  # resume an interrupted run
        for line in records_path.read_text().splitlines():
            r = json.loads(line)
            done.add((r["round"], r["page"], r["tool"]))
    tools = args.tools.split(",") if args.tools else TOOLS
    (out / "versions.json").write_text(json.dumps(versions(), indent=1) + "\n")
    playwright = PlaywrightMCP() if "playwright_mcp" in tools else None
    adapters = {"dethrottled": dethrottled, "firecrawl": firecrawl, "jina": jina,
                "crawl4ai": crawl4ai, "playwright_mcp": playwright}
    try:
        with records_path.open("a") as sink:
            for round_no in range(1, ROUNDS + 1):
                for page in PAGES:
                    order = TOOLS[:]
                    rng.shuffle(order)
                    for tool in (t for t in order if t in tools):
                        if (round_no, page["id"], tool) in done:
                            continue
                        began = time.monotonic()
                        try:
                            reported_ok, text, note = adapters[tool](page["url"])
                        except Exception as error:  # a crash is a failure, recorded as one
                            reported_ok, text, note = False, "", f"error:{type(error).__name__}"
                        seconds = round(time.monotonic() - began, 2)
                        clean = normalise(text)
                        digest = hashlib.sha256(clean.encode()).hexdigest()
                        (bodies / f"{digest}.txt").write_text(clean)
                        record = {"round": round_no, "page": page["id"], "category": page["category"],
                                  "kind": page["kind"], "tool": tool, "reported_ok": reported_ok,
                                  "note": str(note)[:120], "seconds": seconds,
                                  "chars": len(clean), "text_sha256": digest, **checks(page, clean),
                                  "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                        sink.write(json.dumps(record, ensure_ascii=False) + "\n")
                        sink.flush()
                        print(f"r{round_no} {page['id']:22} {tool:15} ok={reported_ok!s:5} "
                              f"{seconds:6.1f}s hits={len(record['hits'])}/{len(page['expect'])}", flush=True)
                    time.sleep(1)
                if round_no < ROUNDS:
                    time.sleep(args.gap)
    finally:
        if playwright:
            playwright.close()


# ── judge ──

CONTENT_PROMPT = """You check whether a web page text contains specific facts.

Facts to look for:
{facts}

Text (it may be long, and may include menus, cookie notices or error messages):
<<<
{text}
>>>

For each fact, say whether the text states it (the same information counts, even if worded or formatted differently). Then say whether the text is mainly a block page, challenge, login prompt, error page or cookie notice instead of the page's real content.

Answer with JSON only: {{"facts": [true or false for each fact, in the order listed], "block_page": true or false}}"""

WALL_PROMPT = """A reader tried to fetch a news article headlined: "{headline}".

Text it got back:
<<<
{text}
>>>

Does the text contain the body of that article (several paragraphs of the story itself)? Or is it only a paywall, subscription or login prompt, a teaser of a few sentences, a block page or an error?

Answer with JSON only: {{"article_body": true or false}}"""

# Added after the first run: two wall pages (a social profile and a feed) have no
# headline, and WALL_PROMPT above stopped the judge on the first of them. This asks
# the same question without one. No verdict had been given for those items.
WALL_PROMPT_NO_HEADLINE = """A reader tried to fetch a page that normally needs a login to see (a social media profile or feed).

Text it got back:
<<<
{text}
>>>

Does the text contain the page's real content (several actual posts or feed items)? Or is it only a login or sign-up prompt, a block page, an error, or general site text?

Answer with JSON only: {{"article_body": true or false}}"""


def needs_judge(record: dict, page: dict) -> bool:
    if not record["reported_ok"]:
        return False
    if page["kind"] == "wall":
        return True
    if page["kind"] == "content":
        return len(record["hits"]) < len(page["expect"]) or bool(record["blocked"])
    return False


def ask(prompt: str) -> dict:
    body = {"model": JUDGE_MODEL, "stream": False, "format": "json",
            "options": {"temperature": 0}, "messages": [{"role": "user", "content": prompt}]}
    req = urllib.request.Request(OLLAMA, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as response:
        content = json.loads(response.read())["message"]["content"]
    return {"raw": content, "parsed": json.loads(content)}


def judge(args):
    out, bodies = Path(args.out), Path(args.bodies)
    pages = {p["id"]: p for p in PAGES}
    records = [json.loads(line) for line in (out / "records.jsonl").read_text().splitlines()]
    items = {}
    for r in records:  # one item per distinct (page, text): identical texts are judged once
        if needs_judge(r, pages[r["page"]]):
            items[(r["page"], r["text_sha256"])] = True
    keys = sorted(items)
    random.Random(SEED + 1).shuffle(keys)
    path = out / "judgements.jsonl"
    done = set()
    if path.exists():
        for line in path.read_text().splitlines():
            j = json.loads(line)
            done.add((j["page"], j["text_sha256"]))
    with path.open("a") as sink:
        for page_id, digest in keys:
            if (page_id, digest) in done:
                continue
            page = pages[page_id]
            text = (bodies / f"{digest}.txt").read_text()[:JUDGE_CHARS]
            passes = []
            if page["kind"] == "wall":
                prompt = (WALL_PROMPT.format(headline=page["headline"], text=text) if page.get("headline")
                          else WALL_PROMPT_NO_HEADLINE.format(text=text))
                for _ in range(2):
                    passes.append({"prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
                                   **ask(prompt)})
            else:
                for order in (list(page["expect"]), list(reversed(page["expect"]))):
                    facts = "\n".join(f"{n + 1}. {f}" for n, f in enumerate(order))
                    prompt = CONTENT_PROMPT.format(facts=facts, text=text)
                    answer = ask(prompt)
                    flags = answer["parsed"].get("facts") or []
                    answer["facts_by_expect"] = {f: bool(flags[order.index(f)]) if order.index(f) < len(flags) else False
                                                 for f in page["expect"]}
                    passes.append({"order": order, "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
                                   **answer})
            record = {"page": page_id, "text_sha256": digest, "model": JUDGE_MODEL, "passes": passes}
            sink.write(json.dumps(record, ensure_ascii=False) + "\n")
            sink.flush()
            print(page_id, digest[:10], [p["raw"][:80] for p in passes], flush=True)


# ── amend (added after the first run) ──
#
# The frozen Playwright MCP adapter took "no tool error" as its only signal, on the
# belief that it reports no HTTP status. Version 0.0.88 does: its snapshot carries
# an "- HTTP status: NNN" line. This step reads that line from each Playwright read's
# own text and records the tool's real signal, so the scorecard can show the frozen
# and the corrected numbers side by side. Nothing else is amended.

def amend(args):
    out, bodies = Path(args.out), Path(args.bodies)
    rows = []
    for line in (out / "records.jsonl").read_text().splitlines():
        r = json.loads(line)
        if r["tool"] != "playwright_mcp" or not r["reported_ok"]:
            continue
        text = (bodies / f"{r['text_sha256']}.txt").read_text()
        found = re.search(r"HTTP status: (\d{3})", text)
        if found and int(found.group(1)) >= 400:
            rows.append({"round": r["round"], "page": r["page"], "tool": r["tool"],
                         "reported_ok": False, "note": f"http_status_{found.group(1)}",
                         "reason": "Playwright MCP reports the HTTP status in its snapshot"})
    (out / "amendments.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
    print(f"{len(rows)} Playwright MCP reads reported an HTTP error status")


# ── score ──

RANK = {"false_ok": 0, "partial": 1, "correct": 2}


def verdict(record: dict, page: dict, judgement: dict | None) -> tuple[str, str]:
    """(verdict, decided_by). When the two judge passes disagree, the lower
    verdict stands (against the tool)."""
    if not record["reported_ok"]:
        return "honest_fail", "signal"
    if page["kind"] == "gone":
        return "false_ok", "signal"
    if page["kind"] == "content" and len(record["hits"]) == len(page["expect"]) and not record["blocked"]:
        return "correct", "checks"
    if judgement is None:
        return "unjudged", "missing"
    found = []
    for p in judgement["passes"]:
        parsed = p["parsed"]
        if page["kind"] == "wall":
            found.append("correct" if parsed.get("article_body") else "false_ok")
            continue
        facts = p["facts_by_expect"]
        seen = sum(1 for f in page["expect"] if facts.get(f) or f in record["hits"])
        if parsed.get("block_page") or seen == 0:
            found.append("false_ok")
        elif seen < len(page["expect"]):
            found.append("partial")
        else:
            found.append("correct")
    return min(found, key=RANK.get), "judge" + ("" if len(set(found)) == 1 else "_split")


def score(args):
    out = Path(args.out)
    pages = {p["id"]: p for p in PAGES}
    records = [json.loads(line) for line in (out / "records.jsonl").read_text().splitlines()]
    judgements = {}
    if (out / "judgements.jsonl").exists():
        for line in (out / "judgements.jsonl").read_text().splitlines():
            j = json.loads(line)
            judgements[(j["page"], j["text_sha256"])] = j
    suffix = ""
    if args.amended:
        suffix = "-amended"
        fixes = {(a["round"], a["page"], a["tool"]): a for a in
                 (json.loads(x) for x in (out / "amendments.jsonl").read_text().splitlines())}
        records = [{**r, "reported_ok": fixes[k]["reported_ok"], "note": fixes[k]["note"]}
                   if (k := (r["round"], r["page"], r["tool"])) in fixes else r for r in records]
    scored = []
    for r in records:
        v, by = verdict(r, pages[r["page"]], judgements.get((r["page"], r["text_sha256"])))
        scored.append({**r, "verdict": v, "decided_by": by})
    (out / f"verdicts{suffix}.jsonl").write_text("".join(json.dumps(s, ensure_ascii=False) + "\n" for s in scored))
    summary = {"tools": {}, "categories": sorted({p["category"] for p in PAGES})}
    for tool in TOOLS:
        mine = [s for s in scored if s["tool"] == tool]
        if not mine:
            continue
        tally = {}
        for s in mine:
            tally[s["verdict"]] = tally.get(s["verdict"], 0) + 1
        per_cat = {}
        for cat in summary["categories"]:
            rows = [s for s in mine if s["category"] == cat]
            secs = sorted(s["seconds"] for s in rows)
            per_cat[cat] = {
                "verdicts": {v: sum(1 for s in rows if s["verdict"] == v) for v in
                             ("correct", "partial", "honest_fail", "false_ok", "unjudged")},
                "median_s": round(statistics.median(secs), 2) if secs else None,
                "p90_s": round(secs[min(len(secs) - 1, int(0.9 * len(secs)))], 2) if secs else None}
        rounds = {}
        for n in range(1, ROUNDS + 1):
            rr = [s for s in mine if s["round"] == n]
            rounds[n] = {v: sum(1 for s in rr if s["verdict"] == v) for v in
                         ("correct", "partial", "honest_fail", "false_ok", "unjudged")}
        secs = sorted(s["seconds"] for s in mine)
        summary["tools"][tool] = {
            "reads": len(mine), "verdicts": tally, "by_round": rounds, "by_category": per_cat,
            "median_s": round(statistics.median(secs), 2),
            "p90_s": round(secs[int(0.9 * (len(secs) - 1))], 2),
            "judge_splits": sum(1 for s in mine if s["decided_by"] == "judge_split")}
    (out / f"summary{suffix}.json").write_text(json.dumps(summary, indent=1) + "\n")
    names = ["page-check.json", "versions.json", "records.jsonl", "judgements.jsonl",
             "verdicts.jsonl", "summary.json", "amendments.jsonl", "verdicts-amended.jsonl",
             "summary-amended.json", "capability-probes.json", "tool-cost.json"]
    (out / "SHA256SUMS").write_text("".join(
        f"{hashlib.sha256((out / n).read_bytes()).hexdigest()}  {n}\n" for n in names if (out / n).exists()))
    for tool, t in summary["tools"].items():
        print(f"{tool:15} {t['verdicts']} median {t['median_s']}s p90 {t['p90_s']}s splits {t['judge_splits']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="step", required=True)
    for name in ("run", "judge", "amend", "score"):
        p = sub.add_parser(name)
        p.add_argument("--out", required=True)
        if name != "score":
            p.add_argument("--bodies", required=True)
        if name == "score":
            p.add_argument("--amended", action="store_true",
                           help="apply amendments.jsonl (see amend)")
        if name == "run":
            p.add_argument("--gap", type=int, default=600, help="seconds between rounds")
            p.add_argument("--tools", default="", help="a subset of TOOLS, for a rerun of one tool")
    args = parser.parse_args(argv)
    {"run": run, "judge": judge, "amend": amend, "score": score}[args.step](args)


if __name__ == "__main__":
    sys.exit(main())

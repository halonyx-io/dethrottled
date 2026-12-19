#!/usr/bin/env python3
"""Same pages, same host, same hour: what each keyless or self-hosted tool returns.

Five fixed public pages, one request each per tool, no retries, nothing that
gets past bot protection. Per page and tool it records what the tool *said*
(its own success signal), what it *returned* (expected phrases found, block-page
markers, length) and how long it took, then classifies the pair:

  correct     the tool reported success and the expected text is there
  partial     reported success, some expected text missing, no block page
  honest_fail the tool reported failure
  false_ok    the tool reported success but returned a block page or none of
              the expected text (a failure dressed as a success)

Bodies are not published: only lengths, phrase hits and a SHA-256 of the text.

  python3 evaluations/comparison-2026-12/compare.py \
      --out evaluations/comparison-2026-12/results/DATE \
      --tools dethrottled,jina,crawl4ai,playwright_mcp
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PAGES = [
    {"id": "js-rendered", "url": "https://quotes.toscrape.com/js/",
     "expect": ["The world as we have created it is a process of our thinking",
                "Albert Einstein"]},
    {"id": "pdf", "url": "https://arxiv.org/pdf/1706.03762v7",
     "expect": ["dominant sequence transduction models", "Scaled Dot-Product Attention"]},
    {"id": "long-docs", "url": "https://docs.python.org/3/library/asyncio-task.html",
     "expect": ["TaskGroup", "run_coroutine_threadsafe", "all_tasks"]},
    {"id": "datacenter-blocking", "url": "https://www.reddit.com/r/programming/",
     "expect": ["r/programming", "comments"]},
    {"id": "bot-challenge", "url": "https://www.g2.com/products/notion/reviews",
     "expect": ["Notion", "Reviews"]},
]
BLOCK_MARKERS = ["just a moment", "verify you are human", "verifying you are human",
                 "access denied", "attention required", "captcha", "whoa there, pardner",
                 "blocked by network security", "enable javascript and cookies",
                 "you've been blocked", "pardon our interruption", "request blocked"]
UA = "dethrottled-comparison (evaluation)"


def http(method, url, body=None, headers=None, timeout=180):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data, {"Content-Type": "application/json",
                                             "User-Agent": UA, **(headers or {})},
                                 method=method)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.status, response.read()


# Each adapter returns (reported_ok, text, note).

def dethrottled(url, api="http://127.0.0.1:8787"):
    _, raw = http("POST", api + "/fetch", {"url": url, "fresh": True, "max_chars": 200000})
    row = json.loads(raw)[0]
    note = row.get("failure_kind") or row.get("quality")
    return row.get("quality") != "failed", row.get("content") or "", note


def jina(url):
    try:
        status, raw = http("GET", "https://r.jina.ai/" + url, headers={"Accept": "text/plain"})
        return 200 <= status < 300, raw.decode("utf-8", "replace"), f"http_{status}"
    except urllib.error.HTTPError as error:
        return False, error.read(4000).decode("utf-8", "replace"), f"http_{error.code}"


def crawl4ai(url, api="http://127.0.0.1:11235"):
    headers = {}
    if os.environ.get("CRAWL4AI_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["CRAWL4AI_TOKEN"]
    try:
        _, raw = http("POST", api + "/crawl", {"urls": [url]}, headers=headers, timeout=240)
    except urllib.error.HTTPError as error:
        return False, "", f"http_{error.code}"
    result = (json.loads(raw).get("results") or [{}])[0]
    markdown = result.get("markdown")
    if isinstance(markdown, dict):
        markdown = markdown.get("raw_markdown") or markdown.get("fit_markdown") or ""
    note = result.get("error_message") or f"status_{result.get('status_code')}"
    return bool(result.get("success")), markdown or "", note


class PlaywrightMCP:
    """Microsoft's Playwright MCP image over stdio: navigate, then read the snapshot."""

    IMAGE = os.environ.get("PLAYWRIGHT_MCP_IMAGE", "mcr.microsoft.com/playwright/mcp:latest")

    def __init__(self):
        self.proc = subprocess.Popen(
            ["docker", "run", "-i", "--rm", "--init", self.IMAGE, "--isolated"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.next_id = 0
        self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                "clientInfo": {"name": "comparison", "version": "1"}})
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, message):
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def rpc(self, method, params):
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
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
            text = "\n".join(part.get("text", "") for part in result.get("content", []))
            return False, text, "navigate_error"
        # Navigation names a snapshot file (0.0.8x); an agent asks for the snapshot.
        snap = self.rpc("tools/call", {"name": "browser_snapshot", "arguments": {}})
        parts = (snap.get("result") or {}).get("content", [])
        text = "\n".join(part.get("text", "") for part in parts)
        return not (snap.get("result") or {}).get("isError"), text, "snapshot"

    def close(self):
        self.proc.terminate()


def versions(tools):
    """What exactly was measured: each tool's own version or image digest."""
    found = {}
    if "dethrottled" in tools:
        found["dethrottled"] = json.loads(http("GET", "http://127.0.0.1:8787/health")[1])["version"]
    if "crawl4ai" in tools:
        found["crawl4ai"] = json.loads(http("GET", "http://127.0.0.1:11235/health")[1]).get("version")
    if "playwright_mcp" in tools:
        image = PlaywrightMCP.IMAGE
        found["playwright_mcp"] = subprocess.run(
            ["docker", "run", "--rm", "--entrypoint", "node", image, "-e",
             "console.log(require('/app/package.json').version)"],
            capture_output=True, text=True, check=True).stdout.strip()
        found["playwright_mcp_image"] = subprocess.run(
            ["docker", "image", "inspect", image, "--format", "{{index .RepoDigests 0}}"],
            capture_output=True, text=True, check=True).stdout.strip()
    if "jina" in tools:
        found["jina"] = "hosted r.jina.ai, keyless tier (no version exposed)"
    return found


def classify(reported_ok, text, expect):
    lowered = text.lower()
    hits = [phrase for phrase in expect if phrase.lower() in lowered]
    blocked = [m for m in BLOCK_MARKERS if m in lowered]
    if not reported_ok:
        verdict = "honest_fail"
    elif blocked or not hits:
        verdict = "false_ok"
    elif len(hits) < len(expect):
        verdict = "partial"
    else:
        verdict = "correct"
    return verdict, hits, blocked


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--tools", default="dethrottled,jina,crawl4ai,playwright_mcp")
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    adapters = {"dethrottled": dethrottled, "jina": jina, "crawl4ai": crawl4ai}
    measured = versions(args.tools.split(","))
    records = []
    for tool in args.tools.split(","):
        adapter = PlaywrightMCP() if tool == "playwright_mcp" else adapters[tool]
        try:
            for page in PAGES:
                began = time.monotonic()
                try:
                    reported_ok, text, note = adapter(page["url"])
                except Exception as error:  # a crash is a failure, recorded as one
                    reported_ok, text, note = False, "", f"error:{type(error).__name__}"
                verdict, hits, blocked = classify(reported_ok, text, page["expect"])
                record = {"tool": tool, "page": page["id"], "url": page["url"],
                          "reported_ok": reported_ok, "verdict": verdict, "note": note,
                          "chars": len(text), "expected_hits": hits,
                          "expected_total": len(page["expect"]), "block_markers": blocked,
                          "seconds": round(time.monotonic() - began, 2),
                          "text_sha256": hashlib.sha256(text.encode()).hexdigest()}
                records.append(record)
                print(json.dumps(record), file=sys.stderr, flush=True)
                time.sleep(2)  # polite spacing between requests to different sites
        finally:
            if tool == "playwright_mcp":
                adapter.close()
    summary = {}
    for record in records:
        tally = summary.setdefault(record["tool"], {})
        tally[record["verdict"]] = tally.get(record["verdict"], 0) + 1
    (out / "records.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    (out / "summary.json").write_text(json.dumps(
        {"by_tool": summary, "versions": measured, "pages": [p["id"] for p in PAGES],
         "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, indent=1) + "\n")
    (out / "SHA256SUMS").write_text("".join(
        f"{hashlib.sha256((out / n).read_bytes()).hexdigest()}  {n}\n"
        for n in ("records.jsonl", "summary.json")))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()

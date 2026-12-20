#!/usr/bin/env python3
# ruff: noqa: E501  (request bodies kept on one line each)
"""Cheap live probes behind the "tested" cells of the capability table.

Each probe sends one documented request to a running tool and records what
came back (success flag, error text, a short sample), never page bodies.

  CRAWL4AI_TOKEN=... python3 evaluations/benchmarks-2026-12/capability_probes.py --out results/DATE
"""
from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

FIRECRAWL = "http://127.0.0.1:3002"
CRAWL4AI = "http://127.0.0.1:11235"
DETHROTTLED = os.environ.get("BENCH_DETHROTTLED", "http://127.0.0.1:18810")
PAGE = "https://quotes.toscrape.com/"


def call(method, url, body=None, headers=None, timeout=150):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data, {"Content-Type": "application/json", **(headers or {})},
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def summarise(status, raw, pick):
    try:
        payload = json.loads(raw)
    except ValueError:
        return {"http": status, "sample": raw[:160].decode("utf-8", "replace")}
    return {"http": status, **pick(payload)}


def c4(body):
    token = os.environ.get("CRAWL4AI_TOKEN", "")
    return call("POST", CRAWL4AI + "/crawl", body, {"Authorization": "Bearer " + token})


def fc(path, body):
    return call("POST", FIRECRAWL + path, body)


def first_c4(p):
    r = (p.get("results") or [{}])[0]
    return {"success": r.get("success"), "detail": p.get("detail"),
            "screenshot": bool(r.get("screenshot")),
            "extracted": str(r.get("extracted_content"))[:80] if r.get("extracted_content") else None}


def fc_pick(p):
    data = p.get("data") or {}
    return {"success": p.get("success"), "error": (p.get("error") or "")[:160],
            "results": len(data.get("web") or []) if isinstance(data, dict) else None}


PROBES = {
    "firecrawl.search": lambda: summarise(*fc("/v2/search", {"query": "okapi animal", "limit": 3}), fc_pick),
    "firecrawl.actions": lambda: summarise(*fc("/v2/scrape", {"url": PAGE, "formats": ["markdown"],
                                                             "actions": [{"type": "click", "selector": "li.next a"}]}), fc_pick),
    "firecrawl.json_without_llm": lambda: summarise(*fc("/v2/scrape", {"url": PAGE, "formats": [{"type": "json", "prompt": "first author"}]}), fc_pick),
    "firecrawl.screenshot": lambda: summarise(*fc("/v2/scrape", {"url": PAGE, "formats": ["screenshot"]}), fc_pick),
    "firecrawl.change_tracking": lambda: summarise(*fc("/v2/scrape", {"url": PAGE, "formats": ["markdown", "changeTracking"]}), fc_pick),
    "crawl4ai.screenshot": lambda: summarise(*c4({"urls": [PAGE], "crawler_config": {"type": "CrawlerRunConfig", "params": {"cache_mode": "bypass", "screenshot": True}}}), first_c4),
    "crawl4ai.css_extraction": lambda: summarise(*c4({"urls": [PAGE], "crawler_config": {"type": "CrawlerRunConfig", "params": {
        "cache_mode": "bypass", "extraction_strategy": {"type": "JsonCssExtractionStrategy", "params": {"schema": {
            "type": "dict", "value": {"name": "q", "baseSelector": ".quote",
                                      "fields": [{"name": "author", "selector": ".author", "type": "text"}]}}}}}}}), first_c4),
    "crawl4ai.js_code_default": lambda: summarise(*c4({"urls": [PAGE], "crawler_config": {"type": "CrawlerRunConfig", "params": {"js_code": ["1"]}}}), first_c4),
    "crawl4ai.deep_crawl_default": lambda: summarise(*c4({"urls": [PAGE], "crawler_config": {"type": "CrawlerRunConfig", "params": {
        "deep_crawl_strategy": {"type": "BFSDeepCrawlStrategy", "params": {"max_depth": 1, "max_pages": 3}}}}}), first_c4),
    "jina.search_keyless": lambda: {"http": call("GET", "https://s.jina.ai/okapi%20animal", headers={"Accept": "application/json"})[0]},
    "jina.css_selector": lambda: {"http": call("GET", "https://r.jina.ai/" + PAGE, headers={"X-Target-Selector": ".author", "X-No-Cache": "true"})[0]},
    "jina.screenshot": lambda: (lambda s, raw: {"http": s, "is_link": raw.lstrip().startswith(b"http"), "sample": raw[:40].decode("utf-8", "replace")})(
        *call("GET", "https://r.jina.ai/" + PAGE, headers={"X-Respond-With": "screenshot", "X-No-Cache": "true"})),
    "dethrottled.search": lambda: summarise(*call("POST", DETHROTTLED + "/v2/search", {"query": "okapi animal", "limit": 3}),
                                            lambda p: {"results": len(p.get("results") or [])}),
    "dethrottled.drive_click": lambda: summarise(*call("POST", DETHROTTLED + "/drive", {
        "url": PAGE, "allowed_hosts": ["quotes.toscrape.com"], "screenshot": "always",
        "steps": [{"action": "click", "selector": "li.next a"}, {"action": "text"}]}),
        lambda p: {"ok": p.get("ok"), "final_url": (p.get("final") or {}).get("url"), "screenshot": bool(p.get("screenshot_b64"))}),
    "dethrottled.change_detection": lambda: (lambda first: summarise(*call("POST", DETHROTTLED + "/fetch", {
        "url": PAGE, "if_changed_from": json.loads(first[1])[0].get("document_sha256")}),
        lambda p: {"unchanged": p[0].get("unchanged")}))(call("POST", DETHROTTLED + "/fetch", {"url": PAGE})),
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    found = {}
    for name, probe in PROBES.items():
        try:
            found[name] = probe()
        except Exception as error:  # recorded, not hidden
            found[name] = {"error": repr(error)[:200]}
        found[name]["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        print(name, json.dumps(found[name])[:200], flush=True)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "capability-probes.json").write_text(json.dumps(found, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

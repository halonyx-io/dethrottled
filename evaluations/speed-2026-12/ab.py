#!/usr/bin/env python3
"""Speed without regression: a fixed page and query set, two API builds side by side.

  python3 ab.py vet --api http://127.0.0.1:8787            # one pass, fact hits per page
  python3 ab.py start NAME IMAGE PORT                       # an arm beside the live stack
  python3 ab.py run --arm base=http://127.0.0.1:18801 --arm cand=http://127.0.0.1:18802 \\
                    --rounds 2 --out results/DATE-change
  python3 ab.py gate results/DATE-change                    # the no-regression verdict
  python3 ab.py stop NAME
  python3 ab.py start-browser NAME IMAGE                   # a candidate browser worker
  python3 ab.py start NAME IMAGE PORT --browser http://speed-ab-NAME:19888

Each arm is its own API container on the stack's network, sharing the stack's workers
(browser, formats, media, Tor, SearXNG; the live stack still runs
the docling worker, which only the 1.11.4 arm can use) and starting with an empty data volume,
so neither arm has warm caches or learned waymarks the other lacks. Reads are fresh
(`cache_mode: bypass`); searches are `fresh`. For every page the arm that goes first
is drawn from a seeded shuffle, so origin and CDN caches favour neither. Requests run
one at a time.

The gate (see gate()): on every page, in every round, the candidate's verdict and fact
hits are at least the base's in the same round; no new failed, thin or suspect result;
no new failure kind; and a speed gain counts only beyond the run-to-run spread.
"""
from __future__ import annotations

import argparse
import json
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
SET_FILE = "pages.json"
SET = json.loads((HERE / SET_FILE).read_text())
STACK_ENV_FROM = "dethrottled-dethrottled-1"
NETWORK = "dethrottled_default"
PROJECT = "dethrottled"
RANK = {"correct": 3, "honest_fail": 3, "partial": 2, "wrong_fail": 1, "false_ok": 0,
        "failed": 0}


def call(api, path, body=None, timeout=240):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(api + path, data=data,
                                     headers={"Content-Type": "application/json"},
                                     method="POST" if body is not None else "GET")
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read())
            status = response.status
    except urllib.error.HTTPError as error:
        payload, status = {"http_error": error.code, "body": error.read()[:500].decode(
            "utf-8", "replace")}, error.code
    except Exception as error:  # timeouts and refused connections are results too
        payload, status = {"client_error": repr(error)[:300]}, 0
    return payload, status, round((time.perf_counter() - started) * 1000)


def verdict(page, row):
    """correct / partial / false_ok / honest_fail / wrong_fail for one fetch row."""
    text = row.get("content") or row.get("text") or ""
    hits = [bool(re.search(p, text, re.I)) for p in page.get("facts", [])]
    failed = row.get("quality") == "failed"
    if page.get("expect") == "fail":
        ok = failed and row.get("failure_kind") in page.get("failure_kind", [])
        return ("honest_fail" if ok else "wrong_fail"), hits
    if failed:
        return "failed", hits
    if hits and all(hits):
        return "correct", hits
    if any(hits):
        return "partial", hits
    return "false_ok", hits


def fetch_record(api, page):
    payload, status, elapsed = call(api, "/fetch", {
        "url": page["url"], "max_chars": 200000, "cache_mode": "bypass",
        "response_format": "concise"})
    row = payload[0] if isinstance(payload, list) and payload else (
        payload if isinstance(payload, dict) else {})
    outcome, hits = verdict(page, row)
    return {"id": page["id"], "category": page["category"], "http_status": status,
            "elapsed_ms": elapsed, "verdict": outcome, "fact_hits": hits,
            "quality": row.get("quality"), "content_status": row.get("content_status"),
            "failure_kind": row.get("failure_kind"), "tier": row.get("tier"),
            "content_chars": len(row.get("content") or ""),
            "warnings": len(row.get("warnings") or []),
            "attempts": [{k: a.get(k) for k in ("tier", "outcome", "elapsed_ms", "status")}
                         for a in row.get("acquisition_attempts") or []],
            "render_phases": next((a["render_browser"].get("phases")
                                   for a in reversed(row.get("acquisition_attempts") or [])
                                   if isinstance(a.get("render_browser"), dict)), None),
            "error": payload.get("client_error") or payload.get("http_error")
            if isinstance(payload, dict) else None}


def search_record(api, query):
    payload, status, elapsed = call(api, "/v2/search",
                                    {"query": query, "limit": 10, "fresh": True})
    results = payload.get("results", []) if isinstance(payload, dict) else []
    return {"query": query, "http_status": status, "elapsed_ms": elapsed,
            "results": len(results), "outcome": payload.get("outcome")
            if isinstance(payload, dict) else None,
            "urls": [r.get("url") for r in results],
            "dated": sum(1 for r in results if r.get("published_at") or r.get("date_hint"))}


def cmd_vet(args):
    for page in SET["pages"]:
        record = fetch_record(args.api, page)
        print(f"{record['verdict']:12} {record['elapsed_ms']:6} ms {record['tier'] or '-':16} "
              f"{page['id']:22} hits={record['fact_hits']} kind={record['failure_kind']}",
              flush=True)


def cmd_run(args):
    arms = dict(item.split("=", 1) for item in args.arm)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(args.seed)
    meta = {"arms": {name: call(api, "/health")[0] for name, api in arms.items()},
            "seed": args.seed, "rounds": args.rounds, "started": time.time(),
            "set_version": SET["version"], "set_file": SET_FILE}
    meta["categories"] = args.category or "all"
    (out / "meta.json").write_text(json.dumps(meta, indent=1))
    with (out / "records.jsonl").open("a") as sink:
        for round_number in range(1, args.rounds + 1):
            items = [("fetch", p) for p in SET["pages"]
                     if not args.category or p["category"] in args.category] + \
                    ([("search", q) for q in SET["queries"]] if not args.no_search else [])
            for kind, item in items:
                order = list(arms)
                rng.shuffle(order)
                for position, name in enumerate(order):
                    record = (fetch_record if kind == "fetch" else search_record)(
                        arms[name], item)
                    record.update(kind=kind, arm=name, round=round_number,
                                  position=position)
                    sink.write(json.dumps(record) + "\n")
                    sink.flush()
                label = item["id"] if kind == "fetch" else item
                print(f"round {round_number} {kind} {label}", flush=True)
    meta["finished"] = time.time()
    (out / "meta.json").write_text(json.dumps(meta, indent=1))


def load(folder):
    return [json.loads(line) for line in (Path(folder) / "records.jsonl").read_text()
            .splitlines() if line.strip()]


def gate(folder, base="base", cand="cand"):
    records = load(folder)
    fetches = {(r["round"], r["id"], r["arm"]): r for r in records if r["kind"] == "fetch"}
    rounds = sorted({r["round"] for r in records})
    problems, per_page = [], []
    meta = json.loads((Path(folder) / "meta.json").read_text())
    chosen = meta.get("categories")
    for page in SET["pages"]:
        if isinstance(chosen, list) and page["category"] not in chosen:
            continue
        for round_number in rounds:
            b, c = fetches.get((round_number, page["id"], base)), \
                fetches.get((round_number, page["id"], cand))
            if not b or not c:
                problems.append(f"{page['id']} round {round_number}: missing a record")
                continue
            if RANK[c["verdict"]] < RANK[b["verdict"]]:
                problems.append(f"{page['id']} round {round_number}: {b['verdict']} -> "
                                f"{c['verdict']}")
            if sum(c["fact_hits"]) < sum(b["fact_hits"]):
                problems.append(f"{page['id']} round {round_number}: facts "
                                f"{sum(b['fact_hits'])} -> {sum(c['fact_hits'])}")
            if c["quality"] in {"failed", "thin", "suspect"} and \
                    b["quality"] not in {"failed", "thin", "suspect"}:
                problems.append(f"{page['id']} round {round_number}: quality "
                                f"{b['quality']} -> {c['quality']}")
            if c["failure_kind"] and c["failure_kind"] != b["failure_kind"]:
                problems.append(f"{page['id']} round {round_number}: failure_kind "
                                f"{b['failure_kind']} -> {c['failure_kind']}")
            per_page.append({"id": page["id"], "round": round_number,
                             "base_ms": b["elapsed_ms"], "cand_ms": c["elapsed_ms"]})

    def summary(kind, arm):
        values = [r["elapsed_ms"] for r in records if r["kind"] == kind and r["arm"] == arm]
        if not values:
            return None
        values.sort()
        return {"n": len(values), "median_ms": statistics.median(values),
                "p90_ms": values[int(0.9 * (len(values) - 1))],
                "total_ms": sum(values)}

    ratios = [p["cand_ms"] / p["base_ms"] for p in per_page if p["base_ms"]]
    searches = {arm: [r for r in records if r["kind"] == "search" and r["arm"] == arm]
                for arm in (base, cand)}
    search_problems = []
    for query in SET["queries"]:
        for round_number in rounds:
            b = next((r for r in searches[base] if r["query"] == query
                      and r["round"] == round_number), None)
            c = next((r for r in searches[cand] if r["query"] == query
                      and r["round"] == round_number), None)
            if b and c and c["results"] < min(b["results"], 5):
                search_problems.append(f"search {query!r} round {round_number}: "
                                       f"{b['results']} -> {c['results']} results")
    return {
        "passed": not problems and not search_problems,
        "problems": problems + search_problems,
        "fetch": {arm: summary("fetch", arm) for arm in (base, cand)},
        "search": {arm: summary("search", arm) for arm in (base, cand)},
        "per_page_ratio_median": statistics.median(ratios) if ratios else None,
        "verdicts": {arm: dict(sorted(
            {v: sum(1 for r in records if r["kind"] == "fetch" and r["arm"] == arm
                    and r["verdict"] == v) for v in RANK}.items())) for arm in (base, cand)},
    }


def cmd_gate(args):
    print(json.dumps(gate(args.folder, args.base, args.cand), indent=1))


def docker(*args, check=True):
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check)


def cmd_start(args):
    """An API container beside the live stack: its environment, its workers, an empty
    data volume of its own (plus the browser worker's signing key, which it must share)."""
    env = docker("inspect", STACK_ENV_FROM, "--format",
                 "{{range .Config.Env}}{{println .}}{{end}}").stdout.splitlines()
    env_file = Path(f"/tmp/speed-ab-{args.name}.env")
    lines = [line for line in env if line and not line.startswith(
        ("PATH=", "HOME=", "HOSTNAME=", "PYTHON", "LANG=", "GPG"))]
    if args.browser:
        # This arm renders and searches through a candidate browser worker.
        lines = [line for line in lines if not line.startswith(
            ("DETHROTTLED_RENDER_URL=", "DETHROTTLED_BROWSER_SEARCH_URL="))]
        lines += [f"DETHROTTLED_RENDER_URL={args.browser}",
                  f"DETHROTTLED_BROWSER_SEARCH_URL={args.browser}"]
    env_file.write_text("\n".join(lines) + "\n")
    volume = f"speed-ab-{args.name}"
    docker("rm", "-f", f"speed-ab-{args.name}", check=False)
    docker("volume", "rm", volume, check=False)
    docker("volume", "create", volume)
    docker("run", "--rm", "-u", "0", "-v", f"{PROJECT}_dethrottled-data:/src:ro",
           "-v", f"{volume}:/dst", "--entrypoint", "sh", args.image, "-c",
           "mkdir -p /dst/dnb && cp -a /src/dnb/. /dst/dnb/ && chown -R $(stat -c %u:%g /src) /dst")
    read_only = [f"{PROJECT}_adblock-state:/filters:ro", f"{PROJECT}_dnb-trust:/trust:ro",
                 f"{PROJECT}_rerank-models:/models/rerank-ettin-68m:ro",
                 f"{PROJECT}_tor-control:/run/tor-control:ro"]
    docker("run", "-d", "--name", f"speed-ab-{args.name}", "--network", NETWORK,
           "-p", f"127.0.0.1:{args.port}:8787", "--env-file", str(env_file),
           "--group-add", "10001", "--cpus", "8", "--memory", "3g",
           "-v", f"{volume}:/data", *[a for m in read_only for a in ("-v", m)], args.image)
    for _ in range(90):
        payload, status, _ = call(f"http://127.0.0.1:{args.port}", "/health", timeout=5)
        if status == 200:
            print(f"speed-ab-{args.name} up on {args.port}: {payload.get('version')}")
            return
        time.sleep(2)
    raise SystemExit(docker("logs", "--tail", "40", f"speed-ab-{args.name}").stdout)


def cmd_start_browser(args):
    """A candidate browser worker beside the live one: the live container's settings,
    signing keys and filters, and a fresh state volume of its own. Reachable from
    the stack network as http://speed-ab-NAME:19888."""
    live = "dethrottled-dnb-1"
    env = docker("inspect", live, "--format",
                 "{{range .Config.Env}}{{println .}}{{end}}").stdout.splitlines()
    env_file = Path(f"/tmp/speed-ab-{args.name}.env")
    env_file.write_text("\n".join(line for line in env if line.startswith(
        ("DETHROTTLED_", "DNB_"))) + "\n")
    groups = json.loads(docker("inspect", live, "--format",
                               "{{json .HostConfig.GroupAdd}}").stdout or "[]") or []
    volume = f"speed-ab-{args.name}-state"
    docker("rm", "-f", f"speed-ab-{args.name}", check=False)
    docker("volume", "rm", volume, check=False)
    docker("volume", "create", volume)
    docker("run", "-d", "--name", f"speed-ab-{args.name}", "--network", NETWORK,
           "--env-file", str(env_file), "--cap-add", "NET_ADMIN", "--init",
           "--shm-size", "1g", "--memory", "4g", "--cpus", "4",
           *[a for g in groups for a in ("--group-add", g)],
           "-v", f"{PROJECT}_adblock-state:/filters:ro", "-v", f"{PROJECT}_dnb-trust:/trust:ro",
           "-v", f"{volume}:/state", args.image)
    for _ in range(90):
        probe = docker("exec", f"speed-ab-{args.name}", "python", "-c",
                       "import urllib.request;urllib.request.urlopen("
                       "'http://127.0.0.1:19888/health',timeout=3)", check=False)
        if probe.returncode == 0:
            print(f"speed-ab-{args.name} up: http://speed-ab-{args.name}:19888")
            return
        time.sleep(2)
    raise SystemExit(docker("logs", "--tail", "40", f"speed-ab-{args.name}").stdout)


def cmd_stop(args):
    docker("rm", "-f", f"speed-ab-{args.name}", check=False)
    docker("volume", "rm", f"speed-ab-{args.name}", check=False)
    docker("volume", "rm", f"speed-ab-{args.name}-state", check=False)
    print("stopped", args.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    vet = sub.add_parser("vet")
    vet.add_argument("--api", default="http://127.0.0.1:8787")
    run = sub.add_parser("run")
    run.add_argument("--arm", action="append", required=True)
    run.add_argument("--rounds", type=int, default=2)
    run.add_argument("--seed", type=int, default=20261220)
    run.add_argument("--out", required=True)
    run.add_argument("--no-search", action="store_true")
    run.add_argument("--category", action="append",
                     help="only pages of this category (repeatable)")
    check = sub.add_parser("gate")
    check.add_argument("folder")
    check.add_argument("--base", default="base")
    check.add_argument("--cand", default="cand")
    start = sub.add_parser("start")
    start.add_argument("name")
    start.add_argument("image")
    start.add_argument("port", type=int)
    start.add_argument("--browser", help="a candidate browser worker URL for this arm")
    browser = sub.add_parser("start-browser")
    browser.add_argument("name")
    browser.add_argument("image")
    stop = sub.add_parser("stop")
    stop.add_argument("name")
    parser.add_argument("--set", default="pages.json",
                        help="the page set, a file beside this script (render-pages.json)")
    args = parser.parse_args()
    global SET, SET_FILE
    SET_FILE, SET = args.set, json.loads((HERE / args.set).read_text())
    {"vet": cmd_vet, "run": cmd_run, "gate": cmd_gate, "start": cmd_start,
     "start-browser": cmd_start_browser, "stop": cmd_stop}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())

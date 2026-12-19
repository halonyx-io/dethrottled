#!/usr/bin/env python3
"""Does Ettin's choice between results two and three beat the provider's?

The production reranker (DETHROTTLED_RERANK_DEPTH=3, KEEP_FIRST=1) reorders only
positions two and three. This measures whether that swap improves which page a
limit-2 read gets, on fresh queries:

1. A throwaway API container with the reranker off gives the provider order.
2. Ettin scores positions two and three exactly as server.py does
   (rerank.rerank_rows on the same two rows and query), inside the same image.
3. Where Ettin disagrees, both pages are read and a blind judge (evaluation
   only, as in evaluations/search-policy) picks the page that better answers the
   query, twice with the order swapped; an inconsistent verdict counts as a tie.

  python3 evaluations/rerank-shortlist/compare.py --out evaluations/rerank-shortlist/results/DATE
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "efficiency"))
import measure  # noqa: E402  (container start/stop helpers, same environment copy)

JUDGE = "deepseek-v4.1-flash:cloud"
OLLAMA = "http://127.0.0.1:11434/api/chat"

QUERIES = [
    "how to rotate postgres logs", "what causes aurora borealis colours",
    "difference between tcp keepalive and http keepalive", "how do vaccines train t cells",
    "rust async cancellation safety", "why is the sky darker at higher altitude",
    "sqlite vacuum into backup", "how does a heat pump work in winter",
    "python packaging pyproject optional dependencies", "what is a mortgage offset account",
    "docker healthcheck start period", "how do tides depend on the moon",
    "golang context cancellation propagation", "what is the krebs cycle",
    "nginx location regex priority", "how do noise cancelling headphones work",
    "javascript event loop microtasks", "what is a roth ira conversion",
    "linux oom killer score adjust", "how are diamonds formed",
    "css grid auto-fit vs auto-fill", "what is inflation targeting",
    "git bisect automate with script", "how do bees communicate",
    "kubernetes liveness vs readiness probe", "how does carbon dating work",
    "typescript satisfies operator", "what causes jet lag",
    "redis eviction policies", "how do electric car regenerative brakes work",
    "openssl verify certificate chain", "what is the gut microbiome",
    "ffmpeg extract audio without reencoding", "how do glaciers move",
    "systemd service restart on failure", "what is quantitative easing",
    "postgres explain analyze buffers", "how do solar panels lose efficiency",
    "vim macros recursive", "how do octopuses change colour",
    "terraform state locking", "what is a sourdough starter",
    "http caching etag vs last-modified", "how do earthquakes get measured",
    "python dataclass slots", "what is the placebo effect",
    "zfs scrub frequency", "how do airplanes stay in the air",
    "graphql n+1 problem", "what is compound interest",
    "lua coroutines explained", "how does the human eye focus",
    "ssh agent forwarding risks", "what is a black hole event horizon",
    "make vs ninja build speed", "how do plants know which way is up",
    "webrtc turn server needed", "what causes thunder",
    "mysql gap locks", "how do submarines dive",
]


def ettin_scores(pairs):
    """Run the shipped rerank_rows in the measurement container, once for all pairs."""
    script = (
        "import json,sys\n"
        "from dethrottled import rerank\n"
        "out=[]\n"
        "for q,rows in json.load(sys.stdin):\n"
        "    ranked=rerank.rerank_rows(rows,q)\n"
        "    if not all('neural_score' in r for r in ranked):\n"
        "        raise SystemExit('Ettin did not score: model unavailable')\n"
        "    out.append([r['url'] for r in ranked])\n"
        "print(json.dumps(out))\n")
    result = subprocess.run(
        ["docker", "exec", "-i", "-e", "DETHROTTLED_RERANK=1", measure.NAME,
         "python", "-c", script], input=json.dumps(pairs), capture_output=True,
        text=True, check=True)
    return json.loads(result.stdout.strip().splitlines()[-1])


def read(url, query):
    rows = measure.call("POST", "/fetch", {"urls": [url], "max_chars": 4000, "focus": query,
                                           "response_format": "concise"}, timeout=120)
    row = rows[0] if rows else {}
    text = (row.get("content") or "").strip()
    usable = row.get("quality") not in (None, "failed") and len(text) > 200
    return usable, (row.get("content") or "")[:4000], row.get("quality")


def ask(query, first, second):
    prompt = (
        "You compare two web pages as evidence for a question. Judge only which page "
        "better helps answer the question accurately and directly. Reply with exactly "
        "one token: A, B or TIE.\n\n"
        f"Question: {query}\n\nPage A ({first['url']}):\n{first['text']}\n\n"
        f"Page B ({second['url']}):\n{second['text']}\n")
    body = {"model": JUDGE, "stream": False, "options": {"temperature": 0},
            "messages": [{"role": "user", "content": prompt}]}
    req = urllib.request.Request(OLLAMA, json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=180) as response:
                text = json.loads(response.read())["message"]["content"].strip().upper()
            for verdict in ("TIE", "A", "B"):
                if text.startswith(verdict):
                    return verdict
            return "UNPARSED"
        except OSError:
            time.sleep(5 * (attempt + 1))
    return "ERROR"


def judge(query, provider, ettin):
    """Two blind passes with swapped order; agreement wins, anything else ties."""
    one = ask(query, provider, ettin)   # A = provider
    two = ask(query, ettin, provider)   # A = ettin
    picks = {("A", "B"): "provider", ("B", "A"): "ettin"}
    return picks.get((one, two), "tie"), [one, two]


def bootstrap(outcomes, rounds=10000, seed=7):
    rng = random.Random(seed)
    values = [1 if o == "ettin" else -1 if o == "provider" else 0 for o in outcomes]
    if not values:
        return None
    means = sorted(sum(rng.choice(values) for _ in values) / len(values)
                   for _ in range(rounds))
    return [round(means[int(0.025 * rounds)], 3), round(means[int(0.975 * rounds)], 3)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--version", default="1.11.3")
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    import tempfile
    work = Path(tempfile.mkdtemp(prefix="rerank-"))
    records = []
    try:
        measure.start(args.version, "rerank_off", "dethrottled", "dethrottled_default",
                      "dethrottled-dethrottled-1", work)
        searched = []
        for query in QUERIES:
            result = measure.call("POST", "/v2/search", {"query": query, "limit": 10})
            rows = result.get("results", [])
            if len(rows) < 3:
                records.append({"query": query, "status": "fewer_than_three_rows"})
                continue
            head = [{k: r.get(k) for k in ("url", "title", "snippet", "content") if r.get(k)}
                    for r in rows[1:3]]
            searched.append((query, head))
        ranked = ettin_scores(searched)
        for (query, head), order in zip(searched, ranked):
            provider_url = head[0]["url"]
            ettin_url = order[0]
            record = {"query": query, "provider_pick": provider_url, "ettin_pick": ettin_url,
                      "agree": provider_url == ettin_url}
            if not record["agree"]:
                pages = {}
                for url in (provider_url, ettin_url):
                    usable, text, quality = read(url, query)
                    pages[url] = {"url": url, "text": text, "usable": usable,
                                  "quality": quality}
                record["readable"] = {u: p["usable"] for u, p in pages.items()}
                if all(p["usable"] for p in pages.values()):
                    record["outcome"], record["verdicts"] = judge(
                        query, pages[provider_url], pages[ettin_url])
                elif pages[ettin_url]["usable"]:
                    record["outcome"] = "ettin_only_readable"
                elif pages[provider_url]["usable"]:
                    record["outcome"] = "provider_only_readable"
                else:
                    record["outcome"] = "neither_readable"
            records.append(record)
            print(json.dumps({k: v for k, v in record.items() if k != "verdicts"}),
                  file=sys.stderr, flush=True)
    finally:
        measure.stop()
        for item in work.iterdir():
            item.unlink()
        work.rmdir()
    judged = [r["outcome"] for r in records if r.get("outcome") in ("ettin", "provider", "tie")]
    summary = {
        "queries": len(QUERIES), "with_three_rows": sum(1 for r in records if "agree" in r),
        "agree": sum(1 for r in records if r.get("agree")),
        "disagree": sum(1 for r in records if r.get("agree") is False),
        "judged": len(judged), "ettin_wins": judged.count("ettin"),
        "provider_wins": judged.count("provider"), "ties": judged.count("tie"),
        **{name: sum(1 for r in records if r.get("outcome") == name)
           for name in ("ettin_only_readable", "provider_only_readable", "neither_readable")},
        "net_ettin_minus_provider_ci95": bootstrap(judged),
        "judge": JUDGE, "version": args.version,
    }
    (out / "records.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    (out / "SHA256SUMS").write_text("".join(
        f"{hashlib.sha256((out / n).read_bytes()).hexdigest()}  {n}\n"
        for n in ("records.jsonl", "summary.json")))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()

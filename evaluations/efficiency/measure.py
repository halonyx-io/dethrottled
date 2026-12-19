#!/usr/bin/env python3
"""Measure the API's CPU and memory under one fixed burst, per configuration.

Each run starts a throwaway API container beside a running stack (same image,
the stack's environment, its browser, search and workers) with its own EMPTY
data volume, so caches start cold and the live data is never touched. It warms
the models, waits for quiet, fires the load from the 2026-12-19 efficiency brief
(five concurrent search-and-fetch, limit 8, fresh, plus one research), samples the
container's own cgroup once a second, and removes everything it started.

Variants alternate within one window, in a second round reversed, with new
queries for every run (no warm search or extraction caches).

  python3 evaluations/efficiency/measure.py --out evaluations/efficiency/results/DATE \
      [--version 1.11.3] [--rounds 2] [--variants baseline,spin_off,...]
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT = 18796
NAME = "dethrottled-eff-api"
VOLUME = "dethrottled-eff-data"

VARIANTS = {
    "baseline": {},
    "spin_off": {"EFF_ONNX_SPIN": "0"},
    "rerank_threads_4": {"DETHROTTLED_RERANK_THREADS": "4"},
    "rerank_off": {"DETHROTTLED_RERANK": "0"},
    "autoindex_off": {"DETHROTTLED_CORPUS_AUTOINDEX": "0"},
    "arena_shrink": {"EFF_ONNX_ARENA": "shrink"},
    "light": {"DETHROTTLED_RERANK": "0", "DETHROTTLED_CORPUS_AUTOINDEX": "0",
              "DETHROTTLED_MULTILINGUAL_CORPUS": "0", "DETHROTTLED_TOR": "0"},
    # Added after the first window: memory stayed at its peak in every variant.
    "malloc_arena_2": {"MALLOC_ARENA_MAX": "2"},
    "malloc_trim_30": {"EFF_MALLOC_TRIM": "30"},
}

SUBJECTS = [
    "rust lifetimes", "postgres partial indexes", "bloom filters", "raft consensus",
    "kubernetes horizontal pod autoscaler", "python descriptors", "sqlite wal mode",
    "http/3 quic", "zstd dictionaries", "linux io_uring", "wireguard routing",
    "git worktrees", "onnx quantization", "redis streams", "nginx rate limiting",
    "tcp bbr congestion control", "webassembly components", "systemd timers",
    "btrfs snapshots", "openstreetmap overpass api", "photosynthesis light reactions",
    "roman aqueducts", "coral bleaching", "sourdough hydration", "monsoon formation",
    "lithium iron phosphate batteries", "basalt columns", "jazz modal harmony",
]
FACETS = ["explained", "common pitfalls", "best practices", "vs alternatives"]


def queries(facets=FACETS):
    for facet in facets:
        for subject in SUBJECTS:
            yield f"{subject} {facet}"


def docker(*args, check=True):
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check)


def call(method, path, body=None, timeout=180):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data,
                                 {"Content-Type": "application/json"}, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read())


class Cgroup:
    def __init__(self, container):
        cid = docker("inspect", "-f", "{{.Id}}", container).stdout.strip()
        self.root = Path(f"/sys/fs/cgroup/system.slice/docker-{cid}.scope")

    def sample(self):
        cpu = dict(line.split() for line in (self.root / "cpu.stat").read_text().splitlines())
        mem = dict(line.split() for line in (self.root / "memory.stat").read_text().splitlines())
        return {"t": time.monotonic(), "usage_usec": int(cpu["usage_usec"]),
                "memory_current": int((self.root / "memory.current").read_text()),
                "anon": int(mem["anon"])}


class Sampler(threading.Thread):
    def __init__(self, cgroup):
        super().__init__(daemon=True)
        self.cgroup, self.samples, self.stop = cgroup, [], threading.Event()

    def run(self):
        while not self.stop.is_set():
            self.samples.append(self.cgroup.sample())
            self.stop.wait(1.0)


def start(version, variant, project, network, env_from, work):
    env = docker("inspect", env_from, "--format",
                 "{{range .Config.Env}}{{println .}}{{end}}").stdout.splitlines()
    keep = [line for line in env if line and not line.startswith(
        ("PATH=", "HOME=", "HOSTNAME=", "PYTHON", "LANG=", "GPG"))]
    overrides = VARIANTS[variant]
    keep = [line for line in keep if line.split("=", 1)[0] not in overrides]
    keep += [f"{k}={v}" for k, v in overrides.items()]
    env_file = work / "api.env"
    env_file.write_text("\n".join(keep) + "\n")
    docker("rm", "-f", NAME, check=False)
    docker("volume", "rm", "-f", VOLUME, check=False)
    docker("volume", "create", VOLUME)
    docker("run", "--rm", "-u", "0", "-v", f"{project}_dethrottled-data:/src:ro",
           "-v", f"{VOLUME}:/dst", "--entrypoint", "sh", f"dethrottled-api:{version}", "-c",
           "mkdir -p /dst/dnb && cp -a /src/dnb/. /dst/dnb/ && chown -R $(stat -c %u:%g /src) /dst")
    mounts = [f"{project}_adblock-state:/filters:ro", f"{project}_dnb-trust:/trust:ro",
              f"{project}_rerank-models:/models/rerank-ettin-68m:ro",
              f"{project}_tor-control:/run/tor-control:ro", f"{HERE / 'onnx_lab'}:/lab:ro"]
    docker("run", "-d", "--name", NAME, "--network", network,
           "-p", f"127.0.0.1:{PORT}:8787", "--env-file", str(env_file), "-e", "PYTHONPATH=/lab",
           "-v", f"{VOLUME}:/data", *[a for m in mounts for a in ("-v", m)],
           f"dethrottled-api:{version}")
    for _ in range(120):
        try:
            if call("GET", "/health", timeout=5).get("version") == version:
                return
        except OSError:
            pass
        time.sleep(2)
    raise SystemExit("measurement container never answered /health")


def stop():
    docker("rm", "-f", NAME, check=False)
    docker("volume", "rm", "-f", VOLUME, check=False)


def quiet(cgroup, cores=0.05, seconds=10, cap=300):
    """Wait until CPU stays under `cores` for `seconds`; return the wait."""
    began, calm, last = time.monotonic(), 0, cgroup.sample()
    while time.monotonic() - began < cap:
        time.sleep(1)
        now = cgroup.sample()
        rate = (now["usage_usec"] - last["usage_usec"]) / 1e6 / (now["t"] - last["t"])
        calm = calm + 1 if rate < cores else 0
        last = now
        if calm >= seconds:
            return time.monotonic() - began
    return None


def timed(kind, body):
    began = time.monotonic()
    path = "/search-and-fetch" if kind == "search_fetch" else "/research"
    try:
        result = call("POST", path, body, timeout=240)
        rows = result if isinstance(result, list) else result.get("sources", [])
        ok = sum(1 for row in rows if isinstance(row, dict) and row.get("quality") != "failed")
        return {"kind": kind, "seconds": round(time.monotonic() - began, 3),
                "ok": True, "rows": len(rows), "usable": ok}
    except Exception as error:  # a failed request is a result, kept as one
        return {"kind": kind, "seconds": round(time.monotonic() - began, 3),
                "ok": False, "error": type(error).__name__}


def one_run(version, variant, qs, project, network, env_from):
    work = Path(tempfile.mkdtemp(prefix="eff-"))
    try:
        start(version, variant, project, network, env_from, work)
        cgroup = Cgroup(NAME)
        # Warm the way a live service is warm: one search (reranker) and one corpus
        # query (embedding models), on queries never used for the measured load.
        warm = next(qs)
        call("POST", "/v2/search", {"query": warm, "limit": 5}, timeout=120)
        call("GET", "/corpus/search?q=" + urllib.request.quote(warm), timeout=120)
        settle = quiet(cgroup)
        sampler = Sampler(cgroup)
        sampler.start()
        time.sleep(3)
        idle_index = len(sampler.samples) - 1
        load = [("search_fetch", {"query": next(qs), "limit": 8, "fresh": True})
                for _ in range(5)] + [("research", {"question": next(qs)})]
        began = time.monotonic()
        with ThreadPoolExecutor(max_workers=len(load)) as pool:
            requests = list(pool.map(lambda item: timed(*item), load))
        answered = time.monotonic()
        tail = quiet(cgroup, cap=300)
        quiet_at = time.monotonic()
        for mark in (120, 300):
            while time.monotonic() - answered < mark:
                time.sleep(1)
        sampler.stop.set()
        sampler.join()
        return {"variant": variant, "env": VARIANTS[variant], "version": version,
                "settle_seconds": settle, "load_started": began, "answered": answered,
                "quiet_at": quiet_at, "tail_seconds": tail, "idle_index": idle_index,
                "requests": requests, "samples": sampler.samples,
                "load": [{"kind": k, "query": b.get("query") or b.get("question")}
                         for k, b in load]}
    finally:
        stop()
        for item in work.iterdir():
            item.unlink()
        work.rmdir()


def summarise(run):
    s = run["samples"]
    rates = [((b["usage_usec"] - a["usage_usec"]) / 1e6 / (b["t"] - a["t"]), b["t"])
             for a, b in itertools.pairwise(s) if b["t"] > a["t"]]
    window = [r for r, t in rates if run["load_started"] <= t <= run["quiet_at"] + 1]
    def at(seconds):
        target = run["answered"] + seconds
        return min(s, key=lambda x: abs(x["t"] - target))["anon"]
    first = min(s, key=lambda x: abs(x["t"] - run["load_started"]))
    last = min(s, key=lambda x: abs(x["t"] - run["quiet_at"]))
    latencies = [r["seconds"] for r in run["requests"]]
    return {
        "variant": run["variant"],
        "peak_cores": round(max(window), 2) if window else None,
        "cpu_seconds": round((last["usage_usec"] - first["usage_usec"]) / 1e6, 1),
        "tail_seconds": None if run["tail_seconds"] is None else round(run["tail_seconds"], 1),
        "latency_median": round(statistics.median(latencies), 2),
        "latency_max": round(max(latencies), 2),
        "failed_requests": sum(1 for r in run["requests"] if not r["ok"]),
        "anon_mib_idle": round(s[run["idle_index"]]["anon"] / 2**20),
        "anon_mib_peak": round(max(x["anon"] for x in s) / 2**20),
        "anon_mib_after_120s": round(at(120) / 2**20),
        "anon_mib_after_300s": round(at(300) / 2**20),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--version", default="1.11.3")
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--variants", default=",".join(VARIANTS))
    parser.add_argument("--facets", default="",
                        help="comma-separated query facets (default: the first window's)")
    parser.add_argument("--project", default="dethrottled")
    parser.add_argument("--network", default="dethrottled_default")
    parser.add_argument("--env-from", default="dethrottled-dethrottled-1")
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    names = args.variants.split(",")
    order = []
    for round_number in range(args.rounds):
        order += names if round_number % 2 == 0 else list(reversed(names))
    # A later window must not repeat an earlier one's queries (warm caches):
    # give it other --facets.
    qs = queries([f.strip() for f in args.facets.split(",")] if args.facets else FACETS)
    runs_path = out / "runs.jsonl"
    for index, variant in enumerate(order):
        print(f"[{index + 1}/{len(order)}] {variant}", file=sys.stderr, flush=True)
        run = one_run(args.version, variant, qs, args.project, args.network, args.env_from)
        with runs_path.open("a") as handle:
            handle.write(json.dumps(run) + "\n")
        print("   ", json.dumps(summarise(run)), file=sys.stderr, flush=True)
    write_summary(out)


def write_summary(out):
    runs = [json.loads(line) for line in (out / "runs.jsonl").read_text().splitlines()]
    summaries = [summarise(run) for run in runs]
    by = {}
    for item in summaries:
        by.setdefault(item["variant"], []).append(item)
    medians = {v: {k: statistics.median(i[k] for i in items if i[k] is not None)
                   if any(i[k] is not None for i in items) else None
                   for k in items[0] if k != "variant"}
               for v, items in by.items()}
    (out / "summary.json").write_text(json.dumps(
        {"runs": summaries, "median_by_variant": medians}, indent=1) + "\n")
    (out / "SHA256SUMS").write_text("".join(
        f"{hashlib.sha256((out / n).read_bytes()).hexdigest()}  {n}\n"
        for n in ("runs.jsonl", "summary.json")))


if __name__ == "__main__":
    main()

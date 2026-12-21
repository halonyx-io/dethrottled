#!/usr/bin/env python3
"""Memory of a whole stack, freshly started: what a new install idles at.

Starts the repository's Compose file under a throwaway project with existing
images, empty volumes and an empty env file so no local .env leaks in. --shape
lite (the default) adds the override Guided Setup writes for Lite (built by
guided.override itself); --shape full adds nothing, which is the Full stack that
`docker compose up` and `dethrottled stack up` start. It records each
container's memory once the stack is ready and quiet, again after a small burst
of reads, and removes the project, volumes included.

  python3 evaluations/efficiency/stack_memory.py --shape lite --out RESULTS_DIR
  python3 evaluations/efficiency/stack_memory.py --shape full --out RESULTS_DIR
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from dethrottled import __version__, guided  # noqa: E402

PROJECT, PORT = "dethrottled-effstack", 19192
VERSION = __version__  # the checkout's own images unless --version says otherwise
QUERIES = ["glacier mass balance measurement methods", "tcp keepalive linux tuning guide",
           "medieval bookbinding techniques overview"]
PDF = "https://arxiv.org/pdf/1706.03762v7"


def compose(env_file, override, *args, check=True):
    # Nothing from the caller's shell or a local .env may change the shape.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("COMPOSE_", "DETHROTTLED_"))}
    env.update(DETHROTTLED_VERSION=VERSION, DETHROTTLED_PORT=str(PORT))
    result = subprocess.run(["docker", "compose", "--env-file", env_file, "-p", PROJECT,
                             "-f", str(ROOT / "docker-compose.yml"), "-f", override, *args],
                            cwd=ROOT, env=env, capture_output=True, text=True)
    if check and result.returncode:
        raise SystemExit("docker compose " + " ".join(args) + " failed:\n" + result.stderr[-2000:])
    return result


def call(path, body=None, timeout=300):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data,
                                     {"Content-Type": "application/json"},
                                     method="POST" if body is not None else "GET")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def memory():
    out = subprocess.run(["docker", "ps", "--format", "{{.Names}}", "--filter",
                          f"label=com.docker.compose.project={PROJECT}"],
                         capture_output=True, text=True).stdout.split()
    stats = {}
    for name in out:
        inspect = json.loads(subprocess.run(["docker", "inspect", name], capture_output=True,
                                            text=True).stdout)[0]
        scope = f"/sys/fs/cgroup/system.slice/docker-{inspect['Id']}.scope"
        current = int(Path(scope, "memory.current").read_text())
        anon = next(int(line.split()[1]) for line in Path(scope, "memory.stat").read_text()
                    .splitlines() if line.startswith("anon "))
        service = inspect["Config"]["Labels"]["com.docker.compose.service"]
        stats[service] = {"memory_mib": round(current / 2**20), "anon_mib": round(anon / 2**20)}
    stats["total"] = {key: sum(v[key] for v in stats.values())
                      for key in ("memory_mib", "anon_mib")}
    return stats


def main():
    global VERSION
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--version", default=VERSION)
    parser.add_argument("--settle", type=int, default=180)
    parser.add_argument("--shape", choices=("lite", "full"), default="lite")
    args = parser.parse_args()
    VERSION = args.version
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    plan = (guided.override(PROJECT, PORT, "default", 1, 2, False, False, None,
                            rerank_threads=4, shape="lite", multilingual=False, tor=False)
            if args.shape == "lite" else {"services": {}})
    work = Path(tempfile.mkdtemp(prefix="effstack-"))
    override, env_file = work / f"{args.shape}.yml", work / "empty.env"
    override.write_text(json.dumps(plan))
    env_file.write_text("")
    record = {"version": VERSION, "shape": args.shape, "plan": plan, "services": compose(
        str(env_file), str(override), "config", "--services").stdout.split()}
    try:
        compose(str(env_file), str(override), "up", "-d", "--no-build")
        deadline = time.time() + 300
        while time.time() < deadline:
            try:
                if call("/ready", timeout=5).get("status") in ("ok", "degraded", "initializing"):
                    break
            except Exception:
                pass
            time.sleep(5)
        time.sleep(args.settle)
        record["idle"] = memory()
        began = time.time()
        with ThreadPoolExecutor(4) as pool:
            jobs = [pool.submit(call, "/search-and-fetch",
                                {"query": q, "limit": 5, "fresh": True}) for q in QUERIES]
            jobs.append(pool.submit(call, "/fetch", {"url": PDF, "fresh": True}))
            outcomes = []
            for job in jobs:
                try:
                    job.result()
                    outcomes.append("ok")
                except Exception as error:
                    outcomes.append(type(error).__name__)
        record["burst"] = {"seconds": round(time.time() - began, 1), "outcomes": outcomes}
        record["after_burst"] = memory()
        time.sleep(300)
        record["after_300s"] = memory()
    finally:
        compose(str(env_file), str(override), "down", "-v", "--remove-orphans", check=False)
    name = f"{args.shape}-stack.json"
    (out / name).write_text(json.dumps(record, indent=1) + "\n")
    digest = hashlib.sha256((out / name).read_bytes()).hexdigest()
    with open(out / "SHA256SUMS", "a") as sums:
        sums.write(f"{digest}  {name}\n")
    print(json.dumps({k: record[k] for k in ("services", "idle", "burst", "after_300s")
                      if k in record}, indent=1))


if __name__ == "__main__":
    main()

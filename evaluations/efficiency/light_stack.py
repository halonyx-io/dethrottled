#!/usr/bin/env python3
"""Memory of a whole Light stack, freshly started: what a new install idles at.

Starts the repository's Compose file under a throwaway project with the override
Guided Setup writes for "Light" (built by guided.override itself), existing
images and empty volumes, and an empty env file so no local .env leaks in. It
records each container's memory once the stack is ready and quiet, again after a
small burst of reads, and removes the project, volumes included.

  python3 evaluations/efficiency/light_stack.py --out evaluations/efficiency/results/DATE-light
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
from dethrottled import guided  # noqa: E402

PROJECT, PORT = "dethrottled-efflight", 19192
VERSION = "1.11.3"
QUERIES = ["glacier mass balance measurement methods", "tcp keepalive linux tuning guide",
           "medieval bookbinding techniques overview"]
PDF = "https://arxiv.org/pdf/1706.03762v7"


def compose(env_file, override, *args, check=True):
    # Nothing from the caller's shell or a local .env may change the shape.
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("COMPOSE_", "DETHROTTLED_"))}
    env.update(DETHROTTLED_VERSION=VERSION, DETHROTTLED_PORT=str(PORT))
    return subprocess.run(["docker", "compose", "--env-file", env_file, "-p", PROJECT,
                           "-f", str(ROOT / "docker-compose.yml"), "-f", override, *args],
                          cwd=ROOT, env=env, capture_output=True, text=True, check=check)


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
    parser.add_argument("--version", default="1.11.3")
    parser.add_argument("--settle", type=int, default=180)
    args = parser.parse_args()
    VERSION = args.version
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    plan = guided.override(PROJECT, PORT, "default", 1, 2, False, False, None,
                           rerank_threads=4, shape="light", multilingual=False, tor=False)
    work = Path(tempfile.mkdtemp(prefix="efflight-"))
    override, env_file = work / "light.yml", work / "empty.env"
    override.write_text(json.dumps(plan))
    env_file.write_text("")
    record = {"version": VERSION, "plan": plan, "services": compose(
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
    (out / "light-stack.json").write_text(json.dumps(record, indent=1) + "\n")
    digest = hashlib.sha256((out / "light-stack.json").read_bytes()).hexdigest()
    (out / "SHA256SUMS").write_text(f"{digest}  light-stack.json\n")
    print(json.dumps({k: record[k] for k in ("services", "idle", "burst", "after_300s")
                      if k in record}, indent=1))


if __name__ == "__main__":
    main()

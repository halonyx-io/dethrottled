"""Search latency of two source trees, alternating, one fresh query each turn.

    python measure.py SRC_A SRC_B results.json

Each tree runs in its own process with its own empty data directory (no shared
search cache), inside the live API container so both use the same network,
SearXNG and browser worker. Queries alternate A, B, A, B... and no query is
asked twice, so neither side reads the other's warm cache. Times are the
wall-clock time of POST /search through the app, as a caller sees it.
"""
import json
import subprocess
import sys
import time

WORKER = r'''
import json, os, sys, time, tempfile
sys.path.insert(0, sys.argv[1])
os.environ["DETHROTTLED_DATA_DIR"] = tempfile.mkdtemp(prefix="lat-")
os.environ["DETHROTTLED_WAYMARKS"] = "0"
from fastapi.testclient import TestClient
from dethrottled import server, __version__
client = TestClient(server.app)
print(json.dumps({"ready": __version__}), flush=True)
for line in sys.stdin:
    profile, query = line.rstrip("\n").split("\t", 1)
    started = time.monotonic()
    response = client.post("/search", json={"query": query, "profile": profile})
    body = response.json() if response.status_code == 200 else {}
    rows = body if isinstance(body, list) else body.get("results", [])
    first = rows[0] if rows else {}
    print(json.dumps({"ms": int((time.monotonic() - started) * 1000),
                      "status": response.status_code, "rows": len(rows),
                      "engine_ms": first.get("search_elapsed_ms")}), flush=True)
'''

QUERIES = [
    ("fast", "kestrel nesting habits urban"), ("fast", "sourdough hydration ratio rye"),
    ("fast", "penang laksa history"), ("fast", "zigbee vs thread smart home"),
    ("fast", "tardigrade survival vacuum"), ("fast", "ferrofluid speaker cooling"),
    ("fast", "basalt fiber rebar strength"), ("fast", "otter tool use rocks"),
    ("fast", "sundial equation of time"), ("fast", "durian ripeness signs"),
    ("fast", "nftables set timeout syntax"), ("fast", "lichen air quality indicator"),
    ("fast", "bamboo scaffolding hong kong"), ("fast", "cuttlefish camouflage cells"),
    ("fast", "vinyl record warping fix"), ("fast", "rambutan tree pruning"),
    ("web", "how do heat pumps work in cold climates"),
    ("web", "rust borrow checker lifetimes explained"),
    ("web", "history of the strait of malacca trade"), ("web", "best way to store coffee beans"),
    ("web", "why is the dead sea so salty"), ("web", "postgres vacuum full vs autovacuum"),
    ("web", "how monsoon winds form"), ("web", "what is a bloom filter used for"),
    ("web", "origin of batik textile"), ("web", "how do solar inverters sync to grid"),
    ("web", "symptoms of dengue fever stages"), ("web", "how does tcp congestion control work"),
    ("web", "cameron highlands tea plantation history"), ("web", "what causes aurora colors"),
    ("web", "linux cgroups v2 memory limits"), ("web", "how are pearls cultured"),
]


def start(src):
    proc = subprocess.Popen([sys.executable, "-c", WORKER, src], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True, bufsize=1)
    ready = json.loads(proc.stdout.readline())
    return proc, ready["ready"]


def ask(proc, profile, query):
    proc.stdin.write("%s\t%s\n" % (profile, query))
    proc.stdin.flush()
    return json.loads(proc.stdout.readline())


a, version_a = start(sys.argv[1])
b, version_b = start(sys.argv[2])
rows = []
for index, (profile, query) in enumerate(QUERIES):
    proc, version = (a, version_a) if index % 2 == 0 else (b, version_b)
    row = {"version": version, "profile": profile, "query": query, **ask(proc, profile, query)}
    rows.append(row)
    print(json.dumps(row), flush=True)
    time.sleep(2)
for proc in (a, b):
    proc.stdin.close()
    proc.wait(timeout=30)
json.dump({"a": version_a, "b": version_b, "rows": rows}, open(sys.argv[3], "w"), indent=1)

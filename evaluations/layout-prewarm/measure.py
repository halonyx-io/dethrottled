"""Pre-warmed docling children against the previous worker (see README.md).

    python measure.py OLD_IMAGE NEW_IMAGE MODELS_VOLUME RESULTS_JSON [ROUNDS]

Starts two throwaway layout workers with the stack's limits (4 CPUs, 8 GiB),
each on its own copy of MODELS_VOLUME, on a network of their own; nothing is
published and the live stack is not touched. Jobs alternate between the two
workers (which one goes first alternates by round) so both see the same
machine at the same moment. Afterwards a third worker with a 45-second warm
window shows the spare expiring and the cold start that follows.

Needs Docker and PyMuPDF (the fixtures are built from the repo's PDFs).
"""
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import fitz

HERE = Path(__file__).resolve().parent
FIXTURES = HERE.parents[1] / "docs/benchmarks/2026-11-01-measured/fixtures"
TAG = f"layout-prewarm-{int(time.time())}"
LIMITS = ["--cpus", "4", "--memory", "8g", "--pids-limit", "256", "--init"]


def sh(*args, check=True):
    return subprocess.run(args, text=True, capture_output=True, check=check).stdout.strip()


def documents():
    ruled = (FIXTURES / "ruled-table.pdf").read_bytes()
    scanned = (FIXTURES / "scanned-table.pdf").read_bytes()
    six = fitz.open()
    for data in (scanned, ruled) * 3:
        six.insert_pdf(fitz.open(stream=data, filetype="pdf"), from_page=0, to_page=0)
    return {"ruled-1p": (ruled, 1), "scanned-1p": (scanned, 1),
            "mixed-6p": (six.tobytes(), 6)}


def start(name, image, volume, warm=None):
    env = [] if warm is None else ["-e", f"WORKER_WARM_SECONDS={warm}"]
    sh("docker", "run", "-d", "--name", name, "--network", TAG, *LIMITS, *env,
       "-e", "OMP_NUM_THREADS=4", "-v", f"{volume}:/models", image)
    ip = sh("docker", "inspect", "-f",
            "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", name)
    url = f"http://{ip}:19891"
    for _ in range(120):
        try:
            urllib.request.urlopen(url + "/ready", timeout=2)
            return url
        except OSError:
            time.sleep(1)
    raise SystemExit(f"{name} never became ready")


def memory(name):
    """cgroup memory now: total charged and anonymous (process) memory, MiB."""
    raw = sh("docker", "exec", name, "sh", "-c",
             "cat /sys/fs/cgroup/memory.current; grep '^anon ' /sys/fs/cgroup/memory.stat")
    current, anon = raw.split("\n")
    return {"current_mib": round(int(current) / 2**20),
            "anon_mib": round(int(anon.split()[1]) / 2**20)}


def convert(url, data, pages):
    request = urllib.request.Request(
        f"{url}/convert?page_start=1&page_end={pages}&ocr=true&ocr_language=eng",
        data=data, method="POST", headers={"Content-Type": "application/pdf"})
    started = time.monotonic()
    out = json.load(urllib.request.urlopen(request, timeout=200))
    return {"seconds": round(time.monotonic() - started, 2), "status": out["status"],
            "chars": len(out["text"]), "tables": out["tables_total"]}


def metrics(url):
    return json.load(urllib.request.urlopen(url + "/metrics", timeout=5))


def main():
    old_image, new_image, models, out_path = sys.argv[1:5]
    rounds = int(sys.argv[5]) if len(sys.argv) > 5 else 4
    docs = documents()
    volumes = [f"{TAG}-{side}" for side in ("old", "new", "expiry")]
    names = {"old": f"{TAG}-old", "new": f"{TAG}-new", "expiry": f"{TAG}-expiry"}
    sh("docker", "network", "create", TAG)
    try:
        for volume in volumes:
            sh("docker", "volume", "create", volume)
            sh("docker", "run", "--rm", "--network", "none", "--user", "0",
               "-v", f"{models}:/from:ro", "-v", f"{volume}:/to",
               "--entrypoint", "sh", new_image, "-c", "cp -a /from/. /to/")
        urls = {"old": start(names["old"], old_image, volumes[0]),
                "new": start(names["new"], new_image, volumes[1])}
        result = {"old_image": old_image, "new_image": new_image,
                  "old_image_id": sh("docker", "image", "inspect", "-f", "{{.Id}}", old_image),
                  "new_image_id": sh("docker", "image", "inspect", "-f", "{{.Id}}", new_image),
                  "host_cpus": int(sh("nproc")), "limits": LIMITS,
                  "idle_after_start": {side: memory(names[side]) for side in urls},
                  "jobs": []}
        for number in range(rounds):
            order = ["old", "new"] if number % 2 == 0 else ["new", "old"]
            for doc, (data, pages) in docs.items():
                for side in order:
                    row = {"round": number + 1, "doc": doc, "side": side,
                           **convert(urls[side], data, pages)}
                    time.sleep(10)  # a loaded spare is ready again ~7 s after a job
                    row["memory_10s_after"] = memory(names[side])
                    result["jobs"].append(row)
                    print(json.dumps(row), flush=True)
        result["metrics"] = {side: metrics(urls[side]) for side in urls}
        for side in urls:
            sh("docker", "rm", "-f", names[side])

        # A short warm window: the spare expires and the next job starts cold.
        url = start(names["expiry"], new_image, volumes[2], warm=45)
        data, pages = docs["ruled-1p"]
        expiry = {"warm_seconds": 45, "first_job": convert(url, data, pages)}
        time.sleep(10)
        expiry["memory_spare_waiting"] = memory(names["expiry"])
        expiry["second_job_warm"] = convert(url, data, pages)
        time.sleep(60)
        expiry["memory_after_expiry"] = memory(names["expiry"])
        expiry["metrics_after_expiry"] = metrics(url)
        expiry["job_after_expiry_cold"] = convert(url, data, pages)
        result["expiry"] = expiry
        print(json.dumps(expiry), flush=True)
        Path(out_path).write_text(json.dumps(result, indent=1) + "\n")
    finally:
        for name in names.values():
            sh("docker", "rm", "-f", name, check=False)
        for volume in volumes:
            sh("docker", "volume", "rm", "-f", volume, check=False)
        sh("docker", "network", "rm", TAG, check=False)


if __name__ == "__main__":
    main()

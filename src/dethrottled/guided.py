"""Guided Setup for the managed and checkout Compose stacks."""

import json
import os
import platform
import re
import shlex
import shutil
import sys
from collections import Counter
from pathlib import Path

GIB = 1024**3
PLAN_KEY = "x-dethrottled-guided"
DISK_GIB = {"default": 12, "media": 15}
# Lite (called Light before 1.14): the same API and MCP surface, without the optional
# background work. One definition for Guided Setup, `stack up --lite` and the
# docker-compose.lite.yml overlay (tests/test_stack.py keeps the three identical).
LITE_SETTINGS = {"DETHROTTLED_RERANK": "0", "DETHROTTLED_CORPUS_AUTOINDEX": "0",
                 "DETHROTTLED_MULTILINGUAL_CORPUS": "0", "DETHROTTLED_TOR": "0"}
SHAPES = {"lite", "full"}
# What each shape is, in the words Guided Setup, `stack up --help` and the docs use.
# Memory: the whole default stack, measured fresh on x86-64 and ARM64 (docs/REQUIREMENTS.md).
SHAPE_TEXT = {
    "lite": "Search, page reads with the browser, documents and OCR, research, crawls and "
            "batch jobs. No background corpus indexing, multilingual embeddings, reranker "
            "or Tor. Measured on 1.14.0: 1.0-1.3 GiB idle, 1.4-2.2 GiB after reads.",
    "full": "Everything in Lite, plus background corpus indexing with multilingual "
            "embeddings, search over Tor as a last fallback, and optional speech "
            "transcription. Measured on 1.14.0: 1.0-1.4 GiB idle, 2.2-3.4 GiB after reads.",
}


def shape_name(shape):
    """A saved plan's shape: "light", from plans saved before 1.14, is Lite."""
    return "lite" if shape == "light" else shape


_TIMEZONE = re.compile(r"[A-Za-z][A-Za-z0-9_+\-]*(?:/[A-Za-z0-9_+\-]+){0,2}")
_LANG = re.compile(r"[a-z]{2,3}(?:_[A-Z]{2})?(?:\.[A-Za-z0-9-]+)?")


def host_timezone():
    """The machine's IANA timezone, or None (the browser then reports UTC)."""
    candidates = [os.getenv("TZ", "").lstrip(":")]
    try:
        candidates.append(Path("/etc/timezone").read_text().strip())
    except OSError:
        pass
    try:
        target = os.readlink("/etc/localtime")
        candidates.append(target.split("zoneinfo/", 1)[1] if "zoneinfo/" in target else "")
    except OSError:
        pass
    return next((c for c in candidates if c and c != "UTC" and _TIMEZONE.fullmatch(c)), None)


def host_language():
    """The machine's language (e.g. en_GB.UTF-8), or None for C/POSIX/unset."""
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.getenv(name, "")
        if value and _LANG.fullmatch(value):
            return value
    return None


def browser_identity(machine):
    """What the browser should truthfully report about this machine (1.9.0)."""
    return {"timezone": machine.get("timezone") or "", "lang": machine.get("lang") or ""}


def gpu_devices(gpu):
    """Compose devices and groups for a detected GPU: render node, plus its card."""
    devices, groups = [gpu["path"]], [str(gpu["gid"])]
    if gpu.get("card"):
        devices.append(gpu["card"])
        if str(gpu["card_gid"]) not in groups:
            groups.append(str(gpu["card_gid"]))
    return {"devices": devices, "group_add": groups}


def automatic(engine, run):
    """Browser settings `stack up` applies without a saved plan (1.9.0).

    Only what is true of this machine and safe by default: its timezone and
    language, and an accessible GPU render node on a native Linux engine
    (DETHROTTLED_GPU=off opts out). Sizing choices stay with Guided Setup.
    """
    machine = inspect(engine, run)
    env = {}
    identity = browser_identity(machine)
    if identity["timezone"]:
        env["DETHROTTLED_BROWSER_TIMEZONE"] = identity["timezone"]
    if identity["lang"]:
        env["DETHROTTLED_BROWSER_LANG"] = identity["lang"]
    dnb = {"environment": env} if env else {}
    gpu = next((n for n in machine["gpu_nodes"] if n["accessible"]), None)
    if gpu and machine["native"] and os.getenv("DETHROTTLED_GPU", "auto") != "off":
        dnb.setdefault("environment", {})["DETHROTTLED_BROWSER_GRAPHICS"] = "auto"
        dnb.update(**gpu_devices(gpu))
    return dnb


def cpu_capacities(root, allowed):
    try:
        values = [int((root / f"cpu{cpu}" / "cpu_capacity").read_text()) for cpu in allowed]
    except (OSError, ValueError):
        return []
    return values if values and min(values) > 0 else []


def inspect(engine, run):
    endpoint = os.getenv("DOCKER_HOST")
    if not endpoint or os.getenv("DOCKER_CONTEXT"):
        try:
            endpoint = run(["docker", "context", "inspect", "--format",
                            "{{.Endpoints.docker.Host}}"]).strip()
        except RuntimeError:
            endpoint = ""
    native = (sys.platform.startswith("linux") and endpoint.startswith("unix://")
              and "desktop" not in (engine.get("OperatingSystem") or "").lower()
              and "microsoft" not in platform.release().lower())
    available, total, disk, nodes, capacities = None, None, None, [], []
    if native:
        try:
            capacities = cpu_capacities(Path("/sys/devices/system/cpu"),
                                        os.sched_getaffinity(0))
        except (AttributeError, OSError):
            pass
        try:
            values = {parts[0]: int(parts[1]) * 1024
                      for line in Path("/proc/meminfo").read_text().splitlines()
                      if (parts := line.split()) and parts[0] in {"MemTotal:", "MemAvailable:"}}
            total, available = values.get("MemTotal:"), values.get("MemAvailable:")
        except (OSError, ValueError):
            pass
        try:
            if root := engine.get("DockerRootDir"):
                disk = shutil.disk_usage(root).free
        except OSError:
            pass
        # Mesa needs the primary (card) node as well as the render node to use
        # the GPU under the browser's X display: with renderD128 alone Chrome
        # fell back to llvmpipe (1.9.0 install test).
        cards = []
        for card in sorted(Path("/dev/dri").glob("card*")):
            try:
                if card.is_char_device():
                    cards.append({"path": str(card), "gid": card.stat().st_gid})
            except OSError:
                continue
        for node in sorted(Path("/dev/dri").glob("renderD*")):
            try:
                if not node.is_char_device():
                    continue
                nodes.append({"path": str(node), "gid": node.stat().st_gid,
                              "accessible": os.access(node, os.R_OK | os.W_OK),
                              **({"card": cards[0]["path"], "card_gid": cards[0]["gid"]}
                                 if cards else {})})
            except OSError:
                continue
    return {"cpus": engine.get("NCPU"), "docker_ram": engine.get("MemTotal"),
            "host_ram": total, "available_ram": available, "disk_free": disk,
            "native": native, "gpu_nodes": nodes, "cpu_capacities": capacities,
            "timezone": host_timezone(), "lang": host_language()}


def recommend(machine, usage, shared_host, profile):
    cpus = machine["cpus"] or 1
    capacities = machine.get("cpu_capacities") or []
    equivalent = min(cpus, sum(capacities) / max(capacities)) if capacities else cpus
    ram = (machine["docker_ram"] or 0) / GIB
    strong = equivalent >= 8 and ram >= 12
    concurrency = 2 if strong and (usage != "one" or not shared_host) else 1
    if machine["available_ram"] is not None and machine["available_ram"] < 4 * GIB:
        concurrency = 1
    budget = min(4 if strong else 2, max(1, cpus // (4 if shared_host else 2)))
    if capacities:
        budget = min(budget, max(1, int(equivalent) // (2 if shared_host else 1)))
    threads = max(value for value in (1, 2, 4) if value <= budget)
    half = max(1, cpus // 2)
    return {"concurrency": concurrency, "threads": threads, "rerank_threads": half,
            # Off: a blind test found it no better than provider order (1.11.4).
            "ocr_threads": min(8, half), "rerank": False,
            "index": ram >= 6}


def override(project, port, profile, concurrency, threads, rerank, index, gpu, *,
             rerank_threads, ocr_threads=None, timezone="", lang="", network="native",
             shape=None, multilingual=None, tor=None):
    settings = {
        "DETHROTTLED_RENDER_CONCURRENCY": str(concurrency),
        "DETHROTTLED_RERANK": str(int(rerank)),
        "DETHROTTLED_RERANK_THREADS": str(rerank_threads),
        "DETHROTTLED_EMBED_THREADS": str(threads),
        "DETHROTTLED_CORPUS_AUTOINDEX": str(int(index)),
    }
    if ocr_threads is not None:
        settings["DETHROTTLED_OCR_THREADS"] = str(ocr_threads)
    # 1.11.4: written only when chosen, so plans saved earlier still load unchanged.
    if multilingual is not None:
        settings["DETHROTTLED_MULTILINGUAL_CORPUS"] = str(int(multilingual))
    if tor is not None:
        settings["DETHROTTLED_TOR"] = str(int(tor))
    browser = {"environment": {"DETHROTTLED_RENDER_CONCURRENCY": str(concurrency),
                               "DETHROTTLED_BROWSER_GRAPHICS": "auto" if gpu else "mesa",
                               "DETHROTTLED_BROWSER_NETWORK": network}}
    if timezone:
        browser["environment"]["DETHROTTLED_BROWSER_TIMEZONE"] = timezone
    if lang:
        browser["environment"]["DETHROTTLED_BROWSER_LANG"] = lang
    if gpu:
        browser.update(**gpu_devices(gpu))
    meta = {"version": 1, "project": project, "port": port, "profile": profile}
    if shape is not None:
        meta["shape"] = shape
    services = {
        "dethrottled": {"environment": settings},
        "dnb": browser,
        **{name: {"environment": {"OMP_NUM_THREADS": str(threads)}}
           for name in ("media-worker",)},
    }
    if tor is False:
        # Search over Tor is off, so its container is not started either. It is
        # behind a profile rather than removed: `--profile tor` brings it back.
        services["tor"] = {"profiles": ["tor"]}
    return {PLAN_KEY: meta, "services": services}


def load(path):
    plan = json.loads(path.read_text(encoding="utf-8"))
    meta = plan[PLAN_KEY]
    services = plan["services"]
    api = services["dethrottled"]["environment"]
    browser = services["dnb"]
    port, profile = meta["port"], meta["profile"]
    concurrency = int(api["DETHROTTLED_RENDER_CONCURRENCY"])
    threads = int(api["DETHROTTLED_EMBED_THREADS"])
    rerank_threads = int(api["DETHROTTLED_RERANK_THREADS"])
    ocr_threads = int(api["DETHROTTLED_OCR_THREADS"]) if "DETHROTTLED_OCR_THREADS" in api else None
    gpu = None
    if browser.get("devices"):
        devices, groups = browser["devices"], browser["group_add"]
        if (not 1 <= len(devices) <= 2 or not 1 <= len(groups) <= 2
                or not re.fullmatch(r"/dev/dri/renderD[0-9]+", devices[0])
                or (len(devices) == 2 and not re.fullmatch(r"/dev/dri/card[0-9]+", devices[1]))
                or not all(str(g).isdigit() for g in groups)):
            raise ValueError("Guided Setup can pass only an explicit DRM render node and card.")
        gpu = {"path": devices[0], "gid": int(groups[0])}
        if len(devices) == 2:
            gpu.update(card=devices[1], card_gid=int(groups[-1]))
    env = browser.get("environment", {})
    timezone = env.get("DETHROTTLED_BROWSER_TIMEZONE", "")
    lang = env.get("DETHROTTLED_BROWSER_LANG", "")
    network = env.get("DETHROTTLED_BROWSER_NETWORK", "native")
    if ((timezone and not _TIMEZONE.fullmatch(timezone)) or (lang and not _LANG.fullmatch(lang))
            or network not in {"native", "gate"}):
        raise ValueError("Guided Setup browser timezone, language or network lane is invalid.")
    if (type(port) is not int or not 1 <= port <= 65535 or profile not in DISK_GIB
            or not 1 <= concurrency <= 2 or not 1 <= threads <= 8 or rerank_threads < 1
            or (ocr_threads is not None and not 1 <= ocr_threads <= 8)):
        raise ValueError("Guided Setup port, profile, concurrency or thread count is invalid.")
    shape = meta.get("shape")
    if shape not in {None, "light", *SHAPES}:
        raise ValueError("Guided Setup shape must be lite or full.")
    flags = {}
    for key, name in (("DETHROTTLED_MULTILINGUAL_CORPUS", "multilingual"),
                      ("DETHROTTLED_TOR", "tor")):
        if key in api:
            if api[key] not in {"0", "1"}:
                raise ValueError(f"Guided Setup {key} must be 0 or 1.")
            flags[name] = api[key] == "1"
    expected = override(meta["project"], port, profile, concurrency, threads,
                        api["DETHROTTLED_RERANK"] == "1",
                        api["DETHROTTLED_CORPUS_AUTOINDEX"] == "1", gpu,
                        rerank_threads=rerank_threads, ocr_threads=ocr_threads,
                        timezone=timezone, lang=lang, network=network, shape=shape, **flags)
    if plan != expected:
        raise ValueError("Expected a Guided Setup override with matching service limits.")
    return expected


def choose(title, explanation, options, recommended, ask):
    print(f"\n{title}\n{explanation}")
    values = list(options)
    for number, (key, label) in enumerate(options.items(), 1):
        print(f"  {number}. {label}" + (" [recommended]" if key == recommended else ""))
    while True:
        value = ask("Choose a number or press Enter for the recommendation: ").strip()
        if not value:
            return recommended
        if value.isdecimal() and 1 <= int(value) <= len(values):
            return values[int(value) - 1]
        print("Choose one of the listed numbers.")


def run_guided(args, engine, previous, existing, run, check_port, ask=input):
    machine = inspect(engine, run)

    def gib(value):
        return f"{value / GIB:.1f} GiB" if value is not None else "unknown"

    print("Dethrottled Guided Setup")
    print(f"Docker: {machine['cpus'] or 'unknown'} logical CPUs, {gib(machine['docker_ram'])} RAM")
    groups = Counter(machine.get("cpu_capacities") or [])
    if len(groups) > 1:
        summary = ", ".join(f"{count} at {capacity}" for capacity, count in sorted(groups.items()))
        print(f"Linux reports mixed CPU capacity groups: {summary} (relative units). "
              "Recommendations account for this; CPU placement stays with the scheduler.")
    print(f"Host: {gib(machine['host_ram'])} RAM visible to OS, "
          f"{gib(machine['available_ram'])} currently available")
    print(f"Free on Docker filesystem: {gib(machine['disk_free'])}")
    print(f"Browser timezone: {machine.get('timezone') or 'UTC (none detected)'}; "
          f"language: {machine.get('lang') or 'browser default'}")
    print(f"GPU render nodes detected: {len(machine['gpu_nodes'])}; "
          f"accessible: {sum(node['accessible'] for node in machine['gpu_nodes'])}. "
          "Browser GPU use has not been probed.")
    if not machine["native"]:
        print("Host disk, RAM headroom and GPU access are unverified for this Docker endpoint.")
    if machine["available_ram"] is not None and machine["available_ram"] < 4 * GIB:
        print("Current RAM headroom is low. Consider waiting for other workloads before starting.")
    active = [c for c in existing if c.get("State", {}).get("Running")]
    if active:
        print(f"This Compose project has {len(active)} running containers. "
              "Saving a plan leaves them running. Applying it can recreate affected services.")

    def pick(title, explanation, options, recommended):
        return choose(title, explanation, options, recommended, ask)

    shape = pick("Lite or Full?",
                 f"Lite: {SHAPE_TEXT['lite']}\nFull: {SHAPE_TEXT['full']}\nThe API and MCP "
                 "tools are the same either way. `stack up --lite` or `--full` switches later; "
                 "nothing is migrated. Under 8 GiB of Docker memory, Lite is recommended.",
                 {"lite": "Lite", "full": "Full"},
                 shape_name(previous.get("guided", {}).get(PLAN_KEY, {}).get("shape"))
                 or ("lite" if (machine["docker_ram"] or 0) < 8 * GIB else "full"))
    usage = pick("How will you use Dethrottled?",
                 "More clients may benefit from parallel reads. Remote clients need authenticated "
                 "REST or MCP. This plan keeps the raw API on loopback.",
                 {"one": "One local agent or script", "local": "Several clients on this machine",
                  "remote": "Clients on other devices"}, "one")
    host = pick("Does this machine run other important workloads?",
                "Leave room for local models, other services or everyday desktop work.",
                {"shared": "Yes, leave headroom", "dedicated": "Mostly dedicated to Dethrottled"},
                "shared")
    if shape == "lite":
        profile = "default"
    else:
        profile = pick("Which readers do you need?",
                       "All profiles include web, browser, and the document readers "
                       "(PDF text and tables, OCR, Office, EPUB). Speech downloads its model "
                       "weights on first use.",
                       {"default": "Default", "media": "Add speech transcription",
                        },
                       args.profile or previous.get("profile", "default"))
    disk = machine["disk_free"]
    estimate = DISK_GIB[profile]
    print(f"Allow roughly {estimate} GiB free for a fresh {profile} stack. "
          "This is a planning estimate; cache and retained data vary.")
    if disk is not None and disk < estimate * GIB:
        print("The selected build may run out of disk. Free space or choose a smaller profile.")
    advice = recommend(machine, usage, host == "shared", profile)
    concurrency = pick("How many browser render jobs should run at once?",
                       "Extra slots help simultaneous clients when CPU and RAM allow. "
                       "A single slot queues overlapping renders.",
                       {1: "One render slot", 2: "Two render slots"}, advice["concurrency"])
    threads = pick("How many CPU threads for embeddings and optional workers?",
                   "Fewer threads leave CPU for other requests.",
                   {1: "One thread", 2: "Two threads", 4: "Four threads", 8: "Eight threads"},
                   advice["threads"])
    lite = shape == "lite"
    rerank = False if lite else pick(
        "Use the local search reranker?",
        "Ettin reorders search results two and three and adds local inference work and "
        "about 290 MB of memory. In a blind test it picked the better page no more often "
        "than the provider's own order did (evaluations/rerank-shortlist).",
        {True: "Enable Ettin", False: "Use provider ranking"}, advice["rerank"])
    rerank_threads = advice["rerank_threads"]
    if rerank:
        options = {n: f"{n} threads" for n in sorted({1, 2, 4, 8, rerank_threads})
                   if n <= (machine["cpus"] or 1)}
        rerank_threads = pick("How many CPU threads for the reranker?",
                              "Half the logical CPUs visible to Docker is the starting point.",
                              options, rerank_threads)
    ocr_threads = pick("How many CPU threads per API-side OCR process?",
                       "Half the visible CPUs, up to eight, leaves room for overlapping work.",
                       {n: f"{n} threads" for n in sorted({1, 2, 4, 8, advice["ocr_threads"]})
                        if n <= (machine["cpus"] or 1)}, advice["ocr_threads"])
    index = False if lite else pick(
        "Automatically add eligible public reads to the corpus?",
        "This adds background indexing after reads. Turning it off preserves the existing "
        "corpus and its normal retention policy.",
        {True: "Index eligible reads", False: "Pause automatic indexing"}, advice["index"])
    multilingual = False if lite else pick(
        "Index the corpus with multilingual E5 as well as English MiniLM?",
        "E5 found far more answers in testing, across languages too (evaluations/corpus-v2). "
        "It roughly triples indexing work and adds a 465 MB model.",
        {True: "MiniLM and E5", False: "MiniLM only"}, True)
    tor = False if lite else pick(
        "Keep search over Tor as a last fallback?",
        "It is used only when every direct search route fails; its container idles at about "
        "50 MB.", {True: "Keep the Tor fallback", False: "No Tor"}, True)
    gpu = next((node for node in machine["gpu_nodes"] if node["accessible"]), None)
    if gpu and pick("Use the GPU for the browser?",
                    "Chrome reports the real GPU instead of a software renderer and used about a "
                    "third of the CPU per page in testing. Hardware use is verified when the "
                    "browser worker starts; software rendering remains the fallback.",
                    {"gpu": f"Use {gpu['path']}", "software": "Software"}, "gpu") != "gpu":
        gpu = None
    network = pick("How should the browser reach websites?",
                   "Native: public pages connect directly (HTTP/3 included); each browser runs "
                   "as its own user, confined by a kernel firewall the worker loads at start, "
                   "which needs Docker to grant it NET_ADMIN. If that is refused the worker "
                   "will not start. Gate: every page through the worker's proxy, as before "
                   "1.9.0; no firewall and no extra permission.",
                   {"native": "Native", "gate": "Gate"}, "native")
    identity = browser_identity(machine)
    port = args.port or previous.get("port", 8787)
    if machine["native"]:
        while not any(binding.get("HostPort") == str(port)
                      for c in active if c["Config"]["Labels"]["com.docker.compose.service"]
                      == "dethrottled"
                      for binding in c["NetworkSettings"]["Ports"].get("8787/tcp") or []):
            try:
                check_port(port)
                break
            except RuntimeError:
                print(f"Loopback port {port} is already in use.")
                value = ask("Choose another port: ").strip()
                if value.isdecimal() and 1 <= int(value) <= 65535:
                    port = int(value)
    plan = override(args.project, port, profile, concurrency, threads, rerank, index, gpu,
                    rerank_threads=rerank_threads, ocr_threads=ocr_threads,
                    network=network, shape=shape, multilingual=multilingual, tor=tor,
                    **identity)
    left_out = [name for name, on in (("background corpus indexing", index),
                                      ("multilingual E5", multilingual),
                                      ("the reranker", rerank), ("Tor", tor)) if not on]
    print(f"\nPlan: {shape.capitalize()}, "
          f"{'speech included' if profile == 'media' else 'no speech'}, "
          f"{concurrency} render slot{'s' if concurrency > 1 else ''}, "
          f"{threads} embedding thread{'s' if threads > 1 else ''}, "
          f"{ocr_threads} OCR threads, {network} browser network, "
          f"{'GPU' if gpu else 'software'} rendering, port {port}.")
    if left_out:
        print("Left out: " + ", ".join(left_out) + ".")
    output = args.output or Path("dethrottled.guided.json")
    if ask(f"Save the plan to {output}? [y/N] ").strip().lower() not in {"y", "yes"}:
        print("No configuration saved.")
        return 0
    if output.exists() and ask(f"{output} exists. Replace it? [y/N] ").strip().lower() not in {
            "y", "yes"}:
        print("No configuration saved; choose another file with --output.")
        return 0
    with output.open("w", encoding="utf-8") as stream:
        json.dump(plan, stream, indent=2)
        stream.write("\n")
    print(f"Saved. The managed stack applies it with: dethrottled stack up --config "
          f"{shlex.quote(str(output))}")
    print("From a GitHub checkout, using a POSIX shell:")
    profiles = f" --profile {profile}" if profile != "default" else ""
    print(f"DETHROTTLED_BIND=127.0.0.1 DETHROTTLED_PORT={port} docker compose -p {args.project}"
          f" -f docker-compose.yml -f {shlex.quote(str(output.resolve()))}{profiles} up -d")
    if usage == "remote":
        print("Set up authenticated REST/MCP separately using docs/PUBLIC-ACCESS.md.")
    if ask("Start the managed stack with this plan now? [y/N] ").strip().lower() in {"y", "yes"}:
        args.start_config = output
    return 0

"""Release audit: what the docs and the tree claim, checked against the code and the wire.

    python scripts/release_audit.py                    # offline checks (CI runs these)
    python scripts/release_audit.py --candidate 1.2.3  # before a release: start the built
                                                      # API and adapter images beside a
                                                      # running stack, record every shape
                                                      # (API, MCP, REST, rare states), check
    python scripts/release_audit.py --api http://127.0.0.1:8787
                                                      # after a deploy: check the service
    python scripts/release_audit.py --published 1.2.3 --api http://127.0.0.1:8787 \
        --adapter http://127.0.0.1:18184 --skill-copy PATH
                                                      # after publishing and deploying:
                                                      # every published artifact

--published is the last step of a release, and the release is not done until it
reports 0. It checks what no checkout can: the GitHub release and its tag, PyPI,
the MCP registry, every GHCR image (public, the platforms release.yml publishes,
attested), the README on main, the link card uploaded to GitHub, the product
page, the deployed API and adapters, and each copy of the skill an agent keeps.

Every check fails; none warns. A finding is fixed in the code or the docs, not
listed somewhere as known. The checks exist because each class of mistake below
reached a published release once:

- versions: every place the version is restated says the package version, the
  changelog has the release.
- settings: every DETHROTTLED_* name the product code reads has a row in
  docs/CONFIGURATION.md, and every row there names a setting the code still
  reads. (1.11.2 shipped with 95 undocumented settings and one that did nothing.)
- worker fields: /v2/status passes on every metric the workers report, except
  those deliberately private. (1.11.2 dropped the layout worker's new
  warm-window counters, and the browser worker's network lane, at the API.)
- documented fields: every response field a current guide names in backticks,
  such as `discovery.providers.web.status`, exists in a recorded response.
  (1.11.2 documented `per_source.web` and `browser_search.status`, which are
  not in any response.) The shapes come from the built candidate, recorded
  with --candidate into tests/fixtures/wire-shapes.json: field names only,
  never values.

Exit status 1 when anything fails, with every finding listed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHAPES = ROOT / "tests/fixtures/wire-shapes.json"

# Product code: what ships and runs. The dated experiment harnesses under
# experiments/dnb (phase*_check.py and the like) set variables for their own
# test runs and are not product settings.
PRODUCT = re.compile(
    r"^(src/dethrottled|workers|docling-worker|media-worker|format-worker|adapters"
    r"|browser-search|docker)/.*\.(py|sh)$"
    r"|^experiments/dnb/(?!phase)[^/]*\.(py|sh)$"
    r"|^docker-compose[^/]*\.yml$|^(.*/)?Dockerfile[^/]*$")
SETTING = re.compile(r"\bDETHROTTLED_[A-Z0-9]+(?:_[A-Z0-9]+)*\b")
# Release notes name settings, including removed ones; they read none.
NOT_CODE = {"src/dethrottled/changelog.py"}

# Current guides: what a reader takes as present behaviour. Generated references
# are checked by docs_reference.py; dated reports and plans keep what was true.
GUIDES = ["README.md", "SKILL-dethrottled.md", "AGENTS.md"]
NOT_GUIDES = {"docs/CHANGELOG.md", "docs/HTTP-REFERENCE.md", "docs/MCP-REFERENCE.md",
              "docs/DOCUMENTATION-INVENTORY.md"}
FIELD = re.compile(r"`([a-z_][a-z0-9_]*(?:\[\])?(?:\.[a-z_][a-z0-9_]*(?:\[\])?)+)(?:[:=][^`]*)?`")
# A dotted name that is a file, a host or a Python name is not a response field.
NOT_A_FIELD_SUFFIX = {
    "md", "py", "yml", "yaml", "json", "jsonl", "txt", "sh", "toml", "html", "pdf",
    "svg", "png", "onnx", "key", "pem", "pub", "sqlite", "whl", "gz", "csv", "env", "lan",
    "io", "com", "org", "net", "dev", "example", "local", "internal", "invalid",
}


def tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True,
                         check=True).stdout
    return [line for line in out.splitlines() if line]


def _strip_comments(path: str, text: str) -> str:
    if path.endswith((".py", ".sh", ".yml")) or "Dockerfile" in path:
        return "\n".join(re.sub(r"(^|\s)#.*$", "", line) for line in text.splitlines())
    return text


# ── versions ─────────────────────────────────────────────────────────────────
def check_versions() -> list[str]:
    sys.path.insert(0, str(ROOT / "src"))
    from dethrottled import __version__ as version
    from dethrottled.changelog import RELEASES
    problems = []
    pyproject = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(),
                          re.M)
    if not pyproject or pyproject[1] != version:
        problems.append(f"pyproject.toml version is not {version}")
    if f"This checkout is **{version}**" not in (ROOT / "README.md").read_text():
        problems.append(f"README.md does not say 'This checkout is **{version}**'")
    for path in sorted(ROOT.glob("docker-compose*.yml")):
        for found in re.findall(r"\$\{DETHROTTLED_VERSION:-([^}]+)\}", path.read_text()):
            if found != version:
                problems.append(f"{path.name}: image default {found}, not {version}")
    registry = json.loads((ROOT / "server.json").read_text())
    for where, found in [("version", registry.get("version"))] + [
            (f"packages[{i}].version", p.get("version"))
            for i, p in enumerate(registry.get("packages", []))]:
        if found != version:
            problems.append(f"server.json {where} is {found}, not {version}")
    if f"mcp-name: {registry.get('name')}" not in (ROOT / "README.md").read_text():
        problems.append(f"README.md lacks 'mcp-name: {registry.get('name')}', which the "
                        "MCP registry needs to verify the PyPI package")
    if not RELEASES or RELEASES[0]["version"] != version:
        problems.append(f"src/dethrottled/changelog.py: newest release is not {version}")
    if f"## {version} (" not in (ROOT / "docs/CHANGELOG.md").read_text():
        problems.append(f"docs/CHANGELOG.md has no {version} section "
                        "(run python scripts/docs_reference.py)")
    return problems


# ── settings ─────────────────────────────────────────────────────────────────
SKILL = "SKILL-dethrottled.md"
# The 1.11 tool names merged away in 1.12: the skill must never offer them as tools.
REMOVED_TOOLS = {
    "read_document", "inspect_document", "view_document_image", "document_status",
    "start_fetch_job", "read_fetch_job", "cancel_fetch_job", "resume_fetch_job",
    "extract_with_links", "capabilities", "status", "ready", "stats", "corpus_stats",
}


def check_skill() -> list[str]:
    """The skill agents load must have been reviewed for this release, and name the tools
    this release serves. bump_version.py leaves its `Reviewed for:` line alone on
    purpose: a person (or agent) has to read the skill against the release and move it."""
    sys.path.insert(0, str(ROOT / "src"))
    sys.path.insert(0, str(ROOT / "scripts"))
    from mcp_tool_cost import registered_tools

    from dethrottled import __version__ as version
    text = (ROOT / SKILL).read_text()
    problems = []
    reviewed = re.search(r"^Reviewed for: (\S+)$", text, re.M)
    if not reviewed:
        problems.append(f"{SKILL} has no 'Reviewed for: X.Y.Z' line")
    elif reviewed[1] != version:
        problems.append(f"{SKILL} was reviewed for {reviewed[1]}, not {version}: read it "
                        "against this release's changes, then move the line")
    served = {tool["name"] for tool in registered_tools("full")["tools"]}
    for name in sorted(served):
        if f"`{name}`" not in text:
            problems.append(f"{SKILL} never names the MCP tool `{name}`")
    for number, line in enumerate(text.splitlines(), 1):
        # capabilities, status, ready and stats are also field and section names: they
        # count as a tool only where a table cell starts with one, or beside "tool".
        cells = [c.strip() for c in line.split("|")[1:3]] if line.startswith("|") else []
        for name in sorted(REMOVED_TOOLS - served):
            tick = f"`{name}`"
            as_tool = (("_" in name and tick in line)
                       or any(cell.startswith(tick) for cell in cells)
                       or re.search(rf"{re.escape(tick)} tool|tool {re.escape(tick)}", line))
            if as_tool:
                problems.append(f"{SKILL}:{number} names `{name}`, an MCP tool removed in 1.12")
    return problems


def code_settings(files: list[str]) -> dict[str, str]:
    found = {}
    for path in files:
        if not PRODUCT.search(path) or path in NOT_CODE:
            continue
        try:
            text = _strip_comments(path, (ROOT / path).read_text(encoding="utf-8"))
        except (UnicodeDecodeError, FileNotFoundError):
            continue
        for name in SETTING.findall(text):
            found.setdefault(name, path)
    return found


def documented_settings() -> set[str]:
    rows = set()
    for line in (ROOT / "docs/CONFIGURATION.md").read_text().splitlines():
        if line.startswith("| `DETHROTTLED_"):
            first = line.split("|")[1]
            rows.update(SETTING.findall(first))
    return rows


def check_settings(files: list[str]) -> list[str]:
    in_code = code_settings(files)
    configuration = (ROOT / "docs/CONFIGURATION.md").read_text()
    rows = documented_settings()
    problems = [f"{name} is read by {path} but has no row in docs/CONFIGURATION.md"
                for name, path in sorted(in_code.items())
                if name not in rows and f"`{name}`" not in configuration]
    problems += [f"docs/CONFIGURATION.md documents {name}, which no product code reads"
                 for name in sorted(rows - set(in_code))
                 # A pattern row such as DETHROTTLED_<PROVIDER>_API_KEYS names
                 # settings built at run time; its concrete names are checked.
                 if "<" not in name]
    return problems


# ── worker fields ────────────────────────────────────────────────────────────
def check_worker_fields() -> list[str]:
    sys.path.insert(0, str(ROOT / "src"))
    sys.path.insert(0, str(ROOT))
    from dethrottled.workers import PRIVATE_METRICS, WORKER_METRICS
    from workers.runtime import Runner
    reported = set()
    reported |= set(Runner(str(ROOT / "workers/runtime.py"), timeout=1).metrics())
    problems = [f"workers report metric {name!r}, which /v2/status drops "
                "(add it to WORKER_METRICS, or PRIVATE_METRICS if it must not leave)"
                for name in sorted(reported - WORKER_METRICS - PRIVATE_METRICS)]
    problems += [f"WORKER_METRICS lists {name!r}, which no worker reports"
                 for name in sorted(WORKER_METRICS - reported)]
    return problems


# ── documented fields ────────────────────────────────────────────────────────
def guides(files: list[str]) -> list[str]:
    return GUIDES + [f for f in files if f.startswith("docs/") and f.count("/") == 1
                     and f.endswith(".md") and f not in NOT_GUIDES]


def _python_name(path: str) -> bool:
    """`dethrottled.urls` or `extract.rendered_text`: a module and a name it defines."""
    parts = path.replace("[]", "").split(".")
    if parts[0] == "dethrottled":
        return True
    if not (ROOT / "src/dethrottled" / f"{parts[0]}.py").exists():
        return False
    sys.path.insert(0, str(ROOT / "src"))
    import importlib
    try:
        module = importlib.import_module("dethrottled." + parts[0])
    except Exception:
        return False
    return hasattr(module, parts[1])


def documented_fields(files: list[str]) -> dict[str, str]:
    found = {}
    for guide in guides(files):
        for path in FIELD.findall((ROOT / guide).read_text(encoding="utf-8")):
            if path.rsplit(".", 1)[-1].replace("[]", "") in NOT_A_FIELD_SUFFIX:
                continue
            if _python_name(path):
                continue
            found.setdefault(path, guide)
    return found


def _norm(path: str) -> str:
    return path.replace("[]", "")


def known_paths(shapes: dict) -> set[str]:
    """Every recorded path, and every tail of it, so a guide may name a field
    from any level it is talking about (`providers.web` inside `discovery`)."""
    known = set()
    for name, paths in shapes.get("responses", {}).items():
        # A guide may also name a field through its response
        # (`capabilities.request_contracts`, `initialize.instructions`).
        label = name.split("__")[0]
        for path in paths:
            for parts in (_norm(path).split("."), [label, *_norm(path).split(".")]):
                for start in range(len(parts)):
                    for end in range(start + 1, len(parts) + 1):
                        known.add(".".join(parts[start:end]))
    return known


def check_documented_fields(files: list[str], shapes: dict) -> list[str]:
    known = known_paths(shapes)
    return [f"{guide} names `{path}`, which is in no recorded response "
            f"({SHAPES.relative_to(ROOT)})"
            for path, guide in sorted(documented_fields(files).items())
            if _norm(path) not in known]


# ── live recording ───────────────────────────────────────────────────────────
def shape(value, prefix="") -> set[str]:
    paths = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", key):
                continue
            path = f"{prefix}.{key}" if prefix else key
            paths.add(path)
            paths |= shape(item, path)
    elif isinstance(value, list):
        for item in value[:50]:
            paths |= shape(item, prefix + "[]")
    return paths


def _call(api: str, method: str, path: str, body=None, timeout=180):
    request = urllib.request.Request(
        api.rstrip("/") + path, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        return json.loads(error.read() or b"{}")


# Each call names the response it shapes. Reads use public, durable pages.
CALLS = [
    ("health", "GET", "/health", None),
    ("ready", "GET", "/ready", None),
    ("status", "GET", "/v2/status", None),
    ("capabilities", "GET", "/v2/capabilities", None),
    ("changelog", "GET", "/v2/changelog?since=1.9.8", None),
    ("corpus_stats", "GET", "/corpus/stats", None),
    ("stats", "GET", "/stats", None),
    ("search", "POST", "/v2/search", {"query": "python dataclasses tutorial", "limit": 10}),
    ("search_news", "POST", "/v2/search", {"query": "technology", "profile": "news",
                                           "limit": 5}),
    ("search_academic", "POST", "/v2/search", {"query": "transformer attention",
                                               "profile": "academic", "limit": 5}),
    ("fetch", "POST", "/fetch", {"url": "https://docs.python.org/3/library/dataclasses.html",
                                 "max_chars": 2000}),
    ("fetch_focus", "POST", "/fetch", {"url": "https://sqlite.org/wal.html",
                                       "focus": "checkpoint", "max_chars": 600}),
    ("fetch_rendered", "POST", "/fetch", {"url": "https://quotes.toscrape.com/js/",
                                          "render": "always", "max_chars": 600}),
    ("fetch_tuned", "POST", "/fetch", {"url": "https://example.com/", "render": "never",
                                       "render_delay": 2}),
    ("fetch_pdf", "POST", "/fetch", {"url": "https://arxiv.org/pdf/1706.03762v7",
                                     "max_chars": 2000}),
    # Timed captions, concise: the trimmed cue list and its omitted count.
    ("fetch_captions", "POST", "/fetch", {"url": "https://www.youtube.com/watch?v=zjkBMFhNj_g",
                                          "max_chars": 500, "response_format": "concise"}),
    ("fetch_missing", "POST", "/fetch", {"url": "https://example.com/no-such-page-zz9",
                                         "max_chars": 200}),
    ("fetch_unreachable", "POST", "/fetch", {"url": "https://no-such-host.invalid/",
                                             "max_chars": 200}),
    ("research", "POST", "/research", {"question": "How does SQLite write-ahead logging work?",
                                       "max_sources": 3, "max_ms": 20000}),
    ("fetch_fields", "POST", "/fetch", {"url": "https://example.com/", "selectors": {
        "heading": {"selector": "h1"}, "absent": {"selector": "#no-such-element"}}}),
    ("site_map", "POST", "/site/crawl", {"urls": ["https://docs.python.org/3/library/"],
                                         "mode": "map", "max_pages": 5,
                                         "max_discovery_requests": 2, "render": "never"}),
    ("site_crawl", "POST", "/site/crawl", {"urls": ["https://example.com/"], "max_pages": 2,
                                           "render": "never"}),
    ("drive", "POST", "/drive", {"url": "https://example.com/", "allowed_hosts": ["example.com"],
                                 "steps": [{"action": "snapshot", "limit": 5}]}),
    # Last, so the reads above have been admitted to the corpus.
    ("corpus_search", "GET", "/corpus/search?q=dataclass&mode=lexical", None),
]


def record(api: str) -> dict:
    responses = {}
    for name, method, path, body in CALLS:
        result = _call(api, method, path, body)
        responses[name] = sorted(shape(result))
        print(f"recorded {name}: {len(responses[name])} paths", file=sys.stderr)
    fetched = _call(api, "POST", "/fetch", {"url": "https://arxiv.org/pdf/1706.03762v7",
                                            "max_chars": 500})
    document = (fetched[0] if isinstance(fetched, list) and fetched else {}).get("document_id")
    if document:
        result = _call(api, "GET", f"/documents/{document}?offset=0&limit=500")
        responses["document"] = sorted(shape(result))
    health = _call(api, "GET", "/health")
    return {"recorded_from_version": health.get("version"), "responses": responses}


# ── states a live server shows rarely: the real routes, with only the network stubbed ──
# Brave's onion as served on 25 Nov 2026 (tests/test_tor_door.py): links hidden
# behind /go/v1/, the address shown in the result, a relative date in the snippet.
_BRAVE_ONION = "<html>" + "".join(
    f'<div class="snippet" data-type="web"><a href="/go/v1/AUimC7xZ">'
    f'<cite class="snippet-url"><!--[0-->https://<!--]-->{host}</cite>'
    f'<div class="title search-snippet-title">PostgreSQL autovacuum tuning {i}</div></a>'
    f'<div class="generic-snippet"><div class="content"><span>3 days ago -</span>'
    f' How to tune autovacuum in PostgreSQL.</div></div></div>'
    for i, host in enumerate(["example.org", "example.com"])) + "</html>"


def record_scenarios() -> dict:
    import os
    import tempfile
    import threading
    os.environ.update(DETHROTTLED_DATA_DIR=tempfile.mkdtemp(prefix="release-audit-"),
                      DETHROTTLED_TOR="1", DETHROTTLED_TOR_SOCKS="tor:9050")
    os.environ.pop("DETHROTTLED_TOR_CONTROL", None)
    sys.path.insert(0, str(ROOT / "src"))
    from fastapi.testclient import TestClient

    from dethrottled import discovery, search, server, tor

    class Page:
        def __init__(self, text):
            self.text, self.status_code, self.headers = text, 200, {}

    saved = {(m, n): getattr(m, n) for m, n in [
        (search, "web_search"), (search, "searxng"), (search, "CHAIN_PATIENCE_SECONDS"),
        (discovery, "mwmbl_search"), (discovery, "door_search"), (tor, "_get"),
        (server, "_queue_corpus")]}
    responses = {}
    try:
        server._queue_corpus = lambda *a, **k: None
        discovery.mwmbl_search = lambda *a, **k: []
        discovery.door_search = lambda *a, **k: []
        client = TestClient(server.app)

        # Every door refused but Brave's onion: inferred addresses, relative dates.
        pages = {"ddg-onion": Page("<html><table></table></html>"),
                 "brave-onion": Page(_BRAVE_ONION)}
        tor._get = lambda name, query, timeout, *, enough=10, circuit="": pages[name]
        search.web_search = lambda query, *a, **k: tor.search(query, attempts=[])
        search.searxng = lambda *a, **k: []
        result = client.post("/v2/search", json={"query": "postgresql autovacuum tuning",
                                                 "limit": 5}).json()
        responses["search__brave_onion"] = sorted(shape(result))

        # A web chain still out when another engine has answered: capped.
        release = threading.Event()
        search.web_search = lambda *a, **k: release.wait(10) and []
        search.searxng = lambda *a, **k: [{"url": "https://example.net/s", "engine": "yandex",
                                           "title": "PostgreSQL autovacuum from Yandex"}]
        search.CHAIN_PATIENCE_SECONDS = 0.3
        result = client.post("/v2/search", json={"query": "postgresql vacuum capped",
                                                 "limit": 5}).json()
        release.set()
        responses["search__capped_chain"] = sorted(shape(result))
        responses["corpus_search__indexed"] = record_corpus_scenario(client)
    finally:
        for (module, name), value in saved.items():
            setattr(module, name, value)
    for name, paths in responses.items():
        print(f"recorded {name}: {len(paths)} paths", file=sys.stderr)
    return responses


def record_corpus_scenario(client) -> list[str]:
    """Exercise retained extraction provenance even when live sources are unavailable."""
    from contextlib import ExitStack
    from tempfile import TemporaryDirectory
    from unittest.mock import patch

    from dethrottled import server
    from dethrottled.corpus_v2 import CorpusV2
    from dethrottled.evidence import Documents

    with TemporaryDirectory(prefix="release-corpus-") as path, ExitStack() as connections:
        root = Path(path)
        documents = Documents(root / "evidence.sqlite")
        connections.callback(documents.db.close)
        corpus = CorpusV2(root / "corpus.sqlite", documents=documents)
        connections.callback(corpus.db.close)
        text = "The audit fixture describes dataclass decorator semantics. " * 20
        admitted = corpus.enqueue("https://example.org/release-corpus", "Audit fixture", text, {
            "corpus_visibility": "public",
            "extraction": {"method": "html", "completeness": {
                "status": "suspected_incomplete", "assessment": "structural_samples",
                "sampled_anchors": 12, "missing_samples": 3,
            }},
        })
        with (patch.object(corpus, "_token_chunks", side_effect=FileNotFoundError),
              patch.object(server, "shared_corpus", return_value=corpus)):
            if not admitted["accepted"] or not corpus.run_one():
                raise ValueError("release corpus fixture was not indexed")
            result = client.get("/corpus/search", params={
                "q": "dataclass decorator", "mode": "lexical",
            }).json()
        if not result.get("results"):
            raise ValueError("release corpus fixture returned no search hits")
        return sorted(shape(result))


# ── MCP and REST, through the adapters ───────────────────────────────────────
def _mcp(url, token, payload, session=None):
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
               "Accept": "application/json, text/event-stream"}
    if session:
        headers["mcp-session-id"] = session
    request = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            body, session = response.read().decode(), response.headers.get("mcp-session-id")
    except urllib.error.HTTPError as error:
        body, session = error.read().decode(), session
    messages = [json.loads(line[5:]) for line in body.splitlines() if line.startswith("data:")]
    if not messages and body.strip().startswith("{"):
        messages = [json.loads(body)]
    return (messages[-1] if messages else {}), session


def record_adapters(mcp: str, rest: str, token: str) -> dict:
    responses = {}
    init, session = _mcp(mcp, token, {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "release-audit", "version": "1"}}})
    responses["initialize"] = sorted(shape(init.get("result", {})))
    _mcp(mcp, token, {"jsonrpc": "2.0", "method": "notifications/initialized"}, session)
    called, _ = _mcp(mcp, token, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
        "name": "fetch", "arguments": {"url": "https://example.com/"}}}, session)
    responses["mcp_tool_call"] = sorted(shape(called.get("result", {})))
    drive = {"url": "https://example.com/", "steps": [{"action": "title"}],
             "screenshot": "always", "close_session": True}
    called, _ = _mcp(mcp, token, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
        "name": "drive", "arguments": drive}}, session)
    result = called.get("result", {})
    images = [item for item in result.get("content", []) if item.get("type") == "image"]
    if result.get("isError") or not images:
        detail = called.get("error") or result.get("content", [])
        raise ValueError(f"candidate MCP drive returned no screenshot: {str(detail)[:500]}")
    responses["mcp_drive"] = sorted(shape(result))
    # The candidate adapter allows few calls a minute, so admission refuses one.
    for number in range(4, 16):
        refused, _ = _mcp(mcp, token, {"jsonrpc": "2.0", "id": number, "method": "tools/call",
                                       "params": {"name": "server_info", "arguments": {}}},
                          session)
        if "error" in refused:
            responses["mcp_error"] = sorted(shape(refused))
            break
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    for name, path, body in [("rest_fetch", "/fetch", {"urls": ["https://example.com/"]}),
                             ("rest_drive", "/drive", drive),
                             ("rest_refused", "/fetch", {"url": "http://127.0.0.1/"})]:
        request = urllib.request.Request(rest.rstrip("/") + path, headers=headers,
                                         data=json.dumps(body).encode())
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                value = json.loads(response.read())
                if name == "rest_refused":
                    raise ValueError("candidate REST accepted a private target")
        except urllib.error.HTTPError as error:
            value = json.loads(error.read() or b"{}")
            if name != "rest_refused" or error.code != 400:
                raise ValueError(f"candidate {name} returned HTTP {error.code}: {value}") from error
        if name == "rest_fetch" and not isinstance(value, list):
            raise ValueError("candidate REST fetch returned no results envelope")
        if name == "rest_drive" and not value.get("screenshot_b64"):
            raise ValueError("candidate REST drive returned no screenshot")
        responses[name] = sorted(shape(value))
    for name, paths in responses.items():
        print(f"recorded {name}: {len(paths)} paths", file=sys.stderr)
    return responses


def candidate_image(name: str, version: str) -> str:
    """The name Compose gives image `name` (api, adapters, ...) at `version`.

    Asked of Compose itself, so it resolves exactly as the candidate's build did,
    including a checkout `.env` that sets DETHROTTLED_IMAGE_REGISTRY.
    """
    result = subprocess.run(
        ["docker", "compose", "-f", str(ROOT / "docker-compose.yml"),
         "-f", str(ROOT / "docker-compose.agents.yml"), "--profile", "public",
         "config", "--images"],
        capture_output=True, text=True, cwd=ROOT,
        env={**os.environ, "DETHROTTLED_VERSION": version})
    for image in result.stdout.split():
        if image.rsplit("/", 1)[-1] == f"dethrottled-{name}:{version}":
            return image
    raise SystemExit(f"docker compose names no dethrottled-{name}:{version} image: "
                     f"{(result.stderr or result.stdout).strip()[-300:]}")


def check_images(version: str) -> list[str]:
    """Run, offline, the same self-checks CI runs on the built images: the API
    image's own verifier (pins, `pip check`, models, readers), its packaged
    documentation checks, and `pip check` in the adapters image. A candidate
    that passes everything else can still ship an image that fails these."""
    problems = []
    api, adapters = candidate_image("api", version), candidate_image("adapters", version)
    for image, command in ((api, ["python", "/app/verify_image.py"]),
                           (api, ["python", "/app/scripts/docs_reference.py", "--check"]),
                           (api, ["python", "/app/scripts/check_docs.py"]),
                           (adapters, ["python", "-m", "pip", "check"])):
        result = subprocess.run(["docker", "run", "--rm", "--network", "none",
                                 "--entrypoint", command[0], image, *command[1:]],
                                capture_output=True, text=True)
        print(f"image check {image} {command[-1]}: exit {result.returncode}", file=sys.stderr)
        if result.returncode:
            lines = [line.strip() for line in (result.stdout + result.stderr).splitlines()
                     if any(word in line for word in ("FAIL", "requires", "has requirement",
                                                      "missing", "Error"))]
            problems.append(f"{image} fails {' '.join(command[1:])}: "
                            + ("; ".join(lines[:5]) or f"exit {result.returncode}"))
    return problems


def run_candidate(version: str, network: str, env_from: str, project: str) -> dict:
    """Start the built candidate beside a running stack's workers, record every
    shape through the API, MCP and REST, and remove everything it started."""
    import hashlib
    import secrets
    import tempfile
    names = ["dethrottled-audit-api", "dethrottled-audit-mcp", "dethrottled-audit-rest"]
    volume = "dethrottled-audit-data"
    docker = ["docker"]
    work = Path(tempfile.mkdtemp(prefix="release-audit-"))
    token = secrets.token_urlsafe(32)
    registry = work / "tokens.json"
    registry.write_text(json.dumps({"tokens": [{
        "sha256": hashlib.sha256(token.encode()).hexdigest(),
        "scopes": ["web", "drive", "corpus"]}]}))
    registry.chmod(0o644)
    env = subprocess.run([*docker, "inspect", env_from, "--format",
                          "{{range .Config.Env}}{{println .}}{{end}}"],
                         capture_output=True, text=True, check=True).stdout.splitlines()
    env_file = work / "api.env"
    env_file.write_text("\n".join(line for line in env if line and not line.startswith(
        ("PATH=", "HOME=", "HOSTNAME=", "PYTHON", "LANG=", "GPG"))) + "\n")

    def run(*args, check=True):
        return subprocess.run([*docker, *args], capture_output=True, text=True, check=check)

    try:
        config = json.loads(run("network", "inspect", network).stdout)[0]["IPAM"]["Config"]
        adapter_cidrs = ",".join(item["Subnet"] for item in config if item.get("Subnet"))
        if not adapter_cidrs:
            raise ValueError("candidate audit network has no adapter subnet")
        run("volume", "create", volume)
        # The browser worker trusts the stack's signing key: the candidate signs with it.
        run("run", "--rm", "-u", "0", "-v", f"{project}_dethrottled-data:/src:ro",
            "-v", f"{volume}:/dst", "--entrypoint", "sh", candidate_image("api", version), "-c",
            "mkdir -p /dst/dnb && cp -a /src/dnb/. /dst/dnb/"
            " && chown -R $(stat -c %u:%g /src) /dst")
        read_only = [f"{project}_adblock-state:/filters:ro", f"{project}_dnb-trust:/trust:ro",
                     f"{project}_rerank-models:/models/rerank-ettin-68m:ro",
                     f"{project}_tor-control:/run/tor-control:ro"]
        run("run", "-d", "--name", names[0], "--network", network, "-p", "127.0.0.1:18799:8787",
            "--env-file", str(env_file), "--group-add", "10001",
            "-e", "DETHROTTLED_CALLER_REGISTRY=/run/secrets/tokens.json",
            "-e", f"DETHROTTLED_ADAPTER_CIDRS={adapter_cidrs}",
            "-v", f"{volume}:/data", "-v", f"{registry}:/run/secrets/tokens.json:ro",
            *[a for mount in read_only for a in ("-v", mount)], candidate_image("api", version))
        adapter_env = ["-e", f"MCP_BACKEND_URL=http://{names[0]}:8787",
                       "-e", "MCP_ALLOWED_HOSTS=localhost:*,127.0.0.1:*",
                       "-e", "DETHROTTLED_TOKEN_REGISTRY=/run/secrets/tokens.json",
                       "-e", "DETHROTTLED_ADMISSION_DB=/tmp/admission.sqlite",
                       "-e", "DETHROTTLED_REQUESTS_PER_MINUTE=5",
                       "-v", f"{registry}:/run/secrets/tokens.json:ro"]
        run("run", "-d", "--name", names[1], "--network", network,
            "-p", "127.0.0.1:18798:18184", *adapter_env, candidate_image("adapters", version))
        run("run", "-d", "--name", names[2], "--network", network,
            "-p", "127.0.0.1:18797:18186", *adapter_env, candidate_image("adapters", version),
            "uvicorn", "public_gateway:app", "--host", "0.0.0.0", "--port", "18186")
        import time
        api = "http://127.0.0.1:18799"
        for _ in range(120):
            try:
                if _call(api, "GET", "/health").get("version") == version:
                    break
            except OSError:
                pass
            time.sleep(2)
        else:
            raise SystemExit("the candidate never answered /health")
        time.sleep(5)
        adapters = record_adapters("http://127.0.0.1:18798/mcp",
                                   "http://127.0.0.1:18797", token)
        responses = record(api)["responses"]
        responses.update(adapters)
        return {"api": api, "responses": responses,
                "problems": check_images(version) + check_live(api)}
    finally:
        for name in names:
            run("rm", "-f", name, check=False)
        run("volume", "rm", "-f", volume, check=False)
        for item in work.iterdir():
            item.unlink()
        work.rmdir()


def check_live(api: str, version: str | None = None) -> list[str]:
    sys.path.insert(0, str(ROOT / "src"))
    from dethrottled import __version__ as checkout
    version = version or checkout
    problems = []
    health = _call(api, "GET", "/health")
    if health.get("version") != version:
        problems.append(f"{api} reports version {health.get('version')}, not {version}")
    status = _call(api, "GET", "/v2/status")
    for name, worker in (status.get("workers") or {}).items():
        if worker.get("status") not in {"ready", "not_configured"}:
            problems.append(f"/v2/status: worker {name} is {worker.get('status')}")
    browser = (status.get("workers") or {}).get("browser") or {}
    if browser.get("status") == "ready" and "network_lane" not in browser:
        problems.append("/v2/status: workers.browser has no network_lane")
    return problems


# ── a published release ──────────────────────────────────────────────────────
REPOSITORY = "halonyx-io/dethrottled"
REGISTRY_NAME = "io.github.halonyx-io/dethrottled"
PRODUCT_PAGE = "https://halonyx.io/dethrottled/"


def published_images() -> dict[str, set[str]]:
    """Image name -> platforms, read from release.yml's manifest matrix, so the
    check follows the workflow instead of restating it."""
    text = (ROOT / ".github/workflows/release.yml").read_text()
    found = dict(re.findall(r'- \{image: ([a-z]+), platforms: "([a-z0-9 ]+)"\}', text))
    return {name: set(platforms.split()) for name, platforms in found.items()}


def _get(url: str, headers=None, timeout=60):
    request = urllib.request.Request(url, headers={"User-Agent": "dethrottled-release-audit",
                                                   **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(), response.headers


def _gh(*args) -> str:
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=True).stdout


def check_published(version: str, api: str | None, adapters: list[str],
                    skill_copies: list[str], page: str) -> list[str]:
    import hashlib
    problems = []

    def attempt(label, check):
        try:
            check()
        except Exception as exc:  # every unreachable target is a finding, never a pass
            problems.append(f"{label}: could not check ({type(exc).__name__}: {exc})"[:300])

    def github():
        release = json.loads(_gh("api", f"repos/{REPOSITORY}/releases/tags/v{version}"))
        if release.get("draft") or release.get("prerelease"):
            problems.append(f"GitHub release v{version} is a draft or prerelease")
        subprocess.run(["git", "fetch", "-q", "origin", "main", "--tags"], cwd=ROOT, check=True)
        tagged = subprocess.run(["git", "rev-list", "-n1", f"v{version}"], cwd=ROOT,
                                capture_output=True, text=True, check=True).stdout.strip()
        if subprocess.run(["git", "merge-base", "--is-ancestor", tagged, "origin/main"],
                          cwd=ROOT).returncode:
            problems.append(f"tag v{version} ({tagged[:12]}) is not on main")
        shown = subprocess.run(["git", "show", f"{tagged}:src/dethrottled/__init__.py"],
                               cwd=ROOT, capture_output=True, text=True).stdout
        if f'"{version}"' not in shown:
            problems.append(f"tag v{version} does not carry version {version}")

    def readme():
        text = _get(f"https://raw.githubusercontent.com/{REPOSITORY}/main/README.md")[0].decode()
        if f"This checkout is **{version}**" not in text:
            problems.append(f"README on main does not say 'This checkout is **{version}**'")
        if f"badge/PyPI-v{version}-" not in text:
            problems.append(f"README on main does not show the PyPI {version} badge")

    def link_card():
        query = ('{repository(owner:"%s",name:"%s"){usesCustomOpenGraphImage openGraphImageUrl}}'
                 % tuple(REPOSITORY.split("/")))
        repo = json.loads(_gh("api", "graphql", "-f", f"query={query}"))["data"]["repository"]
        card = (ROOT / "docs/assets/social-preview.png").read_bytes()
        if not repo["usesCustomOpenGraphImage"] or hashlib.sha256(
                _get(repo["openGraphImageUrl"])[0]).digest() != hashlib.sha256(card).digest():
            problems.append("the GitHub link card is not docs/assets/social-preview.png: upload "
                            "it in the repository's Settings > General > Social preview")

    def pypi():
        data = json.loads(_get(f"https://pypi.org/pypi/dethrottled/{version}/json")[0])
        kinds = {item["packagetype"] for item in data.get("urls", [])}
        if not {"bdist_wheel", "sdist"} <= kinds:
            problems.append(f"PyPI dethrottled {version} has {sorted(kinds)}, not wheel and sdist")

    def registry():
        data = json.loads(_get("https://registry.modelcontextprotocol.io/v0/servers?search="
                               + REGISTRY_NAME)[0])
        latest = [entry["server"]["version"] for entry in data.get("servers", [])
                  if entry["server"].get("name") == REGISTRY_NAME and entry.get("_meta", {}).get(
                      "io.modelcontextprotocol.registry/official", {}).get("isLatest")]
        if latest != [version]:
            problems.append(f"MCP registry latest is {latest or 'missing'}, not {version}")

    def image(name, platforms):
        repo = f"{REPOSITORY.split('/')[0]}/dethrottled-{name}"
        token = json.loads(_get(f"https://ghcr.io/token?scope=repository:{repo}:pull")[0])["token"]
        body, headers = _get(f"https://ghcr.io/v2/{repo}/manifests/{version}", {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.oci.image.index.v1+json"})
        found = {m["platform"]["architecture"] for m in json.loads(body).get("manifests", [])
                 if m.get("platform", {}).get("os") == "linux"}
        if found != platforms:
            problems.append(f"ghcr.io/{repo}:{version} has {sorted(found)}, "
                            f"release.yml publishes {sorted(platforms)}")
        digest = headers["Docker-Content-Digest"]
        attested = json.loads(_gh("api", f"orgs/{REPOSITORY.split('/')[0]}/attestations/{digest}"))
        if not attested.get("attestations"):
            problems.append(f"ghcr.io/{repo}:{version} has no provenance attestation")

    def sources():
        """The images' corresponding source, published beside them (1.14.0)."""
        repo = f"{REPOSITORY.split('/')[0]}/dethrottled-sources"
        token = json.loads(_get(f"https://ghcr.io/token?scope=repository:{repo}:pull")[0])["token"]
        body, _ = _get(f"https://ghcr.io/v2/{repo}/manifests/{version}", {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.oci.image.manifest.v1+json"})
        titles = {layer.get("annotations", {}).get("org.opencontainers.image.title")
                  for layer in json.loads(body).get("layers", [])}
        if "SOURCES.json" not in titles:
            problems.append(f"ghcr.io/{repo}:{version} has no SOURCES.json")

    def product_page():
        text = _get(page)[0].decode()
        if f"version {version}" not in text:
            problems.append(f"{page} does not say 'version {version}'")

    def adapter(url):
        _, headers = _get(url.rstrip("/") + "/health")
        for header in ("X-Dethrottled-Version", "X-Dethrottled-Adapter-Version"):
            if headers.get(header) != version:
                problems.append(f"{url} {header} is {headers.get(header)}, not {version}")

    def skills():
        served = _get(api.rstrip("/") + "/skill")[1]["X-Dethrottled-Skill-Sha256"]
        for path in skill_copies:
            if hashlib.sha256(Path(path).read_bytes()).hexdigest() != served:
                problems.append(f"skill copy {path} is not the skill {api} serves: "
                                "replace it with GET /skill")

    attempt("GitHub release", github)
    attempt("README on main", readme)
    attempt("GitHub link card", link_card)
    attempt("PyPI", pypi)
    attempt("MCP registry", registry)
    images = published_images()
    if not images:
        problems.append("release.yml lists no images")
    for name, platforms in sorted(images.items()):
        attempt(f"ghcr.io image {name}", lambda name=name, platforms=platforms:
                image(name, platforms))
    attempt("ghcr.io dethrottled-sources", sources)
    attempt("product page", product_page)
    if api:
        attempt("deployed API", lambda: problems.extend(check_live(api, version)))
        attempt("skill copies", skills)
    elif skill_copies:
        problems.append("--skill-copy needs --api, to compare with the skill it serves")
    for url in adapters:
        attempt(f"adapter {url}", lambda url=url: adapter(url))
    return problems


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--api", help="a running candidate server, for the live checks")
    parser.add_argument("--record", action="store_true",
                        help=f"with --api: record response shapes into {SHAPES.name}")
    parser.add_argument("--candidate", metavar="VERSION",
                        help="run the built dethrottled-api and dethrottled-adapters images of "
                             "VERSION beside a running stack's workers, check them, record "
                             "every shape (API, MCP, REST and rare states) and remove them")
    parser.add_argument("--network", default="dethrottled_default",
                        help="with --candidate: the running stack's network")
    parser.add_argument("--env-from", default="dethrottled-dethrottled-1",
                        help="with --candidate: the running API container to copy settings from")
    parser.add_argument("--project", default="dethrottled",
                        help="with --candidate: the running stack's Compose project")
    parser.add_argument("--published", metavar="VERSION",
                        help="check every published artifact of VERSION and, with --api, "
                             "the deployed service")
    parser.add_argument("--adapter", action="append", default=[],
                        help="with --published: a deployed MCP or REST adapter (repeat)")
    parser.add_argument("--skill-copy", action="append", default=[],
                        help="with --published and --api: a copy of the skill an agent keeps "
                             "(repeat)")
    parser.add_argument("--page", default=PRODUCT_PAGE,
                        help="with --published: the product page that names the version")
    args = parser.parse_args(argv)
    files = tracked()
    problems = []
    if args.published:
        problems += check_published(args.published, args.api, args.adapter,
                                    args.skill_copy, args.page)
    elif args.candidate:
        recorded = run_candidate(args.candidate, args.network, args.env_from, args.project)
        recorded["responses"].update(record_scenarios())
        SHAPES.parent.mkdir(parents=True, exist_ok=True)
        SHAPES.write_text(json.dumps({"recorded_from_version": args.candidate,
                                      "responses": recorded["responses"]},
                                     indent=1, sort_keys=True) + "\n")
        problems += recorded.get("problems", [])
    elif args.api:
        problems += check_live(args.api)
        if args.record:
            recorded = record(args.api)
            recorded["responses"].update(record_scenarios())
            SHAPES.parent.mkdir(parents=True, exist_ok=True)
            SHAPES.write_text(json.dumps(recorded, indent=1, sort_keys=True) + "\n")
    shapes = json.loads(SHAPES.read_text()) if SHAPES.exists() else {}
    problems += check_versions()
    problems += check_skill()
    problems += check_settings(files)
    problems += check_worker_fields()
    if shapes:
        problems += check_documented_fields(files, shapes)
    else:
        problems.append(f"{SHAPES.relative_to(ROOT)} is missing: record it with "
                        "--candidate VERSION beside a running stack")
    for problem in problems:
        print("FAIL", problem)
    print(f"release audit: {len(problems)} finding(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

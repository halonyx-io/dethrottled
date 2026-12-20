"""`dethrottled mcp`: the adapter's own tools over stdio, against a stand-in API."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from dethrottled import mcp_stdio

ROOT = Path(__file__).resolve().parents[1]

# The 1.12 contract. A change here is a breaking change for MCP clients: it needs a
# changelog entry, the skill and the client playbook updated together.
FULL = {"search", "fetch", "research", "search_and_fetch", "crawl_site", "corpus_search",
        "drive", "document", "fetch_job", "server_info"}
CORE = {"search", "fetch", "research", "document", "drive", "server_info"}
LEGACY = {"search", "fetch", "extract_with_links", "search_and_fetch", "research", "drive",
          "read_document", "document_status", "view_document_image", "start_fetch_job",
          "read_fetch_job", "cancel_fetch_job", "resume_fetch_job", "inspect_document",
          "crawl_site", "corpus_search", "corpus_stats", "ready", "capabilities", "status",
          "stats"}


class _Backend(BaseHTTPRequestHandler):
    seen: ClassVar[list] = []

    def log_message(self, *args):
        pass

    def _reply(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.seen.append({"method": "GET", "path": self.path,
                          "authorization": self.headers.get("Authorization")})
        self._reply({"status": "ok", "version": "stand-in"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.seen.append({"method": "POST", "path": self.path, "body": body,
                          "authorization": self.headers.get("Authorization")})
        if self.path.startswith(("/jobs/", "/documents/")):  # these return one object
            self._reply({"status": "ok", "workflow": {"next_actions": []}})
            return
        # A follow-up as the server emits it: the 1.12 tool, a separate action, and
        # arguments that are a valid REST body for endpoint.
        self._reply([{"url": "https://1.1.1.1/", "quality": "ok", "content": "stand-in",
                      "workflow": {"next_actions": [
                          {"tool": "document", "action": {"action": "read"},
                           "endpoint": "/documents/read",
                           "arguments": {"document_id": "doc_a", "offset": 10}},
                          {"tool": "fetch", "endpoint": "/fetch",
                           "arguments": {"urls": ["https://1.1.1.1/"]}}]}}])


@pytest.fixture
def backend():
    _Backend.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Backend)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", _Backend.seen
    server.shutdown()


async def _session(url, *extra, env=None):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    params = StdioServerParameters(
        command=sys.executable,
        args=["-c", "import sys; from dethrottled.cli import main; "
                    "sys.argv = ['dethrottled', *sys.argv[1:]]; main()",
              "mcp", "--url", url, *extra],
        env={**os.environ, "DETHROTTLED_TOKEN": "", **(env or {})})
    return stdio_client(params), ClientSession


def test_stdio_serves_the_adapters_tools_and_reads_as_the_local_caller(backend):
    url, seen = backend

    async def run():
        transport, ClientSession = await _session(url)
        async with transport as (read, write), ClientSession(read, write) as session:
            info = await session.initialize()
            tools = {tool.name for tool in (await session.list_tools()).tools}
            searched = await session.call_tool("search", {"query": "sqlite wal"})
            fetched = await session.call_tool("fetch", {"urls": ["https://1.1.1.1/"]})
            refused = await session.call_tool("search", {"query": "x", "surprise": 1})
            return info, tools, searched, fetched, refused

    info, tools, searched, fetched, refused = asyncio.run(run())
    assert tools == FULL
    assert info.instructions  # the same agent workflow the HTTP adapter serves
    assert not searched.isError and not fetched.isError
    assert refused.isError  # unknown arguments are refused, as over HTTP
    posts = {call["path"]: call for call in seen if call["method"] == "POST"}
    assert posts["/search"]["body"]["evidence_namespace"] == "local"
    assert posts["/fetch"]["body"]["public_only"] is True  # no private targets via an agent
    assert all(call["authorization"] is None for call in seen)


@pytest.mark.parametrize("profile,expected", [("core", CORE), ("legacy", LEGACY)])
def test_stdio_profiles(backend, profile, expected):
    url, _ = backend

    async def run():
        transport, ClientSession = await _session(url, "--tools", profile)
        async with transport as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            return {tool.name for tool in (await session.list_tools()).tools}

    assert asyncio.run(run()) == expected


def _call(url, calls, *extra):
    async def run():
        transport, ClientSession = await _session(url, *extra)
        async with transport as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            return [await session.call_tool(name, arguments) for name, arguments in calls]
    return asyncio.run(run())


def test_merged_tools_route_to_the_same_endpoints(backend):
    url, seen = backend
    results = _call(url, [
        ("document", {"action": "read", "document_id": "doc_a", "offset": 5}),
        ("document", {"action": "structure", "document_id": "doc_a", "limit": 3}),
        ("document", {"action": "status", "url": "https://1.1.1.1/"}),
        ("fetch_job", {"action": "start", "urls": ["https://1.1.1.1/"]}),
        ("fetch_job", {"action": "read", "job_id": "job_a"}),
        ("fetch_job", {"action": "cancel", "job_id": "job_a"}),
        ("fetch", {"urls": ["https://1.1.1.1/"], "links": True}),
        ("server_info", {"section": "corpus"}),
        ("server_info", {}),
    ])
    assert not any(result.isError for result in results)
    posts = [(call["path"], call["body"]) for call in seen if call["method"] == "POST"]
    paths = [path for path, _ in posts]
    assert paths == ["/documents/read", "/documents/structure", "/documents/status",
                     "/jobs/fetch", "/jobs/read", "/jobs/cancel", "/extract-with-links"]
    read = posts[0][1]
    assert read["document_id"] == "doc_a" and read["offset"] == 5
    assert read["max_chars"] == 12000 and read["response_format"] == "concise"
    assert "action" not in read and "limit" not in read  # only the action's own fields
    assert posts[4][1]["cursor"] == 0
    assert [c["path"] for c in seen if c["method"] == "GET"] == ["/corpus/stats",
                                                                 "/v2/capabilities"]


def test_an_argument_for_another_action_is_refused_not_dropped(backend):
    url, seen = backend
    results = _call(url, [
        ("document", {"action": "structure", "document_id": "doc_a", "page_start": 2}),
        ("document", {"action": "status", "url": "https://1.1.1.1/", "document_id": "d"}),
        ("document", {"action": "read"}),
        ("fetch_job", {"action": "cancel", "job_id": "job_a", "cursor": 4}),
        ("fetch_job", {"action": "read"}),
        ("fetch", {"urls": ["https://1.1.1.1/"], "links": True, "focus": "pricing"}),
    ])
    assert all(result.isError for result in results)
    assert "page_start" in results[0].content[0].text
    assert "focus" in results[-1].content[0].text
    assert not [call for call in seen if call["method"] == "POST"]


@pytest.mark.parametrize("profile,first", [
    ("full", {"tool": "document",
              "arguments": {"action": "read", "document_id": "doc_a", "offset": 10}}),
    ("core", {"tool": "document",
              "arguments": {"action": "read", "document_id": "doc_a", "offset": 10}}),
    ("legacy", {"tool": "read_document",
                "arguments": {"document_id": "doc_a", "offset": 10}}),
])
def test_next_actions_are_callable_in_each_profile(backend, profile, first):
    url, _ = backend
    result, = _call(url, [("fetch", {"urls": ["https://1.1.1.1/"]})], "--tools", profile)
    actions = json.loads(result.content[0].text)["workflow"]["next_actions"]  # first row
    assert {k: actions[0][k] for k in ("tool", "arguments")} == first
    assert "action" not in actions[0] and actions[0]["endpoint"] == "/documents/read"
    assert actions[1]["tool"] == "fetch" and actions[1]["arguments"] == {
        "urls": ["https://1.1.1.1/"]}


def test_a_token_is_sent_as_a_bearer_to_a_gateway(backend):
    url, seen = backend  # loopback, so a token may go over plain HTTP

    async def run():
        transport, ClientSession = await _session(url, env={"DETHROTTLED_TOKEN": "t0ken"})
        async with transport as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            await session.call_tool("search", {"query": "sqlite wal"})

    asyncio.run(run())
    post = next(call for call in seen if call["method"] == "POST")
    assert post["authorization"] == "Bearer t0ken"


def test_a_token_is_never_sent_over_plain_http_to_another_machine(monkeypatch, capsys):
    monkeypatch.setenv("DETHROTTLED_TOKEN", "t0ken")
    with pytest.raises(SystemExit) as stopped:
        mcp_stdio.main(["--url", "http://api.example.com"])
    assert stopped.value.code == 2
    assert "only sent over HTTPS" in capsys.readouterr().err


def test_a_non_http_url_is_refused(monkeypatch, capsys):
    monkeypatch.delenv("DETHROTTLED_TOKEN", raising=False)
    with pytest.raises(SystemExit):
        mcp_stdio.main(["--url", "file:///etc/passwd"])
    assert "http(s) address" in capsys.readouterr().err


def test_the_image_runs_the_same_adapter_file():
    dockerfile = (ROOT / "adapters/Dockerfile").read_text()
    assert "COPY src/dethrottled/mcp_adapter.py ./server.py" in dockerfile
    assert not (ROOT / "adapters/mcp_server.py").exists()


def test_the_registry_entry_matches_the_package_and_the_readme():
    import re  # tomllib is 3.11+, and CI still tests 3.10

    import dethrottled
    registry = json.loads((ROOT / "server.json").read_text())
    pyproject = (ROOT / "pyproject.toml").read_text()
    name = re.search(r'^name = "([^"]+)"', pyproject, re.M)[1]
    dependencies = re.search(r"^dependencies = \[(.*?)^\]", pyproject, re.M | re.S)[1]
    package = registry["packages"][0]
    assert registry["version"] == package["version"] == dethrottled.__version__
    assert package["identifier"] == name and package["registryType"] == "pypi"
    assert package["transport"] == {"type": "stdio"}
    assert [a["value"] for a in package["packageArguments"]] == ["mcp"]
    # The registry runs `uvx dethrottled mcp`: the SDK must be in the base install.
    assert '"mcp>=' in dependencies
    assert len(registry["description"]) <= 100
    readme = (ROOT / "README.md").read_text()
    assert f"<!-- mcp-name: {registry['name']} -->" in readme  # PyPI ownership marker

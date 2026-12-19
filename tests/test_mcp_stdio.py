"""`dethrottled mcp`: the adapter's own tools over stdio, against a stand-in API."""
from __future__ import annotations

import ast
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
ADAPTER = ROOT / "src/dethrottled/mcp_adapter.py"


def _adapter_tool_names():
    tree = ast.parse(ADAPTER.read_text())
    names = set()
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) and any(
                "mcp.tool" in ast.unparse(d) for d in node.decorator_list):
            names.add(node.name)
    return names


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
        self._reply([{"url": "https://1.1.1.1/", "quality": "ok", "content": "stand-in"}])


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
    assert tools == _adapter_tool_names() and len(tools) >= 20
    assert info.instructions  # the same agent workflow the HTTP adapter serves
    assert not searched.isError and not fetched.isError
    assert refused.isError  # unknown arguments are refused, as over HTTP
    posts = {call["path"]: call for call in seen if call["method"] == "POST"}
    assert posts["/search"]["body"]["evidence_namespace"] == "local"
    assert posts["/fetch"]["body"]["public_only"] is True  # no private targets via an agent
    assert all(call["authorization"] is None for call in seen)


def test_stdio_core_profile_keeps_six_tools(backend):
    url, _ = backend

    async def run():
        transport, ClientSession = await _session(url, "--tools", "core")
        async with transport as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            return {tool.name for tool in (await session.list_tools()).tools}

    assert asyncio.run(run()) == {"search", "fetch", "search_and_fetch", "read_document",
                                  "drive", "capabilities"}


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

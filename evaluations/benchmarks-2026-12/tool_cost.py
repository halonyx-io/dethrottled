#!/usr/bin/env python3
# ruff: noqa: E501  (request bodies kept on one line each)
"""What each MCP server's tool definitions cost an agent's context, measured alike.

Counted the way scripts/mcp_tool_cost.py counts dethrottled's own: for every tool,
the JSON of its name, description and input schema, plus the server's initialize
instructions; tokens estimated as characters / 4. Servers:

  dethrottled     scripts/mcp_tool_cost.py, profiles full, core and legacy
  playwright_mcp  mcr.microsoft.com/playwright/mcp over stdio
  firecrawl_mcp   firecrawl-mcp (npm, pinned) over stdio, pointed at the
                  self-hosted Firecrawl
  crawl4ai        the Crawl4AI server's /mcp/schema (tools only; it serves no
                  instructions there)
  jina_mcp        Jina's hosted MCP server (mcp.jina.ai), tools/list without a key

  python3 evaluations/benchmarks-2026-12/tool_cost.py --out results/DATE
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIRECRAWL_MCP = "firecrawl-mcp@3.46.0"
PLAYWRIGHT_MCP_IMAGE = "mcr.microsoft.com/playwright/mcp:latest"


def rows(tools: list[dict], instructions: str) -> dict:
    chars = sum(len(json.dumps({"name": t["name"], "description": t.get("description") or "",
                                "inputSchema": t.get("inputSchema") or {}})) for t in tools)
    return {"tools": len(tools), "names": sorted(t["name"] for t in tools),
            "tool_chars": chars, "instructions_chars": len(instructions or ""),
            "session_tokens_estimate": round((chars + len(instructions or "")) / 4)}


def stdio(command: list[str], env: dict | None = None) -> dict:
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True,
                            env={**os.environ, **(env or {})})

    def call(n, method, params):
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": n, "method": method,
                                     "params": params}) + "\n")
        proc.stdin.flush()
        while True:
            line = proc.stdout.readline()
            if not line:
                raise RuntimeError(f"{command[0]} exited")
            if not line.lstrip().startswith("{"):
                continue
            message = json.loads(line)
            if message.get("id") == n:
                return message["result"]
    try:
        init = call(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "tool-cost", "version": "1"}})
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        proc.stdin.flush()
        tools = call(2, "tools/list", {})["tools"]
    finally:
        proc.terminate()
    return rows(tools, init.get("instructions") or "")


def http_mcp(url: str) -> dict:
    def call(n, method, params, session=None):
        headers = {"content-type": "application/json",
                   "accept": "application/json, text/event-stream"}
        if session:
            headers["mcp-session-id"] = session
        req = urllib.request.Request(url, json.dumps({"jsonrpc": "2.0", "id": n, "method": method,
                                                      "params": params}).encode(), headers)
        with urllib.request.urlopen(req, timeout=30) as response:
            body = response.read().decode()
            sid = response.headers.get("mcp-session-id")
        data = next(line[5:] for line in body.splitlines() if line.startswith("data:")) \
            if "data:" in body else body
        return json.loads(data)["result"], sid
    init, sid = call(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "tool-cost", "version": "1"}})
    tools, _ = call(2, "tools/list", {}, sid)
    return {**rows(tools["tools"], init.get("instructions") or ""),
            "server": init.get("serverInfo")}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    found = {}
    own = json.loads(subprocess.run([sys.executable, str(ROOT / "scripts/mcp_tool_cost.py"), "--json"],
                                    capture_output=True, text=True, check=True).stdout)
    for profile, result in own.items():
        found[f"dethrottled_{profile}"] = {"tools": result["tools"],
                                           "session_tokens_estimate": result["session_tokens_estimate"]}
    found["playwright_mcp"] = stdio(["docker", "run", "-i", "--rm", "--init", PLAYWRIGHT_MCP_IMAGE, "--isolated"])
    found["firecrawl_mcp"] = {**stdio(["npx", "-y", FIRECRAWL_MCP],
                                      {"FIRECRAWL_API_URL": "http://127.0.0.1:3002"}),
                              "package": FIRECRAWL_MCP}
    token = os.environ.get("CRAWL4AI_TOKEN", "")
    req = urllib.request.Request("http://127.0.0.1:11235/mcp/schema",
                                 headers={"Authorization": "Bearer " + token} if token else {})
    with urllib.request.urlopen(req, timeout=30) as response:
        schema = json.loads(response.read())
    found["crawl4ai"] = rows([{"name": t["name"], "description": t.get("description"),
                               "inputSchema": t.get("inputSchema") or t.get("input_schema")}
                              for t in schema["tools"]], "")
    found["jina_mcp"] = http_mcp("https://mcp.jina.ai/v1")
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "tool-cost.json").write_text(json.dumps(found, indent=1) + "\n")
    for name, r in found.items():
        print(f"{name:20} {r['tools']:3} tools  about {r['session_tokens_estimate']:6} tokens per session")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

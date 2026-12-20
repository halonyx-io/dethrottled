"""Measure what dethrottled's MCP tool definitions cost a client's context.

Every MCP session loads the server's initialize instructions and the tools/list result
(name, description and input schema of each tool) before the first call; clients such
as Claude Code and OpenClaw put both into the model's context. This prints their size
per profile, in characters and in estimated tokens (characters / 4, the usual rough
rule for English and JSON), and the largest tools.

    python scripts/mcp_tool_cost.py                 # all three profiles, in-process
    python scripts/mcp_tool_cost.py --json          # machine-readable
    python scripts/mcp_tool_cost.py --command "dethrottled mcp"   # a built or installed server

In-process mode imports the adapter from this checkout with each profile; no backend
is contacted, because tools/list needs none.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ("full", "core", "legacy")


def _rows(tools: list[dict], instructions: str) -> dict:
    rows = []
    for tool in tools:
        text = json.dumps({"name": tool["name"], "description": tool["description"],
                           "inputSchema": tool["inputSchema"]})
        rows.append({"name": tool["name"], "chars": len(text),
                     "params": len(tool["inputSchema"].get("properties", {}))})
    rows.sort(key=lambda row: -row["chars"])
    chars = sum(row["chars"] for row in rows)
    return {"tools": len(rows), "chars": chars, "tokens_estimate": chars // 4,
            "instructions_chars": len(instructions),
            "instructions_tokens_estimate": len(instructions) // 4,
            "session_tokens_estimate": (chars + len(instructions)) // 4, "rows": rows}


_LIST = """
import asyncio, json
import dethrottled.mcp_adapter as adapter
tools = asyncio.run(adapter.mcp.list_tools())
print(json.dumps({"instructions": adapter.mcp.instructions or "",
                  "tools": [{"name": t.name, "description": t.description or "",
                             "inputSchema": t.inputSchema} for t in tools]}))
"""


def registered_tools(profile: str) -> dict:
    """This checkout's initialize instructions and tools/list for one profile, as a client
    receives them. A fresh interpreter per profile: the adapter registers at import time."""
    env = {**os.environ, "MCP_TOOL_PROFILE": profile,
           "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), os.environ.get("PYTHONPATH", "")])}
    out = subprocess.run([sys.executable, "-c", _LIST], env=env, capture_output=True,
                         text=True, check=True).stdout
    return json.loads(out.strip().splitlines()[-1])


def in_process(profile: str) -> dict:
    listing = registered_tools(profile)
    return _rows(listing["tools"], listing["instructions"])


async def over_stdio(command: list[str], profile: str) -> dict:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=command[0], args=[*command[1:], "--tools", profile],
                                   env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        info = await session.initialize()
        tools = (await session.list_tools()).tools
    return _rows([{"name": t.name, "description": t.description or "",
                   "inputSchema": t.inputSchema} for t in tools], info.instructions or "")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--profile", choices=PROFILES, action="append")
    parser.add_argument("--command", help="measure a server over stdio, e.g. 'dethrottled mcp'")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    results = {}
    for profile in args.profile or PROFILES:
        results[profile] = (asyncio.run(over_stdio(shlex.split(args.command), profile))
                            if args.command else in_process(profile))
    if args.json:
        print(json.dumps(results, indent=1))
        return 0
    for profile, result in results.items():
        print(f"{profile}: {result['tools']} tools, {result['chars']} chars, "
              f"about {result['tokens_estimate']} tokens; instructions "
              f"{result['instructions_chars']} chars, about "
              f"{result['instructions_tokens_estimate']} tokens; per session about "
              f"{result['session_tokens_estimate']} tokens")
        for row in result["rows"]:
            print(f"  {row['name']:22} {row['chars']:6} chars {row['params']:3} params")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

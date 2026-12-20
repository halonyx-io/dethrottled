"""Drive `dethrottled mcp` (stdio) against a running stack with a real MCP client.

    python scripts/verify_mcp_stdio.py http://127.0.0.1:8787 [--search QUERY]

Starts the installed `dethrottled` command as an MCP server, lists its tools and
calls `server_info` for capabilities and readiness (and `search` when asked,
which touches the live web). Fails unless the server answers for the same version as this package.
CI runs it against the stack it boots from a freshly built wheel.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import dethrottled


def _json(result):
    if result.isError:
        raise SystemExit("tool error: " + " ".join(getattr(b, "text", "") for b in result.content))
    if result.structuredContent:
        return result.structuredContent.get("result", result.structuredContent)
    return json.loads(result.content[0].text)


async def run(url, query):
    command = shutil.which("dethrottled")
    if not command:
        raise SystemExit("the dethrottled command is not on PATH")
    params = StdioServerParameters(command=command, args=["mcp", "--url", url])
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        info = await session.initialize()
        tools = sorted(tool.name for tool in (await session.list_tools()).tools)
        capabilities = _json(await session.call_tool("server_info", {"section": "capabilities"}))
        ready = _json(await session.call_tool("server_info", {"section": "ready"}))
        report = {"server": info.serverInfo.name, "server_version": info.serverInfo.version,
                  "tools": len(tools), "capabilities_version": capabilities.get("version"),
                  "ready": ready.get("status")}
        if query:
            # A list result arrives as one content block per row.
            result = await session.call_tool("search", {"query": query, "limit": 3})
            _json(result)  # raises on a tool error
            rows = [json.loads(block.text) for block in result.content
                    if getattr(block, "text", "")]
            if not all(isinstance(row, dict) and row.get("url") for row in rows):
                raise SystemExit("search returned rows without a url")
            report["search_results"] = len(rows)
    print(json.dumps(report, indent=1))
    problems = []
    if report["server_version"] != dethrottled.__version__:
        problems.append(f"MCP server reports {report['server_version']}")
    if report["capabilities_version"] != dethrottled.__version__:
        problems.append(f"the API behind it is {report['capabilities_version']}")
    if report["tools"] != 10:  # the default (full) profile since 1.12
        problems.append(f"{report['tools']} tools, not the full profile's 10")
    if problems:
        raise SystemExit(f"not {dethrottled.__version__}: " + "; ".join(problems))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("url")
    parser.add_argument("--search", default="")
    args = parser.parse_args(argv)
    asyncio.run(run(args.url, args.search))


if __name__ == "__main__":
    sys.exit(main())

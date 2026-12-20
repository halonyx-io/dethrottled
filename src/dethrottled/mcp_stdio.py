"""`dethrottled mcp`: the MCP adapter's tools over stdio, for one user's own client.

The tools are mcp_adapter.py's, the same code the adapters image serves over
Streamable HTTP, so the two transports cannot drift. What differs is who is
calling. Over HTTP every caller presents a bearer and gets its own namespace
and scopes. Over stdio the caller is whoever started the process:

- Against a raw API (the default, http://127.0.0.1:8787) it acts as the local
  caller: namespace `local`, every scope. Fetch, crawl, drive and document reads
  still ask for public targets only, as the remote adapter does, so an agent
  cannot be talked into reading the private network through it.
- Against a REST gateway (`--url https://...` plus DETHROTTLED_TOKEN), the
  gateway checks the bearer and replaces the namespace and the public-only flag
  with its own, so the token's real scopes apply.
"""
from __future__ import annotations

import argparse
import ipaddress
import logging
import os
from urllib.parse import urlsplit


def _loopback(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="dethrottled mcp",
        description="Serve dethrottled's MCP tools over stdio for an MCP client.")
    parser.add_argument("--url", default=os.getenv("DETHROTTLED_URL", "http://127.0.0.1:8787"),
                        help="the dethrottled API or REST gateway (default: DETHROTTLED_URL, "
                             "else http://127.0.0.1:8787)")
    parser.add_argument("--tools", choices=("full", "core", "legacy"), default="full",
                        help="full: the ten tools (default); core: search, fetch, research, "
                             "document, drive and server_info; legacy: the 21 tool names "
                             "of 1.11, until 1.13")
    args = parser.parse_args(argv)
    url = args.url.rstrip("/")
    if urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).hostname:
        parser.error(f"--url must be an http(s) address, not {args.url!r}")
    token = os.getenv("DETHROTTLED_TOKEN", "").strip()
    if token and urlsplit(url).scheme != "https" and not _loopback(url):
        parser.error("DETHROTTLED_TOKEN is only sent over HTTPS or to this machine")
    # mcp_adapter reads these when it is imported.
    os.environ["MCP_BACKEND_URL"] = url
    os.environ["MCP_TOOL_PROFILE"] = args.tools
    os.environ["MCP_BACKEND_TOKEN"] = token
    from dethrottled import mcp_adapter
    from dethrottled.access import CLAIMS
    # The stdio caller is the local user. Behind a gateway, the bearer decides.
    CLAIMS.set({"label": "stdio", "namespace": "local",
                "scopes": frozenset({"web", "drive", "corpus"})})
    # stderr is the client's log: keep it to warnings, not a line per request.
    for name in ("mcp", "httpx"):
        logging.getLogger(name).setLevel(logging.WARNING)
    mcp_adapter.mcp.run("stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

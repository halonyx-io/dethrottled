from __future__ import annotations

import contextvars
import hashlib
import inspect
import ipaddress
import json
import logging
import os
import secrets
import socket
import time
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import JSONResponse

# One tool surface, two transports. The adapters image runs this file as
# server.py beside flat copies of access, workflow and the version (Streamable
# HTTP, bearer auth); the PyPI package runs it as `dethrottled mcp` (stdio,
# mcp_stdio.py). Same tools, same checks, so the two cannot drift.
try:
    from dethrottled_access import (
        CALLER_AUTHORIZATION,
        CLAIMS,
        REQUEST_ID,
        AccessMiddleware,
        VersionHeaderMiddleware,
        automatic_session,
        require_scope,
    )
    from dethrottled_version import __version__ as ADAPTER_VERSION
    from dethrottled_workflow import INSTRUCTIONS as AGENT_WORKFLOW
    from dethrottled_workflow import LEGACY_TOOLS, mcp_next_actions
except ModuleNotFoundError:
    from dethrottled import __version__ as ADAPTER_VERSION
    from dethrottled.access import (
        CALLER_AUTHORIZATION,
        CLAIMS,
        REQUEST_ID,
        AccessMiddleware,
        VersionHeaderMiddleware,
        automatic_session,
        require_scope,
    )
    from dethrottled.workflow import INSTRUCTIONS as AGENT_WORKFLOW
    from dethrottled.workflow import LEGACY_TOOLS, mcp_next_actions

# Keep the default backend local; Compose supplies its private service address.
MCP_BACKEND_URL = os.getenv("MCP_BACKEND_URL", "http://127.0.0.1:8787").rstrip("/")
# Set only by `dethrottled mcp` pointed at a REST gateway: the gateway checks the
# bearer and overrides the namespace and public-only flags with its own.
MCP_BACKEND_TOKEN = os.getenv("MCP_BACKEND_TOKEN", "")
KEYS_PATH = Path(os.getenv("MCP_KEYS_PATH", "/etc/dethrottled-mcp/keys.json"))
REQUEST_TIMEOUT = float(os.getenv("MCP_REQUEST_TIMEOUT", "90"))
MAX_URLS = int(os.getenv("MCP_MAX_URLS", "10"))
MAX_RESULTS = min(15, int(os.getenv("MCP_MAX_RESULTS", "15")))
MAX_CHARS = int(os.getenv("MCP_MAX_CHARS", "1000000"))
ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv(
        "MCP_ALLOWED_HOSTS",
        "127.0.0.1:*,localhost:*,[::1]:*",
    ).split(",")
    if host.strip()
]


SDK_VERSION = package_version("mcp")

# Tool surface. 1.12 merged the 1.11 tools: full (default, 10 tools), core (6, for
# token-sensitive clients) and legacy (the 21 1.11 names, kept for one release).
MCP_TOOL_PROFILE = os.getenv("MCP_TOOL_PROFILE", "full").strip().lower()
if MCP_TOOL_PROFILE not in {"full", "core", "legacy"}:
    raise SystemExit(f"MCP_TOOL_PROFILE must be full, core or legacy, not {MCP_TOOL_PROFILE!r}")


_BACKEND_IDENTITY = {}
_BACKEND_IDENTITY_AT = 0.0


async def backend_identity():
    global _BACKEND_IDENTITY, _BACKEND_IDENTITY_AT
    now = time.monotonic()
    if _BACKEND_IDENTITY and now - _BACKEND_IDENTITY_AT < 10:
        return _BACKEND_IDENTITY
    try:
        async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
            response = await client.get(MCP_BACKEND_URL + "/health")
            response.raise_for_status()
            observed = response.json().get("version")
            if not isinstance(observed, str) or not observed:
                raise ValueError("missing backend version")
        result = {"version": observed,
                  "status": "match" if observed == ADAPTER_VERSION else "mismatch"}
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
        result = {"version": None, "status": "unavailable", "reason": type(exc).__name__}
    if result != _BACKEND_IDENTITY and result["status"] != "match":
        logging.getLogger(__name__).warning(
            "MCP backend identity %s: adapter=%s backend=%s", result["status"],
            ADAPTER_VERSION, result.get("version"))
    _BACKEND_IDENTITY, _BACKEND_IDENTITY_AT = result, now
    return result


class BackendIdentityMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            original_receive = receive

            async def receive():
                message = await original_receive()
                if message["type"] == "lifespan.startup":
                    await backend_identity()
                return message
        await self.app(scope, receive, send)


class AuthError(Exception):
    pass


MCP_KEY_NAMESPACE = contextvars.ContextVar("mcp_key_namespace", default="local")


def _check_bearer(scope: dict[str, Any]) -> tuple[str, str]:
    claims = CLAIMS.get()
    if claims is None:
        raise AuthError("missing verified identity")
    return claims["label"], claims["namespace"]


class BearerAuthMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path == "/health":
            response = JSONResponse({"status": "ok", "service": "dethrottled-mcp",
                                     "version": ADAPTER_VERSION, "sdk_version": SDK_VERSION,
                                     "backend": await backend_identity()})
            await response(scope, receive, send)
            return

        if scope.get("method") == "OPTIONS":
            response = JSONResponse({"status": "ok"})
            await response(scope, receive, send)
            return

        try:
            label, namespace = _check_bearer(scope)
            scope["mcp_key_label"] = label
        except AuthError as exc:
            response = JSONResponse(
                {"error": "unauthorized", "detail": str(exc)},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        token = MCP_KEY_NAMESPACE.set(namespace)
        try:
            await self.app(scope, receive, send)
        finally:
            MCP_KEY_NAMESPACE.reset(token)


def _bounded_int(value: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or int(value) != value or not minimum <= int(value) <= maximum:
        raise ValueError(f"value must be between {minimum} and {maximum}")
    return int(value)


def _bounded_urls(urls: list[str]) -> list[str]:
    clean = [url.strip() for url in urls if isinstance(url, str) and url.strip()]
    if not clean:
        raise ValueError("at least one URL is required")
    if len(clean) > MAX_URLS:
        raise ValueError(f"at most {MAX_URLS} URLs are supported")
    refused = [url for url in clean if not _public_url(url)]
    if refused:
        # A dead domain is not a private address: say which (1.11).
        if all(_unresolvable(url) for url in refused):
            raise ValueError("host does not resolve: %s (check the address)"
                             % ", ".join(refused[:3]))
        raise ValueError("public HTTP(S) URLs are required")
    return clean


def _unresolvable(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        hostname = (parsed.hostname or "").rstrip(".").lower()
        if parsed.scheme not in {"http", "https"} or not hostname:
            return False
        try:
            ipaddress.ip_address(hostname)
            return False
        except ValueError:
            pass
        socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
        return False
    except socket.gaierror:
        return True
    except (ValueError, OSError, UnicodeError):
        return False


def _public_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False
        if parsed.username or parsed.password or parsed.fragment:
            return False
        if parsed.port not in {None, 80, 443}:
            return False
        hostname = parsed.hostname.rstrip(".").lower()
        if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(
            (".localhost", ".local", ".lan", ".home", ".internal")
        ):
            return False
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        addresses = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        return bool(addresses) and all(
            ipaddress.ip_address(row[4][0]).is_global for row in addresses
        )
    except (ValueError, OSError, UnicodeError):
        return False


def _public_hostname(value: str) -> bool:
    if not isinstance(value, str):
        return False
    hostname = value.strip().lower().rstrip(".")
    if hostname.startswith("*."):
        hostname = hostname[2:]
    if not hostname or "/" in hostname or ":" in hostname:
        return False
    return _public_url("https://" + hostname)


def _hostname_allowed(url: str, allowed_hosts: list[str]) -> bool:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    for raw in allowed_hosts:
        pattern = raw.lower().strip().rstrip(".")
        if pattern.startswith("*."):
            root = pattern[2:]
            if host == root or host.endswith("." + root):
                return True
        elif host == pattern:
            return True
    return False


def _private_session_id(namespace: str, session: str) -> str:
    shared_read = automatic_session(namespace, session)
    if shared_read:
        return shared_read
    digest = hashlib.sha256(session.encode()).hexdigest()[:32]
    prefix = "auto-m" if session.startswith("auto-") else "m"
    return f"{prefix}{namespace[:12]}-{digest}"


def _backend_headers():
    headers = {"X-Request-ID": REQUEST_ID.get(),
               "X-Dethrottled-Caller-Authorization": CALLER_AUTHORIZATION.get()}
    if MCP_BACKEND_TOKEN:
        headers["Authorization"] = "Bearer " + MCP_BACKEND_TOKEN
        headers["User-Agent"] = f"dethrottled-mcp/{ADAPTER_VERSION}"
    return headers


def _backend_result(response):
    if response.status_code == 422:
        detail = response.json().get("detail", [])
        if isinstance(detail, list):
            detail = "; ".join(
                ".".join(map(str, item.get("loc", []))) + ": " + item.get("msg", "invalid")
                for item in detail if isinstance(item, dict))
        raise ValueError("Invalid tool input: " + str(detail)[:1000])
    if response.status_code >= 400:
        try:
            detail = response.json()
        except ValueError:
            detail = {"detail": "backend request failed"}
        raise ValueError(json.dumps({"http_status": response.status_code,
            "detail": detail, "retry_after": response.headers.get("Retry-After")})[:2000])
    return mcp_next_actions(response.json(), MCP_TOOL_PROFILE)


async def _backend_get(path: str, params: dict[str, Any] | None = None) -> Any:
    require_scope("corpus" if path.startswith("/corpus/") else "web")
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, trust_env=False) as client:
        response = await client.get(f"{MCP_BACKEND_URL}{path}", params=params,
                                    headers=_backend_headers())
        return _backend_result(response)


async def _backend_post(
    path: str,
    payload: dict[str, Any],
    timeout: float | None = None,
) -> Any:
    require_scope("drive" if path == "/drive" else "web")
    if path in {"/fetch", "/extract-with-links", "/drive", "/jobs/fetch", "/site/crawl",
                "/documents/read", "/documents/image"}:
        payload = dict(payload, public_only=True)
    if path in {"/fetch", "/extract-with-links", "/research", "/search-and-fetch",
                "/search", "/v2/search",
                "/documents/read", "/documents/status", "/documents/image",
                "/jobs/fetch", "/jobs/read",
                "/jobs/cancel", "/jobs/resume", "/documents/structure", "/site/crawl", "/drive"}:
        payload = dict(payload, evidence_namespace=CLAIMS.get()["namespace"])
    if path in {"/fetch", "/extract-with-links", "/research", "/search-and-fetch"}:
        timeout = max(timeout or REQUEST_TIMEOUT,
                      600 if path in {"/research", "/search-and-fetch"} else 240)
    async with httpx.AsyncClient(
        timeout=timeout or REQUEST_TIMEOUT, trust_env=False
    ) as client:
        response = await client.post(f"{MCP_BACKEND_URL}{path}", json=payload,
                                     headers=_backend_headers())
        return _backend_result(response)





def _compact_tool_result(result):
    """Keep every content block and structured payload; compact JSON text only."""
    def blocks(items):
        out = []
        for block in items:
            if isinstance(block, TextContent):
                try:
                    value = json.loads(block.text)
                except (ValueError, TypeError):
                    pass
                else:
                    block = block.model_copy(update={"text": json.dumps(
                        value, ensure_ascii=False, separators=(",", ":"))})
            out.append(block)
        return out

    if isinstance(result, CallToolResult):
        return result.model_copy(update={"content": blocks(result.content)})
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], dict):
        return blocks(result[0]), result[1]
    if isinstance(result, (list, tuple)):
        return blocks(result)
    return result


class StrictFastMCP(FastMCP):
    """Validate unexpected tool arguments before the SDK can silently drop them."""
    async def call_tool(self, name, arguments):
        return _compact_tool_result(await super().call_tool(name, arguments))

    def add_tool(self, fn, *args, **kwargs):
        # The same description on every Python: 3.13 strips docstring indentation at
        # compile time, 3.12 (the images) sends it, four spaces a line, to every client.
        kwargs.setdefault("description", inspect.cleandoc(fn.__doc__ or ""))
        super().add_tool(fn, *args, **kwargs)
        name = kwargs.get("name") or (args[0] if args else None) or fn.__name__
        tool = self._tool_manager.get_tool(name)
        model = tool.fn_metadata.arg_model
        model.model_config["extra"] = "forbid"
        model.model_rebuild(force=True)
        tool.parameters = _compact_schema(model.model_json_schema(by_alias=True))


def _compact_schema(node: Any) -> Any:
    """The advertised schema without pydantic's noise, which every session pays for:
    `title` repeats the property name, and an optional argument's `anyOf [T, null]`
    with `default: null` says no more than leaving it out. Calls are still validated
    against the full pydantic model (extra=forbid), so nothing is loosened."""
    if isinstance(node, list):
        return [_compact_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    named = {"properties", "$defs"}  # their keys are argument names, not keywords
    node = {key: ({name: _compact_schema(sub) for name, sub in value.items()}
                  if key in named and isinstance(value, dict) else _compact_schema(value))
            for key, value in node.items() if key != "title"}
    options = node.get("anyOf")
    if (isinstance(options, list) and len(options) == 2 and {"type": "null"} in options
            and node.get("default", None) is None):
        kept = next(option for option in options if option != {"type": "null"})
        node = {**{k: v for k, v in node.items() if k not in {"anyOf", "default"}}, **kept}
    return node


mcp = StrictFastMCP(
    "dethrottled MCP",
    instructions=AGENT_WORKFLOW,
    streamable_http_path="/mcp",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(allowed_hosts=ALLOWED_HOSTS),
)


# SDK 1.x exposes version on its low-level server, not the FastMCP constructor.
# Keep the wire application identity distinct from the SDK dependency version.
mcp._mcp_server.version = ADAPTER_VERSION




async def search(
    query: str,
    limit: Annotated[int, Field(ge=1, le=MAX_RESULTS)] = 5,
    fresh: bool = False,
    rank: bool = False,
    corpus: int = 0,
    recency: float = 0.0,
    categories: Literal["", "news", "academic"] = "",
    language: str = "",
    profile: Literal["fast", "web", "balanced", "thorough", "news", "academic"] = "web",
    engines: str = "",
    ranking: Literal["source", "bm25", "fusion"] = "source",
    prefer_domains: list[str] | None = None,
    domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
    diagnostics: bool = False,
    cache_mode: Literal["use", "refresh", "bypass"] = "use",
    max_age: float | None = None,
) -> Any:
    """Find pages: ranked results with url, title, snippet and the engines that found each.

    profile web (general), news, academic, thorough. Leave engines unset: search falls
    back across engines by itself. diagnostics=true adds outcome/degraded and attempts.
    domains/exclude_domains restrict hosts; prefer_domains only reorders.
    """
    return await _backend_post("/v2/search" if diagnostics else "/search", {
        "query": query,
        "limit": _bounded_int(limit, 1, MAX_RESULTS),
        "fresh": fresh,
        "rank": rank,
        "corpus": _bounded_int(corpus, 0, 20),
        "recency": recency,
        "categories": categories,
        "language": language,
        "profile": profile, "engines": engines, "cache_mode": cache_mode, "max_age": max_age,
        "ranking": ranking, "prefer_domains": prefer_domains or [],
        "domains": domains or [], "exclude_domains": exclude_domains or [],
    })


@mcp.resource("dethrottled://skill", name="skill", mime_type="text/markdown",
              description="The agent skill shipped with the running dethrottled build. "
                          "Its sha256 is skill_sha256 in /v2/capabilities.")
async def skill_resource() -> str:
    """The skill as the backend serves it (GET /skill), so it matches the build."""
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, trust_env=False) as client:
        response = await client.get(f"{MCP_BACKEND_URL}/skill",
                                    headers=_backend_headers())
        response.raise_for_status()
        return response.text


@mcp.resource("dethrottled://changelog", name="changelog", mime_type="application/json",
              description="What changed in each dethrottled release, newest first, with a "
                          "breaking flag per change (GET /v2/changelog).")
async def changelog_resource() -> str:
    """The running build's changelog, so a client sees what changed, not just a hash."""
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, trust_env=False) as client:
        response = await client.get(f"{MCP_BACKEND_URL}/v2/changelog",
                                    headers=_backend_headers())
        response.raise_for_status()
        return response.text


async def fetch(
    urls: list[str] | None = None,
    max_chars: Annotated[int, Field(ge=1, le=MAX_CHARS)] = 12000,
    format: Literal["text", "links", "html"] = "text",
    render: Literal["auto", "always", "never"] = "auto",
    fresh: bool = False,
    cache_mode: Literal["use", "refresh", "bypass"] = "use",
    max_age: float | None = None,
    wait_for: str = "",
    render_delay: Annotated[float, Field(ge=0, le=5)] = 0.5,
    headed_fallback: bool = False,
    focus: str = "",
    response_format: Literal["detailed", "concise"] = "concise",
    recovery: Literal["auto", "manual"] = "auto",
    ocr_language: str = "",
    document_mode: Literal["auto", "native"] = "auto",
    ocr_mode: Literal["auto", "always", "never"] = "auto",
    page_start: Annotated[int, Field(ge=1)] = 1,
    page_end: Annotated[int | None, Field(ge=1)] = None,
    row_start: Annotated[int, Field(ge=1)] = 1,
    row_end: Annotated[int | None, Field(ge=1)] = None,
    sheet: str = "",
    max_cell_chars: Annotated[int | None, Field(ge=1, le=1000000)] = None,
    selectors: dict[str, dict[str, Any]] | None = None,
    url: str = "",
    if_changed_from: Annotated[str | None, Field(pattern=r"^[0-9a-f]{64}$")] = None,
    links: bool = False,
) -> Any:
    """Read pages you have URLs for: urls=[...], or url="..." for one.

    focus returns only the passages relevant to a question, with a document_id for
    follow-ups (document action=read). Recovery is automatic, including a browser
    for JavaScript pages and challenges; recovery=manual leaves it to you. Follow
    workflow.next_actions for continuation, page and row calls. quality=ok means
    text was extracted, not that the answer is there; keep partial-read warnings.
    format   text (default) | links (anchors kept as markdown) | html (the source)
    render   auto (browser only if needed) | always | never (fast tiers only)
    page_start/end, row_start/end, sheet  PDF pages and table rows
    selectors  {field: {selector, attribute, all, required, max_matches, max_chars}}
             reads the HTML; check structured_status separately from quality
    if_changed_from  a document_sha256 from an earlier plain read: an unchanged
             page comes back unchanged=true with no text
    links=true  the page's resolved outbound links as well (only urls, max_chars,
             render and fresh apply)
    """
    if not urls and url:
        urls = [url]
    if not urls:
        raise ValueError("fetch needs urls=[...] (or url=... for one page)")
    if links:
        # The links read takes only these; refuse the rest rather than drop them.
        local = locals()
        stray = sorted(name for name, default in _FETCH_DEFAULTS.items()
                       if name not in {"urls", "url", "max_chars", "render", "fresh", "links"}
                       and local[name] != default)
        if stray:
            raise ValueError("fetch links=true does not take: " + ", ".join(stray))
        return await extract_with_links(urls, max_chars=max_chars, render=render,
                                        fresh=fresh)
    return await _backend_post("/fetch", {
        "urls": _bounded_urls(urls),
        "max_chars": _bounded_int(max_chars, 1, MAX_CHARS),
        "format": format,
        "render": render,
        "fresh": fresh,
        "cache_mode": cache_mode, "max_age": max_age, "wait_for": wait_for,
        "render_delay": render_delay, "headed_fallback": headed_fallback,
        "focus": focus, "response_format": response_format, "recovery": recovery,
        "ocr_language": ocr_language,
        "page_start": page_start, "page_end": page_end, "ocr_mode": ocr_mode,
        "document_mode": document_mode,
        "row_start": row_start, "row_end": row_end, "sheet": sheet,
        "max_cell_chars": max_cell_chars,
        "selectors": selectors or {},
        **({"if_changed_from": if_changed_from} if if_changed_from else {}),
    })


_FETCH_DEFAULTS = {name: parameter.default for name, parameter in
                   inspect.signature(fetch).parameters.items()}


async def extract_with_links(
    urls: list[str],
    max_chars: Annotated[int, Field(ge=1, le=MAX_CHARS)] = 12000,
    render: Literal["auto", "always", "never"] = "auto",
    fresh: bool = False,
) -> Any:
    """Read public URLs while retaining resolved outbound links."""
    return await _backend_post("/extract-with-links", {
        "urls": _bounded_urls(urls),
        "max_chars": _bounded_int(max_chars, 1, MAX_CHARS),
        "render": render,
        "fresh": fresh,
    })


async def search_and_fetch(
    query: str,
    limit: Annotated[int, Field(ge=1, le=MAX_RESULTS)] = 3,
    max_chars: Annotated[int, Field(ge=1, le=MAX_CHARS)] = 3000,
    rank: bool = False,
    render: Literal["auto", "always", "never"] = "auto",
    fresh: bool = False,
    document_mode: Literal["auto", "native"] = "auto",
    ocr_mode: Literal["auto", "always", "never"] = "auto",
    ocr_language: str = "",
    profile: Literal["fast", "web", "balanced", "thorough", "news", "academic"] = "web",
    engines: str = "",
    ranking: Literal["source", "bm25", "fusion"] = "source",
    prefer_domains: list[str] | None = None,
    domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
    cache_mode: Literal["use", "refresh", "bypass"] = "use",
    max_age: float | None = None,
    response_format: Literal["detailed", "concise"] = "detailed",
) -> Any:
    """Find pages and read the top results in one call (search options plus fetch's
    render, document and OCR options)."""
    return await _backend_post("/search-and-fetch", {
        "query": query,
        "limit": _bounded_int(limit, 1, MAX_RESULTS),
        "max_chars": _bounded_int(max_chars, 1, MAX_CHARS),
        "rank": rank,
        "render": render,
        "fresh": fresh, "ocr_mode": ocr_mode,
        "document_mode": document_mode, "ocr_language": ocr_language,
        "profile": profile, "engines": engines, "ranking": ranking,
        "prefer_domains": prefer_domains or [], "cache_mode": cache_mode, "max_age": max_age,
        "domains": domains or [], "exclude_domains": exclude_domains or [],
        "response_format": response_format,
    })


async def research(
    question: str,
    queries: list[str] | None = None,
    max_sources: Annotated[int, Field(ge=1, le=20)] = 10,
    max_chars: Annotated[int, Field(ge=500, le=120000)] = 12000,
    fresh: bool = False,
    engines: str = "",
    profile: Literal["web", "balanced", "thorough", "academic", "news"] = "web",
    follow_assets: bool = True,
    categories: Literal["", "news", "academic"] = "",
    response_format: Literal["detailed", "concise"] = "concise",
    domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
    max_ms: Annotated[int, Field(ge=0, le=600000)] | None = None,
) -> dict[str, Any]:
    """Gather cited sources and excerpts for a question across several searches: an
    evidence bundle for you to assess, not a written report.

    queries adds facets (up to ten). max_ms bounds the call (server default 20 s;
    0 = no limit); what was read comes back and the rest is listed as unread.
    """
    if len(queries or []) > 10:
        raise ValueError("at most ten research facets are supported")
    return await _backend_post("/research", {
        "question": question,
        "queries": queries or [],
        "max_sources": _bounded_int(max_sources, 1, 20),
        "max_chars": _bounded_int(max_chars, 500, 120000),
        "fresh": fresh, "follow_assets": follow_assets, "engines": engines, "profile": profile,
        "categories": categories, "response_format": response_format,
        "domains": domains or [], "exclude_domains": exclude_domains or [],
        **({"max_ms": 0 if max_ms == 0 and not isinstance(max_ms, bool)
            else _bounded_int(max_ms, 1000, 600000)} if max_ms is not None else {}),
    }, timeout=600)


class BrowserStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["goto", "click", "fill", "type", "press", "select", "check", "uncheck",
                    "hover", "wait", "wait_for", "text", "html", "attr", "count", "snapshot",
                    "url", "title", "download", "network", "checkpoint",
                    "tabs", "switch_tab", "history", "read_state", "scroll", "expand_details",
                    "settle"]
    frame: str = Field(default="", max_length=1000,
                       description="CSS selector for an allowed iframe")
    selector: str = Field(default="", max_length=1000)
    value: str = Field(default="", max_length=4000)
    url: str = Field(default="", max_length=2048)
    ms: int = Field(default=1000, ge=0, le=30000)
    delay_ms: int = Field(default=0, ge=0, le=1000)
    name: str = Field(default="", max_length=200)
    index: int = Field(default=0, ge=0, le=500)
    limit: int = Field(default=10, ge=1, le=10, description="Snapshot/network list limit")
    max_chars: int | None = Field(default=None, ge=1, le=1000000,
                                 description="Text/HTML output limit; preserves existing defaults")


async def drive(
    steps: list[BrowserStep] | None = None,
    session: str = "",
    url: str = "",
    allowed_hosts: list[str] | None = None,
    canaries: list[str] | None = None,
    screenshot: Literal["never", "failure", "canary", "always"] = "failure",
    screenshot_full_page: bool = False,
    include_events: bool = True,
    close_session: bool = False,
    timeout_ms: Annotated[int, Field(ge=1000, le=180000)] = 45000,
    operation_id: str = "",
    ocr_language: str = "",
) -> dict[str, Any]:
    """Operate a real browser in steps, with structured evidence of what happened.

    Navigate (url, or a goto step), snapshot to find controls, then act. Reuse the
    returned session.id for later calls; close_session when done. allowed_hosts is
    derived from navigation URLs unless set (hostnames, no ports).
    download   captures a file from a control (selector); returns document_id
    network    same-host XHR/fetch responses since the session began; name=body with
               selector=response_id reads one (no headers)
    read_state, scroll, expand_details, settle  loading, details and lazy content
    checkpoint saves cookies and storage for a restart; frame scopes to an iframe;
               tabs/switch_tab follow popups; history lists recent outcomes
    canaries   strings to watch for in the page, title, URL, dialogs and console
    screenshot never | failure (default) | canary | always (returned as an image)
    """
    if operation_id and not session:
        raise ValueError("operation_id requires an explicit named session")
    clean_steps = [step.model_dump(exclude_none=True) if isinstance(step, BrowserStep)
                   else step for step in (steps or [])]
    if len(clean_steps) > 40 or any(not isinstance(step, dict) for step in clean_steps):
        raise ValueError("steps must contain at most 40 objects")
    hosts = allowed_hosts or []
    navigation_urls = ([url] if url else []) + [
        str(step.get("url")) for step in clean_steps
        if str(step.get("action", "")).lower() == "goto" and step.get("url")
    ]
    if any(not _public_url(item) for item in navigation_urls):
        raise ValueError("public HTTP(S) navigation URLs are required")
    if navigation_urls and not hosts:
        hosts = sorted({urlsplit(item).hostname.lower() for item in navigation_urls})
    if len(hosts) > 32 or any(not _public_hostname(host) for host in hosts):
        raise ValueError("allowed_hosts must contain public hostnames without ports; "
                         "omit allowed_hosts to derive it from validated navigation URLs")
    if any(not _hostname_allowed(item, hosts) for item in navigation_urls):
        raise ValueError("navigation URL must match allowed_hosts")
    if screenshot not in {"never", "failure", "canary", "always"}:
        raise ValueError("invalid screenshot mode")
    bounded_timeout = _bounded_int(timeout_ms, 1000, 180000)
    if not session and navigation_urls:
        session = f"auto-{secrets.token_hex(8)}"
    elif not session and clean_steps:
        raise ValueError(
            "session is required for stateful drive steps; navigate first "
            "and reuse the returned session.id"
        )
    internal_session = (
        _private_session_id(MCP_KEY_NAMESPACE.get(), session) if session else ""
    )
    payload = {
        "steps": clean_steps,
        "session": internal_session,
        "url": url,
        "allowed_hosts": hosts,
        "canaries": (canaries or [])[:20],
        "screenshot": screenshot,
        "screenshot_full_page": screenshot_full_page,
        "include_events": include_events,
        "close_session": close_session,
        "timeout_ms": bounded_timeout,
        "operation_id": operation_id, "ocr_language": ocr_language,
    }
    result = await _backend_post(
        "/drive", payload, timeout=max(REQUEST_TIMEOUT, bounded_timeout / 1000 + 20)
    )
    if session and isinstance(result, dict):
        returned_session = result.get("session")
        if isinstance(returned_session, dict) and returned_session.get("id") == internal_session:
            returned_session["id"] = session
    # Preserve the object output contract while making pixels consumable by
    # MCP vision clients, rather than burying base64 in a text-only object.
    screenshot = result.pop("screenshot_b64", None)
    if screenshot:
        return CallToolResult(content=[
            TextContent(type="text", text=json.dumps(result, ensure_ascii=False)),
            ImageContent(type="image", data=screenshot, mimeType="image/png")],
            structuredContent=result)
    return result


async def read_document(document_id: str, focus: str = "", offset: int = 0,
                        max_chars: Annotated[int, Field(ge=1, le=1000000)] = 12000,
                        response_format: Literal["detailed", "concise"] = "concise",
                        reparse: bool = False, row_start: int = 1, row_end: int | None = None,
                        sheet: str = "", max_cell_chars: int | None = None,
                        page_start: int = 1, page_end: int | None = None,
                        document_mode: Literal["auto", "native"] = "auto",
    ocr_mode: Literal["auto", "always", "never"] = "auto",
                        ocr_language: str = ""
                        ) -> dict[str, Any]:
    """Reopen retained source evidence without another origin request.

    Use focus for a new question or offset/next_offset to continue reading.
    Follow workflow.next_actions for later text/pages/rows. Reparse controls need
    source bytes; missing bytes are reacquired automatically if their hash still
    matches the retained version. Otherwise refetch the current source or capture
    a browser export. The document hash identifies the retained
    version, not current web freshness.
    """
    return await _backend_post("/documents/read", {"document_id": document_id,
        "focus": focus, "offset": offset, "max_chars": max_chars,
        "response_format": response_format, "reparse": reparse, "row_start": row_start,
        "row_end": row_end, "sheet": sheet, "max_cell_chars": max_cell_chars,
        "page_start": page_start, "page_end": page_end, "ocr_mode": ocr_mode,
        "document_mode": document_mode,
        "ocr_language": ocr_language})


async def document_status(url: str | None = None, document_id: str | None = None,
                          compare_to: str | None = None) -> dict[str, Any]:
    """Look up your retained evidence by exact URL or document ID without a network read.

    Supply exactly one of url or document_id. Optionally compare the retained
    version with another document ID for the same URL. This never checks the origin.
    """
    return await _backend_post("/documents/status", {
        "url": url, "document_id": document_id, "compare_to": compare_to})


async def view_document_image(document_id: str, page: int = 1,
                              crop: tuple[int,int,int,int] | None = None,
                              max_dimension: int = 2400) -> CallToolResult:
    """Inspect retained PDF/image pixels to verify OCR, charts and numeric tables.

    Uses captured source bytes or automatically reacquires a hashed HTTP source.
    A changed source returns a version conflict rather than misleading pixels.
    Crop coordinates refer
    to the original rendered image before scaling; PDF pages render at 200 DPI.
    """
    result = await _backend_post("/documents/image", {"document_id": document_id,
        "page": page, "crop": crop, "max_dimension": max_dimension})
    pixels = result.pop("image_b64")
    return CallToolResult(content=[TextContent(type="text",text=json.dumps(result)),
                                  ImageContent(type="image",data=pixels,mimeType="image/png")])


async def start_fetch_job(urls: list[str], operation_id: str = "", focus: str = "",
                           render: Literal["auto", "always", "never"] = "auto",
                           max_chars: Annotated[int, Field(ge=1, le=1000000)] = 12000,
                           wait_for: str = "", fresh: bool = False,
                           ocr_language: str = "", page_start: int = 1,
                           document_mode: Literal["auto", "native"] = "auto",
    ocr_mode: Literal["auto", "always", "never"] = "auto",
                           page_end: int | None = None,
                           headed_fallback: bool = False,
                           row_start: int = 1, row_end: int | None = None, sheet: str = "",
                           max_cell_chars: int | None = None,
                           selectors: dict[str, dict[str, Any]] | None = None,
                           response_format: Literal["detailed", "concise"] = "detailed",
                           ) -> dict[str, Any]:
    """Start durable page reads and receive sources as they finish via read_fetch_job.

    Reuse an operation_id only for retrying the identical request. Continue
    polling to read every source; an early useful source need not end coverage.
    """
    return await _backend_post("/jobs/fetch", {"urls": _bounded_urls(urls),
        "operation_id": operation_id, "focus": focus, "render": render,
        "max_chars": max_chars, "wait_for": wait_for, "fresh": fresh,
        "ocr_language": ocr_language, "page_start": page_start, "page_end": page_end,
        "ocr_mode": ocr_mode,
        "document_mode": document_mode,
        "headed_fallback": headed_fallback, "row_start": row_start,
        "row_end": row_end, "sheet": sheet, "max_cell_chars": max_cell_chars,
        "selectors": selectors or {}, "response_format": response_format})


async def read_fetch_job(job_id: str, cursor: int = 0) -> dict[str, Any]:
    """Read new completed sources; reuse next_cursor and respect poll_after_ms.

    Results persist for 24 hours across client disconnects. A server restart
    marks unfinished jobs interrupted; already completed sources remain readable.
    Use resume_fetch_job when resume_available is true.
    """
    return await _backend_post("/jobs/read", {"job_id": job_id, "cursor": cursor})


async def cancel_fetch_job(job_id: str) -> dict[str, Any]:
    """Stop scheduling new reads. In-flight network/OCR calls may still finish."""
    return await _backend_post("/jobs/cancel", {"job_id": job_id})


async def resume_fetch_job(job_id: str) -> dict[str, Any]:
    """Resume an interrupted/cancelled read job, retaining completed source rows.

    Only missing source positions are fetched. This resumes reads, never browser
    mutations. Poll read_fetch_job afterward using the previous next_cursor.
    """
    return await _backend_post("/jobs/resume", {"job_id": job_id})


async def inspect_document(document_id: str, focus: str = "", offset: int = 0,
                           limit: Annotated[int, Field(ge=1, le=100)] = 30) -> dict[str, Any]:
    """Get structured retained-text blocks, exact quotes and versioned citation selectors.

    Use after fetch/read_document for precise evidence, headings and table rows.
    Offsets refer to canonical retained text, not HTML bytes or inferred geometry.
    A returned_row is an extraction ordinal, not a physical spreadsheet row.
    """
    return await _backend_post("/documents/structure", {"document_id": document_id,
        "focus": focus, "offset": offset, "limit": limit})


async def crawl_site(urls: list[str] | None = None,
                     max_pages: Annotated[int, Field(ge=1, le=50)] = 10,
                     max_depth: Annotated[int, Field(ge=0, le=5)] = 2,
                     path_prefix: str = "/",
                     render: Literal["auto", "always", "never"] = "auto",
                     mode: Literal["crawl", "map"] = "crawl",
                     max_discovery_requests: Annotated[int, Field(ge=1, le=20)] = 5,
                     url: str = "",
                     ) -> dict[str, Any]:
    """Read and keep linked or sitemap pages within one site, with coverage.

    Seed URLs from one origin (a sitemap.xml works). Returns document handles, failures,
    the frontier and continuation_urls for a further bounded run. mode=map lists URLs
    from seeds and sitemaps without reading them; max_discovery_requests bounds that.
    """
    if not urls and url:
        urls = [url]
    if not urls:
        raise ValueError("crawl_site needs urls=[...] (or url=... for one site)")
    return await _backend_post("/site/crawl", {"urls": _bounded_urls(urls),
        "max_pages": max_pages, "max_depth": max_depth, "path_prefix": path_prefix,
        "render": render, "mode": mode,
        "max_discovery_requests": max_discovery_requests}, timeout=600)


async def corpus_search(query: str,
                        limit: Annotated[int, Field(ge=1, le=10)] = 5, floor: float | None = None,
                        mode: Literal["auto", "semantic", "lexical", "hybrid"] = "auto",
                        domains: list[str] | None = None,
                        support: Literal["standard", "broad"] = "standard") -> Any:
    """Search evidence kept from earlier public reads. Start with support=standard;
    broad adds warned single-model and cross-language candidates. Check each passage's
    text and query_anchors: matches are candidates, not verified answers."""
    params: dict[str, Any] = {"q": query, "limit": _bounded_int(limit, 1, 10), "mode": mode}
    if support != "standard":
        params["support"] = support
    if floor is not None:
        params["floor"] = float(floor)
    if domains:
        params["domains"] = ",".join(domains)
    return await _backend_get("/corpus/search", params)


async def corpus_stats() -> dict[str, Any]:
    """Return local corpus page and passage counts."""
    return await _backend_get("/corpus/stats")


async def ready() -> dict[str, Any]:
    """Return search-source readiness, distinct from process liveness."""
    return await _backend_get("/ready")


async def capabilities() -> dict[str, Any]:
    """List installed search, read, browser-drive, and extraction capabilities."""
    return await _backend_get("/v2/capabilities")


async def status() -> dict[str, Any]:
    """Return configured components, providers, and profiles."""
    return await _backend_get("/v2/status")


async def stats() -> dict[str, Any]:
    """Return cache, fetch-tier, budget, and domain-health counters."""
    return await _backend_get("/stats")












# ── 1.12 merged tools ───────────────────────────────────────────────────────
# Each forwards only the arguments its action uses and refuses the rest, so a
# merged schema cannot silently drop an argument meant for another action.
def _for_action(tool: str, action: str, given: dict[str, Any], allowed: set[str]) -> dict:
    stray = sorted(k for k, v in given.items() if v is not None and k not in allowed)
    if stray:
        raise ValueError(f"{tool} action={action} does not take: {', '.join(stray)}")
    return {k: v for k, v in given.items() if v is not None}


_DOC_READ = {"document_id", "focus", "offset", "max_chars", "response_format", "reparse",
             "row_start", "row_end", "sheet", "max_cell_chars", "page_start", "page_end",
             "document_mode", "ocr_mode", "ocr_language"}


async def document(
    action: Literal["read", "structure", "image", "status"],
    document_id: str | None = None,
    url: str | None = None,
    compare_to: str | None = None,
    focus: str | None = None,
    offset: Annotated[int | None, Field(ge=0)] = None,
    max_chars: Annotated[int | None, Field(ge=1, le=1000000)] = None,
    limit: Annotated[int | None, Field(ge=1, le=100)] = None,
    page: Annotated[int | None, Field(ge=1)] = None,
    crop: tuple[int, int, int, int] | None = None,
    max_dimension: Annotated[int | None, Field(ge=512, le=4000)] = None,
    page_start: Annotated[int | None, Field(ge=1)] = None,
    page_end: Annotated[int | None, Field(ge=1)] = None,
    row_start: Annotated[int | None, Field(ge=1)] = None,
    row_end: Annotated[int | None, Field(ge=1)] = None,
    sheet: str | None = None,
    max_cell_chars: Annotated[int | None, Field(ge=1, le=1000000)] = None,
    reparse: bool | None = None,
    document_mode: Literal["auto", "native"] | None = None,
    ocr_mode: Literal["auto", "always", "never"] | None = None,
    ocr_language: str | None = None,
    response_format: Literal["detailed", "concise"] | None = None,
) -> dict[str, Any]:
    """Work with evidence you already retained (a document_id from fetch, crawl or drive),
    without another request to the site.

    action=read     more text: offset/next_offset, a new focus, page_start/end or
                    row_start/end (reparse=true re-reads source bytes)
    action=structure  blocks, tables and exact quote selectors (focus, offset, limit)
    action=image    source pixels of a PDF page or image (page, crop, max_dimension),
                    to check OCR, charts and numbers; needs a vision-capable client
    action=status   your retained evidence by url or document_id, optionally compare_to
                    another document_id; never contacts the site
    The document hash names the retained version, not current web freshness.
    """
    given = {"document_id": document_id, "url": url, "compare_to": compare_to,
             "focus": focus, "offset": offset, "max_chars": max_chars, "limit": limit,
             "page": page, "crop": crop, "max_dimension": max_dimension,
             "page_start": page_start, "page_end": page_end, "row_start": row_start,
             "row_end": row_end, "sheet": sheet, "max_cell_chars": max_cell_chars,
             "reparse": reparse, "document_mode": document_mode, "ocr_mode": ocr_mode,
             "ocr_language": ocr_language, "response_format": response_format}
    if action == "status":
        body = _for_action("document", action, given, {"document_id", "url", "compare_to"})
        if bool(body.get("url")) == bool(body.get("document_id")):
            raise ValueError("document action=status needs exactly one of url or document_id")
        return await _backend_post("/documents/status", body)
    if not document_id:
        raise ValueError(f"document action={action} needs document_id")
    if action == "read":
        body = _for_action("document", action, given, _DOC_READ)
        body.setdefault("max_chars", 12000)
        body.setdefault("response_format", "concise")
        return await _backend_post("/documents/read", body)
    if action == "structure":
        body = _for_action("document", action, given,
                           {"document_id", "focus", "offset", "limit"})
        return await _backend_post("/documents/structure", body)
    body = _for_action("document", action, given,
                       {"document_id", "page", "crop", "max_dimension"})
    result = await _backend_post("/documents/image", body)
    pixels = result.pop("image_b64")
    return CallToolResult(content=[TextContent(type="text", text=json.dumps(result)),
                                   ImageContent(type="image", data=pixels,
                                                mimeType="image/png")])


_JOB_START = {"urls", "operation_id", "focus", "render", "max_chars", "wait_for", "fresh",
              "ocr_language", "page_start", "page_end", "document_mode", "ocr_mode",
              "headed_fallback", "row_start", "row_end", "sheet", "max_cell_chars",
              "selectors", "response_format"}


async def fetch_job(
    action: Literal["start", "read", "cancel", "resume"],
    job_id: str | None = None,
    cursor: Annotated[int | None, Field(ge=0)] = None,
    urls: list[str] | None = None,
    operation_id: str | None = None,
    focus: str | None = None,
    render: Literal["auto", "always", "never"] | None = None,
    max_chars: Annotated[int | None, Field(ge=1, le=1000000)] = None,
    wait_for: str | None = None,
    fresh: bool | None = None,
    headed_fallback: bool | None = None,
    page_start: Annotated[int | None, Field(ge=1)] = None,
    page_end: Annotated[int | None, Field(ge=1)] = None,
    row_start: Annotated[int | None, Field(ge=1)] = None,
    row_end: Annotated[int | None, Field(ge=1)] = None,
    sheet: str | None = None,
    max_cell_chars: Annotated[int | None, Field(ge=1, le=1000000)] = None,
    selectors: dict[str, dict[str, Any]] | None = None,
    document_mode: Literal["auto", "native"] | None = None,
    ocr_mode: Literal["auto", "always", "never"] | None = None,
    ocr_language: str | None = None,
    response_format: Literal["detailed", "concise"] | None = None,
) -> dict[str, Any]:
    """Durable background reads for many or slow URLs.

    action=start   urls plus fetch's read options; returns job_id. Reuse an
                   operation_id only to retry the identical request.
    action=read    job_id and cursor: new finished sources, next_cursor and
                   poll_after_ms. Keep polling until every source is read.
    action=cancel  stop scheduling new reads (in-flight reads may finish)
    action=resume  continue an interrupted or cancelled job; completed rows stay
    Results persist 24 hours across disconnects and restarts.
    """
    given = {"job_id": job_id, "cursor": cursor, "urls": urls, "operation_id": operation_id,
             "focus": focus, "render": render, "max_chars": max_chars, "wait_for": wait_for,
             "fresh": fresh, "headed_fallback": headed_fallback, "page_start": page_start,
             "page_end": page_end, "row_start": row_start, "row_end": row_end,
             "sheet": sheet, "max_cell_chars": max_cell_chars, "selectors": selectors,
             "document_mode": document_mode, "ocr_mode": ocr_mode,
             "ocr_language": ocr_language, "response_format": response_format}
    if action == "start":
        body = _for_action("fetch_job", action, given, _JOB_START)
        body["urls"] = _bounded_urls(body.get("urls") or [])
        body.setdefault("max_chars", 12000)
        body.setdefault("response_format", "detailed")
        return await _backend_post("/jobs/fetch", body)
    if not job_id:
        raise ValueError(f"fetch_job action={action} needs job_id")
    allowed = {"job_id", "cursor"} if action == "read" else {"job_id"}
    body = _for_action("fetch_job", action, given, allowed)
    if action == "read":
        body.setdefault("cursor", 0)
    return await _backend_post(f"/jobs/{action}", body)


_SECTIONS = {"capabilities": "/v2/capabilities", "status": "/v2/status", "ready": "/ready",
             "stats": "/stats", "corpus": "/corpus/stats"}


async def server_info(
    section: Literal["capabilities", "status", "ready", "stats", "corpus"] = "capabilities",
) -> dict[str, Any]:
    """What this server can do and how it is doing; for configuring or diagnosing.

    capabilities  installed search, read, browser and corpus features (start here)
    status        components, workers and engine health
    ready         search-source readiness (not process liveness)
    stats         counters: usage per route, loaded models, caches, corpus indexing
    corpus        corpus page and passage counts
    """
    return await _backend_get(_SECTIONS[section])


_ANNOTATIONS = {
    "read_only": ToolAnnotations(readOnlyHint=True, openWorldHint=True),
    "read_only_closed": ToolAnnotations(readOnlyHint=True, openWorldHint=False),
}
# The 1.11 surface, for MCP_TOOL_PROFILE=legacy (removed in 1.13).
_LEGACY = {
    "search": (search, ToolAnnotations(readOnlyHint=True, openWorldHint=True)),
    "fetch": (fetch, ToolAnnotations(readOnlyHint=True, openWorldHint=True)),
    "extract_with_links": (extract_with_links, _ANNOTATIONS["read_only"]),
    "search_and_fetch": (search_and_fetch, ToolAnnotations(readOnlyHint=True, openWorldHint=True)),
    "research": (research, ToolAnnotations(readOnlyHint=True, openWorldHint=True)),
    "drive": (drive, ToolAnnotations(
        readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True)),
    "read_document": (read_document, ToolAnnotations(readOnlyHint=True, openWorldHint=False)),
    "document_status": (document_status, ToolAnnotations(readOnlyHint=True, openWorldHint=False)),
    "view_document_image": (view_document_image, _ANNOTATIONS["read_only_closed"]),
    "start_fetch_job": (start_fetch_job, ToolAnnotations(readOnlyHint=True, openWorldHint=True)),
    "read_fetch_job": (read_fetch_job, ToolAnnotations(readOnlyHint=True, openWorldHint=False)),
    "cancel_fetch_job": (cancel_fetch_job, ToolAnnotations(
        readOnlyHint=False, idempotentHint=True)),
    "resume_fetch_job": (resume_fetch_job, ToolAnnotations(readOnlyHint=True, openWorldHint=True)),
    "inspect_document": (inspect_document, ToolAnnotations(readOnlyHint=True, openWorldHint=False)),
    "crawl_site": (crawl_site, ToolAnnotations(readOnlyHint=True, openWorldHint=True)),
    "corpus_search": (corpus_search, _ANNOTATIONS["read_only_closed"]),
    "corpus_stats": (corpus_stats, None),
    "ready": (ready, None),
    "capabilities": (capabilities, None),
    "status": (status, None),
    "stats": (stats, None),
}

_PROFILES = {
    "full": ["search", "fetch", "research", "search_and_fetch", "crawl_site", "corpus_search",
             "drive", "document", "fetch_job", "server_info"],
    "core": ["search", "fetch", "research", "document", "drive", "server_info"],
    "legacy": list(_LEGACY),
}
_NEW = {
    "document": (document, _ANNOTATIONS["read_only_closed"]),
    "fetch_job": (fetch_job, ToolAnnotations(readOnlyHint=False, idempotentHint=False,
                                             openWorldHint=True)),
    "server_info": (server_info, _ANNOTATIONS["read_only_closed"]),
}
for _name in _PROFILES[MCP_TOOL_PROFILE]:
    _fn, _annotations = _NEW[_name] if _name in _NEW else _LEGACY[_name]
    mcp.add_tool(_fn, name=_name, annotations=_annotations)
assert set(LEGACY_TOOLS) <= set(_LEGACY), "every merged 1.11 tool stays in the legacy profile"



async def _served_version():
    return (await backend_identity()).get("version")


app = VersionHeaderMiddleware(BackendIdentityMiddleware(AccessMiddleware(
    BearerAuthMiddleware(mcp.streamable_http_app()), mcp=True)),
    adapter_version=ADAPTER_VERSION, backend_version=_served_version)

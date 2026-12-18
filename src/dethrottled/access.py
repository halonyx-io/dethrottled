"""Shared public-adapter identity, revocation and cross-process admission.

Only token hashes are persisted. This module uses the standard library so an
MCP bridge and a REST gateway can share it without installing the web engine.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import hmac
import json
import math
import os
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path

CLAIMS = contextvars.ContextVar("access_claims", default=None)
CALLER_AUTHORIZATION = contextvars.ContextVar("caller_authorization", default="")
REQUEST_ID = contextvars.ContextVar("request_id", default="")


def automatic_session(namespace, alias):
    """Reserved read handles share one caller-scoped identity across adapters."""
    suffix = alias.removeprefix("auto-read-")
    if (not alias.startswith("auto-read-") or len(suffix) != 32
            or any(c not in "0123456789abcdef" for c in suffix)):
        return None
    return "auto-reader-" + hashlib.sha256((namespace + "|" + alias).encode()).hexdigest()[:32]


def read_session_alias(url, public_only):
    from urllib.parse import urlsplit
    scope = (urlsplit(url).hostname or "") + "|" + str(bool(public_only))
    return "auto-read-" + hashlib.sha256(scope.encode()).hexdigest()[:32]


class AccessError(Exception):
    def __init__(self, code, status=401, retry_after=1):
        self.code, self.status, self.retry_after = code, status, retry_after
        super().__init__(code)


class Registry:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.tokens = ()
        self.signature = None

    def verify(self, authorization):
        if not authorization.startswith("Bearer ") or not authorization[7:].strip():
            raise AccessError("missing_bearer_token")
        digest = hashlib.sha256(authorization[7:].strip().encode()).hexdigest()
        with self.lock:
            try:
                stat = self.path.stat()
                signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
                if signature != self.signature:
                    data = json.loads(self.path.read_text())
                    tokens = data["tokens"]
                    if not isinstance(tokens, list) or any(
                            not isinstance(t, dict) or len(t.get("sha256", "")) != 64
                            or any(c not in "0123456789abcdef" for c in t["sha256"])
                            or not isinstance(t.get("scopes", []), list) for t in tokens):
                        raise ValueError("invalid registry")
                    self.tokens, self.signature = tuple(tokens), signature
            except (OSError, ValueError, KeyError, TypeError) as exc:
                # A broken or deleted registry must not leave a revoked key alive.
                raise AccessError("credentials_unavailable", 503) from exc
            for item in self.tokens:
                if hmac.compare_digest(digest, item["sha256"]) and not item.get("revoked"):
                    return {"namespace": digest[:16], "label": item.get("label", "client"),
                            "scopes": item.get("scopes", [])}
        raise AccessError("invalid_bearer_token")


class Admission:
    def __init__(self, path, *, per_client=3, global_limit=8, per_minute=120):
        self.path = str(path)
        self.per_client, self.global_limit, self.per_minute = (
            per_client, global_limit, per_minute)
        self.initialized = False
        self.lock = threading.Lock()
        self.keeper = None

    def connection(self):
        with self.lock:
            if not self.initialized:
                keeper = sqlite3.connect(self.path, timeout=0.5, check_same_thread=False)
                keeper.execute("PRAGMA journal_mode=WAL")
                keeper.execute("PRAGMA synchronous=NORMAL")
                keeper.executescript("""
                    CREATE TABLE IF NOT EXISTS leases (
                        id TEXT PRIMARY KEY, client TEXT NOT NULL, expires REAL NOT NULL);
                    CREATE INDEX IF NOT EXISTS lease_client ON leases(client);
                    CREATE TABLE IF NOT EXISTS windows (
                        client TEXT NOT NULL, minute INTEGER NOT NULL, used INTEGER NOT NULL,
                        PRIMARY KEY(client,minute));
                """)
                keeper.commit()
                # Keep WAL open between requests. Closing the last connection
                # forces a checkpoint and disk sync even for temporary leases.
                self.keeper = keeper
                self.initialized = True
        db = sqlite3.connect(self.path, timeout=0.5)
        # Admission leases are ephemeral; evidence and jobs retain their own
        # durability settings. Transactions still serialize quota decisions.
        db.execute("PRAGMA synchronous=NORMAL")
        return db

    def __del__(self):
        keeper = getattr(self, "keeper", None)
        if keeper is not None:
            keeper.close()

    def acquire(self, namespace):
        now = time.time()
        minute, lease = int(now // 60), uuid.uuid4().hex
        try:
            with closing(self.connection()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM leases WHERE expires<=?", (now,))
                db.execute("DELETE FROM windows WHERE minute<?", (minute - 1,))
                active = db.execute("SELECT COUNT(*) FROM leases").fetchone()[0]
                mine = db.execute("SELECT COUNT(*) FROM leases WHERE client=?",
                                  (namespace,)).fetchone()[0]
                used = db.execute("SELECT used FROM windows WHERE client=? AND minute=?",
                                  (namespace, minute)).fetchone()
                if mine >= self.per_client:
                    raise AccessError("caller_busy", 429)
                if active >= self.global_limit:
                    raise AccessError("service_busy", 429)
                if used and used[0] >= self.per_minute:
                    raise AccessError("rate_limited", 429, max(1, math.ceil(60 - now % 60)))
                db.execute("INSERT INTO windows VALUES(?,?,1) ON CONFLICT(client,minute) "
                           "DO UPDATE SET used=used+1", (namespace, minute))
                # Reap leases left by crashed adapters; all adapter timeouts are smaller.
                db.execute("INSERT INTO leases VALUES(?,?,?)", (lease, namespace, now + 300))
            return lease
        except sqlite3.Error as exc:
            raise AccessError("admission_unavailable", 503) from exc

    def release(self, lease):
        try:
            with closing(self.connection()) as db, db:
                db.execute("DELETE FROM leases WHERE id=?", (lease,))
        except sqlite3.Error:
            pass  # Expiry reclaims the lease if a transient storage failure occurs.


def require_scope(scope):
    claims = CLAIMS.get()
    if claims is None or scope not in claims["scopes"]:
        raise AccessError("insufficient_scope", 403)


class VersionHeaderMiddleware:
    """Name the dethrottled build on every response an adapter sends.

    `X-Dethrottled-Version` is the API build that served the data (the backend's
    own header passes through untouched where there is one); responses the
    adapter makes itself (MCP traffic, its own /health, errors) get the
    backend's version as last observed, or the adapter's own when the backend
    has not answered. `X-Dethrottled-Adapter-Version` is the adapter's build.
    Until 1.9.9 only REST-forwarded responses carried the header, so an agent
    on MCP never saw it (Lumina, 1.9.8).
    """

    def __init__(self, app, *, adapter_version: str, backend_version=None):
        self.app = app
        self.adapter_version = adapter_version
        self.backend_version = backend_version

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        served = None
        if self.backend_version is not None:
            try:
                served = await self.backend_version()
            except Exception:  # never fail a response over its label
                served = None
        version = (served or self.adapter_version).encode()
        adapter = self.adapter_version.encode()

        async def labelled(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                names = {name.lower() for name, _ in headers}
                if b"x-dethrottled-version" not in names:
                    headers.append((b"x-dethrottled-version", version))
                if b"x-dethrottled-adapter-version" not in names:
                    headers.append((b"x-dethrottled-adapter-version", adapter))
                message = dict(message, headers=headers)
            await send(message)

        await self.app(scope, receive, labelled)


class AccessMiddleware:
    def __init__(self, app, *, registry=None, admission=None, mcp=False):
        self.app = app
        self.mcp = mcp
        self.registry = registry or Registry(os.environ.get(
            "DETHROTTLED_TOKEN_REGISTRY", "/etc/dethrottled-access/tokens.json"))
        self.admission = admission or Admission(os.environ.get(
            "DETHROTTLED_ADMISSION_DB", "/var/lib/dethrottled-access/admission.sqlite"),
            per_client=int(os.environ.get("DETHROTTLED_CLIENT_CONCURRENCY", "3")),
            global_limit=int(os.environ.get("DETHROTTLED_GLOBAL_CONCURRENCY", "8")),
            per_minute=int(os.environ.get("DETHROTTLED_REQUESTS_PER_MINUTE", "120")))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") == "/health":
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers", []))
        request_id = uuid.uuid4().hex
        lease = None
        try:
            try:
                authorization = headers.get(b"authorization", b"").decode("ascii")
            except UnicodeDecodeError as exc:
                raise AccessError("invalid_bearer_token") from exc
            claims = await asyncio.to_thread(self.registry.verify, authorization)
            path = scope.get("path", "")
            required = "drive" if path == "/drive" else (
                "corpus" if path.startswith("/corpus/") else "web")
            if not path.startswith("/mcp") and required not in claims["scopes"]:
                raise AccessError("insufficient_scope", 403)
            # The stateless adapter sends tool results in POST responses.
            # Idle SSE streams must not hold tool execution leases.
            if self.mcp and path.rstrip("/") == "/mcp" and scope.get("method") == "GET":
                await send({"type": "http.response.start", "status": 405,
                            "headers": [(b"allow", b"POST"),
                                        (b"x-request-id", request_id.encode())]})
                await send({"type": "http.response.body", "body": b""})
                return
            admission_started = time.monotonic()
            acquiring = asyncio.create_task(asyncio.to_thread(
                self.admission.acquire, claims["namespace"]))
            try:
                lease = await asyncio.shield(acquiring)
            except asyncio.CancelledError:
                # A cancelled caller must not strand a lease created by its thread.
                try:
                    abandoned = await acquiring
                    await asyncio.to_thread(self.admission.release, abandoned)
                except AccessError:
                    pass
                raise
            admission_ms = (time.monotonic() - admission_started) * 1000
        except AccessError as exc:
            limiter = ("request_rate" if exc.code == "rate_limited" else
                       "caller_concurrency" if exc.code == "caller_busy" else
                       "global_concurrency" if exc.code == "service_busy" else "access")
            detail = {"error": exc.code, "reason": exc.code, "limiter": limiter,
                      "retryable": exc.status in {429, 503},
                      "retry_after_seconds": exc.retry_after,
                      "retry_kind": "window" if exc.code == "rate_limited" else "poll",
                      "request_id": request_id}
            payload = detail
            if self.mcp and exc.status in {429, 503}:
                payload = {"jsonrpc": "2.0", "error": {
                    "code": -32000, "message": exc.code, "data": detail}}
                if scope.get("method") == "POST":
                    # Rejected requests never reach the SDK. Read only a bounded
                    # body to correlate their error; accepted streams are untouched.
                    try:
                        request = await asyncio.wait_for(self._rpc_request(receive), timeout=1)
                        if (isinstance(request, dict) and request.get("jsonrpc") == "2.0"
                                and isinstance(request.get("method"), str)
                                and type(request.get("id")) in {str, int}):
                            payload["id"] = request["id"]
                    except (ValueError, TypeError, asyncio.TimeoutError):
                        pass
            body = json.dumps(payload).encode()
            response_headers = [(b"content-type", b"application/json"),
                                (b"x-request-id", request_id.encode())]
            if exc.status == 401:
                response_headers.append((b"www-authenticate", b"Bearer"))
            if exc.status in {429, 503}:
                response_headers.append((b"retry-after", str(exc.retry_after).encode()))
                response_headers.append((b"x-dethrottled-limiter", limiter.encode()))
            await send({"type": "http.response.start", "status": exc.status,
                        "headers": response_headers})
            await send({"type": "http.response.body", "body": body})
            return
        authorization_token = CALLER_AUTHORIZATION.set(authorization)
        claims_token = CLAIMS.set(claims)
        trace_token = REQUEST_ID.set(request_id)

        async def traced_send(message):
            if message["type"] == "http.response.start":
                message = dict(message, headers=[*message.get("headers", []),
                                                (b"x-request-id", request_id.encode()),
                                                (b"server-timing",
                                                 f"admission;dur={admission_ms:.2f}".encode())])
            await send(message)

        try:
            await self.app(scope, receive, traced_send)
        finally:
            await asyncio.to_thread(self.admission.release, lease)
            CALLER_AUTHORIZATION.reset(authorization_token)
            CLAIMS.reset(claims_token)
            REQUEST_ID.reset(trace_token)

    @staticmethod
    async def _rpc_request(receive):
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return None
            body.extend(message.get("body", b""))
            if len(body) > 262144:
                return None
            if not message.get("more_body", False):
                return json.loads(body)

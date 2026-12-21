#!/usr/bin/env python3
"""HTTP API for discovery, reading, browser interaction and retained evidence.

Common entry points (see docs/HTTP-REFERENCE.md for the complete contract):

    POST /search              bounded source choices
    POST /v2/search           source choices with attempts and workflow guidance
    POST /fetch               extracted content, quality and provenance
    POST /drive               browser navigation, interaction and session reads
    POST /search-and-fetch    discovery followed by selected reads
    POST /research            bounded multi-source evidence bundles
    POST /site/crawl          bounded same-origin site traversal
    POST /documents/read      retained text and continuation ranges
    POST /jobs/fetch          durable background reads
    POST /v1/dpr/jobs         resumable URL batches for scripts
    POST /v1/dpr/resolve      select and read a source for a query
    GET  /corpus/search       search previously indexed evidence
    GET  /health              process identity and version
    GET  /v2/status           source and worker readiness
    GET  /v2/capabilities     supported tools, formats and limits

The default stack needs no API keys. Optional metered discovery integrations
require explicit configuration. Provider availability, queues and resource
budgets still apply; a successful HTTP response alone does not establish that
content is complete or usable. Search attempts and acquisition metadata expose
which sources and tiers answered, while warnings and continuation steps retain
gaps for callers to assess.

`/fetch` escalates through configured acquisition tiers when content needs
recovery. The `render` option controls browser rendering for a read.
`/site/crawl` follows links within caller-supplied origin/path/page bounds.
`/drive` operates the private browser worker directly, retaining scoped sessions
for navigation, clicks, typing and reads. The automatic read planner uses a
bounded subset of those operations when it observes a reading gap.

`/extract`, `/search-and-extract` and `/extract-with-links` remain compatibility
routes. Request models live in api_models.py and remain importable here.

Run:
    dethrottled --port 8787
    python -m dethrottled.server --port 8787
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, wait
from pathlib import Path
from typing import Literal

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Response

# Read from the package, never restated here.
#
# This was hardcoded to "0.1.0" while pyproject.toml and __init__.py both said
# 0.1.2, so /health and /v2/capabilities reported a version the software had
# not been for two releases. That is the number anyone evaluating this actually
# sees, and a reviewer duly wrote it up as "version 0.1.0 -- early".
#
# Three places claiming a version is two too many.
from . import __version__ as VERSION
from . import (
    consensus,
    dedupe,
    dpr,
    engine_policy,
    providers,
    rerank,
    semantic_cache,
    signals,
    tor,
    wayback,
    waymarks,
    workers,
)
from . import discovery as discovery_doors
from . import domains as domain_health
from . import extract as fx
from . import fetch as fetcher
from . import ocr as ocr_engine
from . import paths as _paths
from . import rank as ranker
from . import research as research_engine
from . import search as fs
from .access import CLAIMS
from .api_models import (
    DocumentImageBody,
    DocumentReadBody,
    DocumentStatusBody,
    DriveBody,
    FetchBody,
    FetchJobBody,
    JobReadBody,
    ResearchBody,
    SearchBody,
    SearchFetchBody,
    SiteBody,
    StructureBody,
)
from .api_models import DriveStep as DriveStep
from .cache import DEFAULT_TTL, NEWS_SEARCH_TTL, Cache, CacheView
from .concurrency import ContextExecutor as ThreadPoolExecutor
from .content import constrained, estimate_tokens, passage_excerpt, present_row, smart_truncate
from .corpus import index_fetched, shared_corpus
from .evidence import Documents
from .jobs import JobError, Jobs
from .workflow import (
    INSTRUCTIONS,
    RESEARCH_CANDIDATE_LIMIT,
    RESEARCH_SOURCE_LIMIT,
    SEARCH_MENU_LIMIT,
    follow_up,
    guidance,
)

_jobs = None
_jobs_lock = threading.Lock()

_documents = None
_documents_lock = threading.Lock()


def retained_document(namespace, identifier):
    own = documents().get(namespace, identifier)
    if own:
        return own
    try:
        corpus = shared_corpus()
        return corpus.public_document(identifier) if hasattr(corpus, "public_document") else None
    except (OSError, ValueError, sqlite3.Error):
        # A missing/invalid public registry never authorizes reading a private
        # namespace, and must not turn an unknown document into a server error.
        return None


def documents():
    global _documents
    with _documents_lock:
        if _documents is None:
            _documents = Documents(_paths.data_dir() / "evidence.sqlite")
        return _documents


def jobs():
    global _jobs
    with _jobs_lock:
        if _jobs is None:
            _jobs = Jobs(_paths.data_dir() / "jobs.sqlite")
        return _jobs


_dpr_jobs = None
_DPR_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="dpr-fetch")


def dpr_jobs():
    global _dpr_jobs
    with _jobs_lock:
        if _dpr_jobs is None:
            _dpr_jobs = Jobs(_paths.data_dir() / "dpr-jobs.sqlite", bulk=True)
        return _dpr_jobs


STARTED = time.time()

_cache = None
_cache_init_lock = threading.Lock()


def cache() -> Cache:
    global _cache
    if _cache is None:
        with _cache_init_lock:
            if _cache is None:
                _cache = Cache(Path(os.environ.get(
                    "DETHROTTLED_CACHE",
                    str(_paths.data_dir() / "cache.sqlite"))))
    return _cache


app = FastAPI(title="dethrottled", version=VERSION,
              description=__import__("dethrottled").__doc__.strip())


# Per-route request counters for /stats (1.11.4). Keys are route templates
# ("/documents/{document_id}"), never concrete paths, bodies or callers.
_USAGE_LOCK = threading.Lock()
_USAGE = {"in_flight": 0, "routes": {}}


def _count(route: str, status: int) -> None:
    with _USAGE_LOCK:
        entry = _USAGE["routes"].setdefault(
            route, {"requests": 0, "client_errors": 0, "server_errors": 0})
        entry["requests"] += 1
        if 400 <= status < 500:
            entry["client_errors"] += 1
        elif status >= 500:
            entry["server_errors"] += 1


def usage_stats() -> dict:
    with _USAGE_LOCK:
        return {"in_flight": _USAGE["in_flight"],
                "routes": {route: dict(entry) for route, entry
                           in sorted(_USAGE["routes"].items())}}


@app.middleware("http")
async def request_trace(request, call_next):
    incoming = request.headers.get("x-request-id", "")
    valid = len(incoming) == 32 and all(c in "0123456789abcdef" for c in incoming)
    trace = incoming if valid else (
        uuid.uuid4().hex)
    with _USAGE_LOCK:
        _USAGE["in_flight"] += 1
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
    finally:
        with _USAGE_LOCK:
            _USAGE["in_flight"] -= 1
        route = getattr(request.scope.get("route"), "path", None) or "unmatched"
        _count(route, status)
    response.headers["X-Request-ID"] = trace
    # Every response names the build that served it (lists like /fetch have no
    # envelope to carry a version field).
    response.headers["X-Dethrottled-Version"] = VERSION
    return response


# Page reads spend most of their time waiting on different origin servers.
# Share eight slots across requests and let one request occupy at most four;
# response rows still come back in the caller's order.
_FETCH_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="page-fetch")


def _read_batch(items, read):
    """Refill completed slots without changing the four-read limit or row order."""
    rows = [None] * len(items)
    remaining = iter(enumerate(items))
    pending = {}

    def submit_next():
        item = next(remaining, None)
        if item is not None:
            index, value = item
            pending[_FETCH_POOL.submit(read, value)] = index

    for _ in range(min(4, len(items))):
        submit_next()
    try:
        while pending:
            completed, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in completed:
                index = pending.pop(future)
                rows[index] = future.result()
                submit_next()
    finally:
        for future in pending:
            future.cancel()  # Already-running reads keep their normal cleanup.
    return rows


def _attempts(meta: dict) -> list:
    """Per-engine telemetry: who answered, with how many rows, how fast.

    Callers use this to tell an honestly empty result from a silently degraded
    one. An engine that has been CAPTCHA-ed out contributes zero rows and no
    error, which looks exactly like a query nobody has written about.
    """
    rows = []
    for name, count in (meta.get("per_source") or {}).items():
        # A source can report a row count or the string "not_configured".
        # Both become a count here, because callers do arithmetic on this
        # field -- but the distinction survives in `status`, which is the
        # whole reason the source bothered to say so.
        configured = not isinstance(count, str)
        rows.append({"engine": name,
                     "count": count if configured else 0,
                     "status": "ok" if configured else count,
                     "elapsed_ms": meta.get("elapsed_ms", 0),
                     "unresponsive": [],
                     **(meta.get("source_reports") or {}).get(name, {}),
                     **(meta.get("source_reports") or {}).get("supplements", {}).get(name, {}),
                     **(meta.get("source_reports") or {}).get("providers", {}).get(name, {})})
    browser = meta.get("browser_search") or {}
    if browser.get("direct"):
        direct = browser["direct"]
        rows.append({"engine": "tls-ddg-lite", "count": direct.get("count", 0),
                     "status": direct.get("status"), "reason": direct.get("reason"),
                     "elapsed_ms": direct.get("elapsed_ms", 0), "unresponsive": [],
                     **{k: direct[k] for k in ("http_status", "retry_after_seconds", "refusal")
                        if k in direct}})
    if browser and (browser.get("attempts") or browser.get("breadth")):
        rows.append({"engine": "browser-search",
                     "count": browser.get("browser_count",
                                          (browser.get("breadth") or {}).get("browser_count", 0)),
                     **({"breadth": browser["breadth"]} if browser.get("breadth") else {}),
                     "status": browser.get("browser_status", browser.get("status", "unknown")),
                     "reason": browser.get("reason"),
                     "elapsed_ms": browser.get("elapsed_ms", 0),
                     "queue_ms": browser.get("queue_ms", 0),
                     "unresponsive": []})
        for attempt in browser.get("attempts") or []:
            rows.append({"engine": "browser-" + str(attempt.get("engine") or "unknown"),
                         "count": attempt.get("count", 0),
                         "status": attempt.get("status"),
                         "reason": attempt.get("reason"),
                         "elapsed_ms": int(1000 * float(attempt.get("elapsed_s") or 0)),
                         "unresponsive": []})
    return rows


def _search_row(row: dict, meta: dict, index: int) -> dict:
    dates = signals.search_date_fields(row)
    shown = dates.get("published_at") or (dates.get("date_hint") or {}).get(
        "resolved") or (dates.get("date_hint") or {}).get("value") or ""
    return {
        "url": row.get("url", ""),
        "title": row.get("title", ""),
        "snippet": row.get("snippet", ""),
        "snippet_tokens": estimate_tokens(
            (row.get("title", "") + " " + row.get("snippet", "")).strip()
        ),
        "publishedDate": row.get("publishedDate") or None,
        **dates,
        "date_source": row.get("date_source", "none"),
        "date_agreement": signals.date_agreement(row, shown),
        # The caller's retained document that dated this row (1.10).
        **({"date_from_document": row["date_from_document"]}
           if row.get("date_from_document") else {}),
        "published_age_days": row.get("published_age_days"),
        "source_type": row.get("source_type") or signals.source_type(row.get("url", "")),
        "fetch_relevance": row.get("fetch_relevance") or signals.fetch_relevance(row),
        "engine": row.get("engine", "dethrottled"),
        "engines": row.get("engines") or [row.get("engine", "dethrottled")],
        "engines_consensus": row.get("engines_consensus", 1),
        "consensus_score": row.get("consensus_score", 1.0),
        "discovery": row.get("discovery", []),
        "category": None,
        "score": row.get("score"),
        "neural_score": row.get("neural_score"),
        "cached": bool(row.get("cached")),
        "retrieved_at": row.get("retrieved_at"),
        "cache_age_seconds": row.get("cache_age_seconds"),
        "upstream_rank": row.get("upstream_rank"),
        "search_attempts": _attempts(meta) if index == 0 else [],
        "search_elapsed_ms": meta.get("elapsed_ms", 0),
        # Which ranking stages actually ran.
        "ranking": meta.get("ranking", []) if index == 0 else [],
        "fanout_queries": meta.get("fanout_queries") if index == 0 else None,
        "dated_results": meta.get("dated_results") if index == 0 else None,
        "date_coverage": meta.get("date_coverage") if index == 0 else None,
        "deduplication": meta.get("deduplication") if index == 0 else None,
        "freshness_note": meta.get("freshness_note") if index == 0 else None,
        "decoy_buckets": meta.get("decoy_buckets") if index == 0 else None,
        "semantic_cache": meta.get("semantic_cache") if index == 0 else None,
        # How the URL was obtained, when an engine hid it (Google's /goto):
        # its own redirect, or matched from another engine's row (inferred).
        **({"destination": row["destination"]} if row.get("destination") else {}),
        **({"unresolved": meta["unresolved"]} if index == 0 and "unresolved" in meta else {}),
        **({"date_engines": meta["date_engines"]} if index == 0 and meta.get("date_engines")
           else {}),
        "from_corpus": bool(row.get("from_corpus")),
        **({"constraints": meta["constraints"]} if index == 0 and "constraints" in meta else {}),
        **({"corpus_evidence": row["corpus_evidence"]} if row.get("corpus_evidence") else {}),
        **({"duplicates": row["duplicates"]} if row.get("duplicates") else {}),
    }


MIME = {
    "captions": "text/vtt", "media": "text/plain", "transcript": "text/plain",
    "text": "text/plain", "json": "application/json", "jsonl": "application/x-ndjson",
    "xml": "application/xml", "eml": "message/rfc822", "zip": "application/zip",
    "gzip": "application/gzip", "tar": "application/x-tar", "image": "application/octet-stream",
    "doc": "application/msword", "ppt": "application/vnd.ms-powerpoint",
    "epub": "application/epub+zip", "rtf": "application/rtf",
    "pdf": "application/pdf", "msg": "application/vnd.ms-outlook",
    "xlsb": "application/vnd.ms-excel.sheet.binary.macroEnabled.12",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "xls": "application/vnd.ms-excel",
    "csv": "text/csv",
    "docx": ("application/vnd.openxmlformats-officedocument"
             ".wordprocessingml.document"),
    "pptx": ("application/vnd.openxmlformats-officedocument"
             ".presentationml.presentation"),
    "html": "text/html",
}


def _search_cache_max_age(body) -> float | None:
    """News searches must not inherit the six-hour general-search TTL."""
    news = body.categories == "news" or body.profile == "news"
    if not news:
        return body.max_age
    if body.max_age is None:
        return NEWS_SEARCH_TTL
    return min(body.max_age, NEWS_SEARCH_TTL)


def _semantic_context(body, limit: int) -> str:
    return json.dumps({
        "categories": body.categories, "profile": body.profile, "engines": body.engines,
        "language": body.language, "domains": body.domains,
        "exclude_domains": body.exclude_domains, "prefer_domains": body.prefer_domains,
        "ranking": body.ranking, "recency": body.recency, "corpus": body.corpus,
        "limit": limit,
    }, sort_keys=True)


def _render_mode(render) -> str:
    """auto | always | never, whichever spelling arrived.

    The enum is canonical and a bool is a documented alias, because this field
    was typed differently on two engines and the mismatch returned 422 on every
    fetch through a bridge for a day. Accepting both on both is what makes them
    agree without breaking either engine's callers.
    """
    if isinstance(render, bool):
        return "always" if render else "auto"
    return render


def _extract_once(url: str, max_chars: int, allow_ocr: bool = True,
                 page_budget: float | None = None, allow_render: bool = True,
                 raw: bool = False, render_first: bool = False,
                 links: bool = False, fresh: bool = False, cache_mode: str = "use",
                 max_age: float | None = None, wait_for: str = "", render_delay: float = 0.5,
                 headed_fallback: bool = False, public_only: bool = False,
                 focus: str = "", evidence_namespace: str = "local",
                 ocr_language: str = "", ocr_mode: str = "auto", page_start: int = 1,
                 page_end: int | None = None, row_start: int = 1,
                 row_end: int | None = None, sheet: str = "",
                 max_cell_chars: int | None = None, document_mode: str = "auto",
                 retain_html: bool = False) -> dict:
    # allow_ocr is the one-URL-versus-many split. OCR costs about 1.4s a page,
    # which is worth it for a page somebody asked for by name and is not worth
    # it multiplied across a page of search results.
    # fresh means fresh. The cache is a parameter, so bypassing it is simply
    # not passing one -- and a field that says it bypasses the cache must, or
    # a caller cannot tell what they measured.
    result = fetcher.fetch_and_extract(url, max_chars=max(max_chars, fetcher.CACHE_CHARS)
                                       if focus else max_chars,
                                       cache=CacheView(cache(),
                                                       mode="refresh" if fresh else cache_mode,
                                                       max_age=max_age),
                                       allow_ocr=allow_ocr,
                                       page_budget=page_budget,
                                       allow_render=allow_render,
                                       render_first=render_first,
                                       keep_html=raw or links or retain_html,
                                       format="html" if raw else "links" if links else "text",
                                       wait_for=wait_for, render_delay=render_delay,
                                       headed_fallback=headed_fallback, public_only=public_only,
                                       ocr_language=ocr_language, ocr_mode=ocr_mode,
                                       page_start=page_start,
                                       page_end=page_end, row_start=row_start, row_end=row_end,
                                       sheet=sheet, max_cell_chars=max_cell_chars,
                                       document_mode=document_mode,
                                       admission_key=evidence_namespace)
    # Record what happened, per domain. A cache hit is not evidence about the
    # site -- it says the cache worked, which is a different fact -- so only
    # live attempts count.
    # Nor is a read our own renderer could not serve: that outage is ours.
    if (not result.get("cached") and not result.get("renderer_unavailable")
            and not result.get("waymark_wall")):
        domain_health.record(url, result["ok"])

    if not result["ok"]:
        attempts = result.get("acquisition_attempts", [])
        kind, explanation = _failure_kind(result, attempts)
        return {"url": url, "content": "", "content_type": None,
                "quality": "failed", "failure_reason": result["reason"][:160],
                "failure_kind": kind,
                # fetch_and_extract now reports which tier it was last
                # standing on when it gave up; a hardcoded None here would
                # throw that away and leave a tier-only consumer with nothing.
                "tier": result.get("tier"), "cached": result.get("cached", False),
                "acquisition_attempts": result.get("acquisition_attempts", []),
                "source_alternatives": result.get("source_alternatives", []),
                "source_type": signals.source_type(url),
                "page_type": "unreadable",
                "date_source": "none",
                "published_age_days": None,
                **({"policy_blocked": result["policy_blocked"]}
                   if result.get("policy_blocked") else {}),
                # The same diagnostic fields a successful read carries: a
                # failed read is when they are needed most (Lumina, 1.9.8).
                "warnings": [explanation, *result.get("warnings", [])],
                "acquisition": result.get("acquisition", {}),
                "browser_recovery": next((a["browser_recovery"] for a in reversed(attempts)
                                          if a.get("browser_recovery")), None),
                "render_browser": next((a["render_browser"] for a in reversed(attempts)
                                        if a.get("render_browser")), None),
                "content_assessment": {"assessment_scope": "no_content",
                                       "usable_content": "none"}}
    row = {
        "url": url,
        "content": result["text"],
        "content_type": MIME.get(result.get("content_type", ""), "text/html"),
        "quality": result.get("quality", "ok"),
        # `tier` says HOW the content was obtained: which fetch tier, which
        # extractor. "It worked" and "it worked on the fourth try through a
        # renderer" are different levels of confidence in the same text.
        "tier": "%s/%s" % (result["tier"], result["extractor"]),
        "cached": result.get("cached", False),
        "title": result.get("title", ""),
        "published": result.get("published", ""),
        # Only present when the caller asked for it. Absent, not empty, so a
        # client can distinguish did-not-ask from asked-and-got-nothing.
        **({"html": result.get("html", "")[:max_chars]} if raw else {}),
        "retrieved_at": result.get("retrieved_at"),
        "cache_age_seconds": result.get("cache_age_seconds", 0),
        "cache_expires_at": result.get("cache_expires_at"),
        # The build that made this read: this one for a fresh read, the
        # recorded one for a cached read ("unrecorded" from before 1.9.6).
        "produced_by_version": (result.get("produced_by_version") or "unrecorded")
                               if result.get("cached") else VERSION,
        "truncated": bool(result.get("truncated")),
        "content_chars": result.get("content_chars", len(result.get("text", ""))),
        "content_status": result.get("content_status", "complete"),
        "assets": result.get("assets", []),
        "warnings": result.get("warnings", []),
        "source_alternatives": result.get("source_alternatives", []),
        "source_canonical": result.get("source_canonical", result.get("url", url)),
        "page_metadata": result.get("page_metadata", {}),
        "content_assessment": _with_scope(result.get("content_assessment", {})),
        "_index_text": result.get("_index_text", result.get("text", "")),
        "acquisition": result.get("acquisition", {}),
        "browser_recovery": result.get("browser_recovery"),
        "acquisition_attempts": result.get("acquisition_attempts", []),
        "extraction": result.get("extraction", {}),
        "source_partial": bool(result.get("extraction", {}).get("partial")),
        "final_url": result.get("url", url),
        "source_sha256": result.get("extraction", {}).get("source_sha256"),
        **({"origin_response": result["origin_response"]} if result.get("origin_response") else {}),
    }
    # A cached row says what the page said when it was read. Past a few days, or
    # from a build that did not record itself, say so in plain words: an agent
    # trusting a week-old copy of a since-removed product page is how a cache
    # burns someone (Lumina, 1.9.9).
    stale = bool(row["cached"]) and (
        (row.get("cache_age_seconds") or 0) > STALE_CACHE_SECONDS
        or row["produced_by_version"] == "unrecorded")
    row["stale"] = stale
    if stale:
        row["warnings"] = [*row["warnings"], (
            "stale_cache: a copy read %.1f days ago%s; the page may have changed or gone "
            "since. Use cache_mode=refresh to read it now."
            % ((row.get("cache_age_seconds") or 0) / 86400,
               " by a build that did not record its version"
               if row["produced_by_version"] == "unrecorded" else ""))]
    row["source_type"] = signals.source_type(url)
    row["page_type"] = signals.page_type(row)
    # A fetched page's date is what the page itself declares (meta, JSON-LD,
    # microdata, or the extractor's reading of the page), not a provider's.
    if row.get("published") and (reason := signals.date_rejection(row["published"])):
        row["date_hint_rejected"] = {"value": row["published"], "reason": reason}
        row["published"] = ""
    elif not row.get("published") and (row.get("page_metadata") or {}).get("date_rejected"):
        row["date_hint_rejected"] = row["page_metadata"]["date_rejected"]
    row["date_source"] = "page" if row.get("published") else "none"
    # declared: the page (or the site's API) states it, in meta tags, JSON-LD,
    # microdata or a <time> element; inferred: the extractor read it from the
    # page's text, which can mistake a cited or version-like date for the
    # page's own (1.12.0; both were date_source "page" before).
    declared = (row.get("page_metadata") or {}).get("published")
    row["date_basis"] = ("none" if not row.get("published")
                         else "declared" if declared and declared == row["published"]
                         else "inferred")
    row["published_age_days"] = signals.age_days(row.get("published", ""))
    # Only stateless, public-only acquisitions are automatically shareable.
    # Interactive/cookie-backed reads keep their caller namespace and are not
    # admitted merely because their URL is publicly routable.
    row["corpus_visibility"] = (
        "public" if public_only and result.get("tier") not in {"headed", "drive"}
        and not result.get("authenticated") and not result.get("private") else "private")
    canonical = row["_index_text"]
    try:
        metadata = {k: v for k, v in row.items() if k not in {"content", "html", "_index_text"}}
        row.update(documents().put(evidence_namespace, url, canonical, metadata))
    except (OSError, ValueError, sqlite3.Error) as exc:
        row["warnings"] = [*row["warnings"], "Document retention unavailable: "
                           + type(exc).__name__]
    if focus:
        selected, evidence = passage_excerpt(canonical, focus, max_chars)
        row.update(content=selected, evidence=evidence, focus=focus,
                   focus_status="term_matches" if evidence else "no_term_matches",
                   content_chars=len(canonical), truncated=len(selected) < len(canonical))
    if links:
        # Falls back to the prose on an empty result rather than handing
        # back nothing: a page whose anchors could not be parsed is still
        # a page the caller asked to read.
        annotated = fx.links(result.get("html", ""), result.get("url", url), max_chars=max_chars)
        if annotated:
            row["content"] = annotated
    elif raw and result.get("html"):
        # format=html asked for the source, so the source is the content. It is
        # still echoed in `html` for callers written against raw=true.
        row["content"] = result["html"][:max_chars]
        row["content_chars"] = len(result["html"])
        row["truncated"] = len(result["html"]) > max_chars
    if retain_html:
        row["_selector_html"] = result.get("html", "")
        row["_selector_html_partial"] = (result.get("reason") == "html_truncated"
                                         or bool(result.get("extraction", {}).get("partial")))
    return row


def _extract_row(url, max_chars, *, recovery="auto", asset_recovery=True, **options):
    """Recover known evidence gaps without guessing UI actions or hiding attempts."""
    row = _extract_once(url, max_chars, **options)
    if (recovery == "auto" and not row.get("policy_blocked")
            and not options.get("raw") and not options.get("links")):
        from .readplan import run
        row = run(url, row, read=lambda target, opts: _extract_once(target, max_chars, **opts),
                  drive=fs.browser_drive, options=options,
                  browser_available=bool(fs.BROWSER_SEARCH_URL), allow_assets=asset_recovery)
        if row.get("read_session") or row.get("browser_recovery"):
            row["corpus_visibility"] = "private"
        canonical = row.get("_index_text", row.get("content", ""))
        if canonical:
            metadata = {k: v for k, v in row.items() if k not in {
                "content", "html", "_index_text", "_selector_html", "_selector_html_partial",
                "document_id", "document_sha256"}}
            try:
                row.update(documents().put(options.get("evidence_namespace", "local"),
                                           row.get("url", url), canonical, metadata))
            except (OSError, ValueError, sqlite3.Error):
                row.setdefault("warnings", []).append("Recovered evidence retention unavailable")
            if options.get("focus"):
                selected, evidence = passage_excerpt(canonical, options["focus"], max_chars)
                row.update(content=selected, evidence=evidence, focus=options["focus"],
                           focus_status="term_matches" if evidence else "no_term_matches",
                           truncated=len(selected) < len(canonical))
            else:
                row["content"], _ = smart_truncate(canonical, max_chars)
                row["truncated"] = row.get("truncated", False) or len(canonical) > max_chars
            row["content_chars"] = len(canonical)
    if row.get("browser_recovery") or row.get("read_session") or any(
            "drive" in str(attempt.get("action", ""))
            for attempt in row.get("recovery_attempts", [])):
        row["corpus_visibility"] = "private"
    row["workflow"] = guidance(
        row, focused=bool(options.get("focus")), rendered_allowed=options.get("allow_render", True)
    )
    return row


from .backfill import BackfillJob  # noqa: E402

_BACKFILL_JOB = BackfillJob()


from .delegation import CallerIdentityMiddleware  # noqa: E402

app.add_middleware(CallerIdentityMiddleware)


@app.on_event("startup")
def initialize_browser_identity():
    if os.getenv("DETHROTTLED_DNB", "0") == "1":
        from .delegation import ensure_keys
        ensure_keys()


@app.on_event("startup")
def start_multilingual_backfill():
    from .adblock import FILTER
    FILTER.start()
    if os.getenv("DETHROTTLED_CORPUS_SCHEMA", "2") != "1":
        shared_corpus().start()
    elif os.getenv("DETHROTTLED_MULTILINGUAL_CORPUS") == "1":
        _BACKFILL_JOB.start()


@app.on_event("shutdown")
def stop_multilingual_backfill():
    from .adblock import FILTER
    FILTER.stop()
    _BACKFILL_JOB.stop()
    from . import corpus
    if hasattr(corpus._SHARED_CORPUS, "stop"):
        corpus._SHARED_CORPUS.stop()
    # Learned records are saved at most once a minute; keep the last minute.
    domain_health.flush()
    waymarks.flush()
    engine_policy.flush()


@app.get("/health")
def health():
    return {"status": "ok", "service": "dethrottled", "version": VERSION}


def _with_scope(assessment: dict) -> dict:
    """Label an assessment cached before assessment_scope existed.

    Exact, not guessed: pollution is "not_assessed" only for structured
    documents, so the scope follows from it.
    """
    if not isinstance(assessment, dict) or not assessment or "assessment_scope" in assessment:
        return assessment
    scope = ("structured_document_not_assessed"
             if assessment.get("pollution") == "not_assessed" else "html_text")
    return {**assessment, "assessment_scope": scope}


def _component_word(row: dict) -> str:
    """One status vocabulary for components: ok, degraded, down or unobserved."""
    return {"available": "ok", "empty": "ok", "degraded": "degraded",
            "unavailable": "down"}.get((row or {}).get("availability"), "unobserved")


# A cached read older than this is flagged `stale` with a warning (1.10).
STALE_CACHE_SECONDS = float(os.environ.get("DETHROTTLED_STALE_CACHE_SECONDS", str(3 * 86400)))


def _failure_kind(result: dict, attempts: list) -> tuple:
    """A failed read's kind, and one sentence on what it means for the caller.

    not_found: the page answered 404/410 on every tier asked (a real browser
    included when the renderer ran), or the last browser got past the site's
    check and got 404/410; blocked: the site refused automated access;
    timeout; renderer_unavailable: our own renderer was busy or down;
    policy_blocked: our own filter or network policy; unreadable: pages came
    back but held no readable text. (content.failed_row adds internal_error
    for reads that raised.)
    """
    tried = [a for a in attempts if a.get("outcome") != "skipped"]
    reasons = " ".join(str(a.get("reason") or "") for a in tried).lower()
    statuses = {a.get("http_status") for a in tried if a.get("http_status")}
    statuses |= {int(code) for code in re.findall(r"http_(\d{3})", reasons)}
    if result.get("policy_blocked"):
        return "policy_blocked", ("policy_blocked: this read was stopped by dethrottled's own "
                                  "%s policy, not by the site." % result["policy_blocked"])
    # Refused before any request left (1.11; these were "unreadable: the page
    # answered", though nothing was asked).
    refusal = str(result.get("reason") or "")
    if refusal in _TARGET_REFUSALS:
        return "policy_blocked", _TARGET_REFUSALS[refusal]
    if result.get("waymark_wall"):
        return "blocked", ("blocked: this site has refused every recent read (known wall); "
                           "the read was skipped and is retried automatically later.")
    if any(a.get("reason") == "not_found_by_site_api" for a in attempts):
        return "not_found", ("not_found: the site's own API says this page does not exist "
                             "(deleted, private, or never existed); the other tiers were skipped. "
                             "Search for its current address.")
    if statuses and statuses <= {404, 410}:
        # "Including a real browser" only when a browser actually got the 404,
        # not when it merely failed to load the page.
        browser = any(a.get("tier") in {"render", "headed"}
                      and re.search(r"(?:render_target_|headed_target_|navigation_)?"
                                    r"http_(?:404|410)\b",
                                    str(a.get("reason") or "")) for a in tried)
        return "not_found", ("not_found: HTTP %s on every tier tried%s. The page is gone or "
                             "has moved; search for its current address."
                             % ("/".join(str(c) for c in sorted(statuses)),
                                ", including a real browser" if browser else ""))
    # A browser that got past the site's check and then got 404/410 is the
    # answer, even though earlier tiers were refused (1.10.0 live: Stack
    # Overflow challenged the renderer, the headed browser got the 404).
    browsers = [a for a in tried if a.get("tier") in {"render", "headed"}]
    gone = re.search(r"(?:render|headed)_target_http_(404|410)\b",
                     str(browsers[-1].get("reason") or "")) if browsers else None
    if gone:
        return "not_found", ("not_found: HTTP %s to a real browser that got past the site's "
                             "check (earlier tiers were refused). The page is gone or has "
                             "moved; search for its current address." % gone.group(1))
    if any(a.get("outcome") == "challenge" for a in tried) or statuses & {401, 403, 429}:
        providers = sorted({str(a.get("provider")) for a in tried
                            if a.get("provider") and a.get("provider") != "unspecified"})
        return "blocked", ("blocked: the site refused automated access on every tier tried%s. "
                           "Use another source, or drive the page if it matters."
                           % (" (%s)" % ", ".join(providers) if providers else ""))
    if result.get("renderer_unavailable") or "render_busy" in reasons:
        return "renderer_unavailable", ("renderer_unavailable: this read needed the JavaScript "
                                        "renderer, which was busy or down. Retry shortly.")
    # No tier got an HTTP answer, and at least one says why: the name does not
    # resolve or the host refused the connection (1.11; a dead domain was
    # "unreadable: the page answered", Bert's 1.10.1 review).
    if refusal == "name_not_resolved":
        return "unreachable", ("unreachable: the site never answered (its name does not "
                               "resolve); nothing was requested. Check the address; the "
                               "site may be gone.")
    if not statuses and _UNREACHABLE.search(reasons):
        dns = bool(re.search(r"dns|name_not_resolved|unreachable:dns|no_address", reasons))
        return "unreachable", ("unreachable: the site never answered (%s) on any tier tried. "
                               "Check the address; the site may be down or gone."
                               % ("its name does not resolve" if dns
                                  else "the connection was refused or failed"))
    if "download_timeout" in reasons:
        return "timeout", ("timeout: the server sent the file too slowly to finish within this "
                           "read's page budget, so the download was stopped. Retry later, or "
                           "use another copy of the file.")
    if "timeout" in reasons or "timed out" in reasons:
        return "timeout", "timeout: the page did not answer in time on the tiers tried."
    return "unreadable", ("unreadable: the page answered but no readable text was extracted "
                          "on any tier tried.")


# Reads refused by target policy before any request was made (fetch.py).
_TARGET_REFUSALS = {
    "public_target_required": (
        "policy_blocked: this address is not a public internet address (private, loopback, "
        "link-local or an internal name), and this read is limited to public targets. "
        "Nothing was requested."),
    "redirect_target_not_public": (
        "policy_blocked: the page redirected to an address that is not a public internet "
        "address, and this read is limited to public targets. The redirect was not followed."),
    "metadata_target_refused": (
        "policy_blocked: this address is link-local or a cloud metadata service, which "
        "dethrottled never reads (DETHROTTLED_ALLOW_LINK_LOCAL=1 allows it on a trusted "
        "server). Nothing was requested."),
}
# Connection failures that mean the host never answered at all. Timeouts are
# their own kind; a policy refusal is never one of these.
_UNREACHABLE = re.compile(
    r"\bconnectionerror\b|tls_connectionerror|dnserror|connecterror|newconnectionerror"
    r"|name_not_resolved|err_name|err_connection_refused|err_address_unreachable"
    r"|err_connection_failed|target_unreachable|network_policy:no_address")


def _health_word(report: dict) -> str:
    """ok, degraded, or initializing: no search observed yet since start-up.

    Read right after a deploy, "degraded" looked like an outage when the server
    had simply not searched yet (seen by agents checking 1.9.x deploys).
    """
    if report["ok"] and not report.get("degraded"):
        return "ok"
    return "initializing" if report.get("initializing") else "degraded"


@app.get("/ready")
def ready():
    report = fs.health()
    return {"status": _health_word(report), **report}


@app.get("/v2/status")
def v2_status():
    report = fs.health()
    worker_status = workers.status()
    return {
        "status": "ok" if report["ok"] and not report.get("degraded") and all(
            row["status"] in {"ready", "not_configured"} for row in worker_status.values())
            and _BACKFILL_JOB.state["status"] in {"disabled", "running", "complete"}
            else "initializing" if _health_word(report) == "initializing" else "degraded",
        "workers": worker_status,
        "adblock": fetcher.adblock.status(),
        "multilingual_backfill": dict(_BACKFILL_JOB.state),
        "discovery": report,
        "components": {
            "service": {"status": "ok", "scope": "process_liveness"},
            "primary_discovery": {**report.get("primary_discovery", {}),
                                  "search_status": report.get("primary_discovery", {})
                                  .get("status"),
                                  "status": _component_word(report.get("primary_discovery",
                                                                       {}))},
            # An unconfigured source is not a down source: "down" sends you
            # looking for a broken service, "not_configured" sends you to the
            # settings, and only one of those is where the problem is.
            "searxng": {"status": report.get("searxng_status", "ok" if report["searxng"]
                        else ("down" if fs.SEARXNG_URL else "not_configured"))},
            "bing_news_rss": {"status": "ok" if report["bing_news"] else
                              _component_word(report.get("news", {}))},
            # The last search door. Reported, never counted against readiness:
            # the stack works the same without it.
            "tor_search": tor.status(),
            # Yahoo and Bing (the date sources) and Mwmbl: resting or not, and
            # their last real outcome. Reported, never counted against readiness.
            "direct_doors": discovery_doors.doors_status(),
        },
        "providers": {k: {"configured": v}
                      for k, v in fx.available().items()},
        "profiles": {p: {"sources": list(v)} for p, v in fs.SOURCE_PROFILES.items()},
        "cost": {"api_calls": None, "daily_caps": None, "keys_required": False,
                 "default_search": "keyless", "optional_metered": providers.configured(),
                 "accounting": "per_request_attempts; cumulative_usage_unavailable"},
        "uptime_seconds": int(time.time() - STARTED),
    }


_SKILL_CACHE: dict = {}


def skill_document() -> tuple[str, str]:
    """The agent skill this build ships, and its sha256.

    Served by the engine itself (1.10) so an agent can fetch the skill that
    matches the running build, and check its own copy against the hash,
    without GitHub: copies kept elsewhere drifted from the build in several
    1.9.x releases. Looked for beside the image's /app files, then in a source
    checkout, then in the wheel's bundled stack.
    """
    if "text" in _SKILL_CACHE:
        return _SKILL_CACHE["text"], _SKILL_CACHE["sha256"]
    from pathlib import Path
    text = None
    for candidate in (os.environ.get("DETHROTTLED_SKILL_PATH", ""),
                      "/app/SKILL-dethrottled.md",
                      str(Path(__file__).resolve().parents[2] / "SKILL-dethrottled.md")):
        if candidate and Path(candidate).is_file():
            text = Path(candidate).read_text(encoding="utf-8")
            break
    if text is None:
        import tarfile
        bundle = Path(__file__).resolve().parent / "_stack" / "context.tar.gz"
        if bundle.is_file():
            with tarfile.open(bundle) as archive:
                member = archive.extractfile("SKILL-dethrottled.md")
                text = member.read().decode("utf-8") if member else None
    if text is None:
        return "", ""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    _SKILL_CACHE.update(text=text, sha256=digest)
    return text, digest


@app.get("/v2/changelog")
def v2_changelog(since: str = Query(default="", max_length=20, pattern=r"^(\d+\.\d+\.\d+)?$")):
    """What changed in each release, newest first; `since` keeps the later ones (1.11)."""
    from . import changelog
    releases = changelog.since(since)
    return {"version": VERSION, "since": since or None, "releases": releases,
            "breaking": [dict(change, version=release["version"]) for release in releases
                         for change in release["changes"] if change["breaking"]]}


@app.get("/skill")
def skill():
    text, digest = skill_document()
    if not text:
        raise HTTPException(status_code=404, detail="skill_not_packaged")
    return Response(text, media_type="text/markdown; charset=utf-8",
                    headers={"X-Dethrottled-Skill-Sha256": digest,
                             "Cache-Control": "no-store"})


@app.get("/v2/capabilities")
def v2_capabilities():
    import hashlib
    import importlib.util
    import shutil

    from .contracts import requests as http_requests
    from .readplan import recovery_budget

    def installed(name: str) -> bool:
        return importlib.util.find_spec(name) is not None

    readable = ["html", "csv", "tsv", "text", "markdown", "json", "jsonl", "xml", "vtt", "srt",
                "svg-text", "eml", "zip", "tar", "gzip", "epub"]
    if workers.endpoint("formats"):
        readable.extend(["msg", "xlsb"])
    if installed("PIL") and shutil.which("tesseract"):
        readable.extend(["png", "jpeg", "webp", "tiff", "gif", "bmp"])
    if shutil.which("antiword"):
        readable.append("doc")
    if shutil.which("catppt"):
        readable.append("ppt")
    for module, formats in (
        ("pypdfium2", ("pdf",)),
        ("openpyxl", ("xlsx",)),
        ("xlrd", ("xls",)),
        ("docx", ("docx",)),
        ("pptx", ("pptx",)),
        ("odf", ("odt", "ods", "odp")),
        ("striprtf", ("rtf",)),
    ):
        if installed(module):
            readable.extend(formats)

    from .adblock import status as adblock_status
    return {
        "service": "dethrottled",
        "request_contracts": http_requests(app.openapi()),
        "optional_search_providers": providers.configured(),
        "adblock": adblock_status(),
        "version": VERSION,
        "client_contract": {
            "workflow_sha256": hashlib.sha256(INSTRUCTIONS.encode()).hexdigest(),
            # The agent skill this build ships (GET /skill); compare with your copy.
            "skill_sha256": skill_document()[1] or None,
            "preserve_fields": ["document_id", "document_sha256", "workflow", "warnings",
                                "source_partial", "truncated", "extraction", "next_offset",
                                "acquisition_attempts", "content_assessment", "read_plan",
                                "evidence_variants", "source_alternatives", "acquisition_url",
                                "access", "navigation_recovery", "structured", "structured_status",
                                "structured_provenance"],
            "mcp_images": "forward native image content blocks to vision-capable models",
            "skill_repository_path": "SKILL-dethrottled.md",
            "startup_check": "Compare initialize.instructions hash with workflow_sha256; "
                             "refresh tools/list after service upgrades.",
            "client_activation": "Server version does not prove a remote plugin revision loaded.",
        },
        # What is CONFIGURED, not what the code is capable of. Listing searxng
        # on a host with no SearXNG is the same class of lie as a health check
        # that reports ok because a socket opened.
        "search": [name for name, on in (
            ("browser-search", bool(fs.BROWSER_SEARCH_URL)),
            # General web: DuckDuckGo, read over TLS and by the browser worker.
            ("web-duckduckgo", True),
            ("searxng-multi-engine", bool(fs.SEARXNG_URL)),
            ("bing-news-rss", True),
            ("google-news-rss", True)) if on],
        # In ladder order, and only what is actually configured.
        "fetch_tiers": [name for name, on in (
            ("direct", True),
            ("tls", fetcher.ENABLE_TLS),
            ("render", bool(fetcher.RENDER_URL)),
            ("headed", bool(fs.BROWSER_SEARCH_URL)),
        ) if on],
        # Browser MANIPULATION, as distinct from the fetch ladder above. /fetch
        # reads a page; /drive operates one. Present only when the private
        # worker that owns the headed browser is configured -- /drive is a
        # straight proxy to it, so with no worker the capability is absent, not
        # degraded. Same rule the fetch tiers follow: never advertise a rung
        # that cannot answer.
        "manipulation": {
            "available": bool(fs.BROWSER_SEARCH_URL),
            "endpoint": "/drive",
            "actions": list(fs.DRIVE_ACTIONS),
            "persistent_sessions": True,
            "automatic_sessions": True,
            "session_ttl_seconds": fs.DRIVE_SESSION_TTL,
            "max_sessions": fs.DRIVE_MAX_SESSIONS,
            "screenshot_modes": ["never", "failure", "canary", "always"],
            "event_telemetry": ["dialogs", "console", "page_errors",
                                "request_failures", "http_errors"],
            "failure_diagnostics": ["hidden", "unstable", "covered",
                                    "out_of_viewport", "disabled", "detached",
                                    "selector_error"],
            "navigation_allowlist": True,
            "operation_replay": "durable journal; unknown outcomes never auto-repeat",
            "operation_retention_seconds": 86400,
            "checkpoint": {"action": "checkpoint", "retention_seconds": 86400,
                           "state": ["cookies", "local_storage", "indexed_db", "session_storage"],
                           "restore": "same session and original allowed_hosts"},
            "network_response_inspection": True,
            "frames": "CSS frame selector within allowed_hosts",
            "tabs": ["tabs", "switch_tab"],
            "action_history": "bounded outcome history; checkpoint persists it",
            "download_reading": True,
            "text_max_chars": 1000000,
        },
        "tiers_resting": fetcher.tier_rest_state(),
        "extract": [k for k, v in fx.available().items() if v],
        "ranking": ranker.available(),
        "corpus": {"multilingual": os.getenv("DETHROTTLED_MULTILINGUAL_CORPUS") == "1",
                   "fusion": "reciprocal_rank", "separate_model_thresholds": True,
                   "schema": int(os.getenv("DETHROTTLED_CORPUS_SCHEMA", "2")),
                   "support_policies": (["standard", "broad"] if os.getenv(
                       "DETHROTTLED_CORPUS_SCHEMA", "2") != "1" else ["legacy"]),
                   "endpoints": {"search": "/corpus/search", "stats": "/corpus/stats"},
                   # How long evidence stays, so a client need not call stats to
                   # know (Nyx, 1.11.1); /corpus/stats carries the same figure.
                   "retention_days": int(os.getenv("DETHROTTLED_CORPUS_RETENTION_DAYS", "90")),
                   "requests": {
                       "search": {"method": "GET", "path": "/corpus/search",
                                  "required_query_parameters": ["q"],
                                  "example": "/corpus/search?q=land%20patent&mode=lexical",
                                  "mcp_query_parameter": "query"},
                       "stats": {"method": "GET", "path": "/corpus/stats",
                                 "required_query_parameters": []}},
                   "answer_support": "unverified",
                   "result_kind": "retrieval_candidates",
                   "modes": ["auto", "semantic", "lexical"] +
                            (["hybrid"] if os.getenv(
                                "DETHROTTLED_CORPUS_SCHEMA", "2") != "1" else []),
                   "visibility": "public-only; interactive reads excluded"},
        "request_limits": {"search_results": SEARCH_MENU_LIMIT, "ddg_results": 10,
                           "supplement_results_per_engine": 3, "supplement_results_total": 6,
                           "fetch_urls": 10, "corpus_results": 10,
                           "read_chars": 1000000, "browser_text_chars": 1000000},
        "research": {"available": True, "model_used": False,
                     "partial_sources": "suspect reads retained separately from clean sources",
                     "max_sources": RESEARCH_SOURCE_LIMIT, "max_queries": 11,
                     "max_candidates": RESEARCH_CANDIDATE_LIMIT, "replacement_candidates": 4,
                     "default_sources": 10, "max_chars_per_source": 120000},
        "read": {
            "content_assessment": {"revision": 1, "non_destructive": True,
                                   "scope": "heuristic website error-banner pollution",
                                   "quality_values": ["ok", "thin", "suspect", "failed"],
                                   "answer_verification": False},
            "formats": readable,
            "pdf_ocr_installed": installed("pypdfium2") and shutil.which("tesseract") is not None,
            # Installed is not the same as reachable: YouTube may refuse this
            # host, so this does not promise that a given transcript succeeds.
            "youtube_captions_configured": (
                installed("youtube_transcript_api")
                and _transcripts_enabled()),
            "format_worker_configured": bool(workers.endpoint("formats")),
            "document_modes": ["auto", "native"],
            "speech_worker_configured": bool(workers.endpoint("speech")),
            "timed_caption_evidence": True,
            "pdf_page_selection": True,
            "pdf_mixed_page_ocr": True,
            "image_ocr_installed": installed("PIL") and shutil.which("tesseract") is not None,
            "ocr_language_selection": True,
            "ocr_languages": ocr_engine.languages(),
            "pdf_max_bytes": fetcher.PDF_MAX_BYTES,
            "document_max_bytes": fetcher.DOC_MAX_BYTES,
        },
        "workflow": {"instructions": INSTRUCTIONS, "automatic_recovery": [
            "transport/format/OCR ladder", "scoped headed challenge recovery",
            "script-only shell recovery",
            "navigation-only rendered retry",
            "up to two image/document asset attempts", "publisher-declared primary representations",
            "observed browser state, details expansion, scroll and primary JSON responses"],
            "read_plan": {"revision": 1, "max_actions": 6,
                          "admission_budget_seconds": recovery_budget(),
                          "semantic_answer_verification": False},
            "next_actions": "Each read returns tool, endpoint, arguments, reason and prerequisites",
            "manual_control": "fetch recovery=manual; explicit render/OCR/ranges remain available"},
        "documents": {"read_endpoint": "/documents/read", "versioned": True,
                      "status_endpoint": "/documents/status",
                      "retention_seconds": 604800, "scoped": True,
                      "structure_endpoint": "/documents/structure",
                      "citation_selectors": "exact text offsets and version hash"},
        "site": {"endpoint": "/site/crawl", "max_pages": 50,
                 "scope": "same origin and caller path prefix", "coverage_ledger": True,
                 "modes": ["crawl", "map"], "map_discovery_requests_default": 5,
                 "map_evidence_reads": 0, "map_candidates_verified": False},
        "jobs": {"submit_endpoint": "/jobs/fetch", "read_endpoint": "/jobs/read",
                 "cancel_endpoint": "/jobs/cancel", "retention_seconds": 86400,
                 "progressive": True, "restart_policy": "unfinished jobs become interrupted",
                 "resume_endpoint": "/jobs/resume", "resume": "explicit; missing sources only"},
        "dpr": {"schema_version": dpr.SCHEMA, "max_items": dpr.MAX_ITEMS,
                "submit_endpoint": "/v1/dpr/jobs", "read_endpoint": "/v1/dpr/jobs/read",
                "resolve_endpoint": "/v1/dpr/resolve", "public_targets_only": True,
                "corpus_indexing": "explicit opt-in"},
        "quotas": None,
        "keys_required": False,

        # Policy, so a caller can choose an engine on what it will and will not
        # do rather than discovering it from a refusal.
        #
        # No tier in the fetch ladder consults robots.txt.
        "respects_robots": False,
        # Every tier here is free and keyless, so a call costs a caller nothing
        # and no budget can be exhausted on their behalf.
        "metered_tiers": False,
        # No fetch tier forwards requested URLs to a hosted-reader service.
        # Target websites are still contacted by the configured transports.
        "leaves_network": False,
        # What `fresh` bypasses.
        "cache_ttl_seconds": 6 * 3600,
        "news_cache_ttl_seconds": NEWS_SEARCH_TTL,

        # Beyond the core contract fields, which every engine takes. A client
        # sends core + whatever is listed here, so one client works against
        # engines that differ without knowing which it is talking to.
        # Every field accepted beyond the core, and nothing that is not. An
        # under-declared field is as bad as an over-declared one: a client that
        # trusts this drops a refinement the engine would have used.
        "compatibility_fields": {"rest_fetch_aliases": ["raw", "links"],
                                 "mcp_fetch": "Use format=html or format=links"},
        "optional_fields": {
            # Canonical cross-transport names; REST aliases are listed separately.
            "search": ["categories", "language", "rank", "engines", "profile",
                       "cache_mode", "max_age", "ranking", "prefer_domains",
                       "corpus", "recency"],
            "fetch": ["format", "document_mode", "wait_for", "render_delay", "headed_fallback",
                      "cache_mode", "max_age", "focus", "response_format", "ocr_language",
                      "page_start", "page_end", "ocr_mode", "row_start", "row_end",
                      "sheet", "max_cell_chars", "recovery"],
        },
    }


def _transcripts_enabled() -> bool:
    from . import media
    return media.ENABLED


def _ranked(body) -> tuple:
    """Search, then order the pool BEFORE anything expensive happens to it.

    The whole point of ranking here rather than in the caller is that fetching
    is the costly step: order first, fetch only the winners. A caller that
    ranks after fetching has already paid for every page it is about to throw
    away.

    Over-fetches the pool on purpose when ranking is on. Ranking `limit` rows
    and returning `limit` rows is not ranking, it is sorting -- there has to be
    something for the ranker to reject.
    """
    limit = body.limit or body.max_items or body.num_results
    neural_requested = rerank.enabled()
    neural_ready = neural_requested and rerank.available()
    pool = min(15, limit * 3) if body.rank or body.ranking != "source" or neural_ready else limit
    from .search_constraints import discovery_query
    provider_query, impossible = discovery_query(body.query, body.domains, body.exclude_domains)
    if impossible:
        return [], {"ranking": [], "discovery": {
            "outcome": "constraints_unsatisfiable", "degraded": False,
            "reason": "include/exclude and site constraints have no intersection"}}, limit
    search_options = dict(
        max_items=pool, categories=body.categories, language=body.language or None,
        # Same again: fresh bypasses the six-hour search cache rather than
        # being accepted and ignored.
        cache=CacheView(cache(), mode="refresh" if body.fresh else body.cache_mode,
                        max_age=_search_cache_max_age(body)),
        profile=body.profile, engines=body.engines,
    )
    fanout = os.getenv("DETHROTTLED_SEARCH_FANOUT", "0").lower() not in {
        "0", "false", "no", "off", "",
    }
    semantic = semantic_cache.shared() if not fanout else None
    semantic_context = _semantic_context(body, limit)
    semantic_hit = None
    if (semantic is not None and not body.fresh and body.cache_mode == "use"):
        semantic_hit = semantic.get(provider_query, semantic_context)
    if semantic_hit is not None:
        rows = semantic_hit["value"].get("rows", [])
        meta = dict(semantic_hit["value"].get("meta", {}),
                    semantic_cache={"hit": True,
                                    "similarity": semantic_hit["similarity"],
                                    "age_seconds": semantic_hit["age_seconds"]})
    else:
        variants = consensus.expand_queries(provider_query) if fanout else [provider_query]
        if len(variants) > 1:
            groups, metas = [], []
            for variant in variants:
                variant_rows, variant_meta = fs.search(variant, **search_options)
                groups.append(variant_rows)
                metas.append(variant_meta)
            rows = consensus.merge_variants(groups)
            meta = dict(metas[0], fanout_queries=variants)
        else:
            rows, meta = fs.search(provider_query, **search_options)
        if (semantic is not None and rows and not body.fresh
                and body.cache_mode != "bypass"):
            semantic.put(provider_query, semantic_context,
                         {"rows": rows, "meta": meta})
    consensus.annotate_consensus(rows)
    rows, stages = ranker.apply(
        rows, body.query, bm25=body.rank or body.ranking == "bm25",
        corpus=body.corpus, recency=body.recency)
    if body.ranking == "fusion":
        rows = ranker.fuse_rows(rows, body.query, recency=body.recency)
        stages.append("rank_fusion")
    # fast is one round of requests and nothing else: no neural pass.
    if rows and neural_requested and body.profile != "fast":
        if not neural_ready:
            stages.append("neural_rerank_unavailable")
        else:
            depth = rerank.positive_setting("DETHROTTLED_RERANK_DEPTH", 3)
            protected = int(rerank.keep_first())
            head = rows[protected:depth]
            if len(head) >= 2:
                ranked = rerank.rerank_rows(head, provider_query)
                if ranked is head:
                    stages.append("neural_rerank_fallback")
                else:
                    rows = rows[:protected] + ranked + rows[depth:]
                    stages.append("neural_rerank")
                    if protected:
                        stages.append("first_stage_lead_retained")
    if body.prefer_domains:
        rows = fs.rank(rows, body.prefer_domains)
        stages.append("preferred_domains")
    rows = fs.bounded_results([r for r in rows if constrained(provider_query, r)], limit)
    if body.domains or body.exclude_domains:
        meta = dict(meta, constraints={"domains": body.domains,
                    "exclude_domains": body.exclude_domains,
                    "provider_query": provider_query, "matching_results": len(rows)})
        if not rows:
            meta["discovery"] = dict(meta.get("discovery", {}),
                constraint_outcome="no_matching_candidates",
                constraint_limitation="One provider page; not proof no matching source exists.")
    # AFTER ranking, and only here. Relevance order is decided above and is
    # not touched; this moves domains that measurably never yield text to the
    # back of the queue, so the fetches about to be spent land on results that
    # can actually be read. Nothing is dropped -- if the whole pool is poor
    # domains, they are still what comes back.
    ordered = domain_health.order_for_fetching(rows) if isinstance(body, SearchFetchBody) else rows
    if ordered[:limit] != rows[:limit]:
        stages.append("fetchability")
    rows = ordered[:limit]
    # Rows no engine, snippet or URL dates: ask the Internet Archive when it
    # first saw them, waiting only briefly (wayback.py). fast does not wait;
    # its lookups still fill the cache for the next search.
    # A page this caller has already read dates its search row with the date
    # the page itself declares (1.10). Only the caller's own documents: one
    # caller's reads never show through to another's results.
    store = documents()
    for row in rows:
        if row.get("url") and signals.date_provenance(row)[1] == "none":
            kept = store.status(getattr(body, "evidence_namespace", "local"), url=row["url"])
            if kept and kept.get("published_at"):
                row.update(published=kept["published_at"], date_source="page",
                           date_from_document=kept["document_id"])
    undated = [row["url"] for row in rows if row.get("url")
               and signals.date_provenance(row)[1] == "none"]
    if undated:
        wayback.fill(undated, wait_seconds=0 if getattr(body, "profile", "") == "fast"
                     else None)
    rows, dated = signals.annotate_dates(rows)
    scores = [row.get("score") for row in rows if isinstance(row.get("score"), (int, float))]
    max_score = max(scores) if scores else None
    for row in rows:
        row["source_type"] = signals.source_type(row.get("url", ""))
        row["fetch_relevance"] = signals.fetch_relevance(row, max_score)
    freshness_note = None
    if rows and dated * 2 < len(rows):
        freshness_note = (
            "Most results are undated; dates are leads, not verified publication dates."
        )
    meta = dict(meta, ranking=stages, dated_results=dated,
                date_coverage=signals.date_coverage(rows),
                freshness_note=freshness_note)
    return rows, meta, limit


@app.post("/search")
def search(body: SearchBody):
    rows, meta, _limit = _ranked(body)
    return [_search_row(r, meta, i) for i, r in enumerate(rows)]


@app.post("/v2/search")
def search_envelope(body: SearchBody):
    rows, meta, _ = _ranked(body)
    return {"results": [_search_row(r, meta, i) for i, r in enumerate(rows)],
            "version": VERSION,
            # Compatibility only: outcome/degraded describe discovery health.
            "status": "ok" if rows else "no_results_or_degraded",
            "outcome": meta.get("discovery", {}).get("outcome", "indeterminate"),
            "degraded": meta.get("discovery", {}).get("degraded", True),
            "degraded_by": meta.get("discovery", {}).get("degraded_by", []),
            "discovery": meta.get("discovery", {}),
            "dated_results": meta.get("dated_results"),
            "date_coverage": meta.get("date_coverage"),
            "deduplication": meta.get("deduplication"),
            "freshness_note": meta.get("freshness_note"),
            "decoy_buckets": meta.get("decoy_buckets"),
            **({"unresolved": meta["unresolved"]} if "unresolved" in meta else {}),
            # Always present (documented on every search): engines a path did
            # not ask are reported not_requested rather than left out.
            "date_engines": meta.get("date_engines") or {
                "yahoo": {"status": "not_requested"}, "bing": {"status": "not_requested"}},
            "fanout_queries": meta.get("fanout_queries"),
            "semantic_cache": meta.get("semantic_cache"),
            **({"constraints": meta["constraints"]} if "constraints" in meta else {}),
            # News order and what each rule moved; documented since 1.8.7 but not
            # returned until 1.8.10 (found checking live 1.8.9).
            **({"engine_order": (meta.get("policy") or {})["engine_order"]}
               if (meta.get("policy") or {}).get("engine_order") else {}),
            "attempts": _attempts(meta), "elapsed_ms": meta.get("elapsed_ms"),
            "ranking": meta.get("ranking", []), "profile": body.profile}


def _harvest(rows) -> list:
    """Keep complete eligible extraction, including explicit quality uncertainty."""
    harvested = []
    for row in rows:
        canonical = row.pop("_index_text", row.get("content", ""))
        if (row.get("quality") in {"ok", "suspect"} and canonical
                and row.get("content_status") not in {"navigation_only", "image_content"}):
            harvested.append((row.get("url", ""), dict(row, content=canonical)))
    return harvested


def _queue_corpus(rows, background=None, *, namespace="local"):
    harvested = _harvest(rows)
    for _, result in harvested:
        result["_document_namespace"] = namespace
    if background is not None and os.getenv("DETHROTTLED_CORPUS_SCHEMA", "2") == "1":
        background.add_task(index_fetched, harvested)
        return
    # Commit admission before acknowledging the read. Inference remains in the
    # worker; a process crash immediately after the response cannot lose its job.
    index_fetched(harvested)
    reports = {url: result["corpus_indexing"] for url, result in harvested
               if "corpus_indexing" in result}
    for row in rows:
        if row.get("url") in reports:
            row["corpus_indexing"] = reports[row["url"]]


@app.post("/fetch")
def fetch_urls(body: FetchBody, background: BackgroundTasks):
    # Named URLs: try hard, OCR included.
    # format is the contract's single name; raw/links remain accepted for
    # callers written against them, and format wins when both are given.
    # Both spellings converge here, so nothing downstream has to know which
    # arrived.
    allow_render, render_first = _render_plan(body)
    want_html = body.format == "html" or (body.format == "text" and body.raw)
    want_links = body.format == "links" or (body.format == "text" and body.links)
    rows = _read_batch(
        [u for u in body.urls if u],
        lambda u: _extract_row(u, body.max_chars, allow_ocr=True,
                               allow_render=allow_render,
                               render_first=render_first,
                               raw=want_html, links=want_links,
                               fresh=body.fresh,
                               # A change check must look at the page now.
                               cache_mode="refresh" if body.if_changed_from else body.cache_mode,
                               max_age=body.max_age, wait_for=body.wait_for,
                               render_delay=body.render_delay,
                               headed_fallback=body.headed_fallback or body.profile == "thorough",
                               public_only=body.public_only, focus=body.focus,
                               evidence_namespace=body.evidence_namespace,
                               ocr_language=body.ocr_language, ocr_mode=body.ocr_mode,
                               document_mode=body.document_mode,
                               page_start=body.page_start,
                               page_end=body.page_end, row_start=body.row_start,
                               row_end=body.row_end, sheet=body.sheet,
                               max_cell_chars=body.max_cell_chars,
                               recovery=body.recovery, retain_html=bool(body.selectors)))
    # Durable admission happens now; tokenization and embedding run in the worker.
    # Harvest the canonical extraction rather than the display format or excerpt.
    _finish_selectors(rows, body)
    _note_unused_render_options(rows, body)
    _queue_corpus(rows, background, namespace=body.evidence_namespace)
    if body.if_changed_from:
        rows = [_change_check(row, body.if_changed_from) for row in rows]
    return [present_row(row, body.response_format) for row in rows]


def _change_check(row: dict, previous: str) -> dict:
    """Answer "has it changed?" without returning the page again (1.10).

    A failed read says nothing about change: it stays a failed row with
    `unchanged: null`. A changed page comes back in full with `unchanged: false`.
    """
    if row.get("quality") == "failed" or not row.get("document_sha256"):
        return dict(row, unchanged=None)
    if row["document_sha256"] != previous:
        # The hash is of the extracted text, and different read routes extract
        # differently: a focus read that went to the browser and a plain direct
        # read of the same unchanged page hash differently (1.10.0 live).
        note = ("change_check: compared with a %s read; a hash from a read that "
                "took another route (focus, selectors, render) differs even when the "
                "page has not changed. Pass the hash of a plain read." % row.get("tier", "live"))
        return dict(row, unchanged=False, warnings=[*(row.get("warnings") or []), note])
    keep = ("url", "final_url", "quality", "tier", "cached", "retrieved_at",
            "produced_by_version", "document_id", "document_sha256", "title", "warnings")
    return {**{key: row[key] for key in keep if key in row},
            "unchanged": True, "content": "", "content_chars": 0, "truncated": False}


def _render_tuning(body):
    """The render options a caller actually set, judged by value.

    Not by which fields arrived: adapters and stored jobs send every field with
    its default, so the 0.5 s default delay cannot be told from an explicit one.
    """
    return [name for name, value, default in (("wait_for", body.wait_for, ""),
                                               ("render_delay", body.render_delay, 0.5))
            if value != default]


def _render_plan(body):
    """(allow_render, render_first) for a read.

    Asking for render tuning asks for a rendered read. Under render "auto" a page
    that reads without a browser was never rendered, so wait_for and
    render_delay silently did nothing, fresh or cached (Lumina, 1.11.1). They now
    put the renderer first, as render "always" does; the cache then only answers
    with a copy rendered with at least that delay and the same wait_for, and the
    cheaper tiers still stand behind a renderer that is resting or beaten.
    """
    mode = _render_mode(body.render)
    allow_render = mode != "never" and body.profile != "fast"
    render_first = mode == "always" or (allow_render and bool(_render_tuning(body)))
    return allow_render, render_first


def _note_unused_render_options(rows, body):
    """Name the render tuning that still did nothing, and why.

    Two cases remain: rendering was ruled out (render "never" or profile
    "fast"), or the renderer was asked first and the read still came from
    another tier because the renderer was unavailable or failed on the page.
    """
    asked = _render_tuning(body)
    if not asked:
        return
    allow_render, _ = _render_plan(body)
    for row in rows:
        if row.get("quality") == "failed" or (row.get("acquisition") or {}).get("rendered"):
            continue
        why = ("render is \"never\"" if _render_mode(body.render) == "never"
               else "profile \"fast\" does not render" if not allow_render
               else "the renderer was asked first but this read came from %s"
               % (row.get("tier") or "another tier"))
        row["warnings"] = [*(row.get("warnings") or []),
                           "render_options_unused: %s had no effect: %s."
                           % (" and ".join(asked), why)]


def _finish_selectors(rows, body):
    from .selectors import fields
    for row in rows:
        html = row.pop("_selector_html", "")
        html_partial = row.pop("_selector_html_partial", False)
        if body.selectors:
            fields(row, body.selectors, html, html_partial=html_partial)


def _job_read(body, url):
    allow_render, render_first = _render_plan(body)
    row = _extract_row(url, body.max_chars, allow_ocr=True,
                       allow_render=allow_render,
                       render_first=render_first, raw=body.format == "html" or body.raw,
                       links=body.format == "links" or body.links,
                       fresh=body.fresh, cache_mode=body.cache_mode, max_age=body.max_age,
                       wait_for=body.wait_for, render_delay=body.render_delay,
                       headed_fallback=body.headed_fallback or body.profile == "thorough",
                       public_only=body.public_only, focus=body.focus,
                       evidence_namespace=body.evidence_namespace, ocr_language=body.ocr_language,
                       ocr_mode=body.ocr_mode, document_mode=body.document_mode,
                       page_start=body.page_start, page_end=body.page_end,
                       row_start=body.row_start, row_end=body.row_end, sheet=body.sheet,
                       max_cell_chars=body.max_cell_chars, recovery=body.recovery,
                       retain_html=bool(body.selectors))
    _finish_selectors([row], body)
    _note_unused_render_options([row], body)
    _queue_corpus([row], namespace=body.evidence_namespace)
    return present_row(row, body.response_format)


def _job_refusal(exc: JobError) -> HTTPException:
    """A busy job queue says when to come back, like every other 429 here: 1.13.0
    sent read_jobs_busy with no Retry-After, and an agent gave up on jobs."""
    return HTTPException(status_code=exc.status, detail=str(exc),
                         headers={"Retry-After": "5"} if exc.status == 429 else None)


@app.post("/jobs/fetch")
def start_fetch_job(body: FetchJobBody):
    payload = body.model_dump(exclude={"operation_id"})
    if not body.selectors:
        # Preserve fingerprints for retries of pre-selector persisted jobs.
        payload.pop("selectors", None)
    try:
        identifier = jobs().submit(body.evidence_namespace,
                                   payload, body.operation_id,
                                   lambda url: _job_read(body, url), _FETCH_POOL)
        return jobs().get(body.evidence_namespace, identifier)
    except JobError as exc:
        raise _job_refusal(exc) from exc


@app.post("/jobs/read")
def read_fetch_job(body: JobReadBody):
    try:
        return jobs().get(body.evidence_namespace, body.job_id, body.cursor, body.limit)
    except JobError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@app.post("/jobs/cancel")
def cancel_fetch_job(body: JobReadBody):
    try:
        return jobs().cancel(body.evidence_namespace, body.job_id)
    except JobError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@app.post("/jobs/resume")
def resume_fetch_job(body: JobReadBody):
    def reader(payload):
        payload = dict(payload, evidence_namespace=body.evidence_namespace)
        saved = FetchBody(**payload)
        return lambda url: _job_read(saved, url)
    try:
        return jobs().resume(body.evidence_namespace, body.job_id, reader, _FETCH_POOL)
    except JobError as exc:
        raise _job_refusal(exc) from exc


def _dpr_read(body, url):
    row = _extract_row(
        url, body.max_chars, public_only=True, allow_render=body.render == "auto",
        cache_mode=body.cache_mode, max_age=body.max_age,
        evidence_namespace=body.evidence_namespace,
    )
    result = dpr.evidence(url, row)
    if body.index_public:
        _queue_corpus([row], namespace=body.evidence_namespace)
        result["corpus_indexing"] = row.get("corpus_indexing")
    return result


def _dpr_error(exc):
    return HTTPException(status_code=exc.status, detail=str(exc),
                         headers={"Retry-After": "2"} if exc.status == 429 else None)


def _dpr_index_scope(enabled):
    claims = CLAIMS.get()
    if enabled and claims and "corpus" not in claims["scopes"]:
        raise JobError("insufficient_corpus_scope", 403)


def _dpr_page(namespace, job_id, cursor=0, limit=10):
    store = dpr_jobs()
    payload = store.payload(namespace, job_id)
    return dpr.batch_page(store.get(namespace, job_id, cursor, limit), payload)


@app.post("/v1/dpr/jobs", status_code=202)
def submit_dpr_job(body: dpr.BatchBody):
    try:
        _dpr_index_scope(body.index_public)
        job_id = dpr_jobs().submit(
            body.evidence_namespace, body.model_dump(exclude={"operation_id"}), body.operation_id,
            lambda url: _dpr_read(body, url), _DPR_POOL)
        return _dpr_page(body.evidence_namespace, job_id)
    except JobError as exc:
        raise _dpr_error(exc) from exc


@app.post("/v1/dpr/jobs/read")
def read_dpr_job(body: dpr.BatchReadBody):
    try:
        return _dpr_page(body.evidence_namespace, body.job_id, body.cursor, body.limit)
    except JobError as exc:
        raise _dpr_error(exc) from exc


@app.post("/v1/dpr/jobs/cancel")
def cancel_dpr_job(body: dpr.BatchReadBody):
    try:
        dpr_jobs().cancel(body.evidence_namespace, body.job_id)
        return _dpr_page(body.evidence_namespace, body.job_id)
    except JobError as exc:
        raise _dpr_error(exc) from exc


@app.post("/v1/dpr/jobs/resume")
def resume_dpr_job(body: dpr.BatchReadBody):
    def reader(payload):
        saved = dpr.BatchBody(**payload)
        _dpr_index_scope(saved.index_public)
        return lambda url: _dpr_read(saved, url)

    try:
        dpr_jobs().resume(body.evidence_namespace, body.job_id, reader, _DPR_POOL)
        return _dpr_page(body.evidence_namespace, body.job_id)
    except JobError as exc:
        raise _dpr_error(exc) from exc


@app.post("/v1/dpr/jobs/retry", status_code=202)
def retry_dpr_job(body: dpr.BatchRetryBody):
    try:
        store = dpr_jobs()
        payload = store.payload(body.evidence_namespace, body.job_id)
        previous = store.get(body.evidence_namespace, body.job_id, 0, dpr.MAX_ITEMS)
        if previous["status"] != "completed":
            raise JobError("complete_or_resume_original_job_first", 409)
        rows = dpr.batch_page(previous, payload)["results"]
        failed = sorted((row for row in rows if row["outcome"] == "failed"),
                        key=lambda row: row["source_index"])
        if not failed:
            raise JobError("no_failed_items_to_retry", 409)
        return submit_dpr_job(dpr.BatchBody(**(payload | {
            "urls": [row["requested_url"] for row in failed],
            "item_keys": [row["item_key"] for row in failed],
            "operation_id": body.operation_id,
        })))
    except JobError as exc:
        raise _dpr_error(exc) from exc


@app.post("/v1/dpr/resolve")
def resolve_dpr_query(body: dpr.ResolveQueryBody):
    try:
        _dpr_index_scope(body.index_public)
    except JobError as exc:
        raise _dpr_error(exc) from exc
    search = body.search.model_copy(update={
        "limit": min(body.search.limit or body.search.max_items or body.search.num_results, 5),
        "corpus": 0,
        "evidence_namespace": body.evidence_namespace,
    })
    candidates, meta, _ = _ranked(search)
    selected = None
    inspected = []
    for index, candidate in enumerate(candidates[:3]):
        read = _dpr_read(body, candidate["url"])
        inspected.append({"rank": index + 1, "url": candidate["url"], "outcome": read["outcome"]})
        if read["outcome"] == "usable":
            selected = {**read, "search_candidate": _search_row(candidate, meta, index)}
            break
    others = [row for index, candidate in enumerate(candidates)
              if (row := _search_row(candidate, meta, index))["url"] !=
              (selected or {}).get("requested_url")]
    return {"schema_version": dpr.SCHEMA, "selected": selected, "inspected": inspected,
            "outcome": "selected" if selected else "no_usable_source",
            "selection_policy": "first_usable_in_search_order",
            "alternatives": others[:body.alternatives],
            "ranking": meta.get("ranking", []), "discovery": meta.get("discovery", {})}


@app.post("/site/crawl")
def crawl_site(body: SiteBody):
    from .site import crawl, map_site
    if body.mode == "map":
        def discover(url):
            result = fetcher.fetch_and_extract(url, max_chars=120000, keep_html=True,
                format="html", allow_ocr=False, public_only=body.public_only,
                allow_render=body.render != "never", render_first=body.render == "always",
                page_budget=15, admission_key=body.evidence_namespace)
            return {"url": url, "final_url": result.get("url", url),
                    "quality": result.get("quality", "ok") if result.get("ok") else "failed",
                    "content": result.get("html") or result.get("text", ""),
                    "truncated": (result.get("truncated", False)
                                  or result.get("reason") == "html_truncated"),
                    "warnings": result.get("warnings", []),
                    "failure_reason": result.get("reason"),
                    "acquisition_attempts": result.get("acquisition_attempts", [])}
        result = map_site(body.urls, discover, max_pages=body.max_pages,
            max_depth=body.max_depth, path_prefix=body.path_prefix,
            max_discovery_requests=body.max_discovery_requests)
        result["workflow"] = {"next_actions": [{"tool": "fetch", "endpoint": "/fetch",
            "arguments": {"urls": [r["url"] for r in result["sources"][:10]]},
            "reason": "Choose candidate URLs before reading; mapping is not evidence."}]
            if result["sources"] else []}
        return result
    result = crawl(body.urls, lambda url: _extract_row(
        url, 120000, raw=True, public_only=body.public_only, page_budget=30,
        evidence_namespace=body.evidence_namespace, recovery="manual",
        allow_render=body.render != "never", render_first=body.render == "always"),
        max_pages=body.max_pages, max_depth=body.max_depth, path_prefix=body.path_prefix)
    result["workflow"] = {"next_actions": [
        {**follow_up("document.read"),
         "arguments": {"document_id": row["document_id"]},
         "reason": "Inspect retained evidence before synthesizing site findings."}
        for row in result["sources"] if row.get("document_id")][:6]}
    return result


@app.post("/documents/structure")
def document_structure(body: StructureBody):
    from .structure import select
    record = retained_document(body.evidence_namespace, body.document_id)
    if record is None:
        raise HTTPException(404, "document_missing_or_expired")
    return select(record, offset=body.offset, limit=body.limit, focus=body.focus)


def _source_artifact(record, namespace, public_only):
    """Acquire source bytes on demand, verifying the retained source version."""
    metadata = record["metadata"]
    artifact = documents().get_artifact(namespace, metadata.get("artifact_id", ""))
    if artifact is not None:
        return artifact
    expected = (
        metadata.get("file_sha256")
        or metadata.get("source_sha256")
        or metadata.get("extraction", {}).get("source_sha256")
    )
    if not expected:
        raise HTTPException(
            status_code=410, detail="source_bytes_missing_and_no_version_hash; refetch URL"
        )
    captured = []
    fetcher.fetch_and_extract(
        metadata.get("acquisition_url") or record["url"],
        cache=None,
        max_chars=1,
        allow_ocr=False,
        allow_render=False,
        public_only=public_only,
        ocr_mode="never",
        source_sink=lambda blob, filename: captured.append((blob, filename)),
    )
    if not captured:
        raise HTTPException(
            status_code=410,
            detail="source_bytes_unavailable; capture the source through browser download",
        )
    blob, filename = captured[-1]
    import hashlib

    if hashlib.sha256(blob).hexdigest() != expected:
        raise HTTPException(
            status_code=409, detail="source_version_changed; fetch current source before inspection"
        )
    identifier = documents().put_artifact(namespace, filename, blob)
    metadata["artifact_id"] = identifier
    documents().put(namespace, record["url"], record["text"], metadata)
    return documents().get_artifact(namespace, identifier)


@app.post("/documents/read")
def read_document(body: DocumentReadBody):
    record = retained_document(body.evidence_namespace, body.document_id)
    if record is None:
        raise HTTPException(status_code=404, detail="document_missing_or_expired")
    text = record.pop("text")
    metadata = record.pop("metadata")
    needs_parse = (body.reparse or body.row_start != 1 or body.row_end is not None
                   or body.sheet or body.max_cell_chars is not None or body.page_start != 1
                   or body.page_end is not None or body.ocr_mode != "auto" or body.ocr_language
                   or body.document_mode != "auto")
    if needs_parse:
        from . import formats
        artifact = _source_artifact({**record, "text": text, "metadata": metadata},
                                    body.evidence_namespace, body.public_only)
        try:
            options = body.model_dump()
            kind = formats.kind_of(artifact["data"], artifact["filename"])
            text, extraction = formats.read_blob(artifact["data"], kind, fetcher.CACHE_CHARS,
                allow_ocr=body.ocr_mode != "never", options=options)
            metadata.update(extraction=extraction, warnings=extraction.get("warnings", []),
                            source_partial=extraction.get("partial", False),
                            content_status="partial" if extraction.get("partial") else "complete",
                            content_chars=len(text))
            # This is a new extraction version, not the old recovery plan's
            # unresolved gap. Its original trace remains on the original handle.
            metadata.pop("read_plan", None)
            from .content import assess_content
            metadata["content_assessment"] = assess_content(text, structured=True)
            record.update(documents().put(body.evidence_namespace, record["url"], text, metadata))
        except ImportError as exc:
            # A base install without the documents extra has no reader for
            # this format: say which one is missing rather than fail with 500.
            raise HTTPException(status_code=422, detail="document_reader_unavailable:"
                                + (exc.name or str(exc))) from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    row = {**metadata, **record, "document_chars": len(text)}
    if body.focus:
        selected, evidence = passage_excerpt(text, body.focus, body.max_chars)
        row.update(content=selected, evidence=evidence, focus=body.focus,
                   focus_status="term_matches" if evidence else "no_term_matches",
                   truncated=len(selected) < len(text), next_offset=None)
    else:
        # The stored metadata keeps the original read's focus and excerpts; they do
        # not describe this unfocused range, and repeating them costs every reader.
        for key in ("evidence", "focus", "focus_status"):
            row.pop(key, None)
        end = min(len(text), body.offset + body.max_chars)
        row.update(content=text[body.offset:end], offset=body.offset,
                   truncated=end < len(text), next_offset=end if end < len(text) else None)
    row["workflow"] = guidance(row, offset=body.offset, focused=bool(body.focus))
    return present_row(row, body.response_format)


@app.post("/documents/status")
def document_status(body: DocumentStatusBody):
    claims = CLAIMS.get()
    namespace = claims["namespace"] if claims else body.evidence_namespace
    store = documents()
    current = store.status(namespace, url=body.url, identifier=body.document_id)
    baseline = store.status(namespace, identifier=body.compare_to) if body.compare_to else None
    comparison = None
    if body.compare_to:
        if not current or not baseline:
            comparison = "unavailable"
        elif current["url"] != baseline["url"]:
            comparison = "different_urls"
        elif current["version_key"] == baseline["version_key"]:
            comparison = "same_retained_version"
        else:
            comparison = "different_retained_version"
    return {"state": "retained" if current else "unknown",
            "document": current, "comparison": comparison, "origin_checked": False}


@app.post("/documents/image")
def document_image(body: DocumentImageBody):
    import io

    from PIL import Image
    record = retained_document(body.evidence_namespace, body.document_id)
    if record is None:
        raise HTTPException(status_code=404, detail="document_missing_or_expired")
    artifact = _source_artifact(record, body.evidence_namespace, body.public_only)
    from . import formats
    kind = formats.kind_of(artifact["data"], artifact["filename"])
    try:
        if kind == "pdf":
            from . import pdf
            png = pdf.render_png(artifact["data"], body.page, 200, max_pixels=40_000_000)
            image = Image.open(io.BytesIO(png)).convert("RGB")
        elif kind == "image":
            image = Image.open(io.BytesIO(artifact["data"]))
            if body.page > getattr(image, "n_frames", 1):
                raise ValueError("page_out_of_range")
            image.seek(body.page - 1)
            if image.width * image.height > 40_000_000:
                raise ValueError("image_pixel_limit")
            image = image.convert("RGB")
        else:
            raise ValueError("image_view_requires_pdf_or_raster_image")
        original_size = image.size
        if image.width * image.height > 40_000_000:
            raise ValueError("image_pixel_limit")
        if body.crop:
            left, top, right, bottom = body.crop
            if not (0 <= left < right <= image.width and 0 <= top < bottom <= image.height):
                raise ValueError("crop_out_of_range")
            image = image.crop(body.crop)
        image.thumbnail((body.max_dimension, body.max_dimension))
        output = io.BytesIO()
        image.save(output, format="PNG")
        if output.tell() > 12_000_000:
            raise ValueError("image_output_too_large; use a crop")
        return {"document_id": body.document_id, "source_sha256": artifact["file_sha256"],
                "page": body.page, "original_size": original_size, "output_size": image.size,
                "crop": body.crop, "mime_type": "image/png",
                "image_b64": base64.b64encode(output.getvalue()).decode()}
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/extract-with-links")
def fetch_with_links(body: FetchBody, background: BackgroundTasks):
    """`/fetch` with the anchors kept. Same verb, different output shape.

    A route rather than only a parameter for the same reason `/extract` is
    still here: it is what existing callers were written against, and renaming
    for tidiness is a poor trade. `links: true` on /fetch does exactly this.

    Note this path does not use the page cache -- keeping the source HTML
    bypasses it, because caching twenty times the bytes to serve a minority of
    requests is the wrong trade for a cache whose whole point is many pages
    cheaply.
    """
    body.links = True
    return fetch_urls(body, background)


@app.post("/drive")
def drive(body: DriveBody):
    """Operate the private browser: navigate, click, fill, read, screenshot.

    The manipulation twin of /fetch. /fetch READS a page; /drive OPERATES one,
    holding a real session the way an agent driving an app has to. Proxied
    straight to the private browser worker, which owns the single warm, headed,
    stealth browser this stack already runs -- so a caller never launches a
    browser, picks a Chromium build, or sets a DISPLAY.

    Steps run in order and the run STOPS at the first failure, reporting which
    step failed and why. A driver that presses on after a failed click is
    describing a page it is no longer looking at.

    The worker being absent, overloaded, or refusing is a 502 here, not an
    empty 200: a caller that asked a browser to click something must never be
    told "ok, nothing happened".
    """
    if body.operation_id and not body.session:
        raise HTTPException(status_code=422,
                            detail="operation_id requires an explicit named session")
    from .access import automatic_session
    logical_session = body.session
    shared_session = automatic_session(body.evidence_namespace, body.session or "")
    if shared_session:
        body.session = shared_session
    has_navigation = bool(body.url) or any(
        step.action.lower() == "goto" and bool(step.url) for step in body.steps
    )
    if not body.session:
        if has_navigation:
            # Navigation starts a workflow. Persist it automatically so the
            # caller can inspect or interact with the same page in a later
            # request instead of being handed an unusable null session ID.
            body.session = f"auto-{secrets.token_hex(8)}"
        elif body.steps:
            raise HTTPException(
                status_code=422,
                detail=(
                    "session is required for stateful drive steps; navigate first "
                    "and reuse the returned session.id"
                ),
            )

    payload = body.model_dump(exclude={"evidence_namespace", "ocr_language"})
    scope_defaulted = "public_only" not in body.model_fields_set
    if scope_defaulted:
        # Unless the caller chose, a public target gets the public browser scope
        # (see research.browser_public). Explicit allowed hosts that resolve
        # privately keep the internal scope.
        from .research import browser_public, public_url
        target = body.url or next((step.url for step in body.steps
                                   if step.action.lower() == "goto" and step.url), "")
        private_host = any(not host.startswith("*.") and not public_url("https://" + host)
                           for host in body.allowed_hosts)
        if target and not private_host:
            payload["public_only"] = browser_public(target)
    try:
        try:
            result = fs.browser_drive(payload)
        except fs.BrowserWorkerError as exc:
            # A session keeps the scope it was created with. A follow-up request
            # without a URL cannot infer it, so retry once with the other scope.
            if not (scope_defaulted and exc.status == 409
                    and "session_scope_changed" in str(exc.detail)):
                raise
            payload = dict(payload, public_only=not payload.get("public_only", False))
            result = fs.browser_drive(payload)
        if shared_session and result.get("session", {}).get("id") == shared_session:
            result["session"]["id"] = logical_session
        for step in result.get("steps", []):
            data = step.get("data")
            if (step.get("action") == "network" and step.get("ok")
                    and isinstance(data, dict) and isinstance(data.get("content"), str)):
                metadata = {"quality": "ok", "content_type": data.get("content_type", ""),
                            "http_status": data.get("status"),
                            "source_partial": bool(data.get("truncated")),
                            "acquisition": {"method": "browser_network_response"},
                            "warnings": ["Captured application response; HTTP status and "
                                         "content must be assessed before using its claims."]}
                data.update(documents().put(body.evidence_namespace, data["url"],
                                             data["content"], metadata))
                data["workflow"] = guidance({**metadata, **data})
            if step.get("action") != "download" or not isinstance(data, dict):
                continue
            encoded = data.pop("download_b64", None)
            if encoded is None:
                continue
            from . import formats
            try:
                blob = base64.b64decode(encoded, validate=True)
                data["artifact_id"] = documents().put_artifact(
                    body.evidence_namespace, data.get("filename", "download"), blob)
                data["capture_succeeded"] = True
                data["file_sha256"] = __import__("hashlib").sha256(blob).hexdigest()
                kind = formats.kind_of(blob, data.get("filename", ""))
                if not kind:
                    raise ValueError("unsupported_download_format")
                text, extraction = formats.read_blob(blob, kind, fetcher.CACHE_CHARS,
                    options={"ocr_language": body.ocr_language,
                             "filename": data.get("filename", "download")})
                data.update(content=text, content_type=kind, extraction=extraction,
                            file_sha256=__import__("hashlib").sha256(blob).hexdigest(),
                            warnings=extraction.get("warnings", []))
                data.update(documents().put(body.evidence_namespace,
                    data.get("source_url", result.get("final", {}).get("url", "")), text,
                    {"filename": data.get("filename"), "extraction": extraction,
                     "file_sha256": data["file_sha256"], "artifact_id": data["artifact_id"]}))
                data["workflow"] = guidance(data)
            except Exception as exc:
                if data.get("artifact_id"):
                    data.update(documents().put(body.evidence_namespace,
                        data.get("source_url", result.get("final", {}).get("url", "")), "",
                        {"artifact_id": data["artifact_id"], "file_sha256": data.get("file_sha256"),
                         "filename": data.get("filename"),
                         "warnings": ["File captured; text conversion failed. "
                                      "Inspect PDF/image pixels or retry parsing."]}))
                step.update(ok=False, reason="download_parse_failed:" + str(exc)[:150])
                result["ok"] = False
        return result
    except fs.BrowserWorkerError as exc:
        # A client-side refusal from the worker (4xx) is the caller's fault and
        # should reach them as-is; only an unreachable or failing worker is a
        # 502. Flattening "your step was malformed" into "bad gateway" is how a
        # caller ends up debugging the wrong machine.
        code = exc.status if 400 <= (exc.status or 0) < 500 else 502
        # The worker's retry hint travels in its body; pass it on as Retry-After
        # too, which is what clients and the MCP adapter read (1.13.0 dropped it).
        wait = exc.detail.get("retry_after_seconds") if isinstance(exc.detail, dict) else None
        headers = ({"Retry-After": str(int(wait))}
                   if code == 429 and isinstance(wait, (int, float)) and wait > 0 else None)
        raise HTTPException(status_code=code, detail=exc.detail, headers=headers) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc


@app.post("/search-and-fetch")
def search_and_fetch(body: SearchFetchBody, background: BackgroundTasks):
    rows, meta, _limit = _ranked(body)
    def read(indexed):
        index, row = indexed
        merged = _search_row(row, meta, index)
        # Coverage is the default: selected scanned sources can use OCR.
        # Callers may explicitly disable it when their task does not need it.
        sf_mode = _render_mode(body.render)
        extracted = _extract_row(row.get("url", ""), body.max_chars,
                                 allow_ocr=body.ocr_mode != "never",
                                 ocr_mode=body.ocr_mode, document_mode=body.document_mode,
                                 ocr_language=body.ocr_language,
                                 page_budget=fetcher.PAGE_BUDGET_BULK,
                                 allow_render=sf_mode != "never",
                                 render_first=sf_mode == "always",
                                 raw=body.raw, fresh=body.fresh, cache_mode=body.cache_mode,
                                 max_age=body.max_age, public_only=True,
                                 evidence_namespace=body.evidence_namespace)
        merged.update({k: v for k, v in extracted.items() if k != "url"})
        return merged

    out = _read_batch(list(enumerate(rows)), read)
    # This is the high-volume route, so it is the one that actually grows the
    # corpus -- and it was growing it by nothing at all.
    _queue_corpus(out, background, namespace=body.evidence_namespace)
    return [present_row(row, body.response_format) for row in out]


_RESEARCH_REQUESTS = threading.BoundedSemaphore(2)
# The research budget a call gets when it sets no max_ms (1.11). 0 turns the
# default off (no overall limit, as before 1.11).
RESEARCH_DEFAULT_MAX_MS = max(0, int(os.environ.get("DETHROTTLED_RESEARCH_MAX_MS", "20000")))


RESEARCH_SPARE_READS = max(0, int(os.environ.get("DETHROTTLED_RESEARCH_SPARE_READS", "1")))


@app.post("/research")
def research(body: ResearchBody, background: BackgroundTasks):
    """Collect a cited, diverse evidence bundle without a language model."""
    if not _RESEARCH_REQUESTS.acquire(blocking=False):
        raise HTTPException(status_code=429, detail={"reason": "research_busy",
                            "limiter": "research", "retryable": True},
                            headers={"Retry-After": "2", "X-Dethrottled-Limiter": "research"})
    started = time.monotonic()
    try:
        if any(not query.strip() or len(query) > 500 for query in body.queries):
            raise HTTPException(status_code=422, detail="invalid research query")
        queries = research_engine.queries_for(body.question, body.queries or None)
        def search_one(query):
            try:
                rows, meta, _ = _ranked(SearchBody(
                    query=query, limit=15, language=body.language,
                    evidence_namespace=body.evidence_namespace,
                    domains=body.domains, exclude_domains=body.exclude_domains,
                    fresh=body.fresh, categories=body.categories,
                    profile=body.profile, engines=body.engines))
                return rows, {"query": query, "found": len(rows),
                              "elapsed_ms": meta.get("elapsed_ms", 0),
                              "outcome": meta.get("discovery", {}).get("outcome", "indeterminate"),
                              "degraded": meta.get("discovery", {}).get("degraded", True),
                              "degraded_by": meta.get("discovery", {}).get("degraded_by", []),
                              "attempts": _attempts(meta)}
            except Exception as exc:
                return [], {"query": query, "found": 0,
                            "outcome": "indeterminate", "degraded": True,
                            "error": type(exc).__name__}

        # Unset means the default budget (1.11; it was no limit, and an
        # uncapped call measured 48 s); 0 asks for no overall limit.
        budget = RESEARCH_DEFAULT_MAX_MS if body.max_ms is None else body.max_ms
        deadline = started + budget / 1000 if budget else None

        def left():
            return None if deadline is None else max(0.0, deadline - time.monotonic())

        # Two research requests may run concurrently; at most two discovery
        # probes from each are active, and results keep the query order. With
        # max_ms, a search still running at the deadline is abandoned (it
        # finishes in the background) and reported as such.
        search_pool = ThreadPoolExecutor(max_workers=2)
        try:
            futures = [search_pool.submit(search_one, query) for query in queries]
            wait(futures, timeout=left())
            probed = [future.result() if future.done() else
                      ([], {"query": query, "found": 0, "outcome": "deadline",
                            "degraded": False, "degraded_by": []})
                      for future, query in zip(futures, queries)]
        finally:
            search_pool.shutdown(wait=False, cancel_futures=True)
        searches = [rows for rows, _ in probed]
        telemetry = [meta for _, meta in probed]

        interleaved = [rows[index] for index in range(max(map(len, searches), default=0))
                       for rows in searches if index < len(rows)]
        # Each facet already obeys the 15-choice/10-DDG/3-per-engine budget.
        # A separate global URL ceiling keeps multi-facet research bounded,
        # without discarding later facets solely for using the same provider.
        admitted = set()
        for row in interleaved:
            key = dedupe.url_key(row["url"])
            if key:
                admitted.add(key)
            if len(admitted) >= RESEARCH_CANDIDATE_LIMIT:
                break
        searches = [[r for r in rows if dedupe.url_key(r["url"]) in admitted]
                    for rows in searches]

        selected = research_engine.select_sources(
            searches, min(RESEARCH_CANDIDATE_LIMIT, body.max_sources + 4),
            official_first=not body.queries)

        def read(item):
            try:
                read_budget = max(body.max_chars, min(fetcher.CACHE_CHARS, 1000000))
                row = _extract_row(item["url"], read_budget,
                                   allow_ocr=True,
                                   page_budget=fetcher.PAGE_BUDGET_BULK,
                                   fresh=body.fresh, public_only=True,
                                   evidence_namespace=body.evidence_namespace, recovery="auto",
                                   asset_recovery=body.follow_assets)
            except Exception as exc:
                from .content import failed_row
                row = failed_row(item["url"], exc)
            if (body.follow_assets and row.get("content_status") == "image_content"
                    and not any(a.get("action") == "read_asset"
                                for a in row.get("read_plan", {}).get("decisions", []))):
                asset_attempts = []
                for asset in row.get("assets", [])[:2]:
                    if asset.get("kind") not in {"image", "document"}:
                        continue
                    try:
                        attachment = _extract_row(asset["url"], read_budget, allow_ocr=True,
                            fresh=body.fresh, public_only=True,
                            evidence_namespace=body.evidence_namespace)
                        asset_attempts.append({"url": asset["url"],
                                               "quality": attachment.get("quality")})
                        if attachment.get("quality") == "ok" and attachment.get("content"):
                            attachment.update(parent_url=item["url"], asset_attempts=asset_attempts)
                            row = attachment
                            break
                    except Exception as exc:
                        asset_attempts.append({"url": asset["url"], "error": type(exc).__name__})
                row["asset_attempts"] = asset_attempts
            content = row.get("content", "")
            selected_content, evidence = passage_excerpt(content, body.question, body.max_chars)
            row["content"] = selected_content
            row["full_extraction_chars"] = len(content)
            row["truncated"] = len(content) > len(selected_content)
            return {**item, **row, "requested_url": item["url"],
                    "title": row.get("title") or item["title"],
                    "evidence": evidence}

        sources, skipped, fingerprints, partial_sources = [], [], [], []
        dedupe_counts = {}

        def readable(item):
            return (item.get("quality") == "ok" and item.get("content")
                    and item.get("content_status") not in {"image_content", "navigation_only"})

        def accept(item):
            if (item.get("quality") == "ok" and item.get("content")
                    and item.get("content_status") not in {
                        "image_content", "navigation_only"}):
                # Same page under another address (final URL or a
                # same-site declared canonical), then the same or
                # nearly the same extracted text. The kept source
                # lists what was collapsed into it.
                fingerprint = dedupe.text_fingerprint(item["content"])
                keys = {dedupe.url_key(item["url"]), dedupe.declared_key(item)} - {None, ""}
                reason, kept = None, None
                for prior_keys, prior_print, prior in fingerprints:
                    if keys & prior_keys:
                        reason, kept = "same_url", prior
                    else:
                        reason = dedupe.content_match(fingerprint, prior_print)
                        kept = prior if reason else None
                    if kept is not None:
                        break
                if kept is not None:
                    dedupe.merge_into(kept, item, reason, provenance=False)
                    dedupe_counts[reason] = dedupe_counts.get(reason, 0) + 1
                    skipped.append({"url": item["url"],
                                    **({"requested_url": item["requested_url"]}
                                       if item.get("requested_url", item["url"])
                                       != item["url"] else {}),
                                    "reason": "duplicate_content",
                                    "duplicate_of": kept["url"],
                                    "duplicate_reason": reason})
                else:
                    sources.append(item)
                    fingerprints.append((keys, fingerprint, item))
            else:
                suspect = item.get("quality") == "suspect"
                if suspect:
                    partial_sources.append(item)
                skipped.append({"url": item["url"],
                                    **({"requested_url": item["requested_url"]}
                                       if item.get("requested_url", item["url"])
                                       != item["url"] else {}),
                                "reason": ("suspected_pollution" if suspect else
                                           item.get("failure_reason"))
                                or (item.get("content_status") if item.get("content_status")
                                    in {"image_content", "navigation_only", "gated"}
                                    else "empty_content")})

        # Reads are refilled as soon as one fails, not once a whole batch has
        # finished: one Cloudflare wall held a batch for 15 s before its
        # replacement could even start. Results are still accepted in
        # selection order, so which copy of a duplicate is kept stays the same.
        pool = ThreadPoolExecutor(max_workers=3)
        stopped, unread = None, []
        try:
            running, finished, offset, cursor = {}, {}, 0, 0

            def top_up():
                nonlocal offset
                expected = (len(sources) + len(running)
                            + sum(1 for i, item in finished.items() if readable(item)))
                # One spare read queued from the start: a page that fails
                # after 4-5 s in the renderer is then already covered instead
                # of starting its replacement only once it has failed.
                while expected < body.max_sources + RESEARCH_SPARE_READS and offset < len(selected):
                    running[pool.submit(read, selected[offset])] = offset
                    offset += 1
                    expected += 1

            top_up()
            while running:
                if left() == 0:
                    stopped = "time_budget"
                    break
                done, _ = wait(running, timeout=left(), return_when=FIRST_COMPLETED)
                for future in done:
                    finished[running.pop(future)] = future.result()
                while cursor in finished and len(sources) < body.max_sources:
                    accept(finished.pop(cursor))
                    cursor += 1
                if len(sources) >= body.max_sources:
                    break
                top_up()
            if stopped:
                # Out of time: keep every read that finished, in selection
                # order, and list what was never read.
                for index in sorted(finished):
                    if len(sources) < body.max_sources:
                        accept(finished.pop(index))
                unread = [{"url": selected[index]["url"],
                           "title": selected[index].get("title", ""),
                           "reason": "time_budget"}
                          for index in sorted(set(running.values()))]
        finally:
            # Enough sources: do not hold the answer for a spare read still in
            # flight. It finishes in the background (and warms the cache).
            pool.shutdown(wait=False, cancel_futures=True)
        sources = sources[:body.max_sources]
        for index, item in enumerate(sources, 1):
            item["id"] = "S%d" % index
        for index, item in enumerate(partial_sources, 1):
            item["id"] = "P%d" % index
        _queue_corpus(sources, background, namespace=body.evidence_namespace)
        coverage = research_engine.coverage_ledger(queries, searches, sources, skipped)
        coverage["candidate_scope"] = "shared_bounded_pool"
        coverage["candidate_limits"] = {"ddg_per_query": 10, "per_supplement_per_query": 3,
                                        "per_query": 15, "total": 24, "max_sources": 20}
        sources = [present_row(row, body.response_format) for row in sources]
        partial_sources = [present_row(row, body.response_format) for row in partial_sources]
        if body.response_format == "concise":
            # Each facet's outcome without its per-engine attempt diagnostics
            # (8.5 KB of a ten-source bundle); detailed keeps them.
            telemetry = [{k: v for k, v in t.items() if k != "attempts"} for t in telemetry]
            # Facet evidence names its source by id; the address and handle are
            # on the source itself.
            for facet in coverage.get("facets", []):
                facet["evidence"] = [{k: v for k, v in item.items()
                                      if k not in {"url", "document_id"}}
                                     for item in facet.get("evidence", [])]
        return {"coverage": coverage, "question": body.question, "queries": telemetry,
                "version": VERSION,
                "sources": sources, "partial_sources": partial_sources, "skipped": skipped,
                **({"unread": unread} if stopped else {}),
                "summary": {"candidates": len(admitted),
                            "selected": len(sources),
                            "read": len(sources),
                            "partial": len(partial_sources),
                            "attempted": len(sources) + len(skipped),
                            "deduplication": dedupe_counts,
                            "elapsed_ms": int((time.monotonic() - started) * 1000),
                            "max_ms": budget or None,
                            "max_ms_source": "default" if body.max_ms is None else "caller",
                            "stopped": stopped or ("time_budget" if any(
                                t.get("outcome") == "deadline" for t in telemetry) else None),
                            "model_used": False}}
    finally:
        _RESEARCH_REQUESTS.release()


@app.get("/corpus/search")
def corpus_search(q: str, limit: int = 10, floor: float | None = None,
                  mode: Literal["auto", "semantic", "lexical", "hybrid"] = "auto",
                  domains: str = "", support: Literal["standard", "broad"] = "standard"):
    """Search what has already been fetched, without fetching anything.

    Schema 2 standard support requires source/model corroboration or query
    anchors in addition to the unchanged model-specific floors. Broad support
    retains unconfirmed candidates with warnings. Neither verifies an answer.
    """
    try:
        if mode == "hybrid" and os.getenv("DETHROTTLED_CORPUS_SCHEMA", "2") == "1":
            raise ValueError("hybrid requires corpus schema 2")
        corpus = shared_corpus()
        options = {"support": support} if hasattr(corpus, "status") else {}
        if not options and support != "standard":
            raise ValueError("support selection requires corpus schema 2")
        hits = corpus.search(q, limit=max(1, min(limit, 10)), floor=floor, mode=mode,
                             domains=[d.strip() for d in domains.split(",") if d.strip()],
                             **options)
    except Exception as exc:
        return {"ok": False, "reason": str(exc)[:200], "results": []}
    retrieval_warnings = getattr(hits, "retrieval_warnings", [])
    hits = hits[:10]
    return {"ok": True, "count": len(hits), "results": hits,
            "support": support if options else "legacy",
            "retrieval_warnings": retrieval_warnings,
            "answer_support": "unverified",
            "result_kind": "retrieval_candidates",
            "support_note": "Support status describes retrieval corroboration, not answer "
                            "presence. Model agreement is not independent source agreement. "
                            "Inspect passage text; counts do not establish subject coverage. "
                            "Query anchors show literal overlap only, not answer support.",
            "broader_retrieval": ("Use support=broad for warned, unconfirmed candidates; "
            "an empty result does not prove absence. Use mode=lexical when semantic models "
            "are unavailable." if options else "Schema 1 retains legacy retrieval; "
            "support selection requires schema 2. An empty result does not prove absence.")}


@app.get("/corpus/stats")
def corpus_stats():
    try:
        corpus = shared_corpus()
        result = {"ok": True, "models": corpus.stats()}
        if hasattr(corpus, "status"):
            index = corpus.status()
            result.update(index=index, lifetimes={
                "search_cache_default_ttl_seconds": DEFAULT_TTL["search"],
                "news_search_cache_ttl_seconds": NEWS_SEARCH_TTL,
                "extraction_cache_default_ttl_seconds": DEFAULT_TTL["extract"],
                "retained_document_ttl_seconds": corpus.documents.ttl,
                "retained_document_max_bytes": corpus.documents.max_bytes,
                "corpus_retention_days": index["limits"]["retention_days"],
                "independent": True,
                "lookup_only_extends_lifetimes": False,
                "retained_document_capacity_eviction_possible": True,
            })
        else:
            result["schema"] = 1
        return result
    except Exception as exc:
        return {"ok": False, "reason": str(exc)[:200], "models": {}}


def _counts_only(health: dict) -> dict:
    domains = health.get("domains", {})
    return {key: value for key, value in health.items() if key != "domains"} | {
        "deprioritised": sum(1 for row in domains.values() if row.get("deprioritised")),
        "domains_hidden": "domain names are shown only to the local operator"}


@app.get("/stats")
def stats():
    # Surface renderer admission, rolling budgets and cooldown state.
    from .adblock import status as adblock_status
    return {"adblock": adblock_status(), "renderer_admission": fetcher._RENDER_QUEUE.stats(),
            "headed_admission": fetcher._HEADED_QUEUE.stats(),
            "cache": cache().stats(), "version": VERSION,
            "tiers_resting": fetcher.tier_rest_state(),
            # Domain names are what callers read. Remote callers (adapter
            # tokens) get counts only; the operator on this host sees names.
            "domain_health": (domain_health.stats() if CLAIMS.get() is None
                              else _counts_only(domain_health.stats())),
            "waymarks": waymarks.stats(),
            "engine_policy": engine_policy.stats(),
            "uptime_seconds": int(time.time() - STARTED),
            "tiers": fetcher.tier_stats(),
            "tier_budget_used": fetcher.budget_state(),
            "tier_budgets": {"render": fetcher.RENDER_BUDGET,
                             "window_seconds": fetcher.BUDGET_WINDOW},
            # Since this process started; route templates only (1.11.4).
            "usage": usage_stats(),
            "models": _model_state(),
            "corpus_indexing": _indexing_state()}


def _model_state() -> dict:
    """Which local models this process has loaded; reading this loads nothing."""
    import sys
    corpus_module = sys.modules.get("dethrottled.corpus")
    loaded = getattr(corpus_module, "_LOADED", {}) if corpus_module else {}
    return {"rerank": {"loaded": rerank._MODEL is not None},
            "minilm": {"loaded": "minilm" in loaded},
            "e5": {"loaded": "e5" in loaded}}


def _indexing_state() -> dict:
    """The corpus index queue, without creating the corpus just to report on it."""
    import sys
    corpus_module = sys.modules.get("dethrottled.corpus")
    shared = getattr(corpus_module, "_SHARED_CORPUS", None) if corpus_module else None
    if shared is None or not hasattr(shared, "db"):
        return {"started": False}
    with shared.lock:
        jobs = dict(shared.db.execute(
            "SELECT state,count(*) FROM index_jobs GROUP BY state"))
    worker = getattr(shared, "worker", None)
    return {"started": True, "pending": jobs.get("pending", 0),
            "running": jobs.get("running", 0),
            "worker_alive": bool(worker and worker.is_alive())}


def main():
    import uvicorn
    parser = argparse.ArgumentParser(
        epilog="Worker management: dethrottled stack {up,status,down} --help")
    parser.add_argument("--host", default=os.environ.get(
        "DETHROTTLED_HOST", "127.0.0.1"),
        help="loopback by default; see docs/OPERATIONS.md before changing it")
    parser.add_argument("--port", type=int, default=int(os.environ.get(
        "DETHROTTLED_PORT", "8787")))
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

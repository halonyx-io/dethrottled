#!/usr/bin/env python3
"""Content-driven fetching through configured acquisition and recovery tiers.

The normal ladder tries direct HTTP, optional browser-like TLS through
curl_cffi, the browser worker's render tier, and conditional headed-browser
recovery. Rendering restrictions and local budgets control which tiers run.
All acquisition tiers run through the configured local transports and workers.
No hosted-reader fallback is provided.

Content validity, format-aware minimums and challenge detection drive escalation.
HTTP 200 alone does not make an empty JavaScript shell or a verification page a
successful read. Results retain acquisition provenance, warnings and partial
content signals. The caller must still assess whether the evidence is useful.

The fetch ladder does not request or consult robots.txt.
"""

from __future__ import annotations

import functools
import os
import re
import threading
import time
from collections import defaultdict
from contextvars import ContextVar
from datetime import datetime, timezone
from itertools import chain
from types import MappingProxyType
from urllib.parse import urljoin, urlparse

from . import __version__, adblock, workers
from . import netfilter as requests
from .challenges import classify as challenge_kind
from .content import decode_html, page_details, short_text, smart_truncate
from .urls import (
    canonical_url as canonical_url,
)

_READ_OPTIONS = ContextVar("read_options", default=MappingProxyType({}))


class TargetPolicyError(ValueError):
    """A public-target policy refusal, not a recoverable transport failure."""


def _refuse_metadata(url):
    from .research import metadata_target
    if metadata_target(url):
        raise TargetPolicyError("metadata_target_refused")


def _get_with_policy(get, url, **kwargs):
    """Validate every redirect target for reads made through a public adapter."""
    from . import adblock
    from .research import metadata_target, public_url
    if not _READ_OPTIONS.get().get("public_only"):
        # Private hosts are allowed here (the operator's own network), but a
        # redirect hop to a link-local or metadata address never is.
        return requests.get_using(get, url, hop_check=_refuse_metadata, **kwargs)
    for _ in range(6):
        adblock.check(url)
        if metadata_target(url):
            raise TargetPolicyError("metadata_target_refused")
        if not public_url(url):
            raise TargetPolicyError("public_target_required")
        response = get(url, **dict(kwargs, allow_redirects=False))
        if response.status_code not in {301, 302, 303, 307, 308}:
            return response
        location = response.headers.get("Location")
        if hasattr(response, "close"):
            response.close()
        if not location:
            raise ValueError("redirect_without_location")
        url = urljoin(url, location)
    raise ValueError("too_many_redirects")

# Identify this fetcher: the software, its version, and that it is automated.
# The fetch ladder does not consult robots.txt.
#
# The default carries no project URL, organisation or contact address (1.11.1).
# It used to name the project's GitHub organisation, so every deployment, by
# anyone and for any purpose, announced the maintainer's business on every
# request. A contact belongs to whoever runs the server: an operator who wants
# sites to reach them sets DETHROTTLED_USER_AGENT with their own address. That
# one setting covers every request dethrottled identifies itself in (pages,
# site APIs, the local SearXNG call).
# The version is stated in exactly one place, __init__.py, and read from there.
# Compose passes an empty value when the operator sets nothing, so empty means
# "use the default" rather than "send no identity".
USER_AGENT = (os.environ.get("DETHROTTLED_USER_AGENT", "").strip()
              or "dethrottled/%s (automated fetcher)" % __version__)
# 10MB, not 3. A truncated HTML download is worse than a failed one: the parser
# still succeeds, on a document missing its tail, and reports a short article
# rather than an error. Real pages are already close to the old ceiling --
# tomshardware measured 2.34MB, 78% of it -- so this was going to start
# silently shortening articles rather than obviously breaking. Median is 0.36MB
# and the buffer is transient, so the headroom is close to free.
MAX_BYTES = int(os.environ.get("DETHROTTLED_MAX_HTML_BYTES", str(10_000_000)))


DEFAULT_TIMEOUT = 20
# Bound connection establishment separately; slow downloads keep their read budget.
CONNECT_TIMEOUT = max(0.1, float(os.getenv("DETHROTTLED_CONNECT_TIMEOUT", "2")))
MIN_DOMAIN_GAP = 1.5


# A real browser TLS fingerprint, without a browser.
#
# A great deal of what gets called "bot detection" never looks at your User-
# Agent: it looks at the shape of the TLS handshake -- cipher order, extension
# order, ALPN, the JA3/JA4 hash -- and every Python HTTP client has a
# conspicuously non-browser one. curl_cffi borrows a real Chrome's.
#
# Measured, this is not a slower fallback but a FASTER one: 310ms median
# against plain requests' 536ms on the same page set, because curl-impersonate
# is C. It sits second in the ladder for that reason.
#
# It does NOT render JavaScript, and it does not fix everything. Two hosts in
# testing returned 403 to every fingerprint tried -- chrome, chrome131,
# chrome124, safari17_0, safari15_5, edge101, firefox133. Those observations did
# not establish which upstream control
# caused the refusal; a failed profile sweep is not an IP-reputation diagnosis.
TLS_IMPERSONATE = os.environ.get("DETHROTTLED_TLS_IMPERSONATE", "chrome")

# Its own short timeout, and this is not a detail -- it is the whole reason the
# tier is safe to add.
#
# Measured: giving it the standard 20s turned a 25s bulk page budget into
# "direct, then tls, then nothing left". The renderer went from 6 solves to 4
# and outright failures went from 7 to 16, while tls itself solved 2. A tier
# that occasionally helps must never be able to spend the budget belonging to
# the tier that usually helps.
#
# 8s is generous for something whose median is 310ms. If it has not answered by
# then it was never going to be the cheap option.
TLS_TIMEOUT = int(os.environ.get("DETHROTTLED_TLS_TIMEOUT", "8"))
# Profile choice is not cosmetic. On one host chrome/safari/firefox all
# returned 200 and edge101 returned 403; on another the chrome family returned
# 163KB where every other profile returned 8KB.
ENABLE_TLS = os.environ.get("DETHROTTLED_ENABLE_TLS", "1").strip() not in (
    "0", "false", "no", "off", "")

# The browser worker's render endpoint (POST /crawl). Empty means no render
# tier: the ladder is one rung shorter, a smaller stack rather than a broken
# one. `docker compose up` sets this to the DNB worker. Until 1.9.0 the renderer
# settings were DETHROTTLED_CRAWL4AI_* and the tier was "crawl4ai"; the old
# setting names are not read (saved waymarks and DETHROTTLED_RESTABLE_TIERS still
# translate the old tier name).
RENDER_URL = os.environ.get("DETHROTTLED_RENDER_URL", "").rstrip("/")
# 25 rather than 90. Measured: this tier solved 1 page in 75 across two
# profiles. A ninety-second licence for a one-in-seventy-five tier means one
# page can cost more than the other forty-nine together.
RENDER_TIMEOUT = int(os.environ.get("DETHROTTLED_RENDER_TIMEOUT", "25"))

# Whole-page admission budget, checked before each tier. Configured renderers
# and headed recovery may need more time than direct HTTP; this bounds their
# admission without changing individual transport timeouts.
PAGE_BUDGET = float(os.environ.get("DETHROTTLED_PAGE_BUDGET", "60"))

# Bulk stays lean. search-and-extract runs its results one after another, so a
# generous per-page ceiling multiplies: six results at 60s each is six minutes
# for one search. Same one-versus-many split that governs OCR and the caps.
PAGE_BUDGET_BULK = float(os.environ.get("DETHROTTLED_PAGE_BUDGET_BULK", "25"))
# Must stay UNDER RENDER_TIMEOUT. It was 45000 against a 25s HTTP timeout,
# so we hung up at 25s on a renderer we had just asked to work for 45 -- paying
# the full wait, discarding the result, and leaving it rendering a page nobody
# would collect. 20s of render inside a 25s wait leaves slack for transport.
RENDER_PAGE_MS = int(os.environ.get("DETHROTTLED_RENDER_PAGE_MS", "20000"))
# Re-enabled 2026-08-26 after the worker was repaired.
#
# It was previously disabled because /render never returned: the service was
# capped at MemoryHigh=750M, and the kernel had throttled it into reclaim 7,392
# times. Two renders stalled, never released their semaphore slots, and every
# later request queued forever behind them while /health stayed green.
#
# Fixed at the source: limits raised to 1500M/2G, and the worker now bounds
# both slot acquisition and the render itself so a stall can no longer wedge
# it. Measured after the fix: example.com 2.1s, TrendForce 3.1s, DIGITIMES
# 3.4s, zero throttle events across 12 renders.
#
# It earns its slot in the ladder: DIGITIMES yields 432 chars through the CF
# Worker and 21,896 through the renderer.
# Local rendering is bounded by concurrent work and a fair queue. A positive
# legacy budget remains an explicit operator ceiling; zero disables rendering.
RENDER_BUDGET = int(os.environ.get("DETHROTTLED_RENDER_BUDGET", "-1"))
from .admission import AdmissionError, FairQueue  # noqa: E402

_RENDER_QUEUE = FairQueue(
    capacity=int(os.getenv("DETHROTTLED_RENDER_CONCURRENCY", "2")),
    max_waiting=int(os.getenv("DETHROTTLED_RENDER_MAX_WAITING", "32")),
    per_client=int(os.getenv("DETHROTTLED_RENDER_PER_CLIENT", "8")))
_HEADED_QUEUE = FairQueue(capacity=1, max_waiting=32, per_client=8)

_locks = defaultdict(threading.Lock)
_last_hit = {}
_lock_guard = threading.Lock()
_tier_stats = defaultdict(int)

# Tier budgets refill on a rolling window. An explicitly configured renderer
# ceiling must not become a process-lifetime cap in a long-running service.
BUDGET_WINDOW = float(os.environ.get("DETHROTTLED_TIER_BUDGET_WINDOW", "3600"))
_spent = defaultdict(list)
_spend_guard = threading.Lock()


def _spend(tier: str, budget: int) -> bool:
    """Take one unit of a tier budget. False when the window is exhausted."""
    now = time.time()
    with _spend_guard:
        recent = [used for used in _spent[tier] if now - used < BUDGET_WINDOW]
        if len(recent) >= budget:
            _spent[tier] = recent
            return False
        recent.append(now)
        _spent[tier] = recent
        return True


def budget_state() -> dict:
    """How much of each tier's window is spent. For /stats, and for diagnosis."""
    now = time.time()
    with _spend_guard:
        return {tier: len([u for u in used if now - u < BUDGET_WINDOW])
                for tier, used in _spent.items()}


def tier_stats() -> dict:
    return dict(_tier_stats)


def reset_tier_stats() -> None:
    _tier_stats.clear()
    with _spend_guard:
        _spent.clear()


def _domain(url: str) -> str:
    try:
        host = urlparse(url).netloc.lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


def _throttle(domain: str) -> None:
    with _lock_guard:
        lock = _locks[domain]
    with lock:
        wait = MIN_DOMAIN_GAP - (time.time() - _last_hit.get(domain, 0.0))
        if wait > 0:
            time.sleep(wait)
        _last_hit[domain] = time.time()


def valid_url(url: str) -> bool:
    """Is this something we could fetch at all?"""
    try:
        parts = urlparse((url or "").strip())
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


# Below this a result is "thin": technically prose, but too little to be worth
# stopping on. Tracked separately from a plain success because a 432-character
# teaser off a paywall satisfies a naive length check while being useless: the
# fetch worked, the page is still not readable, and those are different facts.
THIN_CHARS = int(os.environ.get("DETHROTTLED_THIN_CHARS", "600"))

# An application shell: plenty of HTML but little readable text, served before
# client-side rendering. A static tier stopping on it reports success while
# the content (NSE's index data, a Mastodon profile) has not been read. Below
# SHELL_MAX_TEXT characters with at least SHELL_HTML_RATIO bytes of HTML per
# character of text, the result is kept only as a floor and rendering tiers
# are tried. Thresholds follow web-researcher-mcp's measured shell heuristic.
SHELL_MAX_TEXT = int(os.environ.get("DETHROTTLED_SHELL_MAX_TEXT", "2048"))
SHELL_HTML_RATIO = int(os.environ.get("DETHROTTLED_SHELL_HTML_RATIO", "20"))
# Rendered pages are judged on their whole-page text (extract.rendered_text),
# which carries no link URLs and is about a third of the length of the
# Crawl4AI markdown the 2,048 floor was set against. On 40 rendered pages
# (web-bench browser-settings-ab, round 6) the real shells were 0-942 chars
# (empty renders, Reddit's verify page, Glassdoor's block) and Facebook's
# login-walled profile 427, which the headed browser reads better; Instagram's
# profile, 1,721 chars of real text, is content. 2,048 would call it a shell.
SHELL_RENDER_TEXT = int(os.environ.get("DETHROTTLED_SHELL_RENDER_TEXT", "1200"))
# Tiers a shell can escalate FROM. Static reads go on to rendering; a thin
# crawl render goes on to the headed browser. Headed is last: nothing follows.
SHELL_TIERS = {"direct", "tls", "render"}


STATIC_MIN_CHARS = int(os.environ.get("DETHROTTLED_STATIC_MIN_CHARS", "80"))
_APP_MARKERS = re.compile(
    r'id=["\'](?:root|app|__next|__nuxt|svelte|main-app)["\']|data-reactroot|ng-version|'
    r'__NEXT_DATA__|__NUXT__|window\.__[A-Z_]+__\s*=|<noscript\b|<iframe\b', re.I)
_INLINE_SCRIPT = re.compile(r"<script\b(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.I | re.S)


def _static_page(html: str, chars: int) -> bool:
    """No sign that JavaScript builds this page's content.

    No framework or app-root marker, at most three external scripts and under
    2,000 characters of inline script (analytics, not an app), and no more than
    20 bytes of HTML per character of text already read. example.com (one
    analytics script, 577 bytes for 156 characters) passes; script shells fail.
    """
    if not html or len(html) > 300_000 or _APP_MARKERS.search(html):
        return False
    external = len(re.findall(r"<script\b[^>]*\bsrc=", html, re.I))
    inline = sum(len(body) for body in _INLINE_SCRIPT.findall(html))
    return external <= 3 and inline < 2000 and len(html) <= 20 * max(chars, 1)


def _is_block_text(candidate: dict, html: str) -> bool:
    """A gate, login or challenge page: short and script-free, but not content."""
    from . import challenges
    from .content import gate_kind
    text = candidate.get("text") or ""
    return bool(gate_kind(candidate.get("title", ""), text, html)
                or challenges.classify(html or text))


def _server_sent_main(html: str, text: str) -> bool:
    """The page's own <main> or <article> arrived with its text, and the read has it.

    A short article in heavy markup (MDN's status pages: 814 characters of
    article in 209 KB of navigation) passes the size ratio of a shell, and was
    rendered for 2.8 s to get the same article back with the navigation added.
    A JavaScript shell has an empty or placeholder main container instead:
    measured 2026-12-20, Airbnb's held 47 characters, Vercel's templates 112 and
    NSE's market page 328, against 1,099 on MDN's 418 page, whose direct read
    had 74% of that text and 78% of its words (evaluations/speed-2026-12).
    """
    try:
        from selectolax.lexbor import LexborHTMLParser
        tree = LexborHTMLParser(html)
    except Exception:
        return False
    for node in tree.css("script,style,template,noscript,svg"):
        node.decompose()
    from .extract import _coverage_key
    read = set(_coverage_key(text).split())
    sent = len(" ".join(text.split()))
    for node in tree.css("main,article,[role=main]"):
        body = " ".join(node.text(separator=" ").split())
        words = set(_coverage_key(body).split())
        # Most of the container's text, and most of its distinct words.
        if (len(body) >= THIN_CHARS and words and sent >= 0.6 * len(body)
                and len(words & read) >= 0.6 * len(words)):
            return True
    return False


def _looks_like_shell(name: str, candidate: dict, html) -> bool:
    """`html` is the page source, or its byte count when only that was kept."""
    # Judge the page's own text: an added metadata description must not lift a
    # shell over the threshold (NSE: 1,941 body chars became 2,576).
    chars = int(candidate.get("extraction", {}).get("pre_supplement_chars")
                or candidate.get("chars") or 0)
    size = html if isinstance(html, int) else len(html or "")
    rendered = name == "render"
    floor = SHELL_RENDER_TEXT if rendered else SHELL_MAX_TEXT
    if not (name in SHELL_TIERS
            and (rendered or candidate.get("content_type") == "html")
            and 0 < chars < floor and size >= SHELL_HTML_RATIO * chars):
        return False
    return rendered or not isinstance(html, str) or not _server_sent_main(
        html, candidate.get("text") or "")


def _supplement_thin(candidate: dict, html: str, descriptions=None) -> None:
    """Prefix page-supplied descriptions to a short HTML read that lacks them."""
    if (candidate.get("chars") or 0) >= SHELL_MAX_TEXT or not (html or descriptions):
        return
    if candidate.get("content_type") not in {"html", "", None}:
        return
    text = candidate.get("text") or ""
    folded = " ".join(text.split()).casefold()
    from . import extract as _fx
    found = _fx.meta_descriptions(html) if html else list(descriptions or [])
    extra = [d for d in found if d.casefold() not in folded]
    if not extra:
        return
    text_chars = int(candidate.get("chars") or len(text))
    candidate["text"] = "\n\n".join([*extra, text]).strip()
    candidate["chars"] = len(candidate["text"])
    candidate["extraction"] = {**candidate.get("extraction", {}),
                               "metadata_supplement": len(extra),
                               "pre_supplement_chars": text_chars}
    candidate["warnings"] = [*candidate.get("warnings", []), "page_metadata_description_added"]


def _tidy_text(value: str, limit: int | None = None) -> str:
    """Collapse whitespace on text a tier already extracted for us."""
    import re as _re
    out = _re.sub(r"\s+", " ", str(value or "")).strip()
    if limit and len(out) > limit:
        out = out[:limit].rsplit(" ", 1)[0].strip()
    return out


# A truncated PDF is not a short PDF. The cross-reference table lives at the
# END of the file, so cutting the stream mid-download yields bytes no parser
# can open -- an 8.3MB statistics yearbook failed as "no text layer" for
# exactly that reason, against the 3MB MAX_BYTES meant for runaway HTML.
# So PDFs get their own, larger budget and are downloaded whole or not at all.
# Spreadsheets and decks are small next to PDFs, and anything claiming to be a
# 50MB xlsx is not a statistics table. Kept separate from PDF_MAX_BYTES so the
# two can move independently.
DOC_MAX_BYTES = int(os.environ.get("DETHROTTLED_DOC_MAX_BYTES", str(50 * 1024 * 1024)))

PDF_MAX_BYTES = int(os.environ.get("DETHROTTLED_PDF_MAX_BYTES", str(25 * 1024 * 1024)))


# The PDF reader whose output a cached document holds (see the cache check).
PDF_READER = "pdfium-1"


def _pdf_text(data: bytes, limit: int) -> str:
    """Text from a PDF, or "" if it has none.

    Rejecting PDFs outright at the content-type gate is the wrong call, because
    a great deal of primary material is published as a PDF and as nothing else
    -- statistical releases, standards, filings, tender documents. A source that
    only exists as a PDF would simply be unreachable.

    Pages are read until the limit is reached rather than all of them, because
    a 300-page annual report costs time to parse and the first few pages are
    what any cap keeps anyway. Reading order is pdf.py's: content order, with
    columns kept apart and out-of-place footers and headers put back.

    A scanned PDF has no text layer and returns "" here. That is correct: the
    caller then falls through to the next tier and reports it thin, rather than
    this claiming success with an empty body.
    """
    try:
        from . import pdf
    except ImportError:                               # pragma: no cover
        return ""
    try:
        read = pdf.read_pages(data, char_budget=limit)
    except pdf.PasswordRequired:
        return ""
    return "\n".join(page["text"] for page in read["pages"])


# Classify the interstitial, then attempt browser recovery within the read policy.
def _is_challenge(status: int, headers, body: str) -> bool:
    if status in {403, 429, 503} and (body or "")[:200].lower().lstrip().startswith(
            "just a moment"):
        return True
    return bool(challenge_kind(body, headers))


# A 404/410 from both the plain and the TLS read ends the read there unless
# the error page looks like a JavaScript app shell (scripts and almost no
# text), which a browser may fill in; the renderer still gets those. Until
# 1.10 every 404 went on to the renderer: 4.8 s for httpbin.org/status/404,
# 5 to 9 s for a list of dead links. 0 restores that.
NOT_FOUND_RULE = os.environ.get("DETHROTTLED_404_SHELL_RULE", "1") != "0"
# 1.11: a scripted error page whose title or first heading says "not found"
# is static too (see _declares_not_found). 0 restores the 1.10 test.
NOT_FOUND_TITLE_RULE = os.environ.get("DETHROTTLED_404_TITLE_RULE", "1") != "0"


def _error_page_is_shell(html: str) -> bool:
    if not html.strip():
        return False  # an empty 404 is just a 404
    if NOT_FOUND_TITLE_RULE and _declares_not_found(html):
        return False
    return bool(re.search(r"<script\b", html, re.I)) and len(short_text(html).strip()) < 200


# The error page's own title or first heading saying it is a "not found" page.
# MDN, kubernetes.io and GitHub serve script-heavy 404 pages titled "Page not
# found", which the shell test above sent to the renderer for the same 404
# (3.9 s, 1.6 s; Bert's 1.10.1 review: plain 404s "still burn 9.2 s"). An app
# shell that a browser would fill in carries the app's own title instead (the
# GitHub Pages SPA example: "Single Page Apps for GitHub Pages").
_NOT_FOUND_TITLE = re.compile(
    r"\b404\b|\b410\b|\bnot\s+found\b|\bno\s+longer\s+(?:exists|available)\b"
    r"|\b(?:page|article|file|resource|repository|item|product)\s+"
    r"(?:does\s+not|doesn['\u2019]t|no\s+longer)\s+exist", re.I)


def _declares_not_found(html: str) -> bool:
    import html as _html
    parts = [m.group(1) for m in (
        re.search(r"<title\b[^>]*>(.*?)</title>", html, re.I | re.S),
        re.search(r"<h1\b[^>]*>(.*?)</h1>", html, re.I | re.S)) if m]
    text = _html.unescape(re.sub(r"<[^>]+>", " ", " ".join(parts)))[:600]
    return bool(_NOT_FOUND_TITLE.search(text))


def _http_reason(prefix: str, status: int, headers, body: str) -> str:
    """The reason string for a non-200, told apart properly."""
    if _is_challenge(status, headers, body):
        return "%schallenge_detected" % prefix
    return "%shttp_%d" % (prefix, status)


def _usable(html: str) -> bool:
    return bool(html) and len(html) > 800


# ── tiers ────────────────────────────────────────────────────────────────────

def _filename_hint(headers, fallback):
    from email.message import Message
    message = Message()
    message["content-disposition"] = headers.get("Content-Disposition", "")
    return message.get_filename() or fallback


def _binary_payload(blob, url, ctype, allow_ocr, filename=""):
    from . import formats
    kind = formats.kind_of(blob, filename or url, ctype)
    if not kind:
        return None
    try:
        sink = _READ_OPTIONS.get().get("source_sink")
        if sink is not None:
            sink(blob, filename or url.rsplit("/", 1)[-1])
        options = dict(_READ_OPTIONS.get(), filename=(filename or url.rsplit("/", 1)[-1]))
        text, metadata = formats.read_blob(blob, kind, CACHE_CHARS,
                                           allow_ocr=(allow_ocr
                                                      and options.get("ocr_mode") != "never"),
                                           options=options)
        import hashlib
        metadata.update(source_sha256=hashlib.sha256(blob).hexdigest(), source_bytes=len(blob))
        if not text.strip():
            raise ValueError("document_empty:" + kind)
        if metadata.get("partial"):
            metadata.setdefault("warnings", []).append(
                "Partial extraction; inspect page/member metadata or request another range.")
        return ({"text": text, "structured": True, "content_type": kind,
                 "extraction": metadata, "warnings": metadata.get("warnings", []),
                 "content_status": "partial" if metadata.get("partial") else "complete"},
                "", url)
    except Exception as exc:
        return ({}, "document_parse_failed:" + str(exc)[:120], url)


# ── racing a silent plain request ───────────────────────────────────────────
#
# Some sites accept the plain connection and then never answer it, so the read
# sits out the whole timeout before TLS gets its turn: 18.7 s per read on
# nseindia.com, npr.org and pogo.org (14 Nov 2026), which TLS then read in
# about a second. Shortening the timeout is not an option: 31 of 952 recorded
# plain-HTTP successes took over 5 s, mostly large PDFs and slow government
# sites. So when plain HTTP has had no response at all for TLS_HEDGE_SECONDS,
# TLS starts alongside it and the first usable answer wins. A response that
# has begun (a download in progress) is never raced, and when plain HTTP does
# answer first the TLS result is reused by the TLS step, not fetched twice.
TLS_HEDGE_SECONDS = float(os.environ.get("DETHROTTLED_TLS_HEDGE_SECONDS", "3"))
_DIRECT_RESPONDED = ContextVar("direct_responded", default=None)
_HEDGE_POOL = None

# The page budget, as (monotonic start, seconds), for the read in progress.
# The ladder checks the budget before each tier and lets a running tier finish,
# so as not to throw away a download about to complete. A server that trickles
# its body never fails a per-read timeout, though: a 1.8 MB PDF sent at 9.5 KB/s
# held one search-and-fetch for 311 s against a 25 s budget (2026-12-19). So a
# body download past the budget goes on only while it is on course to finish
# within twice the budget, and never beyond that.
_BODY_WINDOW = ContextVar("body_window", default=None)


def _body_overdue(download_started: float, received: int, expected: int | None) -> str:
    """Why a streaming body must stop now, or "" while it may continue."""
    window = _BODY_WINDOW.get()
    if window is None:
        return ""
    began, budget = window
    now = time.monotonic()
    elapsed = now - began
    if elapsed <= budget:
        return ""
    if elapsed <= 2 * budget:
        if not expected:
            return ""  # no length to judge by: allow up to twice the budget
        rate = received / max(now - download_started, 1e-3)
        if rate > 0 and elapsed + (expected - received) / rate <= 2 * budget:
            return ""
    return ("download_timeout:%d of %s bytes in %.0fs (page budget %.0fs)"
            % (received, expected if expected else "unknown", elapsed, budget))


def _content_length(response) -> int | None:
    try:
        value = int(response.headers.get("Content-Length", ""))
    except (TypeError, ValueError, AttributeError):
        return None
    return value if value > 0 else None


def _hedge_pool():
    global _HEDGE_POOL
    if _HEDGE_POOL is None:
        from .concurrency import ContextExecutor
        _HEDGE_POOL = ContextExecutor(max_workers=16, thread_name_prefix="tls-hedge")
    return _HEDGE_POOL


def _race_direct(direct, tls):
    """Run direct; start tls if direct is silent. Returns (direct_result or None,
    tls_future or None, tls_won_result or None, direct_elapsed_ms)."""
    from concurrent.futures import FIRST_COMPLETED, wait
    from concurrent.futures import TimeoutError as FutureTimeout  # not builtin on 3.10
    started = time.monotonic()
    responded = threading.Event()
    token = _DIRECT_RESPONDED.set(responded)
    try:
        direct_future = _hedge_pool().submit(direct)
    finally:
        _DIRECT_RESPONDED.reset(token)
    try:
        return direct_future.result(timeout=TLS_HEDGE_SECONDS), None, None, None
    except FutureTimeout:
        pass
    if responded.is_set():
        return direct_future.result(), None, None, None
    tls_future = _hedge_pool().submit(tls)
    done, _ = wait({direct_future, tls_future}, return_when=FIRST_COMPLETED)
    if tls_future in done and direct_future not in done:
        payload, reason, final = tls_future.result()
        # A 404/410 carries only diagnostics: that is not an answer that beats
        # plain HTTP (1.11; it marked the plain read "silent" and so kept the
        # 404 rule from applying).
        if payload and set(payload) - {"_diagnostics"} and "challenge" not in reason:
            return None, None, (payload, reason, final), round(
                (time.monotonic() - started) * 1000, 2)
    return direct_future.result(), tls_future, None, None


def _tier_direct(url: str, timeout: int, allow_ocr: bool = False) -> tuple:
    from .identity import POOL
    options = _READ_OPTIONS.get()
    with POOL.borrow(options.get("admission_key", "local"), url, "http",
                     public_only=options.get("public_only", False)) as get:
        return _tier_direct_once(url, timeout, allow_ocr, get=get)


def _origin_response(response):
    return {"status": response.status_code,
            "last_modified": (response.headers.get("Last-Modified") or "")[:128] or None}


def _tier_direct_once(url: str, timeout: int, allow_ocr: bool = False, *, get=None) -> tuple:
    domain = _domain(url)
    response = None
    try:
        _throttle(domain)
        response = _get_with_policy(get or requests.get,
            url, timeout=(min(CONNECT_TIMEOUT, timeout), timeout),
            stream=True, allow_redirects=True,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            })
        responded = _DIRECT_RESPONDED.get()
        if responded is not None:
            responded.set()  # the response has begun: never race a download
        if response.status_code != 200:
            # The response is streamed specifically to bound memory use. Do
            # not read ``response.content`` here: an error page can itself be
            # huge, and checking it would buffer the entire body before the
            # 8KB challenge detector gets a chance to inspect it.
            error_head = bytearray()
            for chunk in response.iter_content(8192):
                error_head.extend(chunk[:8192 - len(error_head)])
                if len(error_head) >= 8192:
                    break
            response.close()
            final_url = str(getattr(response, "url", None) or url)
            head = error_head.decode(response.encoding or "utf-8", errors="replace")
            reason = _http_reason("", response.status_code, response.headers, head)
            if response.status_code in {404, 410}:
                # Whether this 404 page is static, as the TLS step records,
                # for when TLS cannot answer at all (see NOT_FOUND_RULE).
                return ({"_diagnostics": {"error_page_shell": _error_page_is_shell(head)}},
                        reason, final_url)
            return "", reason, final_url
        ctype = response.headers.get("Content-Type", "")
        download_started = time.monotonic()
        # Read the first chunk before choosing a parser. A server's header or
        # the URL can lie in either direction: a PDF may be served as HTML, and
        # an HTML error page may arrive with a spreadsheet Content-Type.
        # 16 KB reads, so a slow body is checked against the page budget every
        # few seconds; the parser is still chosen from the first 64 KB.
        chunks = iter(response.iter_content(16384))
        first = b""
        while len(first) < 65536:
            piece = next(chunks, b"")
            if not piece:
                break
            first += piece
        head = first[:1024].lstrip().lower()
        is_html = head.startswith((b"<!doctype", b"<html"))
        from . import formats
        filename = _filename_hint(response.headers, str(response.url))
        binary_kind = formats.kind_of(first, filename, ctype)
        if binary_kind and not is_html:
            data, size = [], 0
            ceiling = PDF_MAX_BYTES if binary_kind == "pdf" else DOC_MAX_BYTES
            expected = _content_length(response)
            for chunk in chain((first,), chunks):
                size += len(chunk)
                if size > ceiling:
                    if hasattr(response, "close"):
                        response.close()
                    return {}, "document_too_large", str(response.url)
                data.append(chunk)
                overdue = _body_overdue(download_started, size, expected)
                if overdue:
                    return {}, overdue, str(response.url)
            payload, reason, final = _binary_payload(
                b"".join(data), str(response.url), ctype, allow_ocr, filename)
            if isinstance(payload, dict) and payload:
                payload["origin_response"] = _origin_response(response)
            return payload, reason, final
        if not is_html and "html" not in ctype and "xml" not in ctype:
            return "", "content_type:%s" % ctype[:30], url
        html_chunks, size, clipped = [], 0, False
        expected = _content_length(response)
        for chunk in chain((first,), chunks):
            html_chunks.append(chunk)
            size += len(chunk)
            if size > MAX_BYTES:
                clipped = True
                break
            overdue = _body_overdue(download_started, size, expected)
            if overdue:
                return {}, overdue, str(response.url)
        html = decode_html(b"".join(html_chunks), ctype)
        # Truncation used to be invisible. It has to be reported, because the
        # symptom is a short article rather than a failure, and a short article
        # is indistinguishable from a page that was simply short.
        return ({"html": html, "clipped": clipped, "origin_response": _origin_response(response)},
                "html_truncated" if clipped else "", str(response.url))
    except Exception as exc:
        return ({}, str(exc) if isinstance(exc, (adblock.AdblockBlocked, TargetPolicyError))
                else type(exc).__name__, url)
    finally:
        if response is not None and hasattr(response, "close"):
            response.close()


def _render_browser(payload: dict) -> dict:
    """The worker's report on the browser it rendered with (reused, age)."""
    worker = payload.get("dnb") if isinstance(payload.get("dnb"), dict) else {}
    out = {key: worker[key] for key in ("browser_reused", "browser_age_seconds",
                                        "context_reused") if key in worker}
    phases = worker.get("phases")
    if isinstance(phases, dict):
        out["phases"] = {k: v for k, v in phases.items()
                         if k in {"navigate_ms", "wait_for_ms", "settle_ms",
                                  "settle_outcome", "scroll_ms"}
                         and isinstance(v, (int, float, str))}
    return out


def _render_failure(payload: dict) -> dict:
    """What a failed render still tells us. The ladder records it on the
    attempt and drops it from the payload, so the read still counts as failed:
    a field that explains the renderer is worth most when the render failed."""
    browser = _render_browser(payload)
    return {"_diagnostics": {"render_browser": browser}} if browser else {}


def _render_payload(payload: dict, url: str) -> tuple:
    """Pull usable content out of whatever shape the renderer returned.

    The worker returns the rendered page's HTML. Its text is taken whole-page
    (extract.rendered_text), which matched Crawl4AI's markdown fact for fact on
    rendered pages at under a third of the size; see that function. Until
    1.9.0 the worker ran Crawl4AI's markdown generator itself.
    """
    final = payload.get("url") or url

    html = ""
    # Selectors and raw callers need the source DOM, not the extractor's
    # cleaned article fragment. Prefer the full page HTML when requested.
    keep_html = _READ_OPTIONS.get().get("keep_html")
    fields = (("html", "raw_html", "cleaned_html", "fit_html", "content")
              if keep_html
              else ("cleaned_html", "fit_html", "content", "html", "raw_html"))
    for field in fields:
        value = payload.get(field)
        # A selector/raw caller can legitimately ask for a tiny page; do not
        # discard a small but valid source DOM behind the prose threshold.
        if isinstance(value, str) and (len(value) > 8 if keep_html else _usable(value)):
            html = value
            break
    source = next((payload[f] for f in ("html", "raw_html") if isinstance(payload.get(f), str)), "")
    # Kept even when the HTML is not: rendered output gets the same shell test
    # and page-description supplement as a static read.
    rendered = {"source_html_bytes": len(source)} if source else {}
    browser = _render_browser(payload)
    if "browser_reused" in browser:
        rendered["render_browser"] = browser
    if source:
        from . import extract as _fx
        metadata = _fx.page_metadata(source)
        if metadata:
            rendered["page_metadata"] = metadata
        if metadata.get("descriptions"):
            rendered["page_descriptions"] = metadata["descriptions"]
    from .extract import rendered_text
    text = rendered_text(source or html)
    if len(text) > 220:
        result = {"text": text, **rendered}
        # Markdown wins for prose, but selectors/raw callers still need the
        # source DOM. Only retain it when the request asked for HTML.
        if html and _READ_OPTIONS.get().get("keep_html"):
            result["html"] = html
        return result, "", final

    if html:
        return {"html": html, **rendered}, "", final
    return {}, "render_empty", url


def _render_target_error(payload: dict) -> str:
    """Report the target page's HTTP failure, even when rendering succeeded.

    The worker's ``success`` means it produced a page. A rendered 404 can still
    contain enough prose to pass our extraction threshold. On redirects, the
    final response status takes precedence over the original response status.
    """
    headers = payload.get("response_headers") or {}
    if any(k.lower() == "x-dethrottled-blocked" and v == "adblock" for k, v in headers.items()):
        return "adblock_blocked:browser_navigation"
    status = payload.get("redirected_status_code")
    if status is None:
        status = payload.get("status_code")
    try:
        code = int(status)
    except (TypeError, ValueError):
        return ""
    return "render_target_http_%d" % code if code >= 400 else ""


def _render_request(url: str) -> tuple:
    """The DNB worker's render endpoint: POST /crawl.

    The request keeps the shape the worker has always accepted (a list of URLs
    and a browser/crawler config); the response wraps one result in a list.
    """
    payload = {"urls": [url],
              "browser_config": {"type": "BrowserConfig",
                                 "params": {"headless": True}},
              "crawler_config": {"type": "CrawlerRunConfig",
                                 "params": {"cache_mode": "bypass",
                                            "check_robots_txt": False,
                                            "page_timeout": RENDER_PAGE_MS,
                                            "delay_before_return_html": _READ_OPTIONS.get().get(
                                                "render_delay", 0.5),
                                            **({"wait_for": "css:" +
                                                _READ_OPTIONS.get()["wait_for"]}
                                               if _READ_OPTIONS.get().get("wait_for") else {})}}}
    headers = {}
    if os.getenv("DETHROTTLED_DNB", "0") == "1":
        from .access import CLAIMS, read_session_alias
        from .delegation import sign
        claims = CLAIMS.get()
        from .research import browser_public
        public = bool(claims) or browser_public(url, _READ_OPTIONS.get().get("public_only", False))
        headers["X-DNB-Delegation"] = sign(payload,
            owner=claims["namespace"] if claims else None,
            session=read_session_alias(url,public),
            scope="public-read" if public else "local-read",public_only=public)
    response = requests.post(RENDER_URL + "/crawl", json=payload,
                             headers=headers, timeout=max(RENDER_TIMEOUT,
            RENDER_PAGE_MS/1000 + _READ_OPTIONS.get().get("render_delay",.5) + 25)
            if os.getenv("DETHROTTLED_DNB", "0")=="1" else RENDER_TIMEOUT)
    if response.status_code in (429, 503):
        busy, wait = _renderer_busy(response)
        if busy and wait <= RENDER_BUSY_RETRY_MAX:
            # A momentary admission refusal (memory, queue, slots) usually
            # clears within a second or two; one retry beats failing the page.
            time.sleep(wait)
            response = requests.post(RENDER_URL + "/crawl", json=payload, headers=headers,
                                     timeout=max(RENDER_TIMEOUT, RENDER_PAGE_MS / 1000
                                                 + _READ_OPTIONS.get().get("render_delay", .5)
                                                 + 25)
                                     if os.getenv("DETHROTTLED_DNB", "0") == "1"
                                     else RENDER_TIMEOUT)
            busy = (_renderer_busy(response)[0]
                    if response.status_code in (429, 503) else "")
        if busy:
            return {}, "render_busy:" + busy, url
    if response.status_code != 200:
        return {}, "render_http_%d" % response.status_code, url
    body = response.json()
    if not isinstance(body, dict):
        return {}, "render_shape", url
    # `success: false` is a rendered failure, not a transport failure, and it
    # carries the reason. Reporting it beats reporting "empty".
    results = body.get("results")
    payload = (results[0] if isinstance(results, list) and results else body)
    if not isinstance(payload, dict):
        return {}, "render_shape", url
    policy_error = _render_target_error(payload)
    if policy_error.startswith("adblock_blocked:"):
        return {}, policy_error, payload.get("redirected_url") or url
    failure = _render_failure(payload)
    if payload.get("success") is False:
        reason = str(payload.get("error_message") or "render_failed")
        blocked = re.search(r'adblock_blocked:([a-zA-Z0-9.-]+)', reason)
        if blocked and adblock.FILTER.match('https://' + blocked[1]):
            return {}, 'adblock_blocked:' + blocked[1], url
        # Chrome's navigation errors arrive as "Page.goto: net::ERR_... at <url>"
        # followed by a multi-line call log; keep the error, not the log.
        reason = reason.split("\nCall log", 1)[0].strip().splitlines()[0][:240]
        if "ERR_HTTP_RESPONSE_CODE_FAILURE" in reason:
            # Chrome refused to show an HTTP error response with an empty body:
            # the target's status, not a rendering fault (httpbin /status/404,
            # 26 Nov 2026, came back as this raw text with its call log).
            try:
                status = int(payload.get("status_code") or 0)
            except (TypeError, ValueError):
                status = 0
            return failure, ("render_target_http_%d" % status if status >= 400
                             else "render_target_http_error"), url
        if "Structural:" in reason:
            reason = "incomplete_render: " + reason
        # The DNB reports the target's HTTP failure as "http_NNN"; name it as
        # the target's, like _render_target_error does, so it is never
        # mistaken for the rendering service refusing.
        if re.fullmatch(r"http_\d{3}", reason):
            return failure, "render_target_" + reason, url
        return failure, "render_" + reason, url
    target_error = _render_target_error(payload)
    if target_error:
        return failure, target_error, payload.get("redirected_url") or url
    rendered, reason, final = _render_payload(payload, url)
    if not rendered:
        return failure, reason, final
    return rendered, reason, final


# ── tier cooldown ────────────────────────────────────────────────────────────
#
# Tiers get rate limited, and a rate limit is a temporary condition wearing the
# costume of a permanent one. Asking a tier that just said 429 to try the very
# next page wastes a timeout and deepens the limit; dropping it permanently
# throws away a tier that will be fine in ten minutes.
#
# So a tier that refuses is RESTED: skipped for a cooling period, then tried
# again. One probe every cooling period costs almost nothing and the tier heals
# itself without anyone restarting anything.
#
# Backoff doubles per consecutive refusal, capped, and resets the moment the
# tier answers -- so a brief wobble costs one cooldown while a genuinely dead
# tier settles at the cap instead of being asked constantly.
TIER_COOLDOWN = float(os.environ.get("DETHROTTLED_TIER_COOLDOWN", "300"))
TIER_COOLDOWN_MAX = float(os.environ.get("DETHROTTLED_TIER_COOLDOWN_MAX", "3600"))

# What counts as "you are asking too often", as opposed to "that page is not
# here". A 404 says nothing about the tier; a 429 says everything.
_RATE_LIMIT_CODES = (401, 403, 407, 418, 429, 503)

# ONLY these can be rested, and getting this wrong is expensive.
#
# A cooldown is correct for a tier that is a single shared resource: one
# shared rendering service. Refuse once and the next request will
# be refused too, so standing back is right.
#
# It is flatly WRONG for `direct` and `tls`, which are not services at all --
# they are "make an HTTP request", per host. Measured, when they were included:
# one page 403'd, the direct tier was rested globally, and every subsequent
# page in the run skipped straight past it to the renderer. direct went from 42
# solves to 7, the renderer was asked to do 30 pages it had no business doing,
# and extraction fell from 87% to 67%.
#
# A 403 from one host says nothing whatsoever about the next host. Per-host
# per-host pacing is already handled by the per-domain request gap.
_RESTABLE_TIERS = frozenset(
    ("render" if e.strip() == "crawl4ai" else e.strip()) for e in os.environ.get(
        "DETHROTTLED_RESTABLE_TIERS", "render").split(",")
    if e.strip())

_tier_rest = {}                      # tier -> {"until": ts, "strikes": n}
_tier_rest_lock = threading.Lock()


def tier_resting(name: str) -> bool:
    """Is this tier in its cooling period?"""
    if name not in _RESTABLE_TIERS:
        return False
    with _tier_rest_lock:
        entry = _tier_rest.get(name)
        return bool(entry and time.time() < entry["until"])


def tier_refused(name: str, reason: str = "") -> None:
    """Record a refusal and start (or extend) the cooling period.

    A no-op for per-host tiers: see _RESTABLE_TIERS for why that distinction
    is the whole safety of this mechanism.
    """
    if name not in _RESTABLE_TIERS:
        return
    with _tier_rest_lock:
        entry = _tier_rest.get(name) or {"strikes": 0}
        entry["strikes"] += 1
        # The shift is capped BEFORE the power is computed, not after.
        # min(TIER_COOLDOWN * 2 ** (strikes - 1), MAX) reads as if it is
        # bounded, and is not: Python integers do not overflow, so a tier
        # refused a few thousand times built a number with hundreds of digits
        # and raised OverflowError converting it to a float -- only ever under
        # sustained failure, which is exactly when the cooldown matters.
        # Measured: 256 exceptions in a 1,280-refusal stress run.
        shift = min(max(entry["strikes"] - 1, 0), 20)
        entry["until"] = time.time() + min(TIER_COOLDOWN * (2 ** shift),
                                           TIER_COOLDOWN_MAX)
        entry["reason"] = reason[:60]
        _tier_rest[name] = entry


def tier_answered(name: str) -> None:
    """Clear the record. A tier that works is not on a warning."""
    with _tier_rest_lock:
        _tier_rest.pop(name, None)


def tier_rest_state() -> dict:
    """What is resting and for how long. Surfaced by /stats, because a silently
    skipped tier is exactly the kind of degradation that hides for days."""
    now = time.time()
    with _tier_rest_lock:
        return {name: {"resting_for": max(0, int(e["until"] - now)),
                       "strikes": e["strikes"], "reason": e.get("reason", "")}
                for name, e in _tier_rest.items() if now < e["until"]}


# The renderer is one local service: rest it only when the SERVICE is busy
# or unreachable. A target page's 403, timeout or failed navigation says
# nothing about the next site -- measured: one Stack Overflow 403 or a NOAA
# timeout rested rendering for every later page, and EUR-Lex (p05) then failed
# with "crawl4ai:resting" on both 1.8.4 and the test build.
# A DNB admission refusal names itself (render_memory_pressure, render_queue_full,
# render_capacity_busy, ...) and asks for a retry after a second. That is "busy
# right now", not "down": it gets one retry inside the read and, if refused
# again, a short pause (RENDER_BUSY_REST) instead of the escalating cooldown.
# Two such refusals on 14 Nov switched rendering off for 10 minutes for every
# site. Unnamed 429/503 and connection failures keep the full cooldown.
RENDER_BUSY_REST = float(os.environ.get("DETHROTTLED_RENDER_BUSY_REST", "15"))
RENDER_BUSY_RETRY_MAX = float(os.environ.get("DETHROTTLED_RENDER_BUSY_RETRY_MAX", "2"))


def _renderer_busy(response) -> tuple[str, float]:
    """(code, retry_after) for a DNB admission refusal, else ("", 0)."""
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return "", 0.0
    if not (isinstance(detail, dict) and detail.get("retryable")
            and re.fullmatch(r"render_[a-z_]{1,40}", str(detail.get("code", "")))):
        return "", 0.0
    try:
        wait = float(response.headers.get("Retry-After")
                     or detail.get("retry_after_seconds") or 1)
    except (TypeError, ValueError):
        wait = 1.0
    return detail["code"], max(0.0, min(wait, 60.0))


def tier_busy(name: str, reason: str = "") -> None:
    """Pause a restable tier briefly without adding a strike."""
    if name not in _RESTABLE_TIERS or RENDER_BUSY_REST <= 0:
        return
    with _tier_rest_lock:
        entry = _tier_rest.get(name) or {"strikes": 0}
        entry["until"] = max(entry.get("until", 0), time.time() + RENDER_BUSY_REST)
        entry["reason"] = reason[:60]
        _tier_rest[name] = entry


_RENDERER_REFUSAL = re.compile(
    r"render_http_(?:429|503)"
    r"|render_(?:ConnectionError|ConnectTimeout|ReadTimeout|Timeout|ChunkedEncodingError)")


def _service_refusal(name: str, reason: str) -> bool:
    """Should this failure rest the tier (see _RESTABLE_TIERS)?"""
    if name == "render":
        return bool(reason and _RENDERER_REFUSAL.fullmatch(reason))
    return _is_refusal(reason)


def _is_refusal(reason: str) -> bool:
    """Does this failure mean 'stop asking' rather than 'that page is missing'?"""
    if not reason:
        return False
    if "http_" in reason:
        for code in _RATE_LIMIT_CODES:
            if reason.endswith("_%d" % code):
                return True
        return False
    # Transport-level give-ups: the host hung up, or never answered.
    return any(word in reason for word in
               ("Timeout", "ConnectionError", "TooManyRedirects", "SSLError"))


def _tier_tls(url: str) -> tuple:
    if not ENABLE_TLS:
        return {}, "tls_disabled", url
    from .identity import POOL
    options = _READ_OPTIONS.get()
    try:
        with POOL.borrow(options.get("admission_key", "local"), url, "tls", TLS_IMPERSONATE,
                         options.get("public_only", False)) as get:
            return _tier_tls_once(url, get=get)
    except ImportError:
        return {}, "tls_not_installed", url


def _tier_tls_once(url: str, *, get=None) -> tuple:
    """Refetch with a browser's TLS fingerprint. Cheap, fast, no browser.

    Optional: without curl_cffi installed this reports itself unavailable and
    the ladder is one rung shorter, which is the same contract every other
    optional tier honours.
    """
    if not ENABLE_TLS:
        return {}, "tls_disabled", url
    try:
        from curl_cffi import requests as tls_requests
    except ImportError:
        return {}, "tls_not_installed", url
    from ._quiet import quiet_fd2
    try:
        # See _quiet.quiet_fd2: the HTTP/2 layer prints an unclean-shutdown
        # complaint from Rust on some hosts, after the response has already
        # arrived intact. Nothing actionable, and noisy on every such fetch.
        with quiet_fd2():
            response = _get_with_policy(get or tls_requests.get,
                url, impersonate=TLS_IMPERSONATE,
                timeout=(min(CONNECT_TIMEOUT, TLS_TIMEOUT),
                         max(0, TLS_TIMEOUT - min(CONNECT_TIMEOUT, TLS_TIMEOUT))),
                allow_redirects=True, stream=True)
    except Exception as exc:
        reason = (str(exc) if isinstance(exc, (adblock.AdblockBlocked, TargetPolicyError))
                  else "tls_" + type(exc).__name__)
        return {}, reason, url
    try:
        chunks, size = [], 0
        download_started, expected = time.monotonic(), _content_length(response)
        for chunk in response.iter_content(65536):
            size += len(chunk)
            if size > max(DOC_MAX_BYTES, PDF_MAX_BYTES):
                return {}, "tls_document_too_large", str(response.url)
            chunks.append(chunk)
            overdue = _body_overdue(download_started, size, expected)
            if overdue:
                return {}, "tls_" + overdue, str(response.url)
        blob = b"".join(chunks)
        text = decode_html(blob[:MAX_BYTES], response.headers.get("Content-Type", ""))
        if response.status_code >= 400:
            reason = _http_reason("tls_", response.status_code, response.headers, text[:8192])
            # Whether a 404/410 page is a JavaScript shell (an app route a
            # browser would fill in) or a static "not found" (see NOT_FOUND_RULE).
            shell = (response.status_code in {404, 410}
                     and _error_page_is_shell(text[:MAX_BYTES]))
            return ({"_diagnostics": {"error_page_shell": shell}}
                    if response.status_code in {404, 410} else {}), reason, str(response.url)
        if "anomaly.js" in text[:20000].lower():
            return {}, "tls_challenge", str(response.url)
        parsed = _binary_payload(blob, str(response.url),
                                 response.headers.get("Content-Type", ""),
                                 _READ_OPTIONS.get().get("allow_ocr", True),
                                 _filename_hint(response.headers, str(response.url)))
        if parsed is not None:
            if isinstance(parsed[0], dict) and parsed[0]:
                parsed[0]["origin_response"] = _origin_response(response)
            return parsed
        return {"html": text, "origin_response": _origin_response(response)}, "", str(response.url)
    except Exception as exc:
        return {}, "tls_" + type(exc).__name__, str(response.url)
    finally:
        response.close()


def _tier_render(url: str) -> tuple:
    """Headless Chromium you host. Renders JavaScript with bounded, fair admission.

    Optional. With DETHROTTLED_RENDER_URL unset this never runs and the ladder
    is one tier shorter, which is a smaller stack rather than a broken one.

    Executes JavaScript when a plain HTTP read produces only a page shell.
    The configured worker performs rendering rather than a hosted reader.
    """
    if not RENDER_URL:
        return {}, "render_not_configured", url
    if RENDER_BUDGET >= 0 and not _spend("render", RENDER_BUDGET):
        return {}, "render_budget_spent", url

    try:
        with _RENDER_QUEUE.slot(_READ_OPTIONS.get().get("admission_key", "local"),
                               timeout=float(os.getenv("DETHROTTLED_RENDER_QUEUE_SECONDS", "60"))):
            return _render_admitted(url)
    except AdmissionError as exc:
        return {}, str(exc), url


def _render_admitted(url):
    try:
        return _render_request(url)
    except Exception as exc:
        return {}, "render_" + type(exc).__name__, url


# What gets EXTRACTED and CACHED, independent of what the caller asked for.
#
# The cache used to be keyed on (url, max_chars), which meant raising the
# /extract cap from 3500 to 8000 orphaned all 904 cached extractions at a
# stroke -- every page became a cold fetch, on a tier ladder where the hard
# targets are exactly the ones that fail. That is a bad property: it makes
# tuning a cap quietly expensive, so caps do not get tuned.
#
# Retain a generous extraction independently of the requested response size.
# Focused reads and document continuations can reach later sections without
# requiring the agent to ingest the entire source. Provenance marks bounded reads.
CACHE_CHARS = int(os.environ.get("DETHROTTLED_EXTRACT_CACHE_CHARS", "4000000"))


# ── how long a read may be served from cache ────────────────────────────────
#
# Every read with text used to be cached for 21 days. Right for an article,
# wrong for a page that changes: the Hacker News front page was served 2.5
# days old on 14 Nov 2026. And a login wall, a teaser or a suspected error
# banner was replayed to every caller for three weeks although its own label
# said it was not the page. So the lifetime follows what the read is.
CACHE_HUB_SECONDS = float(os.environ.get("DETHROTTLED_CACHE_HUB_SECONDS", "900"))
CACHE_LIVE_SECONDS = float(os.environ.get("DETHROTTLED_CACHE_LIVE_SECONDS", "300"))
CACHE_FEED_SECONDS = float(os.environ.get("DETHROTTLED_CACHE_FEED_SECONDS", "600"))
CACHE_LIMITED_SECONDS = float(os.environ.get("DETHROTTLED_CACHE_LIMITED_SECONDS", "3600"))
# Shop product pages change price and stock daily and disappear when an item is
# delisted: a Walmart listing removed after 18 Nov 2026 was still served from
# cache on 26 Nov (its 21-day article lifetime ran to 9 Dec).
CACHE_PRODUCT_SECONDS = float(os.environ.get("DETHROTTLED_CACHE_PRODUCT_SECONDS", "21600"))
# Not "/p/": newsletters (Substack) publish articles there.
_PRODUCT_PATH = re.compile(r"/(?:ip|dp|gp/product|products?|item|itm)/[^/]+", re.I)
_LIVE_PATH = re.compile(r"(?:^|[/_-])live(?:[/_-]|$)|live-?(?:updates|blog|news)", re.I)


def volatility(out: dict, url: str) -> str:
    """'live', 'feed', 'product', 'hub' or 'stable': how fast this page changes."""
    metadata = out.get("page_metadata") or {}
    path = urlparse(out.get("url") or url).path or "/"
    if "LiveBlogPosting" in (metadata.get("types") or []) or _LIVE_PATH.search(path):
        return "live"
    if (out.get("extraction") or {}).get("feed") or out.get("content_type") in {
            "application/rss+xml", "application/atom+xml"}:
        return "feed"
    if "Product" in (metadata.get("types") or []) or _PRODUCT_PATH.search(path):
        return "product"
    segments = [part for part in path.split("/") if part]
    dated = bool(out.get("published") or metadata.get("published"))
    if (out.get("content_type") in {"", "html", "text/html", None} and not dated
            and (len(segments) == 0 or (len(segments) == 1 and len(segments[0]) <= 24))):
        return "hub"  # a front or section page: no publish date, no article slug
    return "stable"


def cache_lifetime(out: dict, url: str) -> float:
    from .cache import DEFAULT_TTL
    limited = (out.get("quality") in {"thin", "suspect"}
               or (out.get("content_assessment") or {}).get("gate"))
    kind = volatility(out, url)
    lifetime = {"live": CACHE_LIVE_SECONDS, "feed": CACHE_FEED_SECONDS,
                "product": CACHE_PRODUCT_SECONDS,
                "hub": CACHE_HUB_SECONDS}.get(kind, DEFAULT_TTL["extract"])
    return min(lifetime, CACHE_LIMITED_SECONDS) if limited else lifetime


def _within_current_lifetime(value: dict, url: str) -> bool:
    """A copy cached under an older, longer lifetime rule expires by today's
    rule (a product page cached for 21 days before 1.10 now lasts 6 hours)."""
    try:
        read_at = datetime.fromisoformat(str(value.get("retrieved_at"))).timestamp()
    except (TypeError, ValueError):
        return True
    return time.time() - read_at < cache_lifetime(value, url)


def _clip(out: dict, max_chars: int) -> dict:
    """A copy of a cached extraction, cut to what this caller asked for."""
    text = out.get("text") or ""
    if len(text) <= max_chars:
        return out
    clipped = dict(out)
    clipped["text"], _ = smart_truncate(text, max_chars)
    clipped["_index_text"] = text
    clipped["chars"] = len(clipped["text"])
    clipped["content_chars"] = len(text)
    clipped["truncated"] = True
    return clipped


def _fresh_body_window(function):
    """Each read gets its own page-budget window and leaves none behind."""
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        token = _BODY_WINDOW.set(None)
        try:
            return function(*args, **kwargs)
        finally:
            _BODY_WINDOW.reset(token)
    return wrapper


@_fresh_body_window
def _fetch_and_extract(url: str, *, max_chars: int = 3500, timeout: int = DEFAULT_TIMEOUT,
                      cache=None,
                      allow_render: bool = True,
                      render_first: bool = False,
                      allow_ocr: bool = True,
                      page_budget: float | None = None,
                      keep_html: bool = False) -> dict:
    """Run the ladder with EXTRACTION as the success test, not fetch.

    This is the important correction. Escalating only when a fetch fails leaves
    the common case unsolved: TrendForce returns 200 with 52KB through the CF
    Worker and DIGITIMES returns 200 directly, yet neither yields a word of
    article text, because the body arrives via JavaScript. A ladder that stops
    at "HTTP 200" declares victory on an empty shell.

    So each tier is judged on whether it produced readable prose. A cheap tier
    that returns a JS skeleton is a miss, and the page escalates to the
    renderer that can actually resolve it.

    Returns {ok, text, tier, extractor, title, published, chars, url, reason}.
    """
    from . import adblock
    from . import extract as _fx
    try:
        adblock.check(url)
    except adblock.AdblockBlocked as exc:
        return {"ok": False, "text": "", "url": url, "tier": None, "extractor": None,
                "title": "", "published": "", "chars": 0, "cached": False,
                "reason": str(exc), "policy_blocked": "adblock"}

    # keep_html deliberately bypasses the cache. The cache stores the
    # extracted text and NOT the source -- storing megabytes of HTML per page
    # would trade many-pages-cheaply for few-pages-expensively -- so a caller
    # who asked for the source cannot be served from it, and quietly returning
    # a row with no html would be the wrong kind of surprise.
    if cache is not None and not keep_html:
        # Keyed on the url alone. The stored copy is the generous one; what
        # this caller wanted is a clip of it. Validate the stored shape before
        # counting it as a hit: a valid-JSON wrong-shape row is a miss.
        from .cache import valid_extract

        hit = cache.get("extract", url, validator=lambda value: valid_extract(value) and (
            float(value.get("cache_until") or float("inf")) > time.time())
            and _within_current_lifetime(value, url))
        if hit is not None and hit.get("cache_until"):
            hit["cache_expires_at"] = datetime.fromtimestamp(
                hit["cache_until"], timezone.utc).isoformat()
        acquisition = (hit or {}).get("acquisition", {})
        compatible = not render_first or acquisition.get("rendered", False)
        if hit is not None and (challenge_kind(hit.get("text", "")) or
                                not hit.get("text", "").strip()):
            compatible = False
        requested_wait = _READ_OPTIONS.get().get("wait_for", "")
        if requested_wait:
            compatible = compatible and acquisition.get("wait_for") == requested_wait
        compatible = compatible and acquisition.get("page_start", 1) == (
            _READ_OPTIONS.get().get("page_start", 1)) and acquisition.get("page_end") == (
            _READ_OPTIONS.get().get("page_end"))
        compatible = compatible and acquisition.get("ocr_mode", "auto") == (
            _READ_OPTIONS.get().get("ocr_mode", "auto"))
        for option, default in (("document_mode", "auto"), ("row_start", 1),
                                ("row_end", None), ("sheet", ""),
                                ("max_cell_chars", None)):
            compatible = compatible and acquisition.get(option, default) == (
                _READ_OPTIONS.get().get(option, default))
        compatible = compatible and acquisition.get("ocr_language", "") == (
            _READ_OPTIONS.get().get("ocr_language", ""))
        if _READ_OPTIONS.get().get("allow_ocr", True):
            compatible = compatible and acquisition.get("ocr_allowed", True)
        if render_first or requested_wait:
            compatible = compatible and (acquisition.get("render_delay") or 0) >= (
                _READ_OPTIONS.get().get("render_delay", 0.5))
        # A PDF read by an older parser (PyMuPDF until 1.12.0) is read again:
        # the reading order, tables and block boxes differ.
        if (hit or {}).get("extraction", {}).get("pages"):
            compatible = compatible and acquisition.get("pdf_reader") == PDF_READER
        # Old archive XML / flat scan OCR must not hide newly enabled readers.
        if urlparse(url).path.lower().endswith((".msg", ".xlsb")):
            compatible = compatible and acquisition.get("format_worker_configured", False) == bool(
                workers.endpoint("formats"))
        if hit is not None and compatible:
            if hit.get("reason", "").startswith("thin, best available"):
                hit["quality"] = "thin"
            hit["acquisition_attempts"] = [{"tier": "cache", "outcome": "hit", "reason": ""}]
            hit["cached"] = True
            _tier_stats["cache"] += 1
            from .content import annotate_content
            if not hit.get("content_assessment"):
                annotate_content(hit, structured=bool(hit.get("content_type") not in {
                    "", "html", "text/html"}))
            return _clip(hit, max_chars)

    if not valid_url(url):
        _tier_stats["failed"] += 1
        return {"ok": False, "text": "", "tier": None, "extractor": None,
                "title": "", "published": "", "chars": 0, "url": url,
                "reason": "invalid_url", "cached": False}

    tiers = [("direct", lambda: _tier_direct(url, timeout, allow_ocr))]
    # Second, because it is the cheapest thing that can succeed where `direct`
    # failed -- faster than direct in measurement, and it needs no service.
    if ENABLE_TLS:
        tiers.append(("tls", lambda: _tier_tls(url)))
    if allow_render and RENDER_URL and RENDER_BUDGET != 0:
        tiers.append(("render", lambda: _tier_render(url)))
    if allow_render and os.getenv("DETHROTTLED_BROWSER_SEARCH_URL"):
        tiers.append(("headed", lambda: _tier_headed(url)))
    elif allow_render and _READ_OPTIONS.get().get("headed_fallback"):
        tiers.append(("headed", lambda: _tier_headed(url)))

    # render_first moves the renderer to the FRONT of the ladder.
    #
    # The ladder normally escalates only when a cheaper tier fails to yield
    # prose, which is right for almost everything. It is wrong in one case: a
    # page whose static HTML carries SOME readable text -- navigation, a
    # summary, a cookie notice -- while the content the caller wants arrives
    # with JavaScript.  clears THIN_CHARS on the chrome, the ladder is
    # satisfied, and the renderer is never asked. A caller who knows a page
    # needs a browser had no way to say so.
    #
    # The cheap tiers are kept behind it rather than discarded, so a renderer
    # that is resting, over budget or simply beaten by the page still falls
    # through instead of failing outright.
    if render_first:
        tiers.sort(key=lambda pair: pair[0] != "render")
    # Site routes (sites.py): a measured starting step for 50 heavily used
    # sites, and official keyless APIs for walled or slow ones. Everything
    # else in the ladder still follows, in its usual order.
    from . import sites as _sites
    pinned = None if render_first else _sites.pinned_step(url)
    if pinned and any(name == pinned for name, _ in tiers):
        tiers.sort(key=lambda pair: pair[0] != pinned)
    reader = _sites.reader_for(url)
    if reader is not None:
        tiers.insert(0, ("api:" + reader[0], reader[1]))

    reasons, best = [], None
    budget = PAGE_BUDGET if page_budget is None else page_budget
    budget_started = time.time()
    _BODY_WINDOW.set((time.monotonic(), budget))  # reset by _fresh_body_window

    attempts = []
    # Waymarks: steps this site has repeatedly failed while a later one worked,
    # and sites whose browser challenge never clears. See waymarks.py.
    from . import waymarks as _waymarks
    learned = _waymarks.plan(url, _READ_OPTIONS.get().get("admission_key", "local"))
    # A site with an official API reader is never short-circuited by its
    # browser wall: the API does not go through the wall at all.
    if learned["wall"] and reader is None and not _READ_OPTIONS.get().get("headed_fallback"):
        wall = learned["wall"]
        reason = ("waymark_known_wall:%s; the real browser failed this site's challenge "
                  "on the last %d reads; retried automatically after %d s"
                  % (wall["kind"], wall["streak"], wall["retry_after_seconds"]))
        _tier_stats["failed"] += 1
        return {"ok": False, "text": "", "tier": "headed", "extractor": None,
                "title": "", "published": "", "chars": 0, "url": url,
                "reason": reason, "cached": False, "waymark_wall": True,
                "acquisition_attempts": [{"tier": "headed", "outcome": "skipped",
                                          "reason": "waymark:known_wall:" + wall["kind"],
                                          "elapsed_ms": 0, "waymark": wall}],
                "source_alternatives": []}

    # Set when this read needed the renderer and could not have it. Such a read
    # is degraded by our own capacity, not by the page: say so, and do not
    # cache it, or the thin copy outlives the outage.
    renderer_unavailable = []

    def renderer_warning():
        return ("renderer_unavailable:" + renderer_unavailable[0]
                + "; this read could not use the JavaScript renderer and may be "
                "incomplete. Retry shortly.")

    def finish(out):
        if renderer_unavailable and out.get("tier") not in {"render", "headed"}:
            out["warnings"] = [*out.get("warnings", []), renderer_warning()]
            out["renderer_unavailable"] = renderer_unavailable[0]
        # Recheck old cached interstitials on the read path as well.
        out["acquisition_attempts"] = [dict(a) for a in attempts]
        out["schema_version"] = 3
        rendered = out.get("tier") in {"render", "headed"}
        out["acquisition"] = _acquisition_settings(rendered)
        out.setdefault("retrieved_at", datetime.now(timezone.utc).isoformat())
        out.setdefault("cache_age_seconds", 0)
        out.setdefault("content_chars", len(out.get("text", "")))
        out.setdefault("truncated", bool(out.get("extraction", {}).get("partial")))
        # Store the full extraction, hand back only what was asked for.
        #
        # The source, when a caller asked for it, is deliberately NOT cached.
        # It is often twenty times the size of the text extracted from it, and
        # caching it would trade the whole point of a page cache -- many pages
        # cheaply -- for a few pages expensively.
        source = out.pop("html", None)
        if cache is not None and out.get("text") and not out.get("renderer_unavailable"):
            out["volatility"] = volatility(out, url)
            out["cache_until"] = time.time() + cache_lifetime(out, url)
            cache.put("extract", url, value=out)
        out = _clip(out, max_chars)
        if source is not None:
            out["html"] = source
        return out

    # ── video, decided from the URL before anything is fetched ──────────
    #
    # A video page is the one case the ladder cannot win. Fetching it returns a
    # player, rendering it returns a player, and no extractor recovers prose
    # from either -- the words live in a caption track served separately.
    #
    # So it is routed here, on the URL alone, at the cost of one regex against
    # a host allowlist. Anything that is not a video URL falls straight through
    # to the ladder having spent no network at all.
    from . import media as _media
    if _media.is_video(url):
        caption_metadata = {}
        text, _title, why = _media.transcript(url, limit=CACHE_CHARS, metadata=caption_metadata)
        if text:
            out = {"ok": True, "text": text, "tier": "transcript",
                   "extractor": "captions", "title": "", "published": "",
                   "chars": len(text), "url": url, "reason": "",
                   "cached": False, "content_type": "transcript",
                   "extraction": caption_metadata}
            return finish(out)
        # No captions, or blocked. Reported under its own name rather than
        # falling through to a ladder that would spend four tiers proving it
        # cannot read a video player.
        _tier_stats["failed"] += 1
        return {"ok": False, "text": "", "tier": None, "extractor": None,
                "title": "", "published": "", "chars": 0, "url": url,
                "reason": why or "no_transcript", "cached": False}

    # Kept bound past the loop so a total failure can report which tier
    # it was last standing on, rather than reporting nothing at all.
    name = None
    challenged = False
    polluted = False
    alternatives = []
    script_shell = False
    last_attempted = None
    tls_run = dict(tiers).get("tls")
    tls_running = None   # a TLS request the race started, reused by the TLS step
    raced = set()        # steps already answered by the race
    static_not_found = False  # a static 404/410 from direct and TLS (NOT_FOUND_RULE)
    direct_static_404 = False  # direct's own 404/410 page was static
    site_not_found = False    # the site's own API says the page does not exist
    for name, run in tiers:
        if name in raced:
            continue
        if site_not_found:
            # Stack Exchange's API returns migrated and closed questions, so
            # "not found" there means deleted or never existed: the public page
            # is a 404 too. Measured 1.10.1: the browser spent up to 15 s behind
            # Cloudflare to reach the same answer, or never got past the check.
            # GitHub's repository API (1.11) answers 404 exactly when the
            # public repository page does: missing or private.
            attempts.append({"tier": name, "outcome": "skipped", "elapsed_ms": 0,
                             "reason": "not_found_by_site_api"})
            reasons.append("%s:skipped_not_found" % name)
            continue
        if name in {"render", "headed"} and static_not_found and not render_first:
            attempts.append({"tier": name, "outcome": "skipped", "elapsed_ms": 0,
                             "reason": "not_found_static_page"})
            reasons.append("%s:skipped_not_found" % name)
            continue
        if name == "headed" and not (
                challenged or script_shell or polluted or pinned == "headed"
                or _READ_OPTIONS.get().get("headed_fallback")):
            continue
        if name in learned["skip"]:
            why = learned["skip"][name]
            attempts.append({"tier": name, "outcome": "skipped", "elapsed_ms": 0,
                             "reason": "waymark:%s x%d" % (why["kind"], why["streak"]),
                             "waymark": why})
            reasons.append("%s:skipped_by_waymark" % name)
            # A step skipped for its challenges still means this site
            # challenges: keep the real-browser rung available.
            challenged = challenged or why["kind"] in {"challenge", "blocked"}
            continue
        # A resting tier is skipped without being asked. This is the smooth
        # transition: the ladder simply gets shorter for a while and the rungs
        # that still work carry the load.
        if tier_resting(name):
            reasons.append("%s:resting" % name)
            if name == "render":
                renderer_unavailable.append("resting:" + tier_rest_state().get(
                    name, {}).get("reason", ""))
            continue
        # A static shell, or a page served without prose, is HTML the server
        # gave freely, not a block: TLS impersonation got the same result in
        # every recorded case (shell 21/21, no prose 56/56), so go straight to
        # rendering. Challenges and failed fetches still try TLS, which does
        # rescue those (12 and 28 recorded reads).
        if (name == "tls" and attempts and attempts[-1]["tier"] == "direct"
                and attempts[-1]["outcome"] in {"shell", "response"}
                and any(other == "render" and not tier_resting(other)
                        for other, _ in tiers)):
            reasons.append("tls:skipped_after_static_shell")
            continue
        # Checked before each tier rather than enforced during one: a tier
        # already running is allowed to finish, because killing a fetch that is
        # about to succeed wastes everything spent on it. This stops the NEXT
        # attempt, which is where a runaway page actually costs its minute.
        if (time.time() - budget_started > budget
                and not (name == "headed" and (challenged or script_shell))):
            if best is None:
                reasons.append("%s: skipped, page budget of %.0fs spent" % (name, budget))
            continue
        last_attempted = name
        attempt_started = time.monotonic()
        if name == "tls" and tls_running is not None:
            payload, reason, final = tls_running.result()  # started by the race
            tls_running = None
        elif (name == "direct" and TLS_HEDGE_SECONDS > 0 and tls_run is not None
                and "tls" not in learned["skip"] and not tier_resting("tls")):
            result, tls_running, tls_won, silent_ms = _race_direct(run, tls_run)
            if tls_won is not None:
                attempts.append({"tier": "direct", "outcome": "failed", "elapsed_ms": silent_ms,
                                 "reason": "no_response_in_%gs; tls answered first"
                                 % TLS_HEDGE_SECONDS})
                reasons.append("direct:silent")
                name = last_attempted = "tls"
                raced.add("tls")
                result = tls_won
            payload, reason, final = result
        else:
            payload, reason, final = run()
        diagnostics = (payload.pop("_diagnostics", None) or {}
                       if isinstance(payload, dict) else {})
        if (name.startswith("api:") and not payload
                and re.search(r"_(?:question|answer|repo|issue|package|post|item)_not_found$",
                              str(reason or ""))):
            site_not_found = True
        if (name == "direct" and reason in {"http_404", "http_410"}
                and diagnostics.get("error_page_shell") is False):
            direct_static_404 = True
        if (NOT_FOUND_RULE and name == "tls" and reason in {"tls_http_404", "tls_http_410"}
                and "error_page_shell" in diagnostics and not diagnostics["error_page_shell"]
                and all(re.fullmatch(r"(?:tls_)?http_(?:404|410)", str(a.get("reason") or ""))
                        or a.get("tier") != "direct" for a in attempts)):
            static_not_found = True
        # Plain HTTP got a static 404 and TLS got no answer at all (timed out
        # or could not connect): nothing contradicts the 404, so the renderer
        # is not asked either (1.11; httpbin's TLS timed out and the read went
        # on to the browser for 12 s, the case behind "plain 404s still burn
        # 9.2 s").
        if (NOT_FOUND_RULE and name == "tls" and direct_static_404 and not payload
                and re.fullmatch(r"tls_(?:Timeout|ConnectTimeout|ReadTimeout|"
                                 r"ConnectionError|tls_timeout|timeout)", str(reason or ""))):
            static_not_found = True
        attempt = {"tier": name, "reason": reason, "outcome": "response" if payload else "failed",
                   "elapsed_ms": round((time.monotonic() - attempt_started) * 1000, 2)}
        browser = ((payload or {}).get("render_browser") if isinstance(payload, dict) else None
                   ) or diagnostics.get("render_browser")
        if browser:
            attempt["render_browser"] = browser
        if diagnostics.get("browser_recovery"):
            attempt["browser_recovery"] = diagnostics["browser_recovery"]
        status = re.fullmatch(r"(?:tls_)?http_(\d{3})", reason)
        if status:
            attempt.update(http_status=int(status[1]), final_url=final,
                           observed_at=datetime.now(timezone.utc).isoformat())
        attempts.append(attempt)
        if (reason.startswith('adblock_blocked:')
                or reason in {"public_target_required", "redirect_target_not_public",
                              "metadata_target_refused"}):
            attempt['outcome'] = 'policy_blocked'
            return {"ok": False, "text": "", "url": final, "tier": name, "extractor": None,
                    "title": "", "published": "", "chars": 0, "cached": False,
                    "reason": reason,
                    "policy_blocked": ("adblock" if reason.startswith('adblock_blocked:')
                                       else "network"),
                    "acquisition_attempts": attempts}
        payload = payload if isinstance(payload, dict) else {}
        html = payload.get("html") or ""
        details = page_details(html, final) if html else {}
        for alternate in details.get("source_alternatives", []):
            if alternate not in alternatives and len(alternatives) < 8:
                alternatives.append(alternate)
        if (html and re.search(r"<(?:script|iframe)\b", html, re.I)
                and len(short_text(html).strip()) < 40):
            script_shell = True
        detected = challenge_kind(payload.get("html") or (
            "" if payload.get("structured") else payload.get("text") or ""))
        reported_block = "anti-bot" in reason.lower() and "http 429" not in reason.lower()
        if detected or "challenge" in reason or reported_block:
            challenged = True
            attempt.update(outcome="challenge", provider=detected or "unspecified")
            if detected:
                attempt["reason"] = reason or "challenge_detected:" + detected
                reasons.append(name + ":" + attempt["reason"])
                continue
        # The rendered page itself refused us (401/403). The headed browser is a
        # different, fuller visit and reads some of these: Bloomberg Markets
        # got 403 from render and was read by live /drive (web-bench
        # browser-settings-ab, round 3). Until 1.9.0 the ladder stopped here.
        if name == "render" and reason in {"render_target_http_401", "render_target_http_403"}:
            challenged = True
            attempt.update(outcome="challenge", provider="http_refusal")
        if name == "render" and reason.startswith("render_busy:"):
            tier_busy(name, reason)
            renderer_unavailable.append(reason.split(":", 1)[1])
        elif _service_refusal(name, reason):
            tier_refused(name, reason)
            if name == "render":
                renderer_unavailable.append(reason)
        elif payload:
            # Answered with something. Whether it extracted is a separate
            # question -- an empty shell is the page's fault, not the tier's,
            # and resting a tier for it would be wrong.
            tier_answered(name)
        candidate = None

        # A tier may hand back already-extracted text. Re-running a local
        # extractor over someone else's good extraction only loses content.
        supplied = payload.get("text")
        # The 220 floor exists to reject junk from HTML extractors. A document
        # that PARSED is a different case: a five-row statistics table or a
        # one-page tender notice is short and completely real, and rejecting it
        # sent both to the html branch to be reported as "empty".
        structured_floor = 1 if payload.get("structured") else 220
        if isinstance(supplied, str) and len(_tidy_text(supplied)) >= structured_floor:
            # A table's row boundaries carry meaning: run two rows together
            # and it no longer says which number belongs to which year. So
            # spreadsheets, OCR pages and slides keep their line breaks.
            if payload.get("structured"):
                from . import documents as _docs
                whole = _docs.tidy_structured(supplied)
                text = _docs.tidy_structured(supplied, limit=CACHE_CHARS)
            else:
                whole = _tidy_text(supplied)
                text = _tidy_text(supplied, limit=CACHE_CHARS)
            supplied_clipped = len(whole) > len(text)
            source = {"html": payload.get("html") or ""} if keep_html else {}
            candidate = {**source,
                         "ok": True, "text": text, "tier": name,
                         "extractor": payload.get("extractor") or "%s-native" % name,
                         "title": payload.get("title", ""),
                         "published": (payload.get("page_metadata") or {}).get("published", ""),
                         "chars": len(text), "url": final,
                         "reason": "", "cached": False,
                         "content_type": payload.get("content_type", ""),
                         "extraction": payload.get("extraction", {}),
                         "warnings": payload.get("warnings", []),
                         "page_metadata": payload.get("page_metadata", {}),
                         "content_status": payload.get("content_status", "complete")}
            if payload.get("source_partial"):
                candidate["source_partial"] = True
            candidate.update({k: details[k] for k in ("source_alternatives", "source_canonical")
                              if k in details})
            if supplied_clipped:
                # Same rule as the HTML path: a cut at the retained extraction
                # budget is reported, never presented as a complete read.
                candidate["extraction"] = {**candidate["extraction"], "partial": True,
                                           "partial_reason": "extraction_cache_limit"}
                candidate["warnings"] = [*candidate["warnings"], "extraction_cache_limit"]
        else:
            html = payload.get("html") or ""
            if not html or _challenge_document(html):
                reasons.append("%s:%s" % (name, reason or "empty"))
                continue
            result = _fx.extract(html, url=final, max_chars=CACHE_CHARS)
            if not result["ok"]:
                small = short_text(html).strip()
                if (len(small) >= 40 or keep_html
                        or _READ_OPTIONS.get().get("format") in {"html", "links"}):
                    result = {"ok": True, "text": small, "tier": "short",
                              "title": "", "published": "", "chars": len(small)}
            if result["ok"] and (result.get("text", "").strip() or keep_html
                                 or _READ_OPTIONS.get().get("format") in {"html", "links"}):
                # The source, only when asked for. finish() strips it before
                # the cache write, so this never bloats the page cache.
                source = {"html": html} if keep_html else {}
                candidate = {**source,
                             "ok": True, "text": result["text"], "tier": name,
                             "extractor": result["tier"],
                             "extraction": {"completeness": result.get("completeness", {})},
                             "page_metadata": result.get("page_metadata", {}),
                             "title": result.get("title", ""),
                             "published": result.get("published", ""),
                             "chars": result["chars"], "url": final,
                             "reason": ("html_truncated"
                                        if payload.get("clipped") else ""),
                             "cached": False, "content_type": "html",
                             **details}
                candidate["warnings"] = [*candidate.get("warnings", []),
                                         *result.get("warnings", [])]
                if result.get("clipped"):
                    candidate["extraction"] = {**candidate["extraction"], "partial": True,
                                               "partial_reason": "extraction_cache_limit"}
            else:
                # Fetched fine, but no prose -- almost always a JS shell.
                reasons.append("%s:fetched_but_%s" % (name, result["reason"]))
                continue

        # Script-only interstitials (Google Scholar) show nothing to the HTML
        # check; their extracted text is the prompt itself.
        late = (challenge_kind(candidate.get("text") or "")
                if not payload.get("structured") else "")
        if late:
            challenged = True
            attempt.update(outcome="challenge", provider=late,
                           reason="challenge_detected:" + late)
            reasons.append(name + ":challenge_detected:" + late)
            continue
        _supplement_thin(candidate, payload.get("html") or "",
                         payload.get("page_descriptions"))
        if payload.get("browser_recovery"):
            candidate["browser_recovery"] = payload["browser_recovery"]
        if payload.get("origin_response"):
            candidate["origin_response"] = payload["origin_response"]
        pending = (payload.get("browser_recovery") or {}).get("document_ready_state") == "loading"
        visible_capture = candidate.get("extraction", {}).get("method") == "browser_visible_text"
        if candidate.get("content_type") == "html" and (
                pending or (payload.get("clipped") and not visible_capture)):
            partial_reason = "browser_document_loading" if pending else "html_capture_limit"
            candidate["extraction"] = {**candidate.get("extraction", {}),
                                       "partial": True, "partial_reason": partial_reason}
            candidate["warnings"] = [*candidate.get("warnings", []), partial_reason]
        from .content import annotate_content
        annotate_content(candidate, payload.get("html") or "",
                         structured=bool(payload.get("structured")))
        suspect = candidate["content_assessment"]["pollution"] == "suspected"
        attempt["content_assessment"] = {
            k: v for k, v in candidate["content_assessment"].items() if k != "spans"}
        if suspect:
            polluted = True
            attempt["outcome"] = "suspected_pollution"
            reasons.append(name + ":suspected_error_banner")
            if best is None or (candidate["content_assessment"]["unflagged_chars"]
                                > best["content_assessment"]["unflagged_chars"]):
                best = candidate
            continue
        # Structured payloads are never "thin". THIN_CHARS asks whether a page
        # gave up only a teaser, which is a question about HTML -- no later
        # tier is going to read a spreadsheet or a scan better than the parser
        # that already read it, so trying them only burns the page budget.
        if (_looks_like_shell(name, candidate,
                              payload.get("html") or payload.get("source_html_bytes") or "")
                and not payload.get("structured")
                and _READ_OPTIONS.get().get("format") not in {"html", "links"}):
            attempt["outcome"] = "shell"
            reasons.append("%s:shell/%d" % (name, candidate["chars"]))
            if (best is None or candidate["content_assessment"]["unflagged_chars"]
                    > best["content_assessment"]["unflagged_chars"]):
                best = candidate
            continue
        if (candidate["chars"] >= THIN_CHARS or payload.get("structured")
                or _READ_OPTIONS.get().get("format") in {"html", "links"}
                or candidate.get("content_status") == "image_content"):
            attempt["outcome"] = "extracted"
            _tier_stats[name] += 1
            return finish(candidate)

        # A short page served with no script at all is complete: no browser can
        # add to it (example.com: 26 words, sent to Chrome by the thin floor,
        # 18 Nov 2026). Its whole-page text is kept, since main-content
        # extraction kept 68 of its ~160 characters.
        html_text = payload.get("html") if isinstance(payload.get("html"), str) else ""
        if (name in {"direct", "tls"} and candidate.get("content_type") == "html"
                and _static_page(html_text, candidate["chars"]) and not candidate.get("warnings")
                and not _sites.advice(url) and not _is_block_text(candidate, html_text)):
            from . import extract as _fx
            whole = _fx.rendered_text(html_text).strip()
            if len(whole) > candidate["chars"]:
                candidate.update(text=whole, chars=len(whole))
            if not (candidate.get("title") or "").strip():
                # The extractors give a short page no title; its <title> is it
                # (example.com came back with title "" in 1.9.5).
                found = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.I | re.S)
                if found:
                    import html as _html
                    candidate["title"] = " ".join(_html.unescape(found[1]).split())[:300]
            if candidate["chars"] >= STATIC_MIN_CHARS:
                candidate["extraction"] = {**candidate.get("extraction", {}),
                                           "static_page": True}
                attempt["outcome"] = "extracted"
                reasons.append("%s:static_page/%d" % (name, candidate["chars"]))
                _tier_stats[name] += 1
                return finish(candidate)
        # Thin: keep it as a floor and let a later tier try to beat it, rather
        # than either discarding a real result or stopping on a teaser.
        attempt["outcome"] = "thin"
        reasons.append("%s:thin/%d" % (name, candidate["chars"]))
        if (best is None or candidate["content_assessment"]["unflagged_chars"]
                > best["content_assessment"]["unflagged_chars"]):
            best = candidate

    if best is not None:
        if best.get("content_assessment", {}).get("pollution") == "suspected":
            _tier_stats[best["tier"] + "-suspect"] += 1
            best["quality"] = "suspect"
            best["reason"] = "suspected pollution, best available: " + ", ".join(reasons)
            return finish(best)
        _tier_stats[best["tier"] + "-thin"] += 1
        best["quality"] = "thin"
        best["warnings"] = [*best.get("warnings", []), "thin_content; coverage_not_verified"]
        hint = _sites.advice(url)
        if hint:
            best["warnings"].append(hint)
        best["reason"] = "thin, best available: " + ", ".join(reasons)
        return finish(best)

    _tier_stats["failed"] += 1
    # `best` is None on this path by construction (the `if best is not None`
    # branch above already returned). `name` is the last tier the loop tried
    # before giving up -- the same "how far did it get" fact `tier` reports on
    # success, so a caller checking only `tier` is not left with nothing.
    failed = {"ok": False, "text": "", "tier": last_attempted, "extractor": None,
              "title": "", "published": "", "chars": 0, "url": url,
              "reason": " | ".join(reasons), "cached": False,
              "acquisition_attempts": attempts, "source_alternatives": alternatives,
              "acquisition": _acquisition_settings(last_attempted in {"render", "headed"})}
    if renderer_unavailable:
        failed.update(warnings=[renderer_warning()],
                      renderer_unavailable=renderer_unavailable[0])
    hint = _sites.advice(url)
    if hint:
        failed["warnings"] = [*failed.get("warnings", []), hint]
    return failed


def _acquisition_settings(rendered: bool) -> dict:
    """The read settings in force, reported on every row, failed ones too."""
    options = _READ_OPTIONS.get()
    return {"rendered": rendered,
            "wait_for": options.get("wait_for", "") if rendered else "",
            "render_delay": options.get("render_delay") if rendered else None,
            "extraction_limit": CACHE_CHARS,
            "page_start": options.get("page_start", 1),
            "page_end": options.get("page_end"),
            "ocr_language": options.get("ocr_language", ""),
            "ocr_mode": options.get("ocr_mode", "auto"),
            "ocr_allowed": options.get("allow_ocr", True),
            "row_start": options.get("row_start", 1),
            "row_end": options.get("row_end"),
            "sheet": options.get("sheet", ""),
            "max_cell_chars": options.get("max_cell_chars"),
            "document_mode": options.get("document_mode", "auto"),
            "pdf_reader": PDF_READER,
            "format_worker_configured": bool(workers.endpoint("formats"))}


def _challenge_document(html: str) -> bool:
    return bool(challenge_kind(html))


class _HeadedReadFailure(ValueError):
    pass


def _tier_headed(url: str) -> tuple:
    backend = os.environ.get("DETHROTTLED_BROWSER_SEARCH_URL", "").rstrip("/")
    if not backend:
        return {}, "headed_unavailable", url
    try:
        queue_timeout = float(os.getenv("DETHROTTLED_HEADED_QUEUE_SECONDS", "60"))
        with _HEADED_QUEUE.slot(_READ_OPTIONS.get().get("admission_key", "local"),
                                timeout=queue_timeout) as ms:
            payload, reason, final = _headed_read(url, backend)
            if "browser_recovery" in payload:
                payload["browser_recovery"]["queue_ms"] = ms
            return payload, reason, final
    except AdmissionError as exc:
        return {}, str(exc).replace("renderer_", "headed_"), url


def _headed_read(url: str, backend: str) -> tuple:
    # Exact-host, caller-scoped browser identity. Never export cookies to another
    # transport or share clearance state across public clients.
    options = _READ_OPTIONS.get()
    from .access import automatic_session, read_session_alias
    from .research import browser_public
    public = browser_public(url, options.get("public_only", False))
    alias = read_session_alias(url, public)
    session = automatic_session(str(options.get("admission_key", "local")), alias)
    started = time.monotonic()
    deadline = started + float(os.getenv("DETHROTTLED_CHALLENGE_WAIT_SECONDS", "15"))
    from .urls import host_family
    body = {"session": session, "screenshot": "never", "allowed_hosts": host_family(url),
            "public_only": public, "timeout_ms": 12000,
            "navigation_wait": "commit"}
    read = {"action": "html", "selector": "html", "max_chars": 120000}

    def drive(steps, navigate=False, park=False):
        payload = {**body, **({"url": url} if navigate else {}), "steps": steps,
                   **({"park_session": True} if park else {})}
        headers = {}
        if os.getenv("DETHROTTLED_DNB", "0") == "1":
            from . import delegation
            headers["x-dnb-delegation"] = delegation.sign(
                payload,
                owner=session,
                session=session,
                scope="public-read",
                public_only=bool(payload.get("public_only")),
                allowed_hosts=payload.get("allowed_hosts") or (),
                path="/drive",
            )
        response = requests.post(backend + "/drive", json=payload,
                                 headers=headers, timeout=15)
        response.raise_for_status()
        value = response.json()
        if not value.get("ok"):
            failed = next((step for step in value.get("steps", []) if not step.get("ok")), {})
            if "adblock_blocked:" in str(failed.get("reason", "")):
                raise adblock.AdblockBlocked("browser_navigation")
            raise _HeadedReadFailure("headed_step_failed:" + str(failed.get("action", "unknown"))
                                     + ":" + str(failed.get("reason") or "drive_failed")[:200])
        return value

    try:
        wait_for = options.get("wait_for")
        steps = ([{"action": "wait_for", "selector": wait_for, "ms": 5000}]
                 if wait_for else [{"action": "wait", "ms": 700}]) + [read]
        data = drive(steps, navigate=True)
        navigation = next((step.get("data") or {} for step in data.get("steps", [])
                           if step.get("action") == "goto"), {})
        restored = bool(data.get("session", {}).get("restored_from_checkpoint"))
        polls = 0
        loading_polls = 0

        def unresolved():
            # What the headed browser saw, kept on the failed attempt.
            return {"_diagnostics": {"browser_recovery": {
                "restored_from_checkpoint": restored,
                "challenge_polls": polls - loading_polls, "loading_polls": loading_polls,
                "document_ready_state": data["steps"][-1].get("document_ready_state"),
                "initial_navigation": navigation,
                "elapsed_ms": int((time.monotonic() - started) * 1000)}}}
        # The page itself answered "gone" to a real browser: that is the
        # answer, not content. Until 1.10 the headed read ignored the status and
        # returned Stack Overflow's "Page not found" page as an ok read (found
        # measuring the 404 rule, 26 Nov 2026).
        if navigation.get("status") in {404, 410}:
            return unresolved(), "headed_target_http_%d" % navigation["status"], (
                data.get("final", {}).get("url") or url)
        while True:
            html = data["steps"][-1].get("data") or ""
            if isinstance(html, dict):
                html = html.get("html", "")
            headers = navigation.get("challenge_headers") if polls == 0 else None
            vendor = challenge_kind(html, headers)
            if vendor == 'login_required':
                return (unresolved(), 'headed_login_required',
                        data.get('final', {}).get('url', url))
            loading = (data["steps"][-1].get("document_ready_state") == "loading"
                       and len(short_text(html).strip()) < 40)
            if not vendor and not loading:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return unresolved(), ("headed_challenge_unresolved:" + vendor if vendor
                                      else "headed_document_still_loading"), url
            data = drive([{"action": "wait", "ms": min(1000, max(1, int(remaining * 1000)))},
                          read])
            polls += 1
            loading_polls += int(loading and not vendor)
        # A cleared challenge reloads the page, so the first navigation's
        # status was the challenge's. The browser reports the status of the
        # document it read; a gone page is the answer here too (1.10.0 live:
        # Stack Overflow's 404 behind a Cloudflare check read as ok).
        status = data["steps"][-1].get("document_status")
        if polls and status in {404, 410}:
            navigation = {**navigation, "document_status": status}
            return unresolved(), "headed_target_http_%d" % status, (
                data.get("final", {}).get("url") or url)
        if (not wait_for and deadline - time.monotonic() > 4
                and os.getenv("DETHROTTLED_HEADED_SETTLE", "1") != "0"):
            # Second look after settling: bounded network-quiet wait plus
            # scroll-until-stable, as the crawl path does, so application pages
            # are not captured at first paint. It only ever adds: a page that
            # navigates away, times out or reads no better keeps the first
            # capture (Indeed redirected during settling and failed the read).
            try:
                settled = drive([{"action": "settle", "ms": 3000, "limit": 10}, read])
                later = settled["steps"][-1].get("data") or ""
                if isinstance(later, dict):
                    later = later.get("html", "")
                if (not challenge_kind(later)
                        and len(short_text(later)) > len(short_text(html))):
                    data, html = settled, later
            except (_HeadedReadFailure, requests.RequestException, ValueError, KeyError):
                pass
        visible = {}
        visible_error = None
        if data['steps'][-1].get('truncated'):
            # Large application DOMs can spend the entire HTML cap on scripts
            # and navigation. Retain actual rendered evidence rather than
            # treating that prefix as a complete read.
            try:
                rendered = drive([{'action': 'text', 'selector': 'body',
                                   'max_chars': min(CACHE_CHARS, 1000000)}])
            except (requests.RequestException, ValueError, _HeadedReadFailure) as exc:
                rendered = {'steps': [{}]}
                visible_error = type(exc).__name__
            snapshot = rendered['steps'][-1]
            text = snapshot.get('data', '')
            if isinstance(text, str) and len(text.strip()) >= 220 and not challenge_kind(text):
                visible = {'text': text, 'content_type': 'html',
                           'extraction': {'method': 'browser_visible_text',
                               'partial': bool(snapshot.get('truncated')),
                               'html_capture_partial': True},
                           'warnings': ['Rendered visible-text fallback; may include '
                                        'navigation, ads and related content. '
                                        'Source completeness remains unverified.']}
        # Checkpoints retain same-browser state across worker restarts. A failed
        # checkpoint must not discard acquired evidence or export credentials.
        # The tab is closed with it ("parked"): a read needs the site's cookies
        # next time, not its page still running scripts. Idle shop pages held
        # 0.5-0.6 GB each for up to 30 minutes before this.
        checkpointed = True
        try:
            drive([{"action": "checkpoint"}], park=True)
        except (requests.RequestException, ValueError):
            checkpointed = False
        return {**visible, "html": html,
                "clipped": bool(data["steps"][-1].get("truncated")),
                "browser_recovery": {
            "visible_text_error": visible_error,
            "restored_from_checkpoint": restored,
            "challenge_polls": polls - loading_polls, "loading_polls": loading_polls,
            "document_ready_state": data["steps"][-1].get("document_ready_state"),
            "initial_navigation": navigation, "checkpointed": checkpointed,
            "elapsed_ms": int((time.monotonic() - started) * 1000)}}, "", (
                data.get("final", {}).get("url") or url)
    except (adblock.AdblockBlocked, _HeadedReadFailure) as exc:
        return {}, str(exc), url
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        return {}, "headed_" + type(exc).__name__, url


def fetch_and_extract(url: str, *, max_chars: int = 3500, timeout: int = DEFAULT_TIMEOUT,
                      cache=None, allow_render: bool = True, render_first: bool = False,
                      allow_ocr: bool = True, page_budget: float | None = None,
                      keep_html: bool = False, format: str = "text", wait_for: str = "",
                      render_delay: float = 0.5, headed_fallback: bool = False,
                      public_only: bool = False, ocr_language: str = "", ocr_mode: str = "auto",
                      page_start: int = 1, page_end: int | None = None,
                      row_start: int = 1, row_end: int | None = None, sheet: str = "",
                      max_cell_chars: int | None = None, document_mode: str = "auto",
                      source_sink=None, admission_key="local") -> dict:
    """Read a URL with request-local rendering/target policy and bounded output."""
    options = dict(format=format, wait_for=wait_for, render_delay=render_delay,
                   headed_fallback=headed_fallback, public_only=public_only,
                   keep_html=keep_html,
                   ocr_language=ocr_language, ocr_mode=ocr_mode,
                   page_start=page_start, page_end=page_end,
                   allow_ocr=allow_ocr, row_start=row_start, row_end=row_end,
                   sheet=sheet, max_cell_chars=max_cell_chars, document_mode=document_mode,
                   source_sink=source_sink, admission_key=admission_key)
    token = _READ_OPTIONS.set(options)
    try:
        from .research import metadata_target
        if metadata_target(url):
            return {"ok": False, "text": "", "reason": "metadata_target_refused",
                    "cached": False, "tier": None}
        if options.get("public_only"):
            from .research import public_url, unresolvable
            if not public_url(url):
                # A dead domain fails the public check too; say which it is.
                return {"ok": False, "text": "", "cached": False, "tier": None,
                        "reason": ("name_not_resolved" if unresolvable(url)
                                   else "public_target_required")}
        result = _fetch_and_extract(url, max_chars=max_chars, timeout=timeout, cache=cache,
                                    allow_render=allow_render, render_first=render_first,
                                    allow_ocr=allow_ocr, page_budget=page_budget,
                                    keep_html=keep_html)
        if options.get("public_only") and result.get("url"):
            from .research import public_url
            if not public_url(result["url"]):
                return {"ok": False, "text": "", "reason": "redirect_target_not_public",
                        "cached": False, "tier": None}
        if not result.get("cached") and not result.get("renderer_unavailable"):
            from . import waymarks
            waymarks.observe(url, result.get("acquisition_attempts") or [], admission_key)
        return result
    finally:
        _READ_OPTIONS.reset(token)

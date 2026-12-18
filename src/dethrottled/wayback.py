"""First-capture dates from the Internet Archive, for search rows with no date.

Why: a search's dates come from engines that show them (Yahoo, Bing while Yahoo
rests), from snippet text and from dates written into URLs. When Yahoo and Bing
both rest, most web rows have none. The Archive's keyless CDX API knows when it
first captured a URL: not the publication date, but a hard "existed by" bound
that no search engine controls. Proposed by Nyx (1.9.9 review).

Measured 26 Nov 2026 from the AMD64 test host: 4 of 5 result URLs had a capture, 1.1 to 2.9 s
per lookup. Then about 100 lookups, four at a time, got web.archive.org to refuse
connections from this address outright: the Archive publishes no limit, but the
`wayback` client library cut its default to 24 requests a minute to match the
servers' hard limits. So lookups are capped at RATE_PER_MINUTE across the whole
process, a refused connection rests them for an hour, and the feature is OFF by
default (DETHROTTLED_WAYBACK_DATES=1 turns it on) until it is measured at that
rate; see docs/plans/1.10.md. That is too slow for the search's own 1 s supplement wait, so the
lookups run in the background: a search waits at most WAIT_SECONDS for them,
later answers fill the cache, and the next search that returns the same URL has
its date at once. A first capture is only ever a lead (`date_hint.source:
archive_first_seen`, never `published_at`).
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import quote

from . import netfilter as requests

CDX = "https://web.archive.org/cdx/search/cdx?url={url}&output=json&limit=1&fl=timestamp"
ENABLED = os.environ.get("DETHROTTLED_WAYBACK_DATES", "0") == "1"
RATE_PER_MINUTE = max(1, int(os.environ.get("DETHROTTLED_WAYBACK_RATE", "20")))
WAIT_SECONDS = float(os.environ.get("DETHROTTLED_WAYBACK_WAIT", "0.5"))
TIMEOUT_SECONDS = 6.0
# A URL with no capture is remembered too, but for less time: it may be
# captured later.
FOUND_TTL = 30 * 86400
MISSING_TTL = 2 * 86400
REST_SECONDS = 600.0  # after the Archive answers 429/503
BLOCK_SECONDS = 3600.0  # after it refuses the connection itself
MAX_PER_SEARCH = 10

_LOCK = threading.Lock()
_KNOWN: dict = {}       # url -> (date or "", expires_at)
_PENDING: dict = {}     # url -> Future
_REST = {"until": 0.0}
_SENT: list = []        # monotonic times of lookups in the last minute
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="wayback")


def cached(url: str) -> str:
    """The first-capture date already known for `url` (YYYY-MM-DD), or ""."""
    with _LOCK:
        entry = _KNOWN.get(url)
    if entry and entry[1] > time.time():
        return entry[0]
    return ""


def _remember(url: str, date: str) -> None:
    with _LOCK:
        _KNOWN[url] = (date, time.time() + (FOUND_TTL if date else MISSING_TTL))
        if len(_KNOWN) > 20000:  # bounded: drop the oldest-expiring half
            for key, _ in sorted(_KNOWN.items(), key=lambda item: item[1][1])[:10000]:
                _KNOWN.pop(key, None)


def _lookup(url: str) -> str:
    try:
        response = requests.get(CDX.format(url=quote(url, safe="")), timeout=TIMEOUT_SECONDS,
                                headers={"User-Agent": "dethrottled (date lookup)"})
        if response.status_code in {429, 503}:
            with _LOCK:
                _REST["until"] = time.time() + REST_SECONDS
            return ""
        rows = response.json() if response.status_code == 200 else []
        stamp = rows[1][0] if isinstance(rows, list) and len(rows) > 1 and rows[1] else ""
        date = ("%s-%s-%s" % (stamp[:4], stamp[4:6], stamp[6:8])
                if len(stamp) >= 8 and stamp[:8].isdigit() else "")
        _remember(url, date)
        return date
    except requests.ConnectionError:
        # Refused outright: the Archive is blocking this address. Stop asking.
        with _LOCK:
            _REST["until"] = time.time() + BLOCK_SECONDS
        return ""
    except (requests.RequestException, ValueError, TypeError, IndexError):
        return ""  # not remembered: a network error says nothing about the URL
    finally:
        with _LOCK:
            _PENDING.pop(url, None)


def fill(urls: list, *, wait_seconds: float | None = None) -> int:
    """Start lookups for URLs not yet known; wait briefly for them.

    Returns how many lookups were started. Never raises and never waits longer
    than `wait_seconds` (WAIT_SECONDS by default).
    """
    if not ENABLED or time.time() < _REST["until"]:
        return 0
    futures = []
    with _LOCK:
        now = time.monotonic()
        _SENT[:] = [sent for sent in _SENT if now - sent < 60]
        for url in urls[:MAX_PER_SEARCH]:
            entry = _KNOWN.get(url)
            if entry and entry[1] > time.time():
                continue
            future = _PENDING.get(url)
            if future is None:
                if len(_SENT) >= RATE_PER_MINUTE:
                    break  # the rest wait for a later search
                _SENT.append(now)
                future = _PENDING[url] = _POOL.submit(_lookup, url)
            futures.append(future)
    budget = WAIT_SECONDS if wait_seconds is None else wait_seconds
    if futures and budget > 0:
        wait(futures, timeout=budget)
    return len(futures)

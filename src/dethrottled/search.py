#!/usr/bin/env python3
"""Bounded discovery through DDG acquisition paths and supplementary sources.

Default web/balanced profiles combine DDG-family choices with small SearXNG
Yahoo/Yandex supplements, preserving source order. Fast uses DDG only.
Compose enables a static DDG Lite probe before the private browser worker.
DDG acquisition alternatives share one budget.
News and academic profiles select their own sources. Google News headlines
need resolution to publisher URLs before they enter a source menu.

Upstream engines can refuse requests or return unrelated results. Attempts,
provider provenance and cooldown state remain visible for callers to assess.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import deque
from concurrent.futures import TimeoutError as FuturesTimeout
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, urlparse

import feedparser

from . import adblock, providers, search_diagnostics, signals
from . import netfilter as requests
from . import paths as _paths
from .concurrency import ContextExecutor as ThreadPoolExecutor
from .content import constrained
from .dedupe import match_destination, merge_into, url_key
from .discovery import SOURCE_PROFILES, tls_search
from .fetch import USER_AGENT
from .workflow import PRIMARY_SEARCH_LIMIT, SEARCH_MENU_LIMIT, SUPPLEMENT_SEARCH_LIMIT

# Standalone Python has no SearXNG URL unless configured. Compose supplies its
# private SearXNG service for supplementary, news and academic discovery.
SEARXNG_URL = os.environ.get("DETHROTTLED_SEARXNG_URL", "").rstrip("/")

# Default general-web discovery uses DDG with bounded Yahoo/Yandex supplements.
# DEFAULT_ENGINES below applies to SearXNG calls without an explicit selection;
# the web-profile orchestration supplies its own engine names.
# Refused engines rest in persisted health state before another attempt.
_HEALTH_TTL = int(os.environ.get("DETHROTTLED_ENGINE_REST_SECONDS", "1800"))
_DEAD_ENGINES = {}


def result_family(row):
    engine = str(row.get("engine") or "unknown").lower()
    if engine == "web-ddg-onion":
        # DuckDuckGo's index reached over Tor. Its own family so that its
        # answer never counts as clearnet DuckDuckGo recovering (which would
        # lift DDG's cooldown and send the next search back to a door that
        # refuses this address). It is only asked when DDG gave nothing, so it
        # never stands beside a DDG row as a second vote.
        return "ddg-onion"
    # DuckDuckGo News is the same provider: one family, one budget.
    if (engine in {"duckduckgo", "ddg-lite", "ddg-html", "tls-ddg-lite", "duckduckgo news"}
            or (engine.startswith("web-") and any(name in engine for name in (
                "ddg", "duckduckgo")))):
        return "ddg"
    return engine.removeprefix("web-browser-").removeprefix("web-").replace(" ", "-")


_DECOY_MIN_RESULTS = 4
_DECOY_LOW = 0.25
_DECOY_WITNESS = 0.50


def _coherence_terms(query: str) -> list:
    """Ordered query terms worth checking in a result bucket."""
    terms, seen = [], set()
    for token in re.findall(r"[^\W_]+", (query or "").casefold()):
        if len(token) <= 3 or token in seen:
            continue
        seen.add(token)
        terms.append(token)
    return terms


def bucket_coherence(rows: list, query: str) -> float:
    """Share of a bucket mentioning any query term beyond the first.

    A bucket that only echoes the first word is the decoy pattern. When the
    query has fewer than two useful terms there is no signal to measure.
    """
    terms = _coherence_terms(query)
    if len(terms) < 2 or not rows:
        return 1.0
    rest = terms[1:]
    hits = 0
    for row in rows:
        text = ("%s %s" % (row.get("title", ""), row.get("snippet", ""))).casefold()
        if any(term in text for term in rest):
            hits += 1
    return hits / len(rows)


def drop_decoy_buckets(rows: list, query: str) -> tuple:
    """Drop a low-coherence source only when another source proves the query
    can be echoed. Returns (kept rows, reports)."""
    from collections import defaultdict

    groups = defaultdict(list)
    for row in rows:
        groups[result_family(row)].append(row)
    scores = {
        family: (bucket_coherence(items, query), len(items))
        for family, items in groups.items()
    }
    witness = any(
        count >= _DECOY_MIN_RESULTS and score >= _DECOY_WITNESS
        for score, count in scores.values()
    )
    if not witness or len(scores) < 2:
        return rows, []
    dropped = set()
    reports = []
    for family, (score, count) in scores.items():
        if count >= _DECOY_MIN_RESULTS and score < _DECOY_LOW:
            dropped.add(family)
            reports.append({"source": family, "results": count,
                            "coherence": round(score, 3), "action": "dropped"})
    if not dropped:
        return rows, []
    return [row for row in rows if result_family(row) not in dropped], reports


# The web chain's other doors answer in DDG's place: their rows are primary
# results with DDG's budget, not three-row supplements (1.9.1 capped a Yahoo
# answer at three rows when DDG refused, halving the menu).
WEB_CHAIN_FAMILIES = {"ddg", "tls-bing", "tls-yahoo", "ddg-onion", "brave-onion", "google"}


def bounded_results(rows, limit=SEARCH_MENU_LIMIT, *, primary_limit=PRIMARY_SEARCH_LIMIT):
    """One budget per web-chain family; small supplements, canonical deduplication."""
    out, counts, seen, supplements = [], {}, {}, 0
    for row in rows:
        key = url_key(row.get("url", ""))
        family = result_family(row)
        cap = primary_limit if family in WEB_CHAIN_FAMILIES else SUPPLEMENT_SEARCH_LIMIT
        if key and key in seen:
            merge_into(seen[key], row)
            continue
        if (not key or counts.get(family, 0) >= cap
                or (family not in WEB_CHAIN_FAMILIES and supplements >= 6)):
            continue
        row = dict(row)
        seen[key] = row
        counts[family] = counts.get(family, 0) + 1
        supplements += family not in WEB_CHAIN_FAMILIES
        out.append(row)
        if len(out) >= min(limit, SEARCH_MENU_LIMIT):
            break
    return out


def _health_path():
    return Path(os.environ.get(
        "DETHROTTLED_ENGINE_HEALTH",
        _paths.data_dir() / "engine-health.json"))


# Engine health is read, modified and written back, from request threads.
#
# FastAPI runs a sync route in a threadpool, so this file is touched
# concurrently in production and was doing so unsynchronised. Measured under 32
# threads recording 1,280 failures: the final count was ZERO. Not merely lost
# updates -- `write_text` truncates before it writes, so a reader landing
# mid-write got invalid JSON, fell back to an empty dict, and wrote that empty
# dict back over everything.
#
# The lock serialises the read-modify-write; the temp-file rename makes every
# write atomic, so a reader sees either the old file or the new one and never
# half of either.
_health_lock = threading.Lock()


def _load_health() -> dict:
    try:
        return json.loads(_health_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_health(health: dict) -> None:
    try:
        path = _health_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(health, indent=1, sort_keys=True),
                       encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _rested(engines: str, *, namespace: str = "") -> str:
    """The configured engines, minus any that refused us recently.

    Rested rather than removed. Rate limits and CAPTCHAs lift, so an engine is
    skipped for half an hour and then tried again; a permanently dead one just
    fails again and is rested again, which costs one request every half hour
    rather than one per search.
    """
    health, now = _load_health(), time.time()
    wanted = [e.strip() for e in engines.split(",") if e.strip()]
    if not wanted:
        return ""

    def last_failure(engine):
        key = f"{namespace}:{engine}" if namespace else engine
        return float((health.get(key) or {}).get("at", 0))

    alive = [e for e in wanted
             if now - last_failure(e) > _HEALTH_TTL]
    # An explicitly selected blocked engine must rest too. Returning it here
    # made every request another retry when there was only one provider.
    return ",".join(alive)


def _record_failure(name: str, reason: str, *, namespace: str = "") -> None:
    """Note that an engine refused us. Held under the lock end to end, because
    read-then-write is only safe if nothing can interleave between the two."""
    with _health_lock:
        health = _load_health()
        key = f"{namespace}:{name}" if namespace else name
        health[key] = {"at": time.time(), "reason": str(reason)[:80],
                       "fails": int((health.get(key) or {}).get("fails", 0)) + 1}
        _save_health(health)


_DDG_RECOVERY = False


def _ddg_admit():
    """Only failed-family recovery is single-flight; healthy searches stay concurrent."""
    global _DDG_RECOVERY
    with _health_lock:
        state = _load_health().get("family:ddg", {})
        now = time.time()
        if state.get("until", 0) > now:
            return False, False, state
        if state.get("fails"):
            if _DDG_RECOVERY:
                return False, False, dict(state, recovering=True)
            _DDG_RECOVERY = True
            return True, True, state
        return True, False, state


def _ddg_refusal(report):
    direct = report.get("direct", {})
    browser = report.get("attempts", [])
    # A TLS-only refusal often succeeds in Chromium. Do not suppress that path.
    # Local browser queue 429s and ordinary timeouts are not upstream refusals.
    return ((direct.get("refusal") or direct.get("http_status") in {202, 429}) and
            {r.get("engine") for r in browser if r.get("status") in {202, 429}
             or r.get("reason") == "challenge_page"} >= {"ddg-lite", "ddg-html"})


def _ddg_retry_after(observation):
    # Both the TLS adapter and browser attempts carry bounded server waits.
    if observation.get("http_status", observation.get("status")) in {202, 429, 503}:
        return max(0, min(86400, observation.get("retry_after_seconds", 0)))
    return 0


def _ddg_finish(rows, report, recovering):
    global _DDG_RECOVERY
    with _health_lock:
        if recovering:
            _DDG_RECOVERY = False
        health = _load_health()
        fresh_success = (
            report.get("direct", {}).get("status") == "ok"
            or report.get("direct", {}).get("status") == "no_matching_candidates"
            or report.get("status") == "no_matching_candidates"
            or (report.get("status") == "ok" and report.get("count", 0) > 0))
        retry_after = max([_ddg_retry_after(report.get("direct", {})),
                           *(_ddg_retry_after(a) for a in report.get("attempts", []))])
        if fresh_success and not retry_after and (
                any(result_family(row) == "ddg" for row in rows)
                or report.get("status") == "no_matching_candidates"):
            if health.pop("family:ddg", None):
                _save_health(health)
        elif _ddg_refusal(report) or retry_after:
            old = health.get("family:ddg", {})
            failures = min(8, old.get("fails", 0) + 1)
            delay = retry_after or min(_HEALTH_TTL, 30 * 2 ** (failures - 1))
            reason = "retry_after" if retry_after else "correlated_refusals"
            health["family:ddg"] = {"at": time.time(), "until": time.time() + delay,
                                    "fails": failures, "reason": reason}
            report.update(upstream_status="cooldown",
                          cooldown_until=health["family:ddg"]["until"])
            _save_health(health)


# Bing News comes from its own RSS (bing_news), which keeps dates; SearXNG's
# Bing News engine returned none dated in any probe and logs parsing errors.
DEFAULT_ENGINES = os.environ.get(
    "DETHROTTLED_SEARXNG_ENGINES",
    "duckduckgo news,qwant news")
# Qwant News answers in about 0.8 s; 15 timings of DDG+Qwant were 0.3-0.7 s
# with one 2 s spike (14 Nov 2026).
NEWS_SEARXNG_SECONDS = float(os.environ.get("DETHROTTLED_NEWS_SEARXNG_SECONDS", "1.5"))
# One missed cap never rests an engine, but one that misses it this many times
# running is not answering: on 16 Nov 2026 Qwant refused this server (403,
# error_code 50) after about 4 s, every news search waited the full cap for it,
# and news searches went from about 0.9 s to 1.6-2.5 s. It is then rested like
# any refusing engine and retried after the usual half hour.
CAP_STRIKES = max(2, int(os.environ.get("DETHROTTLED_SEARXNG_CAP_STRIKES", "3")))
_CAP_RUNS: dict = {}
_CAP_LOCK = threading.Lock()

# Engine families, for a bundle that wants more than the default web and news.
# A scientific or technical subject gets far more from crossref and openalex
# than from another news aggregator; a market question gets nothing from either.
ENGINE_GROUPS = {
    "web": "yandex",
    "news": "google news,bing news,duckduckgo news,reuters",
    "academic": "arxiv,crossref,openalex,semantic scholar",
}

GOOGLE_NEWS = "https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
BING_NEWS = "https://www.bing.com/news/search?q={q}&format=RSS"

MAX_GNEWS_RESOLUTIONS = int(os.environ.get("DETHROTTLED_GNEWS_RESOLVE", "3"))
# A cap on *attempts*, not successes. If Bing cannot resolve any headline,
# success-only accounting otherwise issues one lookup for every Google result.
MAX_GNEWS_LOOKUPS = int(os.environ.get("DETHROTTLED_GNEWS_LOOKUPS", "4"))

_GN_SUFFIX = re.compile(r"\s+-\s+[^-]{2,40}$")
_TAGS = re.compile(r"<[^>]+>")

# Browser-ish UA for the news RSS endpoints specifically; both serve degraded
# or empty feeds to obviously-automated agents. Article fetching still uses the
# identifiable USER_AGENT from fetch.py.
RSS_UA = ("Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/128.0 Safari/537.36")


def _domain(url: str) -> str:
    try:
        host = urlparse(url).netloc.lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


def _norm(**kw) -> dict:
    url = kw.get("url", "")
    return {
        "title": kw.get("title", ""),
        "url": url,
        "snippet": kw.get("snippet", ""),
        "content": kw.get("content", ""),
        "publishedDate": kw.get("published", ""),
        "engine": kw.get("engine", ""),
        "source": kw.get("source") or _domain(url),
    }


def _unwrap_bing(link: str) -> str:
    """Recover the publisher URL from a Bing News apiclick redirector."""
    try:
        params = parse_qs(urlparse(link).query)
        target = (params.get("url") or [""])[0]
        if target.startswith("http"):
            return target
    except Exception:
        pass
    return link


def searxng(query: str, *, max_items: int = 8, categories: str = "",
            engines: str = "", timeout: int = 40, cache=None,
            language=None, diagnostics=None, time_limit: float | None = None) -> list:
    started = time.monotonic()
    if not SEARXNG_URL:
        if diagnostics is not None:
            diagnostics.update(status="not_configured")
        return []
    max_items = max(1, min(max_items, SEARCH_MENU_LIMIT))
    engines = _rested(engines or DEFAULT_ENGINES, namespace="searxng")
    family = _load_health().get("family:ddg", {})
    if family.get("until", 0) > time.time():
        if cache is not None and "duckduckgo" in engines.split(","):
            hit = cache.get("search", "sx-single-page-v2", query, engines, categories, max_items,
                            language)
            if hit is not None:
                found = bounded_results([r for r in hit if constrained(query, r)], max_items,
                    primary_limit=SUPPLEMENT_SEARCH_LIMIT)
                if diagnostics is not None:
                    diagnostics.update(status="cached", upstream_status="cooldown", elapsed_ms=0,
                                       admitted_count=len(found), cooldown_until=family["until"])
                return found
        engines = ",".join(e for e in engines.split(",") if e.strip() != "duckduckgo")
    if not engines:
        if diagnostics is not None:
            diagnostics.update(status="cooldown", elapsed_ms=0)
        return []  # Empty engines would otherwise select SearXNG's defaults.
    if cache is not None:
        hit = cache.get("search", "sx-single-page-v2", query, engines, categories, max_items,
                        language)
        if hit is not None:
            if diagnostics is not None:
                diagnostics.update(status="cached", elapsed_ms=0,
                                   admitted_count=len(bounded_results(
                                       [r for r in hit if constrained(query, r)], max_items,
                    primary_limit=SUPPLEMENT_SEARCH_LIMIT)))
            return bounded_results([r for r in hit if constrained(query, r)], max_items,
                    primary_limit=SUPPLEMENT_SEARCH_LIMIT)

    params = {"q": query, "format": "json", "engines": engines,
              "pageno": 1, "language": language or "all", "safesearch": 0}
    if time_limit:
        # SearXNG drops engines that answer later than this, so one slow
        # engine cannot set the whole search's time.
        params["timeout_limit"] = time_limit
    # Never alongside named engines: SearXNG then adds every engine in the
    # category, which on 14 Nov 2026 put 50 undated Brave rows, Wikinews and
    # the failing Google News/Reuters scrapers into every news search.
    if categories and not engines:
        params["categories"] = categories
    # Worth as much as translating the query. A French query without it returns
    # 66 rows and 28 useful; with it, 108 and 57, and twice as many of them on
    # Moroccan domains.
    if language:
        params["language"] = language

    rows = []
    try:
        response = requests.get(SEARXNG_URL + "/search", params=params,
                                timeout=timeout, headers={"User-Agent": USER_AGENT})
        if response.status_code == 200:
            payload = response.json()
            errors = payload.get("unresponsive_engines") or []
            # An engine that missed the time cap WE set is slow this once, not
            # refusing us: report it as capped, never rest it. Resting it would
            # have switched DuckDuckGo News and Qwant off for 30 minutes after
            # a single slow answer (found in review, 14 Nov 2026).
            # SearXNG then suspends a timed-out engine for its ban_time_on_fail
            # (5 s) and reports "Suspended: timeout" meanwhile: the same event,
            # and it rested Qwant for 30 minutes on live 1.8.9.
            capped = sorted({entry[0] for entry in errors if time_limit and len(entry) > 1
                             and str(entry[1]).lower().removeprefix("suspended: ").strip()
                             == "timeout"})
            if diagnostics is not None:
                diagnostics.update(status="degraded" if errors else "ok", unresponsive=errors)
                if time_limit:
                    diagnostics.update(time_limit_seconds=time_limit, capped=capped)
            # Free engines block self-hosted instances routinely, and SearXNG
            # answers 200 with fewer results rather than failing. That is how
            # DuckDuckGo went from half this pool to nothing without anybody
            # noticing. Reported once per engine per process, because it is a
            # standing condition rather than an event.
            rested_after_caps = []
            if time_limit:
                with _CAP_LOCK:
                    for name in [e.strip() for e in engines.split(",") if e.strip()]:
                        if name not in capped:
                            _CAP_RUNS.pop(name, None)  # it answered (or refused outright)
                            continue
                        _CAP_RUNS[name] = _CAP_RUNS.get(name, 0) + 1
                        if _CAP_RUNS[name] >= CAP_STRIKES:
                            _CAP_RUNS.pop(name, None)
                            rested_after_caps.append(name)
                if diagnostics is not None and rested_after_caps:
                    diagnostics["rested_after_caps"] = rested_after_caps
            for entry in errors:
                name = entry[0] if entry else "?"
                reason = entry[1] if len(entry) > 1 else "unresponsive"
                if name in capped and name not in rested_after_caps:
                    continue
                if name in rested_after_caps:
                    reason = "missed the %gs cap %d times running" % (time_limit, CAP_STRIKES)
                _record_failure(name, reason, namespace="searxng")
                if name not in _DEAD_ENGINES:
                    _DEAD_ENGINES[name] = reason
                    print("  [dethrottled] engine %r is not answering: %s "
                          "(resting it for %d min)"
                          % (name, reason, _HEALTH_TTL // 60), flush=True)
            ranks = {}
            for item in payload.get("results") or []:
                if item.get("url"):
                    engine = item.get("engine", "searxng")
                    ranks[engine] = ranks.get(engine, 0) + 1
                    rows.append(dict(_norm(
                        title=item.get("title", ""), url=item["url"],
                        snippet=item.get("content", ""),
                        published=item.get("publishedDate") or "",
                        engine=engine), discovery=[{
                            "provider": "searxng:" + engine, "query": query,
                            "rank": ranks[engine], "page": 1}]))
        elif diagnostics is not None:
            diagnostics.update(status="http_" + str(response.status_code))
    except Exception as exc:
        rows = []
        if diagnostics is not None:
            diagnostics.update(status="failed", reason=adblock.error_reason(exc))

    rows = bounded_results([r for r in rows if constrained(query, r)], max_items,
                           primary_limit=SUPPLEMENT_SEARCH_LIMIT)
    if diagnostics is not None:
        diagnostics["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        diagnostics["admitted_count"] = len(rows)
    if cache is not None and rows:
        cache.put("search", "sx-single-page-v2", query, engines, categories, max_items,
                  language, value=rows)
    return rows


def bing_news(query: str, *, max_items: int = 8, timeout: int = 25, cache=None,
              diagnostics=None) -> list:
    max_items = max(1, min(max_items, SUPPLEMENT_SEARCH_LIMIT))
    if cache is not None:
        hit = cache.get("search", "bnews", query, max_items)
        if hit is not None:
            if diagnostics is not None:
                diagnostics.update(status="cached", count=len(hit[:max_items]))
            return hit[:max_items]
    rows = []
    try:
        response = requests.get(BING_NEWS.format(q=quote_plus(query)),
                                timeout=timeout, headers={"User-Agent": RSS_UA})
        if diagnostics is not None:
            diagnostics.update(status="ok" if response.status_code == 200 else
                               "http_" + str(response.status_code),
                               http_status=response.status_code)
        if response.status_code == 200:
            parsed_feed = feedparser.parse(response.content)
            if diagnostics is not None and not parsed_feed.version:
                diagnostics["status"] = "invalid_feed"
            if diagnostics is not None:
                diagnostics.update(feed_items=len(parsed_feed.entries), filtered=0)
            for entry in parsed_feed.entries:
                url = _unwrap_bing(entry.get("link", ""))
                title = entry.get("title", "")
                if (not url or not title or "bing.com" in _domain(url)
                        or not constrained(query, {"url": url})):
                    if diagnostics is not None:
                        diagnostics["filtered"] += 1
                    continue
                rows.append(_norm(
                    title=title, url=url,
                    snippet=_TAGS.sub(" ", entry.get("summary", ""))[:600],
                    published=entry.get("published", ""), engine="bing-news"))
                if len(rows) >= max_items:
                    break
    except Exception as exc:
        rows = []
        if diagnostics is not None:
            diagnostics.update(status="failed", reason=adblock.error_reason(exc))
    if cache is not None and rows:
        cache.put("search", "bnews", query, max_items, value=rows)
    if diagnostics is not None:
        diagnostics["count"] = len(rows)
    return rows


# ── Google News as a real engine, and Reuters through it ─────────────────────
#
# SearXNG's Google News engine scrapes google.com/wml/search, which answers 403
# from here, and its Reuters engine calls an API behind DataDome (401 to plain
# and impersonated clients alike, 14 Nov 2026). Google News RSS answers 200
# with dated items and publisher names; its links are encoded
# news.google.com/rss/articles/<id> tokens, which Google's own page decodes
# through one batchexecute call (about 0.1 s). `site:reuters.com` through the
# same feed returns Reuters-only stories: 100 items on each of three queries.
GNEWS_DECODE = int(os.environ.get("DETHROTTLED_GNEWS_DECODE", "6"))
# Which of these run for the news profile; empty turns both off.
NEWS_FEEDS = {name: site for name, site in (("google-news", ""), ("reuters", "reuters.com"))
              if name in {x.strip() for x in os.environ.get(
                  "DETHROTTLED_NEWS_FEEDS", "google-news,reuters").split(",")}}
_GN_ARTICLE = "https://news.google.com/rss/articles/"
_GN_BATCH = "https://news.google.com/_/DotsSplashUi/data/batchexecute"
_GN_ATTRS = re.compile(r'data-n-a-sg="([^"]+)"[^>]*?data-n-a-ts="([^"]+)"'
                       r'|data-n-a-ts="([^"]+)"[^>]*?data-n-a-sg="([^"]+)"')
_GN_RESULT = re.compile(r'\\?"garturlres\\?",\\?"([^"\\]+)')


def _gnews_decode_one(link: str, timeout: float, cache=None) -> str:
    """news.google.com/rss/articles/<id> -> publisher URL, or "" if it fails."""
    article = urlparse(link).path.rsplit("/", 1)[-1]
    if not article:
        return ""
    if cache is not None:
        hit = cache.get("search", "gnews-url", article, ttl=30 * 86400)
        if hit:
            return hit[0].get("url", "")
    try:
        page = requests.get(_GN_ARTICLE + article, timeout=timeout,
                            headers={"User-Agent": RSS_UA})
        found = _GN_ATTRS.search(page.text) if page.status_code == 200 else None
        if not found:
            return ""
        signature = found.group(1) or found.group(4)
        stamp = found.group(2) or found.group(3)
        request = [["Fbv4je", json.dumps([
            "garturlreq", [["X", "X", ["X", "X"], None, None, 1, 1, "US:en", None, 1,
                            None, None, None, None, None, 0, 1],
                           "X", "X", 1, [1, 1, 1], 1, 1, None, 0, 0, None, 0],
            article, int(stamp), signature])]]
        response = requests.post(
            _GN_BATCH, data={"f.req": json.dumps([request])}, timeout=timeout,
            headers={"User-Agent": RSS_UA,
                     "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"})
        match = _GN_RESULT.search(response.text) if response.status_code == 200 else None
        url = match.group(1) if match and match.group(1).startswith("http") else ""
    except Exception:
        return ""
    if cache is not None and url:
        cache.put("search", "gnews-url", article, value=[{"url": url}])
    return url


def google_news(query: str, *, max_items: int = 8, site: str = "", engine: str = "google-news",
                timeout: int = 15, cache=None, diagnostics=None) -> list:
    """Google News search with publisher URLs, dates and publisher names.

    `site` limits it to one publisher: Reuters is `site="reuters.com"`.
    """
    max_items = max(1, min(max_items, GNEWS_DECODE))
    feed_query = query + (" site:" + site if site else "")
    if cache is not None:
        hit = cache.get("search", engine, query, max_items)
        if hit is not None:
            if diagnostics is not None:
                diagnostics.update(status="cached", count=len(hit))
            return hit[:max_items]
    rows, started = [], time.monotonic()
    try:
        response = requests.get(GOOGLE_NEWS.format(q=quote_plus(feed_query)),
                                timeout=timeout, headers={"User-Agent": RSS_UA})
        if diagnostics is not None:
            diagnostics.update(status="ok" if response.status_code == 200 else
                               "http_" + str(response.status_code),
                               http_status=response.status_code)
        entries = (feedparser.parse(response.content).entries[:max_items * 2]
                   if response.status_code == 200 else [])
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(8, max(1, len(entries)))) as pool:
            urls = list(pool.map(lambda e: _gnews_decode_one(e.get("link", ""), 8, cache),
                                 entries))
        undecoded = landing = 0
        for entry, url in zip(entries, urls):
            publisher = (entry.get("source", {}) or {}).get("title", "")
            title = _GN_SUFFIX.sub("", entry.get("title", "")).strip()
            if not url:
                undecoded += 1
                continue
            if not title or not constrained(query, {"url": url}):
                continue
            from .engine_policy import landing_path
            if landing_path(url):
                landing += 1  # a front page is not a story, whatever its date
                continue
            row = _norm(title=title, url=url, published=entry.get("published", ""),
                        snippet=_TAGS.sub(" ", entry.get("summary", ""))[:600], engine=engine)
            if publisher:
                row["publisher"] = publisher
            rows.append(row)
            if len(rows) >= max_items:
                break
        if diagnostics is not None:
            diagnostics.update(undecoded=undecoded, landing_pages=landing,
                               elapsed_ms=round((time.monotonic() - started) * 1000))
    except Exception as exc:
        rows = []
        if diagnostics is not None:
            diagnostics.update(status="failed", reason=adblock.error_reason(exc))
    if cache is not None and rows:
        cache.put("search", engine, query, max_items, value=rows)
    if diagnostics is not None:
        diagnostics["count"] = len(rows)
    return rows


def google_news_headlines(query: str, *, max_items: int = 8, timeout: int = 25,
                          cache=None) -> list:
    """Headlines only. Links are unusable; see the module docstring."""
    max_items = max(1, min(max_items, SUPPLEMENT_SEARCH_LIMIT))
    if cache is not None:
        hit = cache.get("search", "gnews", query, max_items)
        if hit is not None:
            return hit[:max_items]
    rows = []
    try:
        response = requests.get(GOOGLE_NEWS.format(q=quote_plus(query)),
                                timeout=timeout, headers={"User-Agent": RSS_UA})
        if response.status_code == 200:
            for entry in feedparser.parse(response.content).entries[:max_items]:
                title = entry.get("title", "")
                if not title:
                    continue
                publisher = (entry.get("source", {}) or {}).get("title", "")
                match = _GN_SUFFIX.search(title)
                if match and not publisher:
                    publisher = match.group(0).lstrip(" -").strip()
                title = _GN_SUFFIX.sub("", title).strip()
                rows.append({"title": title, "publisher": publisher,
                             "published": entry.get("published", "")})
    except Exception:
        rows = []
    if cache is not None and rows:
        cache.put("search", "gnews", query, max_items, value=rows)
    return rows


def _title_key(text: str) -> str:
    words = [w for w in re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).split()
             if len(w) > 2]
    return " ".join(words[:8])


# Domains the free sources surface constantly that carry no supply-chain
# information: portfolio aggregators, stock-tip mills, and outright accidents
# (incometax.gov.in matched an early run on generic vocabulary alone).
JUNK_DOMAINS = {
    "incometax.gov.in", "247wallst.com", "fool.com", "investorplace.com",
    "zacks.com", "benzinga.com", "marketbeat.com", "tipranks.com",
    "simplywall.st", "stocktwits.com", "insidermonkey.com", "gurufocus.com",
    "barchart.com", "investing.com", "tradingview.com",
}


def rank(rows: list, prefer: set | None = None) -> list:
    """Order results so good publishers survive truncation.

    Free sources skew hard toward syndication: one measured pool came back 52
    secondary to 4 reputable, dominated by a single financial-news aggregator
    mirroring everyone else. That matters whenever you care WHO said something
    rather than merely that it was said -- an aggregator-heavy pool is a pool
    of echoes, and an echo cannot be cited.

    Ranking here is a cheap counterweight: preferred domains first, junk last,
    original order preserved within each band. Both lists are yours to supply;
    see JUNK_DOMAINS for the only opinion shipped by default, and why.
    """
    prefer = {d.lower() for d in (prefer or set())}

    def band(row):
        domain = _domain(row.get("url", ""))
        if domain in JUNK_DOMAINS:
            return 2
        if domain in prefer or any(domain.endswith("." + p) for p in prefer):
            return 0
        return 1

    return [row for _b, row in sorted(
        ((band(r), r) for r in rows), key=lambda pair: pair[0])]


# How many reputable domains to sweep when the pool comes back thin, and the
# share below which the sweep fires. Kept small on purpose: every sweep query
# is another hit on scraped SERP engines, and those CAPTCHA out under load.
SWEEP_DOMAINS = int(os.environ.get("DETHROTTLED_SWEEP_DOMAINS", "4"))
SWEEP_THRESHOLD = float(os.environ.get("DETHROTTLED_SWEEP_THRESHOLD", "0.35"))


def reputable_sweep(query: str, domains: list, *, max_per_domain: int = 3,
                    cache=None) -> list:
    """Ask specific trusted publishers directly, with `site:` scoping.

    This exists because of a measured failure, not a hunch. Free sources find
    the right stories but usually surface them through syndication, so a pool
    that looks healthy by row count can contain almost nothing citable.

    Fixing the attribution instead was tried first and does not work: of eight
    blocked syndicator pages, ZERO declared a canonical URL pointing back at
    the original. They self-canonicalise and present the content as their own,
    so there is nothing to follow.

    So the pool has to change rather than the labelling. `site:`-scoped SearXNG
    queries against known-good publishers returned 18 on-target results where
    Bing News RSS managed 3.
    """
    rows = []
    for domain in domains[:SWEEP_DOMAINS]:
        try:
            found = searxng("%s site:%s" % (query, domain),
                            max_items=max_per_domain, cache=cache)
        except Exception:
            continue
        for row in found:
            # site: is a hint, not a guarantee -- engines honour it loosely.
            if _domain(row.get("url", "")).endswith(domain):
                rows.append(row)
    return rows


# ── general web search ───────────────────────────────────────────────────────
#
# Added because the original three sources were two news feeds and an optional
# SearXNG, which means a reference question ("okapi bm25 ranking function")
# returned whatever a news site happened to publish about the subject. A news
# feed is a bad way to answer a question that is not news.
#
# DuckDuckGo is read two ways: a TLS request to DDG Lite (tls_search), then
# the private browser worker (browser_search). Until 1.9.0 a third route, the
# `ddgs` library, read the same DuckDuckGo through another impersonation stack
# (primp); it was removed for lack of measured value (no ddgs result in live
# 1.8.11 traffic; web-bench browser-settings-ab DESIGN-1.8.12), along with
# DETHROTTLED_WEB_ENGINES, which selected its other scrapers.

WEB_TIMEOUT = int(os.environ.get("DETHROTTLED_WEB_TIMEOUT", "20"))
BROWSER_SEARCH_URL = os.environ.get("DETHROTTLED_BROWSER_SEARCH_URL", "").rstrip("/")
DRIVE_SESSION_TTL = int(os.environ.get("DETHROTTLED_DRIVE_SESSION_TTL", "1800"))
DRIVE_MAX_SESSIONS = int(os.environ.get("DETHROTTLED_DRIVE_MAX_SESSIONS", "8"))

# The actions the private browser worker will perform. The worker is the
# enforcer and owns the same list in its service.py; this copy exists so the
# API can advertise the capability without a live round-trip to a status route.
# A caller reading /v2/capabilities gets the truth whether or not the worker is
# answering at that instant.
DRIVE_ACTIONS = (
    "read_state", "scroll", "expand_details", "settle",
    "download", "network", "checkpoint", "tabs", "switch_tab", "history",
    "goto", "click", "fill", "type", "press", "select", "check", "uncheck", "hover",
    "wait", "wait_for", "text", "html", "attr", "count", "snapshot", "url", "title",
)


class BrowserWorkerError(RuntimeError):
    """The private browser worker refused or could not be reached.

    Carries the worker's own HTTP status so the API can pass a 4xx back to the
    caller unchanged instead of laundering every worker refusal into a 502.
    """

    def __init__(self, status: int | None, detail):
        self.status = status
        self.detail = detail if detail is not None else "browser worker error"
        super().__init__("browser worker refused (%s): %s" % (status, self.detail))
# The three discovery sources wait on unrelated network services. Reuse a
# bounded pool across API requests instead of creating three new threads per
# call; consume futures in the original source order to preserve ranking and
# deduplication semantics.
_SOURCE_POOL = ThreadPoolExecutor(max_workers=12, thread_name_prefix="search-source")


def browser_search(query: str, *, max_items: int = 8, cache=None,
                   diagnostics: dict | None = None, engines=None) -> list:
    """Use the private Compose browser worker for validated web discovery.

    A failed, overloaded, or absent worker returns no rows; SearXNG and the
    news sources still carry the request. Document reading remains in the
    normal Dethrottled fetch pipeline.
    """
    max_items = max(1, min(max_items, PRIMARY_SEARCH_LIMIT))
    if not BROWSER_SEARCH_URL:
        if diagnostics is not None:
            diagnostics.update(status="not_configured", attempts=[])
        return []
    if diagnostics is not None:
        diagnostics["browser_count"] = 0
    cache_namespace = ("browser-compact-v1" if not engines
                       else "browser-%s-v1" % "-".join(engines))
    if cache is not None:
        hit = cache.get("search", cache_namespace, query, max_items)
        if hit is not None:
            found = bounded_results([r for r in hit if constrained(query, r)], max_items)
            if diagnostics is not None:
                diagnostics.update(status="cached", attempts=[], count=len(found),
                                   browser_count=len(found))
            return found
    started = time.monotonic()
    try:
        response = requests.post(BROWSER_SEARCH_URL + "/search",
                                 json={"query": query, "limit": max_items,
                                       **({"engines": list(engines)} if engines else {})},
                                 timeout=18)
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("browser response is not an object")
        detail = payload.get("detail") if isinstance(payload.get("detail"), dict) else {}
        if diagnostics is not None:
            diagnostics.update(status="ok" if response.ok else "http_" + str(response.status_code),
                               attempts=payload.get("attempts") or detail.get("attempts") or [],
                               elapsed_ms=int(1000 * float(payload.get("service_s")
                                   or detail.get("service_s") or time.monotonic() - started)),
                               queue_ms=int(1000 * float(payload.get("queue_s")
                                   or detail.get("queue_s") or 0)))
            if detail.get("reason"):
                diagnostics["reason"] = str(detail["reason"])[:200]
        response.raise_for_status()
        if not payload.get("ok"):
            return []
        if payload.get("constraint_outcome") == "no_matching_candidates":
            if diagnostics is not None:
                diagnostics.update(status="no_matching_candidates", count=0, browser_count=0)
            return []
        rows, dropped = [], {"invalid_url": 0, "short_title_or_snippet": 0}
        for item in payload.get("results", []):
            url = str(item.get("url") or "")
            parsed = urlparse(url)
            title = str(item.get("title") or "").strip()
            snippet = str(item.get("snippet") or "").strip()
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                dropped["invalid_url"] += 1
                continue
            if len(title) < 10 or len(snippet) < 25:
                dropped["short_title_or_snippet"] += 1
                continue
            row = _norm(title=title, url=url, snippet=snippet,
                        engine="web-browser-" + str(item.get("engine")
                            or payload.get("engine") or "unknown"))
            if item.get("destination") in {"redirect", "direct"}:
                row["destination"] = {"method": item["destination"], "inferred": False}
            rows.append(row)
        kept = [r for r in rows if constrained(query, r)]
        found = bounded_results(kept, max_items)
        if diagnostics is not None:
            diagnostics.update(count=len(found), browser_count=len(found))
            if engines:
                # Stage counts after the worker: what the API dropped and why.
                diagnostics["api_stages"] = {
                    "received": len(payload.get("results", [])), **dropped,
                    "constrained_out": len(rows) - len(kept),
                    "bounded_out": len(kept) - len(found), "delivered": len(found)}
        if cache is not None and rows:
            cache.put("search", cache_namespace, query, max_items, value=rows)
        return found
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        if diagnostics is not None and "status" not in diagnostics:
            diagnostics.update(status=type(exc).__name__, attempts=[])
        return []


def browser_drive(payload: dict, *, timeout: int | None = None) -> dict:
    """Drive the private browser worker: navigate, click, fill, read.

    The worker owns the one warm, headed, stealth browser. This hands a bounded
    scripted sequence to it and returns the worker's own step-by-step report.

    Deliberately different from browser_search(): that path treats the worker
    as an optional discovery source and degrades to no rows when it is absent.
    This one is a request to *do work*, so an absent or failing worker is a
    raised error, not an empty result. A caller asking a browser to click
    something must never be told "ok, nothing happened".
    """
    if not BROWSER_SEARCH_URL:
        raise BrowserWorkerError(None, "browser worker not configured "
                                 "(DETHROTTLED_BROWSER_SEARCH_URL is unset)")
    try:
        if timeout is None:
            timeout = max(90, int(payload.get("timeout_ms", 45000) / 1000) + 15)
        options = {}
        if os.getenv("DETHROTTLED_DNB", "0") == "1":
            from .access import CLAIMS
            from .delegation import sign
            claims = CLAIMS.get()
            if claims:
                payload = dict(payload, public_only=True)
            public = payload.get("public_only",False)
            timeout = max(timeout, payload.get("timeout_ms",45000)/1000 + 20)
            options["headers"] = {"X-DNB-Delegation":sign(payload,
                owner=claims["namespace"] if claims else None,
                session=payload.get("session", ""),
                scope="public-drive" if public else "local-drive",public_only=public,
                allowed_hosts=payload.get("allowed_hosts",[]),
                operation=payload.get("operation_id", ""),path="/drive")}
        response = requests.post(BROWSER_SEARCH_URL + "/drive",
                                 json=payload, timeout=timeout, **options)
    except requests.RequestException as exc:
        raise BrowserWorkerError(None, "browser worker unreachable: %s" % exc) from exc
    if response.status_code >= 400:
        detail = None
        try:
            body = response.json()
            detail = body.get("detail") if isinstance(body, dict) else body
        except ValueError:
            detail = response.text[:300]
        raise BrowserWorkerError(response.status_code, detail)
    out = response.json()
    if not isinstance(out, dict):
        raise BrowserWorkerError(None, "browser worker response is not an object")
    return out


# Front doors to the same (mostly Bing) index after DuckDuckGo, each called
# directly with its own pacing and rest (discovery.door_search).
SUPPLEMENT_WAIT_SECONDS = float(os.environ.get("DETHROTTLED_SUPPLEMENT_WAIT", "1.0"))
YANDEX_SEARXNG_SECONDS = 2.0
# Mwmbl's API is slower than the other supplements: from the live server on 25
# Nov 2026 it answered in a median 1.9 s (0.7-4.2 s), within 1.0 s only 2 times
# in 10, so the shared wait dropped it from most searches. 2.5 s takes in 7-8 of
# 10, at the cost of up to 1.5 s more when Mwmbl is slow.
MWMBL_WAIT_SECONDS = float(os.environ.get("DETHROTTLED_MWMBL_WAIT", "2.5"))
SUPPLEMENT_EVERY = int(os.environ.get("DETHROTTLED_SUPPLEMENT_EVERY", "3"))
FAST_GRACE_SECONDS = float(os.environ.get("DETHROTTLED_FAST_GRACE", "0.3"))
# How long a search waits on the web chain once a supplement has rows. The
# chain's last links are the onion doors, whose deadline is 45 s; with Yandex or
# Mwmbl already answered, a search sat for all of it (47 s, Bert, 1.11.1). 20 s
# takes in every door before Tor and DuckDuckGo's onion (2.5-10 s measured 25
# Nov 2026); Brave's onion (22-35 s) then counts only when nothing else
# answered. The chain keeps running and caches what it finds. 0: wait in full.
CHAIN_PATIENCE_SECONDS = float(os.environ.get("DETHROTTLED_CHAIN_PATIENCE", "20"))
INDEX_DOORS = tuple(d.strip() for d in os.environ.get(
    "DETHROTTLED_INDEX_DOORS", "yahoo,bing").split(",") if d.strip() in {"bing", "yahoo"})
GOOGLE_LAST_RESORT = os.environ.get("DETHROTTLED_GOOGLE_LAST_RESORT", "1") == "1"


def _await_chain(task, tasks, started):
    """The web chain's rows, or FuturesTimeout once it has taken longer than
    CHAIN_PATIENCE_SECONDS and another engine already has rows to return."""
    others = [t for name, t in tasks.items() if name != "web"]
    while True:
        try:
            return task.result(timeout=0.2)
        except FuturesTimeout:
            if time.time() - started < CHAIN_PATIENCE_SECONDS:
                continue
            if any(t.done() and t.exception() is None and t.result() for t in others):
                raise


def _snapshot(value, tries=5):
    import copy
    for _ in range(tries):
        try:
            return copy.deepcopy(value)
        except RuntimeError:  # changed size while copied: the chain is still writing
            time.sleep(0.01)
    return {"status": "capped"}


def _beyond_ddg(query, *, max_items, cache, report, doors=True, google=True) -> list:
    """Yahoo and Bing, then the onion doors over Tor, then (sparingly) Google.

    Reached only when DuckDuckGo gave nothing usable. A door whose page only
    echoes the first query word is Bing's decoy answer to a suspected bot: it
    is rested like a refusal and the next door is asked.
    """
    from .discovery import door_search, rest_door
    tried = report.setdefault("doors", [])
    for name in INDEX_DOORS if doors else ():
        attempt = {}
        rows = door_search(name, query, max_items=max_items, cache=cache, diagnostics=attempt)
        if (rows and len(rows) >= _DECOY_MIN_RESULTS
                and bucket_coherence(rows, query) < _DECOY_LOW):
            attempt.update(status="decoy", count=0, refusal=True)
            attempt.pop("candidates", None)  # a decoy page's URLs are not trusted
            rest_door(name)
            rows = []
        tried.append(attempt)
        if rows:
            report.update(status="ok", count=len(rows), door=name)
            return rows[:max_items]
    from . import tor
    if google and tor.enabled():
        # Every door from this server's address has refused: the same search
        # from other addresses, through DuckDuckGo's onion and then Brave's
        # (see tor.py). Before Google, whose browser reads are throttled after
        # a few queries.
        attempts: list = []
        rows = tor.search(query, max_items=max_items, cache=cache, attempts=attempts)
        answered = next((a for a in attempts if a.get("status") in {"ok", "cached"}), None)
        hidden = [item for a in attempts for item in a.pop("unresolved_items", [])]
        if (rows and len(rows) >= _DECOY_MIN_RESULTS
                and bucket_coherence(rows, query) < _DECOY_LOW):
            answered.update(status="decoy", count=0)
            rows, hidden = [], []
        if hidden:
            report.setdefault("unresolved", []).extend(hidden)
        tried.extend(attempts)
        if rows:
            report.update(status="ok", count=len(rows), door=answered["engine"])
            return rows[:max_items]
    if google and GOOGLE_LAST_RESORT and BROWSER_SEARCH_URL:
        google = {}
        rows = browser_search(query, max_items=max_items, cache=cache,
                              diagnostics=google, engines=["google"])
        google_attempt = next((a for a in google.get("attempts", [])
                               if isinstance(a, dict) and a.get("engine") == "google"), {})
        stages = google_attempt.get("google")
        if google_attempt.get("unresolved"):
            report.setdefault("unresolved", []).extend(google_attempt["unresolved"])
        tried.append({"engine": "browser-google", "status": google.get("status"),
                      "count": len(rows), "elapsed_ms": google.get("elapsed_ms"),
                      **({"stages": stages} if stages else {}),
                      **({"api_stages": google["api_stages"]} if google.get("api_stages") else {})})
        if rows:
            report.update(status="ok", count=len(rows), door="google")
            return rows
    return []


def _acquire_web(query: str, *, max_items: int = 8, cache=None,
               engines=None, diagnostics: dict | None = None) -> list:
    """General web results, keyless, via whichever engines still answer.

    Each engine is rested by the same health machinery the SearXNG engines
    use: one that refuses is skipped for half an hour and then retried, so a
    block costs one request per engine per half hour rather than one per
    search.

    DDG Lite over TLS first (when DETHROTTLED_CHEAP_DISCOVERY=1), then the
    browser worker. Profile orchestration still retains results from other
    sources when both come back empty.
    """
    max_items = max(1, min(max_items, PRIMARY_SEARCH_LIMIT))
    # Only DuckDuckGo is read here since 1.9.0 (see above); other engine
    # names have no reader and return nothing.
    if engines in (None, ["duckduckgo"]):
        cheap = []
        if os.environ.get("DETHROTTLED_CHEAP_DISCOVERY", "0") == "1":
            direct = {}
            cheap = tls_search(query, max_items=max_items, cache=cache,
                               diagnostics=direct, worker=BROWSER_SEARCH_URL)
            if diagnostics is not None:
                diagnostics["direct"] = direct
            if cheap:
                if diagnostics is not None:
                    diagnostics.update(status=direct.get("status"), attempts=[])
                return cheap[:max_items]
            if direct.get("status") == "no_matching_candidates":
                if diagnostics is not None:
                    diagnostics.update(status="no_matching_candidates", attempts=[])
                return []
            # DuckDuckGo refused or answered thinly: the other doors to the
            # same index before the (slow) browser.
            report = diagnostics if diagnostics is not None else {}
            others = _beyond_ddg(query, max_items=max_items, cache=cache, report=report,
                                 google=False)
            if others:
                report["attempts"] = []
                return others
            if _ddg_retry_after(direct):
                report.update(status="retry_after", attempts=[])
                return _beyond_ddg(query, max_items=max_items, cache=cache, report=report,
                                   doors=False)
        browser_report = diagnostics if diagnostics is not None else {}
        found = browser_search(query, max_items=max_items, cache=cache,
                               diagnostics=browser_report)
        if browser_report.get("status") == "no_matching_candidates":
            return []
        if not found and not cheap:
            others = _beyond_ddg(query, max_items=max_items, cache=cache, report=browser_report,
                                 doors=not browser_report.get("doors"))
            if others:
                return others
        if not found and any(_ddg_retry_after(a) for a in browser_report.get("attempts", [])):
            return []
        merged, seen = [], {}
        for row in [*cheap, *found]:
            key = url_key(row.get("url", ""))
            if key and key in seen:
                merge_into(seen[key], row)
            elif key:
                seen[key] = dict(row)
                merged.append(seen[key])
        if merged:
            return bounded_results(merged, max_items)
    return []


def web_search(query: str, *, max_items: int = 8, cache=None,
               engines=None, diagnostics: dict | None = None) -> list:
    report = diagnostics if diagnostics is not None else {}
    family_only = engines is None or engines == ["duckduckgo"]
    recovering = False
    if family_only:
        admitted, recovering, state = _ddg_admit()
        if not admitted:
            status = "recovery_in_progress" if state.get("recovering") else "cooldown"
            report.update(status=status, count=0, family="ddg", cooldown_until=state.get("until"))
            if cache is not None:
                maximum = max(1, min(max_items, PRIMARY_SEARCH_LIMIT))
                keys = [("search", "web", "duckduckgo", query, maximum)]
                if engines is None:
                    keys.insert(0, ("search", "browser-compact-v1", query, maximum))
                    if os.environ.get("DETHROTTLED_CHEAP_DISCOVERY", "0") == "1":
                        keys.insert(0, ("search", "tls-ddg-lite", query, maximum))
                for key in keys:
                    hit = cache.get(*key)
                    if hit is not None:
                        found = bounded_results([r for r in hit if constrained(query, r)], maximum)
                        report.update(status="cached", upstream_status=status, count=len(found))
                        return found
            if engines is None:
                # DuckDuckGo is cooling down; the other doors are not.
                others = _beyond_ddg(query, max_items=max(1, min(max_items, PRIMARY_SEARCH_LIMIT)),
                                     cache=cache, report=report)
                if others:
                    report["families"] = sorted({result_family(r) for r in others})
                    return others
            return []
    rows = []
    try:
        rows = _acquire_web(query, max_items=max_items, cache=cache,
                            engines=engines, diagnostics=report)
    finally:
        if family_only:
            _ddg_finish(rows, report, recovering)
    if report.get("attempts") or str(report.get("status", "")).startswith("http_"):
        report["browser_status"] = report.get("status")
    direct = report.get("direct", {})
    refused = (direct.get("refusal") or direct.get("http_status") in {202, 429}
               or any(a.get("status") in {202, 429} or a.get("reason") == "challenge_page"
                      for a in report.get("attempts", [])))
    if rows:
        report["status"] = "cached" if report.get("status") == "cached" else "ok"
    elif refused:
        # An empty library fallback does not prove a genuinely empty query when
        # another DDG route returned a challenge. Preserve its failed attempts.
        if report.get("status") in {None, "ok", "cached", "no_results", "not_configured"}:
            report["status"] = "unavailable"
        report.setdefault("upstream_status", "unavailable")
    elif report.get("status") in {"no_results", "no_matching_candidates"}:
        pass  # an engine answered and nothing matched: genuinely empty
    elif report.get("status") in {"ok", "cached"}:
        report["status"] = "indeterminate"
    else:
        report.setdefault("status", "unavailable")
    report["count"] = len(rows)
    report["families"] = sorted({result_family(r) for r in rows})
    return rows


def _recover_destinations(merged: list, report: dict) -> list:
    """Destinations for results an engine listed without one, from rows in hand.

    `report["unresolved"]` holds them (Google's throttled /goto links, and
    Brave's onion results that showed no address). The pool is only what
    this search already collected and trusts: rows that survived decoy
    filtering, plus rows a direct door rejected as off-topic (never a decoy
    door's). No extra request is made. A match joins an
    existing row as another discovery, or becomes a row labelled as an
    inferred destination; the rest are returned for meta["unresolved"].
    """
    items = report.get("unresolved") or []
    if not items:
        return []
    candidates = [row for attempt in report.get("doors", [])
                  if isinstance(attempt, dict) and attempt.get("status") != "decoy"
                  for row in attempt.get("candidates", [])]
    by_key = {url_key(row.get("url", "")): row for row in merged}
    left = []
    for item in items:
        match = match_destination(item, merged + candidates)
        if match is None:
            left.append({key: item.get(key) for key in
                         ("rank", "title", "snippet", "domain", "engine", "reason")})
            continue
        source = match.get("engine") or "unknown"
        provider = item.get("engine", "google")
        entry = {"provider": provider, "rank": item.get("rank"),
                 "destination": {"method": "cross_engine_match", "inferred": True,
                                 "matched_from": source}}
        existing = by_key.get(url_key(match["url"]))
        if existing is not None:
            existing.setdefault("discovery", []).append(entry)
            continue
        row = _norm(title=item.get("title", ""), url=match["url"],
                    snippet=item.get("snippet", ""),
                    engine="web-browser-google" if provider == "google" else "web-" + provider)
        row.update(discovery=[entry], destination=entry["destination"],
                   upstream_rank=item.get("rank"))
        by_key[url_key(match["url"])] = row
        merged.append(row)
    return left


def _blend_news(rows: list) -> list:
    """Give explicit news searches web context and two independent news slots.

    Browser web results otherwise fill the whole short result window before
    the news sources are reached. Preserve each source's ranking and the full
    result pool; only interleave their existing rows. If a source is empty,
    the other sources fill its slots.
    """
    web, bing, other_news = deque(), deque(), deque()
    for row in rows:
        engine = row.get("engine", "")
        if engine.startswith("web-"):
            web.append(row)
        elif engine == "bing-news":
            bing.append(row)
        else:
            other_news.append(row)
    mixed = []
    while web or bing or other_news:
        for source in (web, bing, other_news):
            if source:
                mixed.append(source.popleft())
    return mixed


def search(query: str, *, max_items: int = SEARCH_MENU_LIMIT, categories: str = "",
           cache=None, log_fn=None, prefer_domains=None, language=None,
           profile="web", engines="") -> tuple:
    """Query every free source and merge. Returns (rows, meta)."""
    max_items = max(1, min(max_items, SEARCH_MENU_LIMIT))
    started = time.time()
    sources = set(x.strip() for x in engines.split(",") if x.strip()) if engines else set(
        SOURCE_PROFILES.get(categories or profile, SOURCE_PROFILES["balanced"]))
    seen, merged, per_source, dedupe_counts = {}, [], {}, {}

    def add(rows, tag):
        added = 0
        for position, row in enumerate(rows, 1):
            url = row.get("url", "")
            if not constrained(query, row):
                continue
            # Canonical, so one article is one row whatever query string or
            # mobile host it arrived under.
            key = url_key(url)
            if not key:
                continue
            row = dict(row)
            signals.resolve_relative_date(row)
            provenance = [dict(entry) for entry in row.get(
                "discovery", [{"provider": tag, "query": query}])]
            if tag == "web":
                for entry in provenance:
                    if entry.get("provider") == "web":
                        entry.setdefault("rank", position)
            row.setdefault("upstream_rank", next(
                (entry["rank"] for entry in provenance if entry.get("rank")), position))
            row["discovery"] = provenance
            if key in seen:
                # Keep the first row's place, but not at the cost of what the
                # duplicate carries: a SearXNG copy often has the date the DDG
                # copy lacks.
                merge_into(seen[key], row)
                dedupe_counts["same_url"] = dedupe_counts.get("same_url", 0) + 1
                continue
            # Titles alone cannot prove syndication. Preserve independent URLs;
            # research deduplicates mirrors using the actual extracted content.
            seen[key] = row
            merged.append(row)
            added += 1
        if isinstance(per_source.get(tag, 0), int):  # not "failed" or "capped"
            per_source[tag] = per_source.get(tag, 0) + added

    browser_diagnostics = {}
    tasks = {}
    source_reports = {"web": browser_diagnostics, "searxng": {}, "specialist": {},
                      "supplements": {}}
    if "web" in sources:
        tasks["web"] = _SOURCE_POOL.submit(
            web_search, query, max_items=min(max_items, PRIMARY_SEARCH_LIMIT), cache=cache,
            diagnostics=browser_diagnostics)
    # Separate engine calls preserve each provider's original order/rank.
    # Exactly one first page; SearXNG engines do not accept a result-count hint.
    if "yandex" in sources:
        report = source_reports["supplements"].setdefault("yandex", {})
        # A time cap, so one slow answer counts as "capped" rather than a
        # refusal. Without it SearXNG's own 3 s timeout was recorded as Yandex
        # refusing, and each one rested Yandex for 30 minutes: 15 times on live
        # 1.9.6-1.9.7 (25 Nov 2026) while it answered in 0.6-1.1 s when asked.
        # CAP_STRIKES misses in a row still rest it.
        tasks["yandex"] = _SOURCE_POOL.submit(
            searxng, query, max_items=SUPPLEMENT_SEARCH_LIMIT, engines="yandex",
            cache=cache, language=language, timeout=8, diagnostics=report,
            time_limit=YANDEX_SEARXNG_SECONDS)
    # Keyless direct supplements: Mwmbl's API, and Bing or Yahoo when asked for
    # by name (otherwise they are the web chain's fallback doors).
    from .discovery import door_search, mwmbl_search
    if "mwmbl" in sources:
        report = source_reports["supplements"].setdefault("mwmbl", {})
        tasks["mwmbl"] = _SOURCE_POOL.submit(
            mwmbl_search, query, max_items=SUPPLEMENT_SEARCH_LIMIT, cache=cache,
            diagnostics=report)
    def door_supplement(door, report):
        # The whole first page: its rows lend dates to DDG's copies of the
        # same URLs (DDG Lite snippets carry none); at most three novel rows
        # join the menu. Named as a supplement, not a web-chain answer.
        rows = door_search(door, query, max_items=PRIMARY_SEARCH_LIMIT, cache=cache,
                           diagnostics=report)
        if len(rows) >= _DECOY_MIN_RESULTS and bucket_coherence(rows, query) < _DECOY_LOW:
            # A page that only echoes the first query word is the engine's
            # answer to a suspected bot: no dates, no rows, rest the door.
            from .discovery import rest_door
            report.update(status="decoy", count=0, refusal=True)
            report.pop("candidates", None)
            rest_door(door)
            rows = []
        if (not rows and door == "yahoo" and report.get("refusal")
                and "bing" not in doors):
            # Yahoo refused during this search (a 500 comes back in about half
            # a second): ask Bing for the dates now, not only once Yahoo rests.
            return door_supplement("bing", source_reports["supplements"].setdefault("bing", {}))
        return [dict(row, engine=door) for row in rows]
    doors = [door for door in ("bing", "yahoo") if door in sources]
    from .discovery import door_resting
    if "yahoo" in doors and "bing" not in doors and door_resting("yahoo"):
        # Yahoo is the date source beside DDG; while it rests (it refuses this
        # server for half an hour at a time) Bing's dated snippets stand in.
        doors.append("bing")
    for door in doors:
        report = source_reports["supplements"].setdefault(door, {})
        tasks[door] = _SOURCE_POOL.submit(door_supplement, door, report)
    if "news" in sources:
        source_reports["bing-news"] = {}
        tasks["bing-news"] = _SOURCE_POOL.submit(
            bing_news, query, max_items=min(max_items, SUPPLEMENT_SEARCH_LIMIT), cache=cache,
            diagnostics=source_reports["bing-news"])
        tasks["searxng"] = _SOURCE_POOL.submit(
            searxng, query, max_items=SEARCH_MENU_LIMIT, categories="news",
            cache=cache, language=language, timeout=8, diagnostics=source_reports["searxng"],
            time_limit=NEWS_SEARXNG_SECONDS)
        for name, site in NEWS_FEEDS.items():
            source_reports[name] = {}
            tasks[name] = _SOURCE_POOL.submit(
                google_news, query, max_items=SUPPLEMENT_SEARCH_LIMIT, site=site, engine=name,
                cache=cache, diagnostics=source_reports[name])
    specialists = [e for e in ("crossref", "openalex", "arxiv") if e in sources]
    if specialists:
        tasks["specialist"] = _SOURCE_POOL.submit(
            searxng, query, max_items=SEARCH_MENU_LIMIT, engines=",".join(specialists),
            cache=cache, language=language, timeout=8, diagnostics=source_reports["specialist"])
    source_reports["providers"] = {}
    for provider in providers.NAMES:
        if provider in sources:
            report = source_reports["providers"].setdefault(provider, {})
            tasks[provider] = _SOURCE_POOL.submit(
                providers.search, provider, query, min(max_items, SUPPLEMENT_SEARCH_LIMIT), report)
    completed = {}
    supplement_names = {"yandex", "mwmbl", "bing", "yahoo"}
    wait_until = None
    for name, task in sorted(tasks.items(), key=lambda item: item[0] in supplement_names):
        try:
            if name in supplement_names and profile != "thorough":
                # The web chain is waited for in full; supplements only until
                # SUPPLEMENT_WAIT_SECONDS after the search began (fast: not at
                # all once the chain has answered). 2 of 8 measured searches
                # waited 0.4-0.6 s on one slow supplement (18 Nov 2026).
                # fast waits FAST_GRACE_SECONDS past the chain's answer: Yahoo
                # (its dates) landed 50-440 ms after DDG on 6 of 8 queries, so
                # with no grace its dates came and went (Nyx: 7/8 vs 0/8).
                if wait_until is None:
                    if profile == "fast" and completed.get("web"):
                        wait_until = time.time() + FAST_GRACE_SECONDS
                    else:
                        wait_until = max(started + SUPPLEMENT_WAIT_SECONDS, time.time())
                until = wait_until
                if name == "mwmbl" and profile != "fast":
                    until = max(until, started + MWMBL_WAIT_SECONDS)
                completed[name] = task.result(timeout=max(0.01, until - time.time()))
            elif name == "web" and profile != "thorough" and CHAIN_PATIENCE_SECONDS > 0:
                completed[name] = _await_chain(task, tasks, started)
            else:
                completed[name] = task.result()
        except FuturesTimeout:
            completed[name] = []
            per_source[name] = "capped"
            source_reports["supplements"].get(name, {}).update(status="capped")
            if name == "web":
                # The chain thread is still writing its diagnostics; answer
                # with a copy, so the response cannot change while it is sent.
                browser_diagnostics = _snapshot(browser_diagnostics)
                browser_diagnostics.update(
                    status="capped", capped_after_seconds=round(time.time() - started, 1),
                    note="The web chain had not answered when other engines had; their "
                         "results are returned now and the chain finishes in the background.")
                source_reports["web"] = browser_diagnostics
        except Exception as exc:
            completed[name] = []
            per_source[name] = "failed"
            report = source_reports.get(name)
            if report is None:
                report = source_reports["supplements"].get(name)
            if report is None:
                report = source_reports["providers"].get(name)
            if report is not None:
                report.update(status="failed", reason=adblock.error_reason(exc))
    # News first for the news profile, in engine-policy order (see
    # engine_policy.py): DuckDuckGo News, Qwant News and Bing's RSS carry dates,
    # and entering after DuckDuckGo web they were cut by the limit (7 dated
    # results in 158 over 20 news queries, 14 Nov 2026).
    news_policy = None
    if "news" in sources:
        from . import engine_policy
        news_sources = ("searxng", "bing-news", "google-news", "reuters")
        tagged = {id(row): name for name in news_sources for row in completed.get(name, [])}
        news_rows = [row for name in news_sources for row in completed.get(name, [])]
        engine_policy.observe("news", news_rows)
        ordered, news_policy = engine_policy.order("news", news_rows)
        for row in engine_policy.news_order(ordered):
            add([row], tagged[id(row)])
    if "web" in completed:
        add(completed["web"], "web")
    supplements = ("yandex", "mwmbl", "yahoo", "bing")
    # A supplement's copy of a URL already listed merges into it (dates,
    # provenance); only novel rows compete for the three supplement places.
    for engine in supplements:
        novel = []
        for row in completed.get(engine, []):
            if url_key(row.get("url", "")) in seen:
                add([row], engine)
            else:
                novel.append(row)
        if engine in completed:
            completed[engine] = novel
    primary_count = len(merged)
    for index in range(SUPPLEMENT_SEARCH_LIMIT):
        for engine in supplements:
            if engine in completed:
                add(completed[engine][index:index + 1], engine)
    if not news_policy and SUPPLEMENT_EVERY > 0:
        # Supplements used to start at row eleven, after DDG's ten, so at any
        # limit up to ten callers saw DDG alone. One now follows every
        # SUPPLEMENT_EVERY primary rows; DDG's own top rows keep their order.
        primary, extra = merged[:primary_count], merged[primary_count:]
        mixed = []
        for index, row in enumerate(primary, 1):
            mixed.append(row)
            if index % SUPPLEMENT_EVERY == 0 and extra:
                mixed.append(extra.pop(0))
        merged[:] = mixed + extra
    for name, rows in completed.items():
        if name not in {"web", *supplements} and not (
                news_policy and name in {"searxng", "bing-news", "google-news", "reuters"}):
            add(rows, name)
    if source_reports["supplements"] and "searxng" not in completed:
        per_source["searxng"] = sum(v for e in ("yandex",)
                                           if isinstance(v := per_source.get(e, 0), int))
    for name in ("web", "bing-news", "searxng", "google-news", "reuters"):
        per_source.setdefault(name, "not_requested")

    # Google News is discovery only: resolve a bounded number of headlines it
    # surfaced that nothing else did, then drop the rest rather than emit URLs
    # that cannot be fetched.
    # Do not resolve more headlines when the bounded visible menu is full.
    usable_count = len(bounded_results(
        [r for r in merged if _domain(r.get("url", "")) not in JUNK_DOMAINS], max_items))
    if "news" not in sources or (usable_count >= max_items and not prefer_domains):
        per_source["gnews-resolved"] = ("not_requested" if "news" not in sources
                                        else "skipped_full_pool")
    elif completed.get("google-news"):
        per_source["gnews-resolved"] = "skipped_google_news_decoded"
    else:
        resolved, looked_up = 0, 0
        known = {_title_key(r.get("title", "")) for r in merged}
        for headline in google_news_headlines(query, max_items=max_items, cache=cache):
            if resolved >= MAX_GNEWS_RESOLUTIONS or looked_up >= MAX_GNEWS_LOOKUPS:
                break
            key = _title_key(headline["title"])
            if not key or key in known:
                continue
            looked_up += 1
            found = bing_news(headline["title"], max_items=2, cache=cache)
            if found:
                add(found[:1], "gnews-resolved")
                known.add(key)
                resolved += 1

    merged = [r for r in merged if _domain(r.get("url", "")) not in JUNK_DOMAINS]
    merged, decoy_reports = drop_decoy_buckets(merged, query)
    decoy_dropped = sum(report["results"] for report in decoy_reports)
    unresolved = _recover_destinations(merged, browser_diagnostics)

    # Self-tuning: only sweep when the pool is actually short of trusted
    # publishers, so a healthy query costs nothing extra and a thin one gets
    # help. Rotating the domain list by query keeps one publisher from
    # absorbing every sweep across a run.
    swept = 0
    prefer = sorted({str(d).lower() for d in (prefer_domains or [])})
    if prefer and merged:
        strong = sum(1 for r in merged
                     if any(_domain(r.get("url", "")).endswith(p) for p in prefer))
        if (strong / len(merged)) < SWEEP_THRESHOLD:
            offset = abs(hash(query)) % len(prefer)
            rotated = prefer[offset:] + prefer[:offset]
            for row in reputable_sweep(query, rotated, cache=cache):
                key = url_key(row.get("url", ""))
                if key and key in seen:
                    merge_into(seen[key], row)
                    dedupe_counts["same_url"] = dedupe_counts.get("same_url", 0) + 1
                elif key:
                    seen[key] = row
                    merged.append(row)
                    swept += 1
            per_source["reputable-sweep"] = swept

    merged = rank(merged, prefer_domains)
    if news_policy:
        # News answers "what happened": fresh stories, then undated ones, then
        # stale ones, then front pages and social posts, at most two per site in
        # the lead (engine_policy.news_order).
        from . import engine_policy
        merged, news_policy["ordering"] = engine_policy.news_order_report(merged)
    # Supplements append to the primary engine order. Merely selecting a profile
    # must not promote a weak supplementary index into the first trusted choices.
    dropped = 0

    menu = bounded_results(merged, max_items)
    meta = {
        "ok": bool(menu),
        "count": len(menu),
        "candidate_pool_count": len(merged),
        "deduplication": dedupe_counts,
        "policy": {"ranking": "source", "primary_limit": PRIMARY_SEARCH_LIMIT,
                   "per_supplement_limit": SUPPLEMENT_SEARCH_LIMIT,
                   "menu_limit": SEARCH_MENU_LIMIT, "automatic_pagination": False,
                   **({"engine_order": news_policy} if news_policy else {})},
        # Recorded rather than omitted. A source that is switched off and a
        # source that answered with nothing are identical in a count of zero,
        # and a caller reading this to decide whether an empty result is
        # trustworthy needs to tell those apart.
        "per_source": (per_source if SEARXNG_URL
                       else dict(per_source, searxng="not_configured")),
        "browser_search": browser_diagnostics,
        "source_reports": source_reports,
        "profile": categories or profile,
        "sources": sorted(sources),
        "junk_dropped": dropped,
        "decoy_dropped": decoy_dropped,
        "decoy_buckets": decoy_reports,
        # Which date-bearing engines answered: DDG Lite shows no dates, so a
        # search's dates come from Yahoo (or Bing while Yahoo rests). With both
        # out, undated rows mean "no date source", not "undated pages". On
        # every search, "not_requested" where a profile does not ask them (news
        # gets its dates from news feeds); until 1.9.9 the field was simply
        # absent there (Lumina, 1.9.8).
        "date_engines": {name: ({key: source_reports["supplements"][name][key]
                                 for key in ("status", "count", "retry_in_seconds")
                                 if key in source_reports["supplements"][name]}
                                if name in source_reports["supplements"]
                                else {"status": "not_requested"})
                         for name in ("yahoo", "bing")},
        **({"unresolved": unresolved} if unresolved or browser_diagnostics.get("unresolved")
           else {}),
        "swept": swept,
        "elapsed_ms": int((time.time() - started) * 1000),
        "cost": "potentially_metered" if sources.intersection(providers.NAMES) else "free",
    }
    meta["discovery"] = search_diagnostics.summarize(meta["per_source"], source_reports)
    search_diagnostics.observe(meta["discovery"])
    if log_fn:
        log_fn("    free-search '%s': %d results %s"
               % (query[:44], len(menu), per_source))
    return menu, meta


# The explicit functional-health CLI uses this evergreen probe query.
# HTTP readiness observes real searches and does not run this query.
PROBE_QUERY = os.environ.get("DETHROTTLED_PROBE_QUERY", "technology")


def health(timeout: int = 20) -> dict:
    # timeout remains accepted for compatibility; status reads never probe upstream.
    report = search_diagnostics.readiness(configured=bool(SEARXNG_URL))
    state = _load_health().get("family:ddg", {})
    until = state.get("until", 0)
    resting = until > time.time()
    report["ddg_family"] = {
        "status": "cooldown" if resting else "recovery_due" if state else "unobserved",
        "cooldown_until": until or None, "failures": state.get("fails", 0)}
    if resting:
        report["ok"] = False
        report["degraded"] = True
        report["primary_discovery"].update(ready=False, upstream_status="cooldown",
                                            availability="unavailable", cooldown_until=until)
    return report

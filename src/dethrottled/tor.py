"""Search over Tor: the last doors, for when this server's address is refused.

Why it exists: every other web door reaches the web from this server's own
address. When DuckDuckGo, Yahoo and Bing all refuse that address, the problem
is the address, and Tor gives queries a different one. Two onion services:

1. DuckDuckGo's onion (Lite page). Real links, 10 results, a small page.
   Measured 25 Nov 2026: 6/6 on fresh circuits in 5-29 s; 10/10 on ONE reused
   circuit in 4-10 s with no rate limit, so its circuit is kept and replaced
   only after a refusal or failure (building a new onion circuit is the slow
   part). Same index as clearnet DDG, but this door exists for when the
   address is the problem, not the index.
2. Brave Search's onion. Its own index. A fresh circuit per query: on one
   circuit it answered 3 queries and then 429. 13/13 across three runs, 8-59 s
   per page. Result links are hidden behind a script-decoded redirect, so
   addresses come from the URL Brave displays (see _breadcrumb_url): 30 of 54
   results had one in a five-query run. It shows dates; DuckDuckGo does not.

Over Tor exits, Bing gave decoys, Yahoo 500, Startpage a block, MetaGer a
captcha and Mojeek nothing (25 Nov 2026), so onion services are the routes
that work.

Asked only after every other door refused (search._beyond_ddg), before Google
in the browser. Never a dependency: with Tor switched off, missing, or not
bootstrapped, this returns nothing quickly and the rest of the stack carries
on as before.

Safety: the only URLs are the constants below. Redirects are not followed,
TLS is verified, and the Tor SOCKS port itself refuses anything but .onion
addresses (OnionTrafficOnly in docker/tor/torrc), so neither this module nor
anything else in the stack can use it as a general proxy. netfilter is not
used here because it checks the destination's resolved address, and an onion
address does not resolve; the constant URLs are the guard.
"""

from __future__ import annotations

import os
import re
import socket
import statistics
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from urllib.parse import parse_qs, quote_plus, unquote, urlsplit

from .content import constrained

DDG_ONION = "duckduckgogg42xjoc72x3sjasowoarfbgcmvfimaftt6twagswzczad.onion"
BRAVE_ONION = "search.brave4u7jddbv7cyviptqjc7jusxh72uik7zt6adtckl5f4nwy2v72qd.onion"
URLS = {"ddg-onion": "https://" + DDG_ONION + "/lite/?q={q}",
        "brave-onion": "https://" + BRAVE_ONION + "/search?q={q}&source=web"}
# Asked in this order; the second only if the first gave nothing usable.
PROVIDERS = ("ddg-onion", "brave-onion")
# Keep the circuit between queries (DDG) or take a fresh one for each (Brave).
STICKY = {"ddg-onion": True, "brave-onion": False}
_MARKS = {"ddg-onion": b"result-link", "brave-onion": b'data-type="web"'}
_DDG_REFUSALS = ("anomaly.js", "bots use duckduckgo", "challenge-platform")


def _number(name, default, cast=float):
    try:
        return cast(os.environ.get(name, default))
    except ValueError:
        return cast(default)


# All of a Tor search, both providers and retries included, finishes within
# this. 25 Nov 2026: DDG 4-29 s, Brave 22-35 s per answered query; 45 s keeps
# a whole search that reaches these doors inside MCP's 90 s.
DEADLINE_SECONDS = _number("DETHROTTLED_TOR_DEADLINE", "45")
# Distinct queries in flight at once; identical ones share one request.
CONCURRENCY = max(1, _number("DETHROTTLED_TOR_CONCURRENCY", "2", int))
# A provider refused on a fresh circuit too: rest it this long, or as long as
# its Retry-After asks if that is longer.
COOLDOWN_SECONDS = _number("DETHROTTLED_TOR_COOLDOWN", "600")
# Tor itself unreachable: skip it this long so a down Tor costs one quick
# failure, not a delay on every search.
TRANSPORT_BACKOFF_SECONDS = 60.0
# A query on one circuit, then (after a 429 or a circuit failure) one more on
# a fresh circuit if time is left.
CIRCUITS_PER_QUERY = 2
MIN_ATTEMPT_SECONDS = 5.0


def enabled() -> bool:
    """On by default; DETHROTTLED_TOR=0 switches it off. Needs a SOCKS address."""
    return os.environ.get("DETHROTTLED_TOR", "1") != "0" and bool(_socks())


def _socks() -> str:
    return os.environ.get("DETHROTTLED_TOR_SOCKS", "").strip()


_LOCK = threading.Lock()
_SLOTS = threading.BoundedSemaphore(CONCURRENCY)
_INFLIGHT: dict = {}


def _fresh_state() -> dict:
    return {"transport_until": 0.0,
            **{name: {"cooldown_until": 0.0, "cooldown_reason": "",
                      "circuit": uuid.uuid4().hex} for name in PROVIDERS}}


def _fresh_stats() -> dict:
    return {name: {"queries": 0, "answered": 0, "empty": 0, "rate_limited": 0,
                   "refused": 0, "transport_errors": 0, "circuit_errors": 0,
                   "provider_errors": 0, "results_contributed": 0,
                   "last_success_at": None, "last_failure": None}
            for name in PROVIDERS}


_STATE = _fresh_state()
_STATS = _fresh_stats()
_BUSY = {"count": 0}
_LATENCY_MS = {name: deque(maxlen=200) for name in PROVIDERS}


def _rest_left(name: str) -> float:
    with _LOCK:
        until = _STATE["transport_until"] if name == "transport" else _STATE[name]["cooldown_until"]
        return max(0.0, until - time.monotonic())


def _count(name: str, **changes) -> None:
    with _LOCK:
        for key, value in changes.items():
            if isinstance(value, int) and not isinstance(value, bool):
                _STATS[name][key] += value
            else:
                _STATS[name][key] = value


def _circuit(name: str, *, rotate: bool = False) -> str:
    """The SOCKS username for this provider's next request. A username Tor has
    not seen gets a circuit of its own (IsolateSOCKSAuth)."""
    if not STICKY[name]:
        return uuid.uuid4().hex
    with _LOCK:
        if rotate:
            _STATE[name]["circuit"] = uuid.uuid4().hex
        return _STATE[name]["circuit"]


class _Page:
    """What one read of the results page produced (status, headers, text)."""

    def __init__(self, status_code, headers, text):
        self.status_code, self.headers, self.text = status_code, headers, text


def _get(name: str, query: str, timeout: float, *, enough: int = 10,
         circuit: str = "") -> _Page:
    """Read a results page, stopping once `enough` results have arrived.

    Brave's onion sends about 300 KB per page, and over Tor that has taken from
    8 to 60 s (25 Nov 2026); the first ten results are in the first 60%.
    """
    from curl_cffi import requests as tls_requests

    from .fetch import TLS_IMPERSONATE
    proxy = "socks5h://%s:x@%s" % (circuit or uuid.uuid4().hex, _socks())
    response = tls_requests.get(URLS[name].format(q=quote_plus(query)), proxy=proxy,
                                timeout=timeout, impersonate=TLS_IMPERSONATE,
                                allow_redirects=False, verify=True, stream=True)
    try:
        body = b""
        if response.status_code == 200:
            for chunk in response.iter_content():
                body += chunk
                # One result past `enough` means the last one wanted is complete.
                if body.count(_MARKS[name]) > enough or len(body) > 2_000_000:
                    break
        return _Page(response.status_code, response.headers,
                     body.decode("utf-8", "replace"))
    finally:
        response.close()


def _failure_kind(exc: Exception) -> str:
    """tor_unavailable: Tor itself is not there. circuit: this circuit failed."""
    code = getattr(exc, "code", None)
    code = getattr(code, "value", code)
    text = str(exc).lower()
    if code == 5 or "resolve proxy" in text or (code == 7 and "over proxy" in text):
        return "tor_unavailable"
    if code == 28 or "timed out" in text or "timeout" in text:
        return "timeout"
    return "circuit"


def _text(node) -> str:
    return " ".join((node.text() if node is not None else "").split())


def _breadcrumb_url(cite) -> str:
    """The result's address from Brave's displayed URL, or "" if it has none.

    Brave's onion hides each result link behind /go/v1/, a page that decodes the
    address in script, so the link itself is unusable without a browser. The
    displayed URL is "https://host <sep> path <sep> parts" (<sep> is U+203A)
    when it is the address, and "https://host   <sep> Home <sep> Blog" (leading
    spaces, then the site's own breadcrumb trail) when it is not. Only the first
    kind is used. 25 Nov 2026: 30 of 54 results in a five-query run showed their
    address (tech queries nearly all, shopping queries a third).
    """
    if cite is None:
        return ""
    trail = cite.css_first("span")
    host_text = cite.text(deep=True)
    if trail is not None:
        host_text = host_text.replace(trail.text(), "")
    host_text = "".join(host_text.split())
    if not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:\d+)?", host_text):
        return ""
    if trail is None:
        return host_text + "/"
    raw = trail.text()
    if not raw.startswith("\u203a"):
        return ""  # a site trail, not an address
    parts = [p.strip() for p in raw.split("\u203a") if p.strip()]
    if not parts or any(re.search(r"\s", p) or p in {"...", "\u2026"} for p in parts):
        return ""
    return host_text + "/" + "/".join(parts)


def parse_ddg(html: str) -> list:
    """(url, title, snippet, date, domain) for each result on DDG's onion Lite page.

    Links are DDG's own redirect (/l/?uddg=<address>), relative to the onion.
    DuckDuckGo shows no dates; a date in the address is still read later
    (signals.date_provenance).
    """
    from selectolax.lexbor import LexborHTMLParser
    tree = LexborHTMLParser(html)
    links, snippets = tree.css("a.result-link"), tree.css(".result-snippet")
    out = []
    for index, link in enumerate(links):
        href = link.attributes.get("href") or ""
        if "uddg=" in href:
            href = unquote(parse_qs(urlsplit(href).query).get("uddg", [""])[0])
        snippet = _text(snippets[index]) if index < len(snippets) else ""
        out.append((href, _text(link), snippet, "", urlsplit(href).hostname or ""))
    return out


def parse(html: str) -> list:
    """(url, title, snippet, date, domain) for each web result on a Brave page."""
    from selectolax.lexbor import LexborHTMLParser
    out = []
    for item in LexborHTMLParser(html).css('[data-type="web"]'):
        link = item.css_first("a[href]")
        href = link.attributes.get("href") or "" if link is not None else ""
        cite = item.css_first("cite")
        target = href if href.startswith(("http://", "https://")) else _breadcrumb_url(cite)
        shown = re.search(r"https?://([A-Za-z0-9.-]+)", cite.text() if cite is not None else "")
        title = item.css_first(".title") or item.css_first(".search-snippet-title")
        snippet = (item.css_first(".snippet-description") or item.css_first(".generic-snippet")
                   or item.css_first(".snippet-content") or item.css_first(".content"))
        text = _text(snippet)
        # Brave puts the page date first ("March 3, 2024 - text"): the engine's
        # date, kept apart from the text. Relative ages ("3 days ago -") stay
        # in the snippet for the usual resolver.
        date = ""
        dated = re.match(r"^([A-Z][a-z]+ \d{1,2}, \d{4}) - ", text)
        if dated:
            date, text = dated.group(1), text[dated.end():]
        out.append((target, _text(title) or _text(link), text, date,
                    shown.group(1).lower() if shown else urlsplit(target).hostname or ""))
    return out


def _rows(query: str, found: list, max_items: int, attempt: dict | None = None,
          name: str = "brave-onion") -> list:
    rows, seen, unresolved = [], set(), []
    for rank, (target, title, snippet, date, domain) in enumerate(found, 1):
        if not target:
            # Brave showed no address for it (see _breadcrumb_url). Kept with
            # its domain and title, which search matches against rows from
            # other engines exactly as for Google's throttled links.
            if domain and len(title) >= 10:
                unresolved.append({"rank": rank, "title": title[:300], "snippet": snippet[:600],
                                   "domain": domain, "engine": name, "reason": "link_hidden"})
            continue
        parsed = urlsplit(target)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.hostname.endswith(".onion") or target in seen or len(title) < 10):
            continue
        seen.add(target)
        row = {"title": title[:300], "url": target, "snippet": snippet[:600],
               "engine": "web-" + name, "publishedDate": date, "cached": False}
        if name == "brave-onion":
            # Rebuilt from the address Brave displays, not from a link: a read
            # may still find the page has moved.
            row["destination"] = {"method": "displayed_url", "inferred": True}
        if constrained(query, row):
            rows.append(row)
        if len(rows) >= max_items:
            break
    if attempt is not None and unresolved:
        attempt["unresolved"] = len(unresolved)
        attempt["unresolved_items"] = unresolved[:20]
    return rows


def search(query: str, *, max_items: int = 8, cache=None, attempts: list | None = None) -> list:
    """DuckDuckGo's onion, then Brave's, within one deadline. One attempt record
    per provider asked goes into `attempts`.

    Concurrent identical queries share one request: eight agents asking the
    same thing during an outage cost each provider one query, not eight."""
    key = (query, max(1, min(max_items, 10)))
    with _LOCK:
        shared = _INFLIGHT.get(key)
        mine = shared is None
        if mine:
            shared = _INFLIGHT[key] = {"done": threading.Event()}
    if not mine:
        shared["done"].wait(DEADLINE_SECONDS + 5)
        if attempts is not None:
            attempts.extend(dict(a, shared_request=True) for a in shared.get("attempts", []))
        return list(shared.get("rows", []))
    tried: list = []
    try:
        rows = _chain(query, max_items=key[1], cache=cache, tried=tried)
        shared.update(rows=rows, attempts=tried)
        return rows
    finally:
        if attempts is not None:
            attempts.extend(tried)
        shared["done"].set()
        with _LOCK:
            _INFLIGHT.pop(key, None)


def _gate() -> dict | None:
    """Why Tor cannot be asked right now, or None if it can."""
    if not enabled():
        return {"status": "not_configured"}
    backoff = _rest_left("transport")
    if backoff:
        return {"status": "tor_unavailable", "retry_in_seconds": int(backoff)}
    control = os.environ.get("DETHROTTLED_TOR_CONTROL", "").strip()
    tor_state = _control(control) if control else {}
    if tor_state.get("reachable") is False:
        return {"status": "tor_unavailable"}
    if tor_state and (tor_state.get("bootstrap_progress") or 0) < 100:
        # Still connecting (the first start takes minutes): say so now rather
        # than spend the deadline on a circuit that cannot exist yet.
        return {"status": "tor_bootstrapping",
                "bootstrap_progress": tor_state.get("bootstrap_progress")}
    return None


def _chain(query, *, max_items, cache, tried) -> list:
    started = time.monotonic()
    closed = _gate()
    if closed is not None:
        tried.append({"engine": "tor", "transport": "tor", "count": 0, "elapsed_ms": 0,
                      **closed})
        return []
    # Distinct queries beyond CONCURRENCY wait for a slot, but not past half
    # the deadline: an overloaded emergency door says so instead of queueing.
    if not _SLOTS.acquire(timeout=DEADLINE_SECONDS / 2):
        with _LOCK:
            _BUSY["count"] += 1
        tried.append({"engine": "tor", "transport": "tor", "status": "busy", "count": 0,
                      "elapsed_ms": int((time.monotonic() - started) * 1000)})
        return []
    try:
        for name in PROVIDERS:
            attempt = {"engine": name, "transport": "tor", "status": "unavailable", "count": 0}
            tried.append(attempt)
            began = time.monotonic()
            try:
                rows = _provider(name, query, max_items=max_items, cache=cache,
                                 attempt=attempt, deadline=started + DEADLINE_SECONDS)
            finally:
                attempt["elapsed_ms"] = int((time.monotonic() - began) * 1000)
            if rows:
                return rows
            if attempt["status"] == "tor_unavailable":
                return []  # Tor itself is gone; the next provider would fail the same way
        return []
    finally:
        _SLOTS.release()


def _provider(name, query, *, max_items, cache, attempt, deadline) -> list:
    if cache is not None:
        hit = cache.get("search", name, query, max_items)
        if hit is not None:
            attempt.update(status="cached", count=len(hit))
            return hit[:max_items]
    resting = _rest_left(name)
    if resting:
        attempt.update(status="resting", refusal=True, retry_in_seconds=int(resting),
                       reason=_STATE[name]["cooldown_reason"])
        return []
    if deadline - time.monotonic() < MIN_ATTEMPT_SECONDS:
        attempt["status"] = "deadline"
        return []
    _count(name, queries=1)
    circuits, retry_after, rotate = [], 0.0, False
    for _ in range(CIRCUITS_PER_QUERY):
        left = deadline - time.monotonic()
        if left < MIN_ATTEMPT_SECONDS:
            break
        began = time.monotonic()
        try:
            response = _get(name, query, timeout=left, enough=min(20, max_items * 3 // 2 + 1),
                            circuit=_circuit(name, rotate=rotate))
        except Exception as exc:
            kind = _failure_kind(exc)
            circuits.append({"outcome": kind, "elapsed_ms": int((time.monotonic() - began) * 1000)})
            if kind == "tor_unavailable":
                _count(name, transport_errors=1, last_failure=_stamp("tor_unavailable"))
                with _LOCK:
                    _STATE["transport_until"] = time.monotonic() + TRANSPORT_BACKOFF_SECONDS
                attempt.update(status="tor_unavailable", circuits=circuits)
                return []
            _count(name, circuit_errors=1, last_failure=_stamp(kind))
            rotate = True
            continue  # this circuit failed; the next one is built fresh
        elapsed = int((time.monotonic() - began) * 1000)
        status, text = response.status_code, response.text or ""
        refused = status in {202, 429} or (name == "ddg-onion" and any(
            marker in text[:20000].lower() for marker in _DDG_REFUSALS))
        circuits.append({"outcome": "refused" if refused and status == 200 else
                         "http_%d" % status, "elapsed_ms": elapsed})
        if refused:
            _count(name, **({"rate_limited": 1} if status == 429 else {"refused": 1}),
                   last_failure=_stamp("rate_limited" if status == 429 else "refused"))
            retry_after = max(retry_after, _retry_after(response.headers.get("Retry-After")))
            rotate = True
            continue  # limits are per circuit: a fresh one usually answers
        if status != 200:
            _count(name, provider_errors=1, last_failure=_stamp("http_%d" % status))
            attempt.update(status="challenge_or_http_error", http_status=status,
                           refusal=True, circuits=circuits)
            _cool_down(name, "http_%d" % status, COOLDOWN_SECONDS)
            return []
        found = parse_ddg(text) if name == "ddg-onion" else parse(text)
        rows = _rows(query, found, max_items, attempt, name)
        with _LOCK:
            _LATENCY_MS[name].append(elapsed)
        attempt.update(http_status=200, circuits=circuits)
        if not rows:
            _count(name, empty=1)
            attempt["status"] = "no_results"
            return []
        _count(name, answered=1, results_contributed=len(rows), last_success_at=_stamp())
        attempt.update(status="ok", count=len(rows))
        if cache is not None:
            cache.put("search", name, query, max_items, value=rows)
        return rows
    attempt["circuits"] = circuits
    refusals = [c for c in circuits if c["outcome"] in {"http_429", "http_202", "refused"}]
    if circuits and len(refusals) == len(circuits):
        # Refused on a fresh circuit as well: the provider is limiting Tor as a
        # whole right now, not one circuit. Rest it, honouring Retry-After.
        wait = max(COOLDOWN_SECONDS, retry_after)
        limited = any(c["outcome"] == "http_429" for c in circuits)
        _cool_down(name, "rate_limited" if limited else "refused", wait)
        attempt.update(status="rate_limited" if limited else "refused", refusal=True,
                       retry_in_seconds=int(wait),
                       **({"http_status": 429} if limited else {}))
    elif circuits and circuits[-1]["outcome"] in {"http_429", "http_202", "refused"}:
        attempt.update(status="rate_limited" if circuits[-1]["outcome"] == "http_429"
                       else "refused")
    elif circuits:
        attempt["status"] = "timeout" if circuits[-1]["outcome"] == "timeout" else "circuit_failed"
    else:
        attempt["status"] = "deadline"
    return []


def _retry_after(value) -> float:
    try:
        return min(3600.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def _cool_down(name: str, reason: str, seconds: float) -> None:
    with _LOCK:
        _STATE[name]["cooldown_until"] = time.monotonic() + seconds
        _STATE[name]["cooldown_reason"] = reason


def _stamp(reason: str = ""):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return {"at": now, "reason": reason} if reason else now


_CONTROL_CACHE: dict = {}


def _control(path: str) -> dict:
    """Bootstrap progress and uptime from Tor's control socket (GETINFO only)."""
    cached = _CONTROL_CACHE.get(path)
    if cached and time.monotonic() - cached[0] < 5:
        return cached[1]
    report: dict = {}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(1.5)
            sock.connect(path)
            sock.sendall(b"AUTHENTICATE\r\nGETINFO status/bootstrap-phase uptime version\r\n"
                         b"QUIT\r\n")
            data = b""
            while chunk := sock.recv(4096):
                data += chunk
        text = data.decode("utf-8", "replace")
        progress = re.search(r"PROGRESS=(\d+)", text)
        summary = re.search(r'SUMMARY="([^"]*)"', text)
        uptime = re.search(r"uptime=(\d+)", text)
        version = re.search(r"version=(\S+)", text)
        report = {"reachable": True,
                  "bootstrap_progress": int(progress.group(1)) if progress else None,
                  "bootstrap_summary": summary.group(1) if summary else None,
                  "uptime_seconds": int(uptime.group(1)) if uptime else None,
                  "tor_version": version.group(1) if version else None}
    except OSError as exc:
        report = {"reachable": False, "reason": type(exc).__name__}
    _CONTROL_CACHE[path] = (time.monotonic(), report)
    return report


def status() -> dict:
    """The Tor door's state for /v2/status. Never affects overall readiness."""
    switched_off = os.environ.get("DETHROTTLED_TOR", "1") == "0"
    if switched_off or not _socks():
        return {"status": "not_configured", "enabled": False,
                "reason": "switched_off" if switched_off else "no_tor_socks_address",
                "toggle": "DETHROTTLED_TOR=1|0"}
    control = os.environ.get("DETHROTTLED_TOR_CONTROL", "").strip()
    tor = _control(control) if control else {"reachable": None, "reason": "no_control_socket"}
    now = time.monotonic()
    with _LOCK:
        stats = {name: dict(_STATS[name]) for name in PROVIDERS}
        latencies = {name: sorted(_LATENCY_MS[name]) for name in PROVIDERS}
        cooldowns = {name: (max(0.0, _STATE[name]["cooldown_until"] - now),
                            _STATE[name]["cooldown_reason"]) for name in PROVIDERS}
        backoff = max(0.0, _STATE["transport_until"] - now)
        busy = _BUSY["count"]
    providers = {}
    for name in PROVIDERS:
        mine, lat = stats[name], latencies[name]
        queries = mine["queries"]
        left, reason = cooldowns[name]
        providers[name] = {
            "order": PROVIDERS.index(name) + 1,
            "circuit": "kept until refused" if STICKY[name] else "fresh per query",
            "cooldown": {"active": bool(left), "retry_in_seconds": int(left),
                         "reason": reason if left else None},
            "since_start": {
                **mine,
                "success_rate": round(mine["answered"] / queries, 3) if queries else None,
                "rate_limit_rate": round(mine["rate_limited"] / queries, 3) if queries else None,
                "latency": {"samples": len(lat), "mean_ms": int(statistics.fmean(lat)),
                            "median_ms": int(statistics.median(lat)),
                            "p95_ms": lat[min(len(lat) - 1, round(0.95 * (len(lat) - 1)))]}
                if lat else None,
            },
        }
    asked = sum(stats[name]["queries"] for name in PROVIDERS)
    if tor.get("reachable") is False or backoff:
        word = "down"
    elif ((tor.get("bootstrap_progress") or 100) < 100
          or all(cooldowns[name][0] for name in PROVIDERS)):
        word = "degraded"
    elif asked == 0 and tor.get("reachable") is None:
        word = "unobserved"
    else:
        word = "ok"
    return {
        "status": word, "enabled": True, "role": "last_resort_search",
        "toggle": "DETHROTTLED_TOR=1|0", "tor": tor,
        "transport_backoff_seconds": int(backoff), "busy_since_start": busy,
        "providers": providers,
        "limits": {"deadline_seconds": DEADLINE_SECONDS, "concurrency": CONCURRENCY,
                   "cooldown_seconds": COOLDOWN_SECONDS},
    }

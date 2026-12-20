"""Bounded, keyless evidence gathering for a question.

This module selects diverse public sources and extracts traceable passages.
It does not produce an answer or call a language model.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import time
from urllib.parse import urlsplit

from .dedupe import NEAR_DUPLICATE_JACCARD, merge_into, url_key
from .dedupe import content_shingles as content_shingles  # re-exported for callers

_WORDS = re.compile(r"[\w-]+", re.UNICODE)
_STOP = frozenset(
    "a an and are as at be by can did do does for from how in into is it "
    "of on or the to was were what when where which who why with".split())


def duplicate_source(fingerprint: set[tuple[str, ...]],
                     accepted: list[tuple[str, set[tuple[str, ...]]]]) -> str | None:
    """Return an accepted source URL when most five-word phrases are shared."""
    if not fingerprint:
        return None
    for url, prior in accepted:
        if not prior:
            continue
        overlap = len(fingerprint & prior)
        if overlap / len(fingerprint | prior) >= NEAR_DUPLICATE_JACCARD:
            return url
    return None


def queries_for(question: str, supplied: list[str] | None = None) -> list[str]:
    """Use the question and one primary-source probe, or caller-supplied facets."""
    candidates = [question, *(supplied or [question.rstrip(" ?.") + " official source"])]
    out, seen = [], set()
    for value in candidates:
        text = " ".join(value.split())[:500]
        key = text.casefold()
        if text and key not in seen:
            seen.add(key)
            out.append(text)
        if len(out) >= 11:
            break
    return out


def coverage_ledger(queries, searches, sources, skipped):
    """Account for retrieval, never certify that lexical matches answer a question."""
    read = {url_key(s.get("requested_url") or s["url"]): s for s in sources}
    failed = {url_key(s.get("requested_url") or s["url"]): s for s in skipped}
    facets = []
    for index, query in enumerate(queries):
        candidates = {url_key(r["url"]): r["url"] for r in searches[index]}
        terms = {w.casefold() for w in _WORDS.findall(query) if len(w) > 2} - _STOP
        evidence = []
        for key, row in read.items():
            if key not in candidates and index not in row.get("query_indexes", []):
                continue
            words = set(_WORDS.findall(row.get("content", "").casefold()))
            evidence.append({"source_id": row["id"], "url": row["url"],
                             "document_id": row.get("document_id"),
                             "matched_terms": sorted(terms & words),
                             "missing_terms": sorted(terms - words),
                             "source_partial": bool(row.get("source_partial")),
                             "excerpt_truncated": bool(row.get("truncated"))})
        unread = [url for key, url in candidates.items() if key not in read and key not in failed]
        failures = [failed[key] for key in candidates if key in failed]
        state = ("evidence_available" if evidence else "read_failed" if failures
                 else "unread" if unread else "no_candidates")
        actions = ([{"tool": "fetch", "arguments": {"urls": unread[:3], "focus": query},
                     "reason": "Discovered sources remain unread."}] if unread else [])
        if not evidence:
            actions.append({"tool": "search", "arguments": {"query": query, "profile": "thorough"},
                            "reason": "No readable evidence for this facet; refine the query."})
        facets.append({"query": query, "state": state, "candidates": len(candidates),
                       "evidence": evidence, "unread": unread, "failed_or_duplicate": failures,
                       "next_actions": actions, "answer_verified": False})
    return {"method": "retrieval_and_lexical_accounting", "answer_verified": False,
            "warning": ("Readable text and matched terms do not establish an answer, "
                        "truth, agreement, or completeness."),
            "facets": facets}


def public_url(url: str) -> bool:
    """Do not let a search result turn research into a local-network fetch."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False
        if parsed.username or parsed.password or parsed.fragment:
            return False
        if parsed.port not in {None, 80, 443}:
            return False
        host = parsed.hostname.rstrip(".").lower()
        if host in {"localhost", "localhost.localdomain"} or host.endswith(
                (".localhost", ".local", ".lan", ".home", ".internal")):
            return False
        addresses = socket.getaddrinfo(
            host, parsed.port or (443 if parsed.scheme == "https" else 80),
            type=socket.SOCK_STREAM)
        return bool(addresses) and all(
            ipaddress.ip_address(row[4][0]).is_global for row in addresses)
    except (ValueError, OSError, UnicodeError):
        return False


_METADATA_NAMES = {"metadata", "metadata.google.internal", "metadata.goog",
                   "instance-data", "instance-data.ec2.internal"}
# Cloud metadata services outside link-local: Alibaba (100.100.100.200) and
# AWS's IPv6 endpoint (fd00:ec2::254).
_METADATA_ADDRESSES = {ipaddress.ip_address("100.100.100.200"),
                       ipaddress.ip_address("fd00:ec2::254")}
_METADATA_SEEN: dict = {}  # host -> (verdict, expires_at)


def _metadata_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_link_local or ip in _METADATA_ADDRESSES


def metadata_target(url: str) -> bool:
    """A link-local or cloud-metadata destination, refused on every read.

    /fetch on the loopback API may read private hosts (the operator's own
    network), but no read has a reason to reach 169.254.0.0/16, fe80::/10 or a
    metadata service: on a cloud host that is where instance credentials live
    (Nyx, 1.10.1 review). The browser's own firewall already refuses these;
    this covers the direct and TLS tiers. DETHROTTLED_ALLOW_LINK_LOCAL=1 lifts it.
    """
    if os.environ.get("DETHROTTLED_ALLOW_LINK_LOCAL", "0") == "1":
        return False
    try:
        host = (urlsplit(url).hostname or "").rstrip(".").lower()
    except ValueError:
        return False
    if not host:
        return False
    if host in _METADATA_NAMES:
        return True
    try:
        return _metadata_address(host)
    except ValueError:
        pass  # a name: resolve it, so a name pointing at 169.254.169.254 is caught too
    now = time.monotonic()
    seen = _METADATA_SEEN.get(host)
    if seen and seen[1] > now:
        return seen[0]
    try:
        verdict = any(_metadata_address(row[4][0])
                      for row in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM))
    except (OSError, UnicodeError, ValueError):
        verdict = False  # does not resolve: nothing to reach
    if len(_METADATA_SEEN) > 4096:
        _METADATA_SEEN.clear()
    _METADATA_SEEN[host] = (verdict, now + 60)
    return verdict


def unresolvable(url: str) -> bool:
    """A well-formed public-looking URL whose name does not resolve (1.11).

    public_url says False for these too; this tells a dead domain apart from a
    private address, so the caller is told the host never answered rather than
    that it is not public.
    """
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").rstrip(".").lower()
        if parsed.scheme not in {"http", "https"} or not host:
            return False
        ipaddress.ip_address(host)
        return False  # an address literal always "resolves"
    except ValueError:
        pass
    try:
        socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        return False
    except socket.gaierror:
        return True
    except (OSError, UnicodeError):
        return False


def public_verdicts(urls) -> dict:
    """public_url for many URLs, resolved concurrently."""
    from concurrent.futures import ThreadPoolExecutor
    unique = list(dict.fromkeys(u for u in urls if u))
    if not unique:
        return {}
    with ThreadPoolExecutor(max_workers=min(16, len(unique))) as pool:
        return dict(zip(unique, pool.map(public_url, unique)))


def browser_public(url: str, requested: bool = False) -> bool:
    """Browser scope for a target: public unless the target is private.

    A public-only browser session pins navigation to the requested host but
    lets page subresources (CDN files, API hosts, challenge scripts) reach any
    public destination, never a private address. An internal session pins ALL
    egress to its allowed hosts, which blocked crates.io READMEs, Bluesky
    profiles and AWS WAF challenges. Every browser caller uses this rule so a
    recovery step or /drive session never re-imposes the narrower scope.
    """
    return bool(requested) or public_url(url)


def _deferred_hosts() -> tuple[str, ...]:
    raw = os.getenv("DETHROTTLED_RESEARCH_DEFER_HOSTS", "")
    return tuple(item.strip().lower() for item in raw.split(",") if item.strip())


def _defer_host(host: str) -> bool:
    host = host.lower()
    return any(host == item or host.endswith("." + item)
               for item in _deferred_hosts())


def select_sources(searches: list[list[dict]], limit: int,
                   *, official_first: bool = False) -> list[dict]:
    """Interleave queries, dedupe URLs, and avoid one site filling the pack.

    The default second query asks for a primary source. Prefer its first
    result in that case: live probes of Python and WHO questions found useful
    official documents there while a broad first query could lead with Reddit
    or local news. Caller-supplied facets keep their given order.
    """
    selected, by_url, per_host, deferred = [], {}, {}, []
    # One DNS lookup per candidate, all at once: done one by one they took
    # 3-10 s of a 17-19 s research call on live 1.9.0 (cold lookups 0.1-0.6 s).
    public = public_verdicts(row.get("url") or "" for rows in searches for row in rows)
    width = max((len(rows) for rows in searches), default=0)
    query_order = list(range(len(searches)))
    if official_first and len(query_order) > 1:
        query_order[0], query_order[1] = query_order[1], query_order[0]
    for rank in range(width):
        for query_index in query_order:
            rows = searches[query_index]
            if rank >= len(rows):
                continue
            row = rows[rank]
            url = row.get("url") or ""
            if not public.get(url):
                continue
            key = url_key(url)
            if key in by_url:
                if query_index not in by_url[key]["query_indexes"]:
                    by_url[key]["query_indexes"].append(query_index)
                merge_into(by_url[key], row, provenance=False)
                continue
            host = urlsplit(url).hostname or ""
            item = {"url": url, "title": row.get("title") or "",
                    "snippet": row.get("snippet") or "",
                    "publishedDate": row.get("publishedDate"),
                    "date_source": row.get("date_source"),
                    "published_age_days": row.get("published_age_days"),
                    "source_type": row.get("source_type"),
                    "fetch_relevance": row.get("fetch_relevance"),
                    "query_indexes": [query_index], "search_rank": rank + 1}
            by_url[key] = item
            if _defer_host(host):
                deferred.append(item)
                continue
            if per_host.get(host, 0) < 2 and len(selected) < limit:
                selected.append(item)
                per_host[host] = per_host.get(host, 0) + 1
            else:
                deferred.append(item)
    # Prefer publisher diversity, but do not discard needed official documents
    # when fewer publishers are available. Deferred rows retain query provenance.
    selected.extend(deferred[:max(0, limit - len(selected))])
    return selected


_SENTENCE_START = re.compile(r"(?:[.!?\u2026][\"')\]\u201d]?\s+|\n+)(?=\S)")
_SENTENCE_END = re.compile(r"[.!?\u2026][\"')\]\u201d]?(?=\s)")


def word_window(text: str, start: int, end: int, *, reach: int = 40) -> tuple[int, int]:
    """Move a window's edges off the middle of a word: to a sentence start or end
    within its first or last quarter, else to the nearest space within `reach`.
    Text without spaces near an edge (Chinese, Japanese) keeps that edge."""
    end = min(end, len(text))
    quarter = max(1, (end - start) // 4)
    if 0 < start < end and not text[start - 1].isspace():
        sentence = _SENTENCE_START.search(text, start, start + quarter)
        space = re.compile(r"\s+").search(text, start, min(end, start + reach))
        if sentence:
            start = sentence.end()
        elif space:
            start = space.end()
    if start < end < len(text) and not text[end].isspace():
        stops = [m.end() for m in _SENTENCE_END.finditer(text, max(start, end - quarter), end)]
        if stops:
            end = stops[-1]
        else:
            cut = max(text.rfind(c, max(start, end - reach), end) for c in " \n\t")
            if cut > start:
                end = cut
    return start, end


def evidence_windows(text: str, question: str, *, count: int = 2,
                     width: int = 700) -> list[dict]:
    """Return non-overlapping source excerpts most aligned with query terms."""
    terms = {word.casefold() for word in _WORDS.findall(question)
             if len(word) > 2 and word.casefold() not in _STOP}
    if not text or not terms:
        return []
    candidates = []
    step = max(width - 150, 200)
    for at in range(0, len(text), step):
        start, end = word_window(text, at, at + width)
        raw = text[start:end]
        excerpt = raw.strip()
        if not excerpt:
            continue
        offset = start + len(raw) - len(raw.lstrip())
        matched = sorted(terms & {word.casefold() for word in _WORDS.findall(excerpt)})
        if matched:
            candidates.append((len(matched), offset, excerpt, matched))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    chosen = []
    for _, offset, excerpt, matched in candidates:
        if any(abs(offset - prior["offset"]) < width for prior in chosen):
            continue
        chosen.append({"offset": offset, "excerpt": excerpt,
                       "matched_terms": matched})
        if len(chosen) >= count:
            break
    return chosen

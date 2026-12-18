"""Search outcomes and bounded readiness observations; never reorder results."""

from __future__ import annotations

import threading
import time

_SUCCESS = {"ok", "cached", "no_results", "no_matching_candidates"}
# "capped": a supplement that missed this search's own time budget. That
# says nothing about the engine, so it neither degrades the search nor counts
# as a health observation (1.9.2 flagged such searches degraded).
#
# "resting": an engine skipped because it refused an earlier search. It was
# not asked, so this search learned nothing about it; its refusal was observed
# when it happened. Counting it made every search "degraded" and
# "partial_results" while Yahoo rested (most of the day on 25 Nov 2026), so an
# agent waiting for "not degraded" never went ahead (Lumina, 1.9.8). Its state
# is still reported per engine and in date_engines.
_SKIPPED = {"not_requested", "not_configured", "capped", "resting"}
_LOCK = threading.Lock()
_OBSERVATIONS = {}
OBSERVATION_TTL = 60.0
# A quiet server is not a broken one: past the TTL the last real observation
# still stands for this long, marked stale, instead of turning into "unknown"
# (which made /status flip degraded <-> ok between idle and busy minutes).
OBSERVATION_RECENT = 1800.0


def outcome(count, report):
    status = report.get("status", "unknown")
    if status in _SKIPPED:
        return status
    if count:
        return "degraded" if status not in _SUCCESS or report.get("upstream_status") in {
            "cooldown", "recovery_in_progress", "unavailable"} else "available"
    if report.get("upstream_status") in {"cooldown", "recovery_in_progress", "unavailable"}:
        return "unavailable"
    if status in _SUCCESS:
        return "empty"
    if status in {"unknown", "thin_or_empty", "indeterminate"}:
        return "unknown"
    return "unavailable"


def summarize(per_source, reports):
    providers = {}
    for name, count in per_source.items():
        if name in {"gnews-resolved", "reputable-sweep"}:
            continue
        report = reports.get(name) or reports.get("supplements", {}).get(name) or (
            reports.get("providers", {}).get(name)) or {}
        # Aggregate SearXNG counts are not another provider vote.
        if name == "searxng" and reports.get("supplements") and not report:
            continue
        count_status = count if isinstance(count, str) else "unknown"
        status = report.get("status", count_status)
        count = count if isinstance(count, int) else 0
        providers[name] = {"count": count, "status": status,
                           "availability": outcome(count, dict(report, status=status)),
                           "upstream_status": report.get("upstream_status", status),
                           "families": report.get("families", [])}
    requested = [r for r in providers.values() if r["status"] not in _SKIPPED]
    useful = any(r["count"] for r in requested)
    unhealthy = any(r["availability"] in {"unavailable", "unknown", "degraded"}
                    for r in requested)
    if useful:
        label = "partial_results" if unhealthy else "results"
    elif requested and all(r["availability"] == "empty" for r in requested):
        label = "no_results"
    elif requested and all(r["availability"] == "unavailable" for r in requested):
        label = "unavailable"
    else:
        label = "indeterminate"
    # Which engines asked during this search failed, so a caller need not dig
    # through every provider's report to see why `degraded` is set (1.10).
    degraded_by = [{"engine": name, "status": r["status"]} for name, r in providers.items()
                   if r["status"] not in _SKIPPED
                   and r["availability"] in {"unavailable", "unknown", "degraded"}]
    return {"outcome": label, "degraded": unhealthy or not requested,
            "degraded_by": degraded_by,
            "providers": providers, "primary": providers.get("web", {
                "status": "not_requested", "availability": "not_requested", "count": 0})}


def observe(discovery):
    now = time.time()
    with _LOCK:
        for name, row in discovery["providers"].items():
            if row["status"] not in _SKIPPED:
                if row["status"] == "cached" and row.get("upstream_status") == "cached":
                    # A cache hit says nothing about the engine, but it must not
                    # erase what was last seen of it either: until 1.9.6 it was
                    # rewritten to "unknown" after the TTL, and one cached search
                    # left /ready degraded while every engine was answering.
                    previous = _OBSERVATIONS.get(name)
                    if previous is not None:
                        previous["cached_results_available"] = True
                    continue
                _OBSERVATIONS[name] = dict(row, observed_at=now)


def readiness(*, configured):
    """Report recent real-search observations without sending upstream probes.

    Cold or stale discovery is unknown, not down. Process/worker liveness is
    checked separately. Normal searches refresh these bounded observations.
    """
    with _LOCK:
        components = {}
        for name in ("web", "yandex", "mwmbl", "bing-news", "google-news", "reuters"):
            row = dict(_OBSERVATIONS.get(name, {}))
            age = max(0, time.time() - row.get("observed_at", 0)) if row else None
            stale = age is None or age >= OBSERVATION_TTL
            # The last real observation stands however old, with its age:
            # "unknown" means never observed, not "observed a while ago".
            availability = row.get("availability", "unknown") if row else "unknown"
            components[name] = dict(
                row, availability=availability, stale=stale,
                observation_state=("unobserved" if age is None else "current" if not stale
                                   else "stale" if age < OBSERVATION_RECENT else "old"),
                last_observed_availability=row.get("availability", "unknown"),
                age_seconds=round(age, 3) if age is not None else None)
        initializing = not bool(_OBSERVATIONS)
    primary = components["web"]
    primary_ready = (primary["availability"] in {"available", "empty", "degraded"}
                     and primary.get("upstream_status") not in {"cooldown", "recovery_in_progress"})
    supplementary = {name: components[name] for name in ("yandex", "mwmbl")}
    sx = any(row["availability"] in {"available", "empty", "degraded"}
             for row in supplementary.values())
    # Degraded or down only on observed failure; an unobserved engine is
    # "unobserved", never a fault (the ok/degraded/down vocabulary of status).
    failing = [r for r in supplementary.values()
               if r["availability"] in {"unavailable", "degraded"}]
    sx_status = ("not_configured" if not configured else
                 "down" if failing and len(failing) == len(supplementary) else
                 "degraded" if failing else
                 "ok" if sx else "unobserved")
    return {"ok": primary_ready, "searxng": sx, "searxng_status": sx_status,
            "bing_news": components["bing-news"]["availability"] in {"available", "empty"},
            "searxng_configured": configured,
            "primary_discovery": dict(primary, ready=primary_ready,
                                      family=("ddg" if primary.get("families") == ["ddg"]
                                              else "web")),
            "supplementary": supplementary, "news": components["bing-news"],
            "news_engines": {name: components[name]
                             for name in ("bing-news", "google-news", "reuters")},
            "initializing": initializing,
            # Degraded means something was seen failing, not merely unobserved.
            "degraded": not primary_ready or any(
                row["availability"] in {"unavailable", "degraded"}
                for row in supplementary.values()),
            "observation_ttl_seconds": OBSERVATION_TTL,
            "detail": "Primary discovery is distinct from supplementary/news availability; "
                      "readiness observations are cached, not an availability guarantee."}

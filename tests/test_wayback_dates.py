"""First-capture dates from the Internet Archive for undated search rows (1.10)."""
import threading

import pytest

from dethrottled import signals, wayback


class Reply:
    def __init__(self, body, status=200):
        self._body, self.status_code = body, status

    def json(self):
        return self._body


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(wayback, "_KNOWN", {})
    monkeypatch.setattr(wayback, "_PENDING", {})
    monkeypatch.setattr(wayback, "_REST", {"until": 0.0})
    monkeypatch.setattr(wayback, "_SENT", [])
    monkeypatch.setattr(wayback, "ENABLED", True)


def test_a_first_capture_becomes_an_archive_lead_never_a_publication_date(monkeypatch):
    monkeypatch.setattr(wayback.requests, "get",
                        lambda url, **k: Reply([["timestamp"], ["20250111121840"]]))
    url = "https://example.org/why-is-my-starter-not-rising"
    assert wayback.fill([url], wait_seconds=2) == 1
    assert wayback.cached(url) == "2025-01-11"
    row = {"url": url, "title": "Starter", "snippet": "Why it stops rising."}
    fields = signals.search_date_fields(row)
    assert fields["published_at"] is None
    assert fields["date_hint"] == {"value": "2025-01-11", "source": "archive_first_seen",
                                   "verified": False}
    rows, dated = signals.annotate_dates([dict(row)])
    assert rows[0]["date_source"] == "archive" and dated == 1
    assert signals.search_date_fields(rows[0])["published_at"] is None  # stays a lead
    assert signals.date_coverage(rows)["archive"] == 1


def test_other_date_sources_win_and_are_not_looked_up(monkeypatch):
    calls = []
    monkeypatch.setattr(wayback.requests, "get", lambda url, **k: calls.append(url))
    row = {"url": "https://example.org/2026/11/13/story", "title": "Story", "snippet": ""}
    assert signals.date_provenance(row) == ("2026-11-13", "url")


def test_slow_lookups_do_not_hold_the_search_and_fill_the_cache_later(monkeypatch):
    gate = threading.Event()

    def slow(url, **k):
        gate.wait(2)
        return Reply([["timestamp"], ["20240301000000"]])
    monkeypatch.setattr(wayback.requests, "get", slow)
    url = "https://example.org/slow"
    wayback.fill([url], wait_seconds=0.05)
    assert wayback.cached(url) == ""  # not yet: the search went on without it
    gate.set()
    wayback._PENDING.get(url) and wayback._PENDING[url].result(2)
    assert wayback.cached(url) == "2024-03-01"


def test_a_refusal_rests_the_archive_and_no_capture_is_remembered(monkeypatch):
    monkeypatch.setattr(wayback.requests, "get", lambda url, **k: Reply([], 429))
    wayback.fill(["https://example.org/a"], wait_seconds=1)
    assert wayback.fill(["https://example.org/b"], wait_seconds=1) == 0  # resting
    monkeypatch.setattr(wayback, "_REST", {"until": 0.0})
    monkeypatch.setattr(wayback.requests, "get", lambda url, **k: Reply([["timestamp"]]))
    wayback.fill(["https://example.org/c"], wait_seconds=1)
    missing = "https://example.org/c"
    assert wayback.cached(missing) == "" and missing in wayback._KNOWN


def test_switched_off_asks_nothing(monkeypatch):
    monkeypatch.setattr(wayback, "ENABLED", False)
    monkeypatch.setattr(wayback.requests, "get", lambda *a, **k: pytest.fail("asked"))
    assert wayback.fill(["https://example.org/x"]) == 0


def test_off_by_default():
    import importlib
    import os
    assert os.environ.get("DETHROTTLED_WAYBACK_DATES") in (None, "0")
    assert importlib.reload(wayback).ENABLED is False


def test_lookups_never_exceed_the_per_minute_cap(monkeypatch):
    """~100 lookups four at a time got web.archive.org to refuse this address."""
    monkeypatch.setattr(wayback, "ENABLED", True)
    monkeypatch.setattr(wayback, "RATE_PER_MINUTE", 3)
    monkeypatch.setattr(wayback, "_SENT", [])
    monkeypatch.setattr(wayback, "_KNOWN", {})
    monkeypatch.setattr(wayback, "_PENDING", {})
    monkeypatch.setattr(wayback, "_REST", {"until": 0.0})
    monkeypatch.setattr(wayback.requests, "get",
                        lambda url, **k: Reply([["timestamp"], ["20250101000000"]]))
    started = wayback.fill(["https://example.org/%d" % i for i in range(8)], wait_seconds=1)
    assert started == 3


def test_a_refused_connection_blocks_lookups_for_an_hour(monkeypatch):
    monkeypatch.setattr(wayback, "ENABLED", True)
    monkeypatch.setattr(wayback, "_SENT", [])
    monkeypatch.setattr(wayback, "_REST", {"until": 0.0})

    def refused(url, **k):
        raise wayback.requests.ConnectionError("Connection refused")
    monkeypatch.setattr(wayback.requests, "get", refused)
    wayback.fill(["https://example.org/r"], wait_seconds=1)
    import time
    assert wayback._REST["until"] - time.time() > 3000

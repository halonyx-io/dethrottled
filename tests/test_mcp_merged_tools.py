"""The merged document and fetch_job tools, as agents actually called them while
dogfooding 1.13.0 (2026-12-20): what they refused, and what they returned."""
from __future__ import annotations

import asyncio

import pytest

from dethrottled import mcp_adapter as m


@pytest.fixture
def backend(monkeypatch):
    calls = []
    replies = {}

    async def post(path, body, **kwargs):
        calls.append((path, body))
        reply = replies.get(path, {})
        return reply(body) if callable(reply) else reply

    monkeypatch.setattr(m, "_backend_post", post)
    return calls, replies


def run(coroutine):
    return asyncio.run(coroutine)


def test_status_accepts_response_format_and_sends_nothing_extra(backend):
    calls, _ = backend
    run(m.document(action="status", url="https://example.org/a", response_format="concise"))
    assert calls == [("/documents/status", {"url": "https://example.org/a"})]


def test_read_and_structure_take_the_url_the_agent_fetched(backend):
    calls, replies = backend
    replies["/documents/status"] = {"state": "retained",
                                    "document": {"document_id": "doc_1"}}
    run(m.document(action="read", url="https://example.org/a", max_chars=150))
    assert calls[-1] == ("/documents/read", {"document_id": "doc_1", "max_chars": 150,
                                             "response_format": "concise"})
    replies["/documents/status"] = {"state": "missing", "document": None}
    with pytest.raises(ValueError, match=r"no retained document for https://example\.org/b"):
        run(m.document(action="read", url="https://example.org/b"))
    with pytest.raises(ValueError, match="needs document_id"):
        run(m.document(action="image"))


def _blocks(n, size):
    return [{"text": "x" * size, "citation": {"selector": {"start": i * size,
                                                            "exact": "x" * size}}}
            for i in range(n)]


def test_structure_keeps_blocks_within_max_chars_and_continues(backend):
    calls, replies = backend
    replies["/documents/structure"] = lambda body: {"blocks": _blocks(8, 2000),
                                                    "matched_blocks": 40,
                                                    "next_offset": body.get("offset", 0) + 8}
    out = run(m.document(action="structure", document_id="doc_1", offset=16, limit=8,
                         max_chars=5000))
    assert calls[-1] == ("/documents/structure", {"document_id": "doc_1", "offset": 16,
                                                  "limit": 8})
    assert len(out["blocks"]) == 2 and out["next_offset"] == 18
    assert out["max_chars_reached"] is True
    # Concise (the MCP default) drops the citation text that repeats the block.
    assert "exact" not in out["blocks"][0]["citation"]["selector"]
    # One block always comes back, however small the budget; detailed keeps exact.
    out = run(m.document(action="structure", document_id="doc_1", max_chars=10,
                         response_format="detailed"))
    assert len(out["blocks"]) == 1 and out["blocks"][0]["citation"]["selector"]["exact"]


def test_job_read_refusal_says_where_the_options_go(backend):
    with pytest.raises(ValueError, match="read options are set once, at action=start"):
        run(m.fetch_job(action="read", job_id="job_1", max_chars=100))


def test_jobs_start_concise_like_the_other_reads(backend):
    calls, _ = backend
    run(m.fetch_job(action="start", urls=["https://example.org/a"]))
    assert calls[-1][1]["response_format"] == "concise"


def test_research_reads_eight_sources_of_two_thousand_characters_by_default(backend):
    calls, _ = backend
    run(m.research(question="what licences do vector databases use"))
    assert (calls[-1][1]["max_sources"], calls[-1][1]["max_chars"]) == (8, 2000)


def test_pages_fetched_together_share_a_default_budget(backend):
    calls, _ = backend
    urls = [f"https://example.org/{i}" for i in range(6)]
    for given, expected in (([urls[0]], 12000), (urls[:2], 10000), (urls[:3], 6666),
                            (urls, 3333), ((urls * 2)[:10], 2000)):
        run(m.fetch(urls=given))
        assert calls[-1][1]["max_chars"] == expected, len(given)
    run(m.fetch(urls=urls, max_chars=12000))  # an explicit budget is kept
    assert calls[-1][1]["max_chars"] == 12000


def test_job_reads_come_three_at_a_time_unless_asked(backend):
    calls, _ = backend
    run(m.fetch_job(action="read", job_id="job_1"))
    assert calls[-1] == ("/jobs/read", {"job_id": "job_1", "cursor": 0, "limit": 3})
    run(m.fetch_job(action="read", job_id="job_1", cursor=3, limit=10))
    assert calls[-1] == ("/jobs/read", {"job_id": "job_1", "cursor": 3, "limit": 10})
    with pytest.raises(ValueError, match="does not take: limit"):
        run(m.fetch_job(action="cancel", job_id="job_1", limit=2))


def test_mcp_search_rows_leave_out_empty_fields_and_attempt_logs():
    from dethrottled.mcp_adapter import _concise_search_rows

    rows = [{"url": "https://example.org/a", "title": "A", "snippet": "s", "score": None,
             "date_hint": None, "engines": ["web"], "decoy_buckets": [], "deduplication": {},
             "freshness_note": "Most results are undated.", "search_attempts": [{"engine": "web"}],
             "date_engines": {"yahoo": {}}, "engines_consensus": 1, "cached": False},
            {"url": "https://example.org/b", "title": "B", "snippet": "", "published_age_days": 0}]
    slim = _concise_search_rows(rows)
    assert slim[0] == {"url": "https://example.org/a", "title": "A", "snippet": "s",
                       "engines": ["web"], "freshness_note": "Most results are undated.",
                       "date_engines": {"yahoo": {}}, "engines_consensus": 1, "cached": False}
    # False and 0 are information, not emptiness.
    assert slim[1] == {"url": "https://example.org/b", "title": "B", "published_age_days": 0}
    assert _concise_search_rows({"detail": "error"}) == {"detail": "error"}

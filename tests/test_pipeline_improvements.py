"""Regressions reproduced during the live end-to-end evaluation."""

import importlib.util
import time

import pytest
from fastapi.testclient import TestClient

from dethrottled import fetch, rank, search, server
from dethrottled.cache import Cache, CacheView
from dethrottled.content import constrained, decode_html, page_details, passage_excerpt


def test_html_charset_does_not_inherit_requests_latin1_default():
    text = '<html><meta charset="UTF-8"><body>Häring — Café 中文字符测试</body></html>'
    assert decode_html(text.encode(), "text/html") == text
    latin = "<html><body>café</body></html>"
    assert decode_html(latin.encode("windows-1252"), "text/html; charset=windows-1252") == latin


def test_refresh_replaces_cached_content_and_bypass_does_not(tmp_path):
    store = Cache(tmp_path / "cache.sqlite")
    store.put("extract", "url", value={"text": "old", "schema_version": 3})
    refresh = CacheView(store, mode="refresh")
    assert refresh.get("extract", "url") is None
    refresh.put("extract", "url", value={"text": "new", "schema_version": 3})
    hit = CacheView(store).get("extract", "url")
    assert hit["text"] == "new" and hit["cached"] is True
    assert hit["retrieved_at"] and hit["cache_age_seconds"] >= 0
    bypass = CacheView(store, mode="bypass")
    bypass.put("extract", "url", value={"text": "must not persist", "schema_version": 3})
    assert CacheView(store).get("extract", "url")["text"] == "new"
    assert CacheView(store, max_age=0).get("extract", "url") is None


@pytest.mark.parametrize("host,allowed", [
    ("docs.python.org", True), ("sub.docs.python.org", True),
    ("docs.python.org.attacker.invalid", False), ("news.example.org", False),
])
def test_site_constraint_matches_host_boundaries(host, allowed):
    assert constrained("site:docs.python.org sqlite3", {"url": "https://" + host}) is allowed


def test_site_constraints_survive_corpus_merge(monkeypatch):
    monkeypatch.setattr(server.fs, "search", lambda *a, **k: ([
        {"url": "https://docs.python.org/a", "title": "sqlite3"}], {}))
    monkeypatch.setattr(server.ranker, "apply", lambda rows, *a, **k: (
        [*rows, {"url": "https://unrelated.example/a", "title": "sqlite3"}], []))
    rows = TestClient(server.app).post("/search", json={
        "query": "site:docs.python.org sqlite3", "corpus": 1}).json()
    assert [r["url"] for r in rows] == ["https://docs.python.org/a"]


def test_empty_search_keeps_attempt_diagnostics(monkeypatch):
    monkeypatch.setattr(server.fs, "search", lambda *a, **k: (
        [], {"per_source": {"web": "challenge"}, "elapsed_ms": 17}))
    data = TestClient(server.app).post("/v2/search", json={"query": "missing"}).json()
    assert data["results"] == [] and data["attempts"][0]["status"] == "challenge"
    assert data["elapsed_ms"] == 17


@pytest.mark.parametrize("path,body", [
    ("/fetch", {"urls": []}),
    ("/fetch", {"urls": ["https://example.org"] * 11}),
    ("/fetch", {"urls": ["https://example.org"], "format": "typo"}),
    ("/fetch", {"urls": ["https://example.org"], "render": "typo"}),
    ("/fetch", {"urls": ["https://example.org"], "render_delay": 100}),
    ("/search", {"query": "x", "limit": 0}),
    ("/search", {"query": "x", "recency": -1}),
    ("/search", {"query": "x", "engines": "imaginary"}),
    ("/search", {"query": "x", "profile": "imaginary"}),
    ("/search", {"query": "   "}),
])
def test_invalid_controls_are_rejected_before_work(path, body):
    assert TestClient(server.app).post(path, json=body).status_code == 422


def test_ranking_reads_snippets_and_exposes_scores():
    rows = [{"title": "Other topic", "snippet": "gardening"},
            {"title": "Reference", "snippet": "sqlite3 autocommit transaction control"}]
    result = rank.rank_rows(rows, "sqlite3 autocommit")
    assert result[0]["title"] == "Reference" and result[0]["score"] > 0
    assert result[0]["upstream_rank"] == 2
    unicode_rows = [{"title": "weather"}, {"title": "数据库事务管理"}]
    assert rank.rank_rows(unicode_rows, "数据库事务管理")[0]["title"] == "数据库事务管理"


def test_passage_selection_precedes_output_clipping():
    text = ("A general introduction to the library. " * 250 +
            "\nAutocommit controls sqlite3 transactions. " * 12)
    selected, evidence = passage_excerpt(text, "sqlite3 autocommit transactions", 900)
    assert "Autocommit" in selected and len(selected) <= 900
    assert evidence[0]["offset"] > 2500
    assert evidence[0]["offset_in"] == "full_extraction"


@pytest.mark.skipif(importlib.util.find_spec("selectolax") is None, reason="HTML extra")
def test_short_and_raw_reads_do_not_require_a_long_article(monkeypatch):
    html = "<html><body><h1>Meeting</h1><p>Begins at 09:30.</p></body></html>"
    monkeypatch.setattr(fetch, "_tier_direct", lambda *a: ({"html": html}, "", a[0]))
    monkeypatch.setattr(fetch, "ENABLE_TLS", False)
    result = fetch.fetch_and_extract("https://example.org/meeting", allow_render=False,
                                     keep_html=True, format="html")
    assert result["ok"] and result["html"] == html
    assert "09:30" in result["text"]


@pytest.mark.skipif(importlib.util.find_spec("selectolax") is None, reason="HTML extra")
def test_image_timetable_is_exposed_as_incomplete_content():
    data = page_details('<html><body><h1>Schedule</h1><img src="/timetable.jpg" '
                        'alt="Passenger ferry schedule"></body></html>', "https://example.org/")
    assert data["content_status"] == "image_content"
    assert data["assets"][0]["url"] == "https://example.org/timetable.jpg"
    assert data["warnings"]


def test_output_representation_is_not_the_corpus_body(monkeypatch):
    indexed = []
    monkeypatch.setattr(server, "index_fetched", lambda rows: indexed.extend(rows))
    monkeypatch.setattr(server.fetcher, "fetch_and_extract", lambda url, **kw: {
        "ok": True, "text": "Canonical prose", "html": "<html>" + "x" * 1000 + "</html>",
        "cached": False, "tier": "direct", "extractor": "short", "url": url})
    row = TestClient(server.app).post("/fetch", json={
        "urls": ["https://example.org/"], "format": "html", "max_chars": 100}).json()[0]
    assert len(row["content"]) == len(row["html"]) == 100 and row["truncated"]
    assert "_index_text" not in row
    assert indexed[0][1]["content"] == "Canonical prose"


def test_render_wait_is_request_local(monkeypatch):
    calls = []

    class Response:
        status_code = 200

        def json(self):
            return {"results": [{"success": True, "markdown": "Ready article " * 100}]}

    monkeypatch.setattr(fetch.requests, "post", lambda *a, **kw: (
        calls.append(kw["json"]) or Response()))
    monkeypatch.setattr(fetch, "RENDER_URL", "https://renderer.invalid")
    monkeypatch.setattr(fetch, "_tier_direct", lambda *a: ({}, "missing", a[0]))
    monkeypatch.setattr(fetch, "ENABLE_TLS", False)
    monkeypatch.setattr(fetch, "tier_resting", lambda tier: False)
    fetch.fetch_and_extract("https://example.org/a", wait_for="#ready article", render_delay=0.7)
    fetch.fetch_and_extract("https://example.org/b")
    assert calls[0]["crawler_config"]["params"]["wait_for"] == "css:#ready article"
    assert "wait_for" not in calls[1]["crawler_config"]["params"]


def test_public_reads_reject_private_redirects_before_following(monkeypatch):
    from dethrottled import research
    called = []
    monkeypatch.setattr(research, "public_url", lambda url: "example.org" in url)

    class Redirect:
        status_code = 302
        @property
        def headers(self):
            return {"Location": "http://localhost/secret"}

    def get(url, **kwargs):
        called.append(url)
        return Redirect()

    token = fetch._READ_OPTIONS.set({"public_only": True})
    try:
        with pytest.raises(ValueError, match="public_target_required"):
            fetch._get_with_policy(get, "https://example.org/")
    finally:
        fetch._READ_OPTIONS.reset(token)
    assert called == ["https://example.org/"]


def test_source_profile_avoids_news_for_web_queries(monkeypatch):
    calls = []
    monkeypatch.setattr(search, "web_search", lambda *a, **k: [
        {"url": "https://example.org/docs", "title": "Useful reference"}])
    monkeypatch.setattr(search, "bing_news", lambda *a, **k: calls.append("news") or [])
    monkeypatch.setattr(search, "searxng", lambda *a, **k: calls.append("searxng") or [])
    rows, meta = search.search("a question", profile="web")
    assert rows and calls == ["searxng"]
    assert meta["sources"] == ["mwmbl", "web", "yahoo", "yandex"]


def test_opaque_identifier_corpus_does_not_return_semantic_near_misses(tmp_path):
    from dethrottled.corpus import Corpus
    corpus = Corpus(tmp_path / "corpus.sqlite")
    corpus._db.execute("INSERT INTO passages VALUES(?,?,?,?,?,?,?)", (
        "one", "https://example.org/", "Unrelated", "A different document entirely",
        "minilm", b"", time.time()))
    corpus._db.commit()
    assert corpus.search("dethrottled-nonexistent-7f291cd3c8") == []


def test_fts_stays_consistent_when_a_document_is_replaced(tmp_path):
    from dethrottled.corpus import Corpus
    corpus = Corpus(tmp_path / "corpus.sqlite")
    if not corpus._fts:
        pytest.skip("SQLite without FTS5")
    for text in ["oldword", "newword"]:
        corpus._db.execute("INSERT OR REPLACE INTO passages VALUES(?,?,?,?,?,?,?)", (
            "same", "https://example.org/", "Doc", text, "minilm", b"", time.time()))
        corpus._db.commit()
    assert not corpus.search("oldword", mode="lexical")
    assert corpus.search("newword", mode="lexical")[0]["text"] == "newword"


def test_passage_ranking_preserves_central_terms_beyond_a_generic_intro():
    intro = "Python sqlite3 control transactions reference introduction. " * 160
    answer = "Set autocommit to False for Python sqlite3 transaction control. " * 20
    text = intro + answer + " Unrelated appendices. " * 200
    selected, evidence = passage_excerpt(
        text, "How does Python sqlite3 autocommit control transactions?", 2500)
    assert "Set autocommit to False" in selected
    assert evidence[0]["offset"] > len(intro) - 1000
    for item in evidence:
        assert text[item["offset"]:item["offset"] + len(item["excerpt"])] == item["excerpt"]
        assert all(term in item["excerpt"].casefold() for term in item["matched_terms"])


def test_specialists_append_only_with_room_after_primary(monkeypatch):
    monkeypatch.setattr(search, "web_search", lambda *a, **k: [
        {"url": f"https://web.example/{i}", "title": f"Web source {i}",
         "engine": "web-ddg-lite"} for i in range(10)])
    monkeypatch.setattr(search, "searxng", lambda *a, **k: [
        {"url": "https://specialist.example/paper", "title": "Academic evidence",
         "engine": "crossref"}])
    rows, _ = search.search("academic evidence", max_items=3, profile="academic")
    assert len(rows) == 3 and all(row["engine"] == "web-ddg-lite" for row in rows)
    menu, _ = search.search("academic evidence", max_items=16, profile="academic")
    assert len(menu) == 11
    assert [r["engine"] for r in menu[:10]] == ["web-ddg-lite"] * 10
    assert menu[-1]["engine"] == "crossref"


def test_focus_returns_windows_in_document_order_with_gaps_marked():
    """Nyx, 1.9.9: a focused read began mid-page 3, then page 4, then page 1."""
    from dethrottled.content import GAP
    filler = "Unrelated filler sentence about something else entirely. " * 40
    early = "Checkpoint mention once in the opening section. "
    late = ("The checkpoint process copies WAL frames back; checkpoint starvation and "
            "checkpoint modes are explained here in detail. ") * 3
    text = early + filler + filler + late + filler
    selected, evidence = passage_excerpt(text, "checkpoint", 2400)
    offsets = [e["offset"] for e in evidence]
    assert offsets == sorted(offsets) and len(evidence) == 2
    assert selected.index("opening section") < selected.index("WAL frames")
    assert GAP in selected  # text between them was left out
    best = min(evidence, key=lambda e: e["rank"])
    assert "WAL frames" in best["excerpt"]  # the richer window is still ranked first
    assert len(selected) <= 2400


def _slow_chain(monkeypatch, chain_seconds, supplement_rows):
    import threading
    release = threading.Event()

    def web(*a, **k):
        release.wait(chain_seconds)
        return [{"url": "https://example.org/chain", "title": "From the web chain"}]

    monkeypatch.setattr(search, "web_search", web)
    monkeypatch.setattr(search, "searxng", lambda *a, **k: list(supplement_rows))
    from dethrottled import discovery
    monkeypatch.setattr(discovery, "mwmbl_search", lambda *a, **k: [])
    monkeypatch.setattr(discovery, "door_search", lambda *a, **k: [])
    monkeypatch.setattr(search, "CHAIN_PATIENCE_SECONDS", 0.3)
    return release


def test_a_stuck_web_chain_does_not_hold_answers_other_engines_gave(monkeypatch):
    """Bert, 1.11.1: a search took 47 s waiting on the onion doors' deadline while
    a supplement had already answered."""
    release = _slow_chain(monkeypatch, 10, [
        {"url": "https://example.net/supplement", "title": "From Yandex", "engine": "yandex"}])
    try:
        started = time.monotonic()
        rows, meta = search.search("a question", profile="web")
        elapsed = time.monotonic() - started
    finally:
        release.set()
    assert elapsed < 3
    assert [r["url"] for r in rows] == ["https://example.net/supplement"]
    assert meta["per_source"]["web"] == "capped"
    assert meta["browser_search"]["status"] == "capped"


def test_with_nothing_else_answered_the_web_chain_is_waited_for(monkeypatch):
    _slow_chain(monkeypatch, 1.0, [])
    rows, meta = search.search("a question", profile="web")
    assert [r["url"] for r in rows] == ["https://example.org/chain"]
    assert meta["per_source"]["web"] != "capped"


def test_thorough_waits_for_the_web_chain_in_full(monkeypatch):
    _slow_chain(monkeypatch, 1.0, [
        {"url": "https://example.net/supplement", "title": "From Yandex", "engine": "yandex"}])
    rows, _ = search.search("a question", profile="thorough")
    assert "https://example.org/chain" in [r["url"] for r in rows]


def test_link_density_is_judged_on_the_main_content_when_there_is_one():
    """MDN's status pages: a short article inside thousands of sidebar links was
    labelled navigation_only and rendered again for the same article."""
    sidebar = "<nav>" + "".join(f"<a href='/r/{n}'>Reference entry {n}</a>"
                                for n in range(800)) + "</nav>"
    article = ("The teapot status code means the server refuses to brew coffee. " * 15)
    page = f"<html><body>{sidebar}<main><article><p>{article}</p></article></main></body></html>"
    assert page_details(page, "https://docs.example/418")["content_status"] == "complete"
    # An index page keeps its links inside <main>: still navigation.
    index = ("<html><body><main>" + "".join(
        f"<a href='/p/{n}'>Topic page number {n}</a> " for n in range(60))
        + "</main></body></html>")
    assert page_details(index, "https://docs.example/")["content_status"] == "navigation_only"
    # No <main>: the whole page decides, as before.
    bare = "<html><body>" + "".join(f"<a href='/p/{n}'>Topic page number {n}</a> "
                                    for n in range(60)) + "<p>Short note.</p></body></html>"
    assert page_details(bare, "https://docs.example/")["content_status"] == "navigation_only"


def test_focus_windows_start_and_end_on_whole_words_with_the_edges_marked():
    """1.12.0: a focused read of sqlite.org/wal.html began "lowing bullets ..." (cut from
    "following") and said nothing about the text left out before it."""
    from dethrottled.content import LEAD, TRAIL
    words = ("alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel")
    filler = " ".join(words[i % 8] + "x" * (i % 5) for i in range(1500))
    text = filler + " The checkpoint copies frames back to the database. " + filler
    for budget in (300, 600, 1200):
        selected, evidence = passage_excerpt(text, "checkpoint", budget)
        assert len(selected) <= budget and "checkpoint" in selected
        assert selected.startswith(LEAD) and selected.endswith(TRAIL)
        for item in evidence:
            start, end = item["offset"], item["offset"] + len(item["excerpt"])
            assert text[start:end] == item["excerpt"]
            assert start == 0 or text[start - 1].isspace()
            assert end == len(text) or text[end].isspace() or text[end - 1] in ".!?"


def test_focus_marks_no_edge_when_nothing_was_left_out_there():
    from dethrottled.content import LEAD, TRAIL
    text = "The checkpoint runs first. " + "Unrelated words follow here. " * 200
    selected, _ = passage_excerpt(text, "checkpoint", 400)
    assert not selected.startswith(LEAD) and selected.endswith(TRAIL)
    assert selected.startswith("The checkpoint runs first.")


def test_focus_keeps_text_without_spaces_whole():
    """Chinese has no spaces to snap to: the window keeps its edges and is not emptied."""
    text = "无关的内容。" * 400 + "检查点会把帧复制回数据库。" + "无关的内容。" * 400
    selected, evidence = passage_excerpt(text, "检查点会把帧复制回数据库", 300)
    assert evidence and len(selected) <= 300


def test_research_evidence_windows_start_on_whole_words():
    from dethrottled.research import evidence_windows
    text = " ".join(f"word{i} filler" for i in range(400)) + " The answer mentions sqlite here."
    for item in evidence_windows(text, "sqlite answer"):
        start = item["offset"]
        assert start == 0 or text[start - 1].isspace()
        assert text[start:start + len(item["excerpt"])] == item["excerpt"]

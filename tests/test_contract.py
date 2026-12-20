"""The API contract: every route returns the documented fields, offline.

A published response shape is a promise, and promises are worth testing. This
stubs the network layer entirely, so it asserts the SHAPE of every route
without depending on the live web, on a search engine being reachable, or on
anything being installed beyond the base package. That is what makes it
runnable in CI on four Python versions and two architectures.

What it deliberately does not test: whether the results are any good. That is
what the benchmark and the live tier matrix are for.
"""
import pytest

fastapi_testclient = pytest.importorskip("fastapi.testclient")
TestClient = fastapi_testclient.TestClient

from dethrottled import search as fs  # noqa: E402
from dethrottled import server as srv  # noqa: E402

SEARCH_ROW_FIELDS = {
    "url", "title", "snippet", "snippet_tokens", "publishedDate", "date_source",
    "published_age_days", "source_type", "fetch_relevance", "engine", "engines",
    "engines_consensus", "consensus_score",
    "category", "score", "cached", "search_attempts", "search_elapsed_ms",
    "ranking", "fanout_queries", "dated_results", "freshness_note", "decoy_buckets",
    "semantic_cache",
    "from_corpus",
}
EXTRACT_ROW_FIELDS = {"url", "content", "content_type", "quality", "tier", "cached",
                      "tokens_estimated", "source_type", "page_type", "date_source"}

FAKE_ROWS = [
    {"url": "https://example.com/one", "title": "One", "snippet": "first",
     "publishedDate": "", "engine": "bing-news"},
    {"url": "https://example.com/two", "title": "Two", "snippet": "second",
     "publishedDate": "", "engine": "bing-news"},
]
FAKE_META = {"ok": True, "count": 2, "per_source": {"bing-news": 2},
             "elapsed_ms": 12, "cost": "free"}


@pytest.fixture
def client(monkeypatch):
    """A server whose network layer answers instantly and never leaves the box."""
    answer = lambda *a, **k: (list(FAKE_ROWS), dict(FAKE_META))  # noqa: E731
    monkeypatch.setattr(fs, "search", answer)
    monkeypatch.setattr(srv.fs, "search",
                        lambda *a, **k: (list(FAKE_ROWS), dict(FAKE_META)))
    monkeypatch.setattr(srv.fetcher, "fetch_and_extract", lambda url, **k: {
        "ok": True, "text": "body text for " + url, "tier": "direct",
        "extractor": "trafilatura", "title": "T", "published": "",
        "chars": 20, "url": url, "reason": "", "cached": False,
        "content_type": "html"})
    # Indexing is a background task and needs no model in a contract test.
    monkeypatch.setattr(srv, "index_fetched", lambda *a, **k: 0)
    return TestClient(srv.app)


def test_health(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["service"] == "dethrottled"
    assert "version" in body


def test_capabilities_reports_only_what_is_configured(client):
    body = client.get("/v2/capabilities").json()
    assert body["keys_required"] is False
    assert body["quotas"] is None
    # direct always exists; the two that need your own infrastructure must not
    # be advertised unless they are actually configured.
    assert "direct" in body["fetch_tiers"]
    assert "bing-news-rss" in body["search"]
    # Corpus embeddings remain installed; the cross-encoder was removed.
    assert set(body["ranking"]) == {
        "bm25", "corpus", "rerank"}
    assert isinstance(body["ranking"]["corpus"], bool)
    assert body["ranking"]["rerank"] is False


def test_status_distinguishes_unconfigured_from_down(client, monkeypatch):
    monkeypatch.setattr(srv.fs, "SEARXNG_URL", "")
    monkeypatch.setattr(srv.fs, "health", lambda: {
        "ok": True, "searxng": False, "bing_news": True, "detail": ""})
    body = client.get("/v2/status").json()
    assert body["components"]["searxng"]["status"] == "not_configured"


def test_search_row_shape(client):
    rows = client.post("/search", json={"query": "anything", "num_results": 2}).json()
    assert rows, "expected rows"
    for r in rows:
        assert SEARCH_ROW_FIELDS <= set(r), SEARCH_ROW_FIELDS - set(r)


def test_search_telemetry_is_on_the_first_row_only(client):
    """Callers read search_attempts once. Repeating it on every row would
    multiply a fixed cost by the result count for no added information."""
    rows = client.post("/search", json={"query": "anything", "num_results": 2}).json()
    assert rows[0]["search_attempts"]
    for r in rows[1:]:
        assert r["search_attempts"] == []


def test_search_reports_which_ranking_stages_ran(client):
    rows = client.post("/search", json={"query": "anything", "rank": True}).json()
    assert "bm25" in rows[0]["ranking"]
    # The response reports what ran. The explicit flags keep this check
    # independent of operator defaults and whether a model is installed.
    rows = client.post("/search", json={"query": "anything", "rank": False,
                                        "rerank": False}).json()
    assert rows[0]["ranking"] == []


def test_source_order_is_default_and_removed_reranker_is_rejected(client):
    """Keep the field for callers, but never silently ignore a true value."""
    body = srv.SearchBody(query="anything")
    assert body.rank is False and body.rerank is False
    response = client.post("/search", json={"query": "anything", "rerank": True})
    assert response.status_code == 422


def test_search_respects_the_result_limit(client):
    rows = client.post("/search", json={"query": "x", "num_results": 1}).json()
    assert len(rows) == 1


def test_extract_row_shape(client):
    rows = client.post("/fetch", json={"urls": ["https://example.com/a"]}).json()
    assert len(rows) == 1
    assert EXTRACT_ROW_FIELDS <= set(rows[0])
    assert rows[0]["quality"] == "ok"
    assert rows[0]["tier"] == "direct/trafilatura"


def test_extract_reports_failure_without_raising(client, monkeypatch):
    """A page that cannot be fetched is a row with a reason, not a 500. One bad
    URL in a batch must not lose the whole response."""
    monkeypatch.setattr(srv.fetcher, "fetch_and_extract", lambda url, **k: {
        "ok": False, "reason": "robots_disallow", "cached": False})
    rows = client.post("/fetch", json={"urls": ["https://example.com/a"]}).json()
    assert rows[0]["quality"] == "failed"
    assert rows[0]["failure_reason"]
    assert rows[0]["content"] == ""


def test_extract_requires_a_nonempty_bounded_batch(client):
    assert client.post("/fetch", json={"urls": []}).status_code == 422


def test_search_and_extract_carries_both_shapes(client):
    rows = client.post("/search-and-fetch",
                       json={"query": "anything", "num_results": 2}).json()
    assert rows
    for r in rows:
        assert SEARCH_ROW_FIELDS <= set(r)
        assert "content" in r and "quality" in r


def test_corpus_routes_are_not_fatal_without_a_model(client):
    """The semantic extra is optional, so these must answer rather than 500
    when it is absent."""
    body = client.get("/corpus/stats").json()
    assert "ok" in body and "models" in body
    body = client.get("/corpus/search", params={"q": "anything"}).json()
    assert "ok" in body and "results" in body


def test_stats_reports_tier_budgets(client):
    """Budget exhaustion used to be invisible. It is surfaced deliberately."""
    body = client.get("/stats").json()
    assert "tiers" in body and "tier_budgets" in body
    assert "tier_budget_used" in body


def test_stats_counts_requests_by_route_template_and_loads_nothing(client):
    """1.11.4: usage counters for tuning. Templates only, never concrete paths."""
    client.get("/health")
    client.get("/health")
    client.get("/documents/no-such-document")
    body = client.get("/stats").json()
    routes = body["usage"]["routes"]
    assert routes["/health"]["requests"] >= 2
    assert not any("no-such-document" in route for route in routes)
    assert body["usage"]["in_flight"] >= 1          # this /stats request itself
    assert set(body["models"]) == {"rerank", "minilm", "e5"}
    assert all(isinstance(m["loaded"], bool) for m in body["models"].values())
    assert "started" in body["corpus_indexing"]


def test_stats_counts_client_and_server_errors(client):
    before = client.get("/stats").json()["usage"]["routes"].get("/fetch", {})
    client.post("/fetch", json={})                  # invalid body: a client error
    after = client.get("/stats").json()["usage"]["routes"]["/fetch"]
    assert after["requests"] == before.get("requests", 0) + 1
    assert after["client_errors"] == before.get("client_errors", 0) + 1


def test_capabilities_advertise_canonical_corpus_routes(client):
    endpoints = client.get('/v2/capabilities').json()['corpus']['endpoints']
    assert endpoints == {'search': '/corpus/search', 'stats': '/corpus/stats'}
    assert client.get(endpoints['stats']).status_code == 200


def test_corpus_stats_report_independent_live_lifetime_settings(client, tmp_path, monkeypatch):
    from dethrottled.corpus_v2 import CorpusV2
    from dethrottled.evidence import Documents

    monkeypatch.setenv('DETHROTTLED_CORPUS_RETENTION_DAYS', '45')
    docs = Documents(tmp_path / 'documents.sqlite', ttl=3600, max_bytes=12345)
    corpus = CorpusV2(tmp_path / 'corpus.sqlite', documents=docs, models=['minilm'])
    monkeypatch.setattr(srv, 'shared_corpus', lambda: corpus)
    try:
        result = client.get('/corpus/stats').json()
        assert result['ok']
        assert result['lifetimes'] == {
            'search_cache_default_ttl_seconds': 21600,
            'news_search_cache_ttl_seconds': 1800,
            'extraction_cache_default_ttl_seconds': 1814400,
            'retained_document_ttl_seconds': 3600,
            'retained_document_max_bytes': 12345,
            'corpus_retention_days': 45,
            'independent': True,
            'lookup_only_extends_lifetimes': False,
            'retained_document_capacity_eviction_possible': True,
        }
    finally:
        corpus.db.close()
        docs.db.close()


def test_legacy_corpus_stats_shape_is_preserved(client, monkeypatch):
    class LegacyCorpus:
        def stats(self):
            return {'legacy': {'passages': 2}}

    monkeypatch.setattr(srv, 'shared_corpus', lambda: LegacyCorpus())
    assert client.get('/corpus/stats').json() == {
        'ok': True, 'models': {'legacy': {'passages': 2}}, 'schema': 1}


def test_corpus_capability_request_example_is_executable(client, monkeypatch):
    class EmptyCorpus:
        def search(self, q, **kwargs):
            assert q == 'land patent'
            assert kwargs['mode'] == 'lexical'
            return []
    monkeypatch.setattr(srv, 'shared_corpus', EmptyCorpus)
    corpus = client.get('/v2/capabilities').json()['corpus']
    contract = corpus['requests']['search']
    assert contract['method'] == 'GET' and contract['path'] == corpus['endpoints']['search']
    assert contract['required_query_parameters'] == ['q']
    assert contract['mcp_query_parameter'] == 'query'
    assert client.get(contract['example']).status_code == 200
    assert client.get(contract['path'], params={'query': 'land patent'}).status_code == 422
    assert client.post(contract['path'], json={'q': 'land patent'}).status_code == 405
    response = client.get(contract['example']).json()
    assert response['result_kind'] == 'retrieval_candidates'
    assert response['answer_support'] == 'unverified'
    assert 'not answer presence' in response['support_note']


def test_a_failed_read_explains_itself_like_a_successful_one(client, monkeypatch):
    """Lumina, 1.9.8: failed rows had warnings null, no acquisition, no
    browser_recovery and no assessment scope."""
    attempts = [
        {"tier": "direct", "outcome": "failed", "reason": "http_404", "http_status": 404},
        {"tier": "tls", "outcome": "failed", "reason": "tls_http_404", "http_status": 404},
        {"tier": "render", "outcome": "failed", "reason": "render_target_http_404",
         "render_browser": {"browser_reused": True, "browser_age_seconds": 30.0}}]
    monkeypatch.setattr(srv.fetcher, "fetch_and_extract", lambda url, **k: {
        "ok": False, "cached": False, "tier": "render", "acquisition": {"rendered": True},
        "reason": "direct:http_404 | tls:tls_http_404 | render:render_target_http_404",
        "acquisition_attempts": attempts})
    row = client.post("/fetch", json={"url": "https://shop.example.com/ip/1"}).json()[0]
    assert row["quality"] == "failed" and row["failure_kind"] == "not_found"
    assert row["warnings"][0].startswith("not_found: HTTP 404 on every tier tried, "
                                         "including a real browser")
    assert row["acquisition"] == {"rendered": True}
    assert row["render_browser"] == {"browser_reused": True, "browser_age_seconds": 30.0}
    assert "browser_recovery" in row and row["browser_recovery"] is None
    assert row["content_assessment"]["assessment_scope"] == "no_content"


@pytest.mark.parametrize("attempts,kind", [
    ([{"tier": "headed", "outcome": "challenge", "provider": "cloudflare",
       "reason": "headed_challenge_unresolved:cloudflare"}], "blocked"),
    ([{"tier": "render", "outcome": "failed", "reason": "render_busy:memory"}],
     "renderer_unavailable"),
    ([{"tier": "direct", "outcome": "failed", "reason": "timeout"}], "timeout"),
    ([{"tier": "render", "outcome": "failed", "reason": "render_empty"}], "unreadable"),
])
def test_failure_kinds(attempts, kind):
    found, sentence = srv._failure_kind({"reason": ""}, attempts)
    assert found == kind and sentence.startswith(kind + ":")


def test_not_found_names_a_real_browser_only_when_one_got_the_404():
    attempts = [{"tier": "direct", "outcome": "failed", "reason": "http_404", "http_status": 404},
                {"tier": "render", "outcome": "failed", "reason": "render_target_http_error"}]
    kind, sentence = srv._failure_kind({"reason": ""}, attempts)
    assert kind == "not_found" and "real browser" not in sentence
    attempts[1]["reason"] = "render_target_http_404"
    assert "including a real browser" in srv._failure_kind({"reason": ""}, attempts)[1]


def test_a_browser_404_past_a_challenge_is_not_found_not_blocked():
    """1.10.0 live: the renderer met Stack Overflow's Cloudflare check (403),
    the headed browser got past it and got the 404; the row said blocked."""
    attempts = [
        {"tier": "direct", "outcome": "skipped", "reason": "waymark:challenge x6"},
        {"tier": "render", "outcome": "challenge", "reason": "render_target_http_403"},
        {"tier": "headed", "outcome": "failed", "reason": "headed_target_http_404"}]
    kind, sentence = srv._failure_kind({"reason": ""}, attempts)
    assert kind == "not_found" and "got past the site's check" in sentence
    # The other way round, a browser still refused at the end, stays blocked.
    attempts[1:] = [
        {"tier": "render", "outcome": "failed", "reason": "render_target_http_404"},
        {"tier": "headed", "outcome": "challenge", "reason": "headed_target_http_403"}]
    assert srv._failure_kind({"reason": ""}, attempts)[0] == "blocked"


def test_if_changed_from_answers_without_the_page(client, monkeypatch):
    """Nyx, 1.9.9: heartbeat jobs refetch whole pages to see whether they changed."""
    seen = []
    original = srv._extract_row

    def watched(url, max_chars, **kwargs):
        seen.append(kwargs.get("cache_mode"))
        return original(url, max_chars, **kwargs)
    monkeypatch.setattr(srv, "_extract_row", watched)

    def read(url, **kwargs):
        return {"ok": True, "text": "Stable page text. " * 40, "tier": "direct",
                "extractor": "trafilatura", "url": url, "cached": False}
    monkeypatch.setattr(srv.fetcher, "fetch_and_extract", read)
    first = client.post("/fetch", json={"url": "https://example.com/a"}).json()[0]
    digest = first["document_sha256"]
    same = client.post("/fetch", json={"url": "https://example.com/a",
                                       "if_changed_from": digest}).json()[0]
    assert same["unchanged"] is True and same["content"] == "" and seen[-1] == "refresh"
    other = client.post("/fetch", json={"url": "https://example.com/a",
                                        "if_changed_from": "0" * 64}).json()[0]
    assert other["unchanged"] is False and other["content"]
    assert other["warnings"][-1].startswith("change_check: compared with a direct")
    bad = client.post("/fetch", json={"url": "https://example.com/a", "if_changed_from": "x"})
    assert bad.status_code == 422


def test_an_old_cached_read_is_flagged_stale(client, monkeypatch):
    monkeypatch.setattr(srv.fetcher, "fetch_and_extract", lambda url, **k: {
        "ok": True, "text": "Cached page text. " * 40, "tier": "direct",
        "extractor": "trafilatura", "url": url, "cached": True,
        "cache_age_seconds": 8 * 86400, "produced_by_version": "unrecorded"})
    row = client.post("/fetch", json={"url": "https://example.com/a"}).json()[0]
    assert row["stale"] is True and row["warnings"][-1].startswith("stale_cache: a copy read 8.0")
    monkeypatch.setattr(srv.fetcher, "fetch_and_extract", lambda url, **k: {
        "ok": True, "text": "Fresh page text. " * 40, "tier": "direct",
        "extractor": "trafilatura", "url": url, "cached": False})
    assert client.post("/fetch", json={"url": "https://example.com/b"}).json()[0]["stale"] is False


def test_a_page_the_caller_read_dates_its_search_row_for_that_caller_only(client, monkeypatch,
                                                                          tmp_path):
    """1.10: an undated search result the caller has already read takes the
    date the page itself declares; another caller's reads never show through."""
    url = "https://example.com/report"
    monkeypatch.setattr(fs, "search", lambda *a, **k: (
        [{"url": url, "title": "A report on undated things", "snippet": "no date here",
          "engine": "web-tls-ddg-lite"}], {"per_source": {"web": 1}}))
    from dethrottled.evidence import Documents
    store = Documents(tmp_path / "evidence.sqlite")
    monkeypatch.setattr(srv, "_documents", store)
    store.put("alice", url, "Report text. " * 50, {"published": "2026-03-04", "quality": "ok"})
    mine = client.post("/v2/search", json={"query": "undated report",
                                           "evidence_namespace": "alice"}).json()
    row = mine["results"][0]
    assert row["date_source"] == "page" and row["published_at"] == "2026-03-04"
    assert row["date_from_document"]  # which retained document dated it
    theirs = client.post("/v2/search", json={"query": "undated report",
                                             "evidence_namespace": "bob"}).json()
    assert theirs["results"][0]["published_at"] is None


@pytest.mark.parametrize("published, declared, basis", [
    ("2022-06-01", "2022-06-01", "declared"),   # meta, JSON-LD, <time> or a site API
    ("2010-03-14", "", "inferred"),             # read from the text by the extractor
    ("", "", "none"),
])
def test_a_fetched_date_says_whether_the_page_declared_it(client, monkeypatch, published,
                                                          declared, basis):
    """1.12.0: date_source was "page" for both a declared date and the
    extractor's guess from the text, which once read python.org's "3.14 series"
    as 2010-03-14."""
    monkeypatch.setattr(srv.fetcher, "fetch_and_extract", lambda url, **k: {
        "ok": True, "text": "Body text. " * 40, "tier": "direct", "extractor": "trafilatura",
        "url": url, "cached": False, "published": published,
        "page_metadata": {"published": declared} if declared else {}})
    row = client.post("/fetch", json={"url": "https://example.com/dated-" + basis}).json()[0]
    assert row["date_basis"] == basis
    assert row["date_source"] == ("none" if basis == "none" else "page")

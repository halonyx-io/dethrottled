"""Small DOMs, response presentation and distinct connect/read budgets."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from dethrottled import fetch, server
from dethrottled.api_models import FetchBody


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("DETHROTTLED_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(server, "_queue_corpus", lambda *a, **kw: None)
    monkeypatch.setattr(fetch, "ENABLE_TLS", False)
    monkeypatch.setattr(fetch, "RENDER_URL", "")
    return TestClient(server.app)


@pytest.mark.parametrize("html,selector,value", [
    ("<h1>Short title</h1>", "h1", "Short title"),
    ("<title>Head only</title>", "title", "Head only"),
    ('<a href="/next"></a>', "a", "/next"),
])
@pytest.mark.parametrize("fmt", ["text", "html"])
def test_tiny_html_retains_selector_dom(client, monkeypatch, html, selector, value, fmt):
    monkeypatch.setattr(fetch, "_tier_direct", lambda *a: ({"html": html}, "", a[0]))
    rule = {"selector": selector}
    if selector == "a":
        rule["attribute"] = "href"
    row = client.post("/fetch", json={
        "urls": ["https://fixture.example/"], "selectors": {"field": rule},
        "format": fmt, "render": "never", "recovery": "manual",
    }).json()[0]
    assert row["structured"] == {"field": value}
    assert row["structured_status"]["satisfied"]
    if fmt == "text":
        assert row["quality"] == "thin"
    assert "_selector_html" not in row


def response(url):
    html = b"<html><body>" + b"Useful evidence. " * 100 + b"</body></html>"
    return SimpleNamespace(status_code=200, headers={"Content-Type": "text/html"},
                           url=url, close=lambda: None, iter_content=lambda n: [html])


def test_render_payload_preserves_html_only_when_requested():
    from dethrottled import fetch

    payload = {"html": ("<html><body><h1>Example Domain</h1><p>"
                        + "padding " * 200 + "</p></body></html>"),
               "cleaned_html": "<html><body><p>cleaned</p></body></html>"}
    token = fetch._READ_OPTIONS.set({"keep_html": True})
    try:
        result, reason, _ = fetch._render_payload(payload, "https://example.com")
    finally:
        fetch._READ_OPTIONS.reset(token)
    assert not reason and "Example Domain" in result["html"]
    # Since 1.9.0 the text is the rendered page's whole-page text.
    assert result["text"].startswith("Example Domain") and "padding" in result["text"]

    tiny = {"cleaned_html": "<h1>Tiny</h1>"}
    token = fetch._READ_OPTIONS.set({"keep_html": True})
    try:
        result, _, _ = fetch._render_payload(tiny, "https://example.com")
    finally:
        fetch._READ_OPTIONS.reset(token)
    assert result["html"] == "<h1>Tiny</h1>"

    token = fetch._READ_OPTIONS.set({"keep_html": False})
    try:
        result, _, _ = fetch._render_payload(payload, "https://example.com")
    finally:
        fetch._READ_OPTIONS.reset(token)
    assert "html" not in result


def test_direct_has_short_connect_budget_and_original_read_budget(monkeypatch):
    seen = {}
    monkeypatch.setattr(fetch, "_throttle", lambda *a: None)

    def get(url, **kw):
        seen.update(kw)
        return response(url)

    fetch._tier_direct_once("https://fixture.example/", 20, get=get)
    assert seen["timeout"] == (2, 20)


def test_short_caller_timeout_is_not_increased(monkeypatch):
    seen = {}
    monkeypatch.setattr(fetch, "_throttle", lambda *a: None)

    def get(url, **kw):
        seen.update(kw)
        return response(url)

    fetch._tier_direct_once("https://fixture.example/", 0.25, get=get)
    assert seen["timeout"] == (0.25, 0.25)


def test_tls_connect_budget_preserves_existing_stream_budget(monkeypatch):
    pytest.importorskip("curl_cffi")
    seen = {}
    monkeypatch.setattr(fetch, "ENABLE_TLS", True)

    def get(url, **kw):
        seen.update(kw)
        return response(url)

    fetch._tier_tls_once("https://fixture.example/", get=get)
    assert seen["timeout"] == (2, 6)


def test_large_detailed_response_warns_without_changing_default_or_evidence():
    from dethrottled.content import present_row

    row = {"content": "Excerpt", "document_id": "retained", "warnings": ["Existing"],
           "extraction": {"pages": [{"page": 1, "text_layer_blocks": [
               {"text": "Fact. " * 30000, "bbox": [1, 2, 3, 4]}]}]}}
    original = deepcopy(row)
    detailed = present_row(row, "detailed")
    assert row == original
    assert FetchBody(urls=["https://fixture.example/"]).response_format == "detailed"
    assert detailed["extraction"] == row["extraction"]
    assert any("response_format=concise" in w for w in detailed["warnings"])
    concise = present_row(row, "concise")
    assert concise["warnings"] == ["Existing"]
    assert "text_layer_blocks" not in concise["extraction"]["pages"][0]
    assert concise["document_id"] == "retained"


def test_small_detailed_response_does_not_warn():
    from dethrottled.content import present_row

    row = {"content": "Short evidence", "quality": "ok"}
    presented = present_row(row, "detailed")
    assert presented["content"] == row["content"] and presented["tokens_estimated"] == 3


def test_clipped_tiny_html_preserves_partial_flag(client, monkeypatch):
    monkeypatch.setattr(fetch, "_tier_direct", lambda *a: (
        {"html": "<h1>Clipped</h1>", "clipped": True}, "html_truncated", a[0]))
    row = client.post("/fetch", json={
        "urls": ["https://fixture.example/"], "render": "never", "recovery": "manual",
        "selectors": {"heading": {"selector": "h1"}},
    }).json()[0]
    assert row["structured"]["heading"] == "Clipped"
    assert row["structured_status"]["source_html_partial"]
    assert row["source_partial"]


@pytest.mark.parametrize("fmt", ["detailed", "concise"])
def test_http_presentation_applies_warning_only_to_large_detailed(client, monkeypatch, fmt):
    row = {"content": "Excerpt", "quality": "ok", "warnings": [],
           "extraction": {"pages": [{"page": 1, "text_layer_blocks": [
               {"text": "Fact. " * 30000}]}]}}
    monkeypatch.setattr(server, "_extract_row", lambda *a, **kw: deepcopy(row))
    result = client.post("/fetch", json={
        "urls": ["https://fixture.example/"], "response_format": fmt,
    }).json()[0]
    assert any("large_detailed_response" in w for w in result["warnings"]) == (fmt == "detailed")
    assert ("text_layer_blocks" in result["extraction"]["pages"][0]) == (fmt == "detailed")
    assert row["warnings"] == []


@pytest.mark.parametrize("transport", ["direct", "tls"])
def test_connected_slow_body_retains_read_allowance(monkeypatch, transport):
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    if transport == "tls":
        pytest.importorskip("curl_cffi")
    data = b"<html><body>" + b"Retained evidence. " * 100 + b"</body></html>"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data[:20])
            self.wfile.flush()
            time.sleep(0.15)
            self.wfile.write(data[20:])

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    monkeypatch.setattr(fetch, "CONNECT_TIMEOUT", 0.05)
    monkeypatch.setattr(fetch, "ENABLE_TLS", True)
    monkeypatch.setattr(fetch, "TLS_TIMEOUT", 1)
    monkeypatch.setattr(fetch, "_throttle", lambda *a: None)
    try:
        url = f"http://127.0.0.1:{httpd.server_port}/"
        if transport == "direct":
            payload, reason, _ = fetch._tier_direct_once(url, 1)
        else:
            payload, reason, _ = fetch._tier_tls_once(url)
        assert reason == "" and payload["html"].encode() == data
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=1)


def test_static_page_rule_accepts_text_pages_and_rejects_app_shells():
    from dethrottled import fetch as f
    page = ("<html><head><title>Example Domain</title><script src=/s.js></script></head>"
            "<body><h1>Example Domain</h1><p>" + "This domain is for use in examples. " * 4
            + "</p></body></html>")
    assert f._static_page(page, 150)
    assert not f._static_page(page.replace("<body>", '<body><div id="root"></div>'), 150)
    inline = "<script>" + "x=1;" * 600 + "</script></head>"
    assert not f._static_page(page.replace("</head>", inline), 150)
    assert not f._static_page(page + "<script src=a.js></script>" * 4, 150)
    assert not f._static_page(page + " " * 5000, 150)  # far more markup than text


def test_a_short_static_page_keeps_its_title(monkeypatch):
    from dethrottled import fetch as f
    page = ("<!doctype html><html><head><title>Example Domain</title>"
            "<script src=/s.js></script></head><body><p>"
            + "This domain is for use in documentation examples without permission. " * 2
            + "</p></body></html>")
    monkeypatch.setattr(f, "_tier_direct", lambda *a, **k: ({"html": page}, "", "https://example.com/"))
    result = f.fetch_and_extract("https://example.com/", max_chars=5000)
    assert result["tier"].startswith("direct") and result["title"] == "Example Domain"


def test_product_pages_get_a_short_cache_lifetime():
    """A Walmart listing removed after 18 Nov 2026 was served from cache on 26 Nov."""
    from dethrottled import fetch as f
    product = {"page_metadata": {"types": ["Product"]}, "content_type": "html",
               "url": "https://shop.example/anything"}
    assert f.volatility(product, product["url"]) == "product"
    assert f.volatility({}, "https://www.walmart.com/ip/Some-Phone/18608023851") == "product"
    assert f.volatility({"published": "2026-01-01"},
                        "https://news.example.substack.com/p/a-long-article-slug") != "product"
    assert f.cache_lifetime(product, product["url"]) == f.CACHE_PRODUCT_SECONDS
    from datetime import datetime, timedelta, timezone
    old = dict(product, retrieved_at=(datetime.now(timezone.utc)
                                      - timedelta(days=2)).isoformat())
    assert not f._within_current_lifetime(old, product["url"])


# ── a trickling body stops at the page budget (2026-12-19: 311 s on a 25 s budget) ──

class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _streamed_pdf(clock, chunk_bytes, seconds_per_chunk, total, consumed):
    def chunks(_size):
        sent = 0
        while sent < total:
            clock.now += seconds_per_chunk
            piece = (b"%PDF-1.7\n" if sent == 0 else b"") + b"x" * chunk_bytes
            piece = piece[:total - sent]
            sent += len(piece)
            consumed.append(len(piece))
            yield piece
    return lambda url, **kw: SimpleNamespace(
        status_code=200, url=url, close=lambda: None, iter_content=chunks,
        headers={"Content-Type": "application/pdf", "Content-Length": str(total)})


def _read_within_budget(monkeypatch, clock, get, budget=25.0):
    monkeypatch.setattr(fetch.time, "monotonic", clock)
    monkeypatch.setattr(fetch, "_throttle", lambda *a: None)
    monkeypatch.setattr(fetch, "_binary_payload",
                        lambda blob, url, *a: ({"text": "parsed", "bytes": len(blob)}, "", url))
    token = fetch._BODY_WINDOW.set((clock.now, budget))
    try:
        return fetch._tier_direct_once("https://slow.example/paper.pdf", 20, get=get)
    finally:
        fetch._BODY_WINDOW.reset(token)


def test_a_trickling_download_stops_at_the_page_budget(monkeypatch):
    consumed, clock = [], _Clock()
    get = _streamed_pdf(clock, 10_000, 1.0, 1_866_601, consumed)  # ~10 KB/s, like Stanford's
    payload, reason, _ = _read_within_budget(monkeypatch, clock, get)
    assert payload == {} and reason.startswith("download_timeout:")
    assert "page budget 25s" in reason
    assert sum(consumed) < 300_000  # stopped near the budget, not after three minutes


def test_a_fast_large_download_past_the_budget_still_finishes(monkeypatch):
    consumed = []
    clock = _Clock()
    total = 20 * 1024 * 1024  # 0.5 MB/s: 40 s in all, inside twice the 25 s budget
    get = _streamed_pdf(clock, 512 * 1024, 1.0, total, consumed)
    payload, reason, _ = _read_within_budget(monkeypatch, clock, get)
    assert not reason and payload["text"] == "parsed" and sum(consumed) == total


def test_a_direct_read_outside_the_ladder_has_no_body_deadline(monkeypatch):
    consumed = []
    clock = _Clock()
    monkeypatch.setattr(fetch.time, "monotonic", clock)
    monkeypatch.setattr(fetch, "_throttle", lambda *a: None)
    monkeypatch.setattr(fetch, "_binary_payload",
                        lambda blob, url, *a: ({"text": "parsed"}, "", url))
    get = _streamed_pdf(clock, 10_000, 1.0, 200_000, consumed)
    payload, reason, _ = fetch._tier_direct_once("https://slow.example/a.pdf", 20, get=get)
    assert not reason and sum(consumed) == 200_000


def test_each_read_gets_a_fresh_window_and_leaves_none_behind():
    seen = []

    @fetch._fresh_body_window
    def read():
        fetch._BODY_WINDOW.set((1.0, 25.0))
        seen.append(fetch._BODY_WINDOW.get())

    read()
    assert seen == [(1.0, 25.0)] and fetch._BODY_WINDOW.get() is None


def test_a_stopped_download_is_reported_as_a_timeout():
    from dethrottled.server import _failure_kind
    kind, sentence = _failure_kind({}, [{
        "tier": "direct", "outcome": "failed",
        "reason": "download_timeout:240000 of 1866601 bytes in 26s (page budget 25s)"}])
    assert kind == "timeout" and "too slowly" in sentence

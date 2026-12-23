"""Every response field the API guide documents must be on the wire (1.10).

Several 1.9.x releases documented fields the wire did not carry in every case
(produced_by_version on cached reads, the version header through the
adapters, render_browser and assessment_scope on failed reads); agents found
each one after release. docs/API.md marks the documented fields with
`<!-- wire-fields NAME: field field ... -->` (and `wire-headers`) comments;
this test drives a fixture request for each NAME and fails when a documented
field is absent. A new marker without a fixture here fails too, so the list
cannot quietly outgrow the check. The adapters' own headers and fields are
checked by scripts/verify_adapter.py.
"""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dethrottled import search as fs
from dethrottled import server as srv

GUIDE = Path(__file__).resolve().parents[1] / "docs" / "API.md"
MARKERS = re.findall(r"<!-- wire-(fields|headers) ([a-z-]+): ([^>]*?) -->",
                     GUIDE.read_text(encoding="utf-8"))


@pytest.fixture
def client(monkeypatch, tmp_path):
    from dethrottled.evidence import Documents
    monkeypatch.setattr(srv, "_documents", Documents(tmp_path / "evidence.sqlite"))
    # No corpus indexing in fixtures: a queued job opens the shared corpus on
    # disk and the next fixture waits for it.
    monkeypatch.setattr(srv, "index_fetched", lambda rows: 0)
    monkeypatch.setattr(fs, "search", lambda *a, **k: (
        [{"url": "https://example.org/a", "title": "A documented field fixture",
          "snippet": "Field fixture text.", "engine": "web-tls-ddg-lite"}],
        {"per_source": {"web": 1}}))
    return TestClient(srv.app)


def _ok(url, **kwargs):
    return {"ok": True, "text": "Readable fixture page text. " * 40, "tier": "direct",
            "extractor": "trafilatura", "url": url, "cached": False}


def _failed(url, **kwargs):
    return {"ok": False, "cached": False, "tier": "render", "acquisition": {"rendered": True},
            "reason": "direct:http_404 | render:render_target_http_404",
            "acquisition_attempts": [
                {"tier": "direct", "outcome": "failed", "reason": "http_404",
                 "http_status": 404},
                {"tier": "render", "outcome": "failed", "reason": "render_target_http_404"}]}


def response_for(name, client, monkeypatch):
    if name in {"search-envelope", "search-row"}:
        body = client.post("/v2/search", json={"query": "documented fields"}).json()
        return body if name == "search-envelope" else body["results"][0]
    if name in {"fetch", "fetch-failed"}:
        monkeypatch.setattr(srv.fetcher, "fetch_and_extract",
                            _ok if name == "fetch" else _failed)
        # recovery=manual: the fixture tests the failed row, not browser recovery.
        # A URL of its own: the fetch fixture just read example.org/a, and a
        # second read of the same page waits on that page's read slot.
        return client.post("/fetch", json={
            "url": "https://example.org/a" if name == "fetch" else "https://gone.example.net/x",
            "recovery": "manual"}).json()[0]
    if name in {"research", "research-summary"}:
        monkeypatch.setattr(srv, "_extract_row", lambda url, max_chars, **k: {
            "url": url, "quality": "ok", "content": "Field fixture evidence text.",
            "tier": "direct/trafilatura", "title": ""})
        monkeypatch.setattr(srv.research_engine, "public_url", lambda url: True)
        body = client.post("/research", json={"question": "documented fields fixture"}).json()
        return body if name == "research" else body["summary"]
    if name == "status-components":
        return client.get("/v2/status").json()["components"]
    if name == "stats":
        return client.get("/stats").json()
    if name == "capabilities-contract":
        return client.get("/v2/capabilities").json()["client_contract"]
    if name == "drive-events":
        monkeypatch.setattr(srv.fs, "browser_drive", lambda payload: {
            "ok": True, "steps": [], "events": {"network_policy_blocks": []},
        })
        return client.post("/drive", json={"url": "https://example.org/"}).json()["events"]
    raise AssertionError("docs/API.md marks %r but this test has no fixture for it" % name)


@pytest.mark.parametrize("kind,name,fields", MARKERS, ids=[m[1] for m in MARKERS])
def test_documented_fields_reach_the_wire(kind, name, fields, client, monkeypatch):
    expected = fields.split()
    if kind == "headers":
        reply = client.get("/health")
        missing = [h for h in expected if h not in reply.headers]
    else:
        body = response_for(name, client, monkeypatch)
        missing = [f for f in expected if f not in body]
    assert not missing, "documented in docs/API.md (%s) but absent: %s" % (name, missing)


def test_the_guide_marks_fields_at_all():
    assert len(MARKERS) >= 8

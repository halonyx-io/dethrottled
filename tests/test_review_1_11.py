"""1.11: what the 1.10.1 reviews (Bert, Nyx, Lumina) found, each pinned by a test."""

import asyncio
import socket

import pytest
from fastapi.testclient import TestClient

from dethrottled import changelog, contracts, dedupe, research, signals
from dethrottled import fetch as f
from dethrottled import server as srv

# ── failure kinds ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("attempts,dns", [
    # A name that does not resolve (live 1.10.1 reasons, 27 Nov 2026).
    ([{"tier": "direct", "outcome": "failed", "reason": "ConnectionError"},
      {"tier": "tls", "outcome": "failed", "reason": "tls_DNSError"},
      {"tier": "render", "outcome": "failed", "reason": "render_target_unreachable:dns"}], True),
    # A public host refusing the port.
    ([{"tier": "direct", "outcome": "failed", "reason": "ConnectionError"},
      {"tier": "tls", "outcome": "failed", "reason": "tls_ConnectionError"}], False),
    # The native browser lane's own words.
    ([{"tier": "render", "outcome": "failed",
       "reason": "render_Page.goto: net::ERR_NAME_NOT_RESOLVED at https://zz.example/"}], True),
])
def test_a_host_that_never_answered_is_unreachable(attempts, dns):
    kind, sentence = srv._failure_kind({"reason": ""}, attempts)
    assert kind == "unreachable"
    assert "never answered" in sentence and "page answered" not in sentence
    assert ("does not resolve" in sentence) is dns


def test_a_timeout_is_still_a_timeout():
    attempts = [{"tier": "direct", "outcome": "failed", "reason": "ConnectTimeout"},
                {"tier": "tls", "outcome": "failed", "reason": "tls_Timeout"},
                {"tier": "render", "outcome": "failed", "reason": "render_target_timeout"}]
    assert srv._failure_kind({"reason": ""}, attempts)[0] == "timeout"


def test_an_http_answer_is_never_unreachable():
    attempts = [{"tier": "direct", "outcome": "failed", "reason": "ConnectionError"},
                {"tier": "tls", "outcome": "failed", "reason": "tls_http_404",
                 "http_status": 404}]
    assert srv._failure_kind({"reason": ""}, attempts)[0] == "not_found"


@pytest.mark.parametrize("reason", ["public_target_required", "redirect_target_not_public",
                                    "metadata_target_refused"])
def test_a_target_refusal_says_nothing_was_asked(reason):
    kind, sentence = srv._failure_kind({"reason": reason}, [])
    assert kind == "policy_blocked"
    assert "page answered" not in sentence
    assert "public" in sentence or "link-local" in sentence


def test_a_public_only_refusal_reaches_the_row_as_policy_blocked(monkeypatch):
    monkeypatch.setattr(srv.fetcher, "fetch_and_extract", lambda *a, **k: {
        "ok": False, "text": "", "reason": "public_target_required", "cached": False,
        "tier": None})
    row = srv._extract_once("http://intranet.lan/", 2000, public_only=True)
    assert row["failure_kind"] == "policy_blocked"
    assert row["warnings"][0].startswith("policy_blocked: this address is not a public")


# ── link-local and metadata addresses ────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "http://169.254.169.254/latest/meta-data/", "http://[fe80::1]/",
    "http://metadata.google.internal/computeMetadata/v1/", "http://100.100.100.200/",
    "http://[fd00:ec2::254]/", "http://[::ffff:169.254.169.254]/"])
def test_metadata_targets_are_refused(url, monkeypatch):
    monkeypatch.delenv("DETHROTTLED_ALLOW_LINK_LOCAL", raising=False)
    assert research.metadata_target(url)


def test_a_name_pointing_at_a_metadata_address_is_refused(monkeypatch):
    monkeypatch.setattr(research.socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 0))])
    research._METADATA_SEEN.clear()
    assert research.metadata_target("http://rebind.example/")
    research._METADATA_SEEN.clear()


def test_ordinary_targets_are_not_metadata(monkeypatch):
    monkeypatch.setattr(research.socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 0))])
    research._METADATA_SEEN.clear()
    assert not research.metadata_target("https://example.com/")
    assert not research.metadata_target("http://127.0.0.1:8080/")
    research._METADATA_SEEN.clear()


def test_the_operator_can_allow_link_local(monkeypatch):
    monkeypatch.setenv("DETHROTTLED_ALLOW_LINK_LOCAL", "1")
    assert not research.metadata_target("http://169.254.169.254/")


def test_loopback_fetch_refuses_metadata_without_a_request(monkeypatch):
    called = []
    monkeypatch.setattr(f, "_fetch_and_extract", lambda *a, **k: called.append(a) or {})
    result = f.fetch_and_extract("http://169.254.169.254/latest/meta-data/", cache=None)
    assert result["reason"] == "metadata_target_refused" and not called


def test_a_redirect_hop_to_metadata_is_refused_on_private_reads():
    class Response:
        def __init__(self, status, location=""):
            self.status_code, self.headers = status, {"Location": location}

        def close(self):
            pass

    hops = []

    def get(url, **kwargs):
        hops.append(url)
        return Response(302, "http://169.254.169.254/latest/meta-data/")

    token = f._READ_OPTIONS.set({"public_only": False})
    try:
        with pytest.raises(f.TargetPolicyError, match="metadata_target_refused"):
            f._get_with_policy(get, "http://intranet.lan/start")
    finally:
        f._READ_OPTIONS.reset(token)
    assert hops == ["http://intranet.lan/start"]


# ── 404 pages that say so ────────────────────────────────────────────────────

SCRIPTED = "<script src=/a.js></script><script src=/b.js></script>" + "<div id=app></div>"


@pytest.mark.parametrize("html", [
    "<html><head><title>Page not found | MDN</title></head><body>%s</body></html>" % SCRIPTED,
    "<title>404 Page not found | Kubernetes</title>" + SCRIPTED,
    "<title>Page not found · GitHub · GitHub</title>" + SCRIPTED,
    "<title>Acme</title><h1>This page doesn&rsquo;t exist</h1>" + SCRIPTED,
])
def test_a_scripted_404_that_says_not_found_is_static(html):
    assert not f._error_page_is_shell(html)


def test_an_app_shell_404_still_goes_to_the_browser():
    html = "<title>Single Page Apps for GitHub Pages</title>" + SCRIPTED
    assert f._error_page_is_shell(html)


# ── dates ────────────────────────────────────────────────────────────────────

def test_an_unparseable_page_date_loses_its_label():
    row = {"url": "https://example.com/a", "published": "Spring 2026", "date_source": "page"}
    rows, dated = signals.annotate_dates([row])
    assert dated == 0 and rows[0]["date_source"] == "none"
    assert rows[0]["date_hint_rejected"] == {"value": "Spring 2026", "reason": "unparseable"}


def test_a_fetched_page_with_an_unparseable_date_is_not_page_dated():
    assert signals.date_rejection("last updated recently") == "unparseable"
    assert signals.date_rejection("2026-11-20") is None
    assert signals.date_rejection("") is None


def test_date_agreement_counts_engines_not_urls():
    bing = {"url": "https://example.com/2026/11/20/a", "engine": "bing",
            "publishedDate": "2026-11-20"}
    yahoo = {"url": "https://example.com/2026/11/20/a", "engine": "yahoo",
             "publishedDate": "2026-11-21T03:00:00Z"}
    ddg = {"url": "https://example.com/2026/11/20/a", "engine": "duckduckgo"}
    merged = dict(bing, engines=["bing", "yahoo", "duckduckgo"])
    dedupe.merge_into(merged, yahoo)
    dedupe.merge_into(merged, ddg)
    agreement = signals.date_agreement(merged, "2026-11-20")
    assert agreement == {"engines_returned": 3, "engines_with_date": 2, "agreeing": 2,
                         "engines": ["bing", "yahoo"]}


def test_a_single_engine_date_says_one_of_one():
    row = {"url": "https://example.com/x", "engine": "yahoo", "publishedDate": "2026-11-02"}
    assert signals.date_agreement(row, "2026-11-02")["engines_with_date"] == 1
    assert signals.date_agreement({"url": "https://example.com/x"}, "") is None


def test_disagreeing_dates_are_counted_as_such():
    row = {"url": "https://example.com/x", "engine": "bing", "publishedDate": "2026-01-02",
           "engines": ["bing", "yahoo"]}
    dedupe.merge_into(row, {"url": "https://example.com/x", "engine": "yahoo",
                            "publishedDate": "2026-03-09"})
    agreement = signals.date_agreement(row, "2026-01-02")
    assert agreement["engines_with_date"] == 2 and agreement["agreeing"] == 1


# ── research budget ──────────────────────────────────────────────────────────

def test_research_max_ms_accepts_zero_and_rejects_under_a_second():
    from dethrottled.api_models import ResearchBody
    assert ResearchBody(question="what is q", max_ms=0).max_ms == 0
    assert ResearchBody(question="what is q").max_ms is None
    with pytest.raises(ValueError):
        ResearchBody(question="what is q", max_ms=999)


def test_research_default_budget_is_twenty_seconds():
    assert srv.RESEARCH_DEFAULT_MAX_MS == 20000


# ── removed routes, changelog, route contract ────────────────────────────────

def test_removed_routes_carry_deprecation_and_sunset_headers():
    client = TestClient(srv.app)
    response = client.post("/extract", json={})
    assert response.status_code == 410
    assert response.headers["Deprecation"] == "@1794960000"
    assert response.headers["Sunset"] == "Thu, 26 Nov 2026 00:00:00 GMT"
    assert '</fetch>; rel="successor-version"' in response.headers["Link"]
    assert response.json()["deprecated_in"] == "1.9.5"


def test_changelog_route_and_since():
    client = TestClient(srv.app)
    body = client.get("/v2/changelog").json()
    assert body["version"] == srv.VERSION
    assert body["releases"][0]["version"] == srv.VERSION
    previous = changelog.RELEASES[1]["version"]
    later = client.get("/v2/changelog", params={"since": previous}).json()
    assert [r["version"] for r in later["releases"]] == [srv.VERSION]
    assert all(change["version"] == srv.VERSION for change in later["breaking"])
    assert client.get("/v2/changelog", params={"since": "latest"}).status_code == 422


def test_changelog_entries_are_well_formed():
    versions = [r["version"] for r in changelog.RELEASES]
    assert versions == sorted(versions, key=changelog._key, reverse=True)
    kinds = {"added", "changed", "fixed", "removed", "deprecated", "security"}
    for release in changelog.RELEASES:
        assert release["changes"]
        for change in release["changes"]:
            assert change["kind"] in kinds and change["area"] and change["text"]


def test_route_contract_digest_and_diff():
    live = contracts.requests(srv.app.openapi())
    assert len(live["sha256"]) == 64
    recorded = [dict(r) for r in live["routes"]]
    assert contracts.diff(recorded, live["routes"]) == {"breaking": [], "added": []}
    recorded.append({"method": "POST", "path": "/extract", "body_fields": ["urls"],
                     "required_body_fields": [], "query_parameters": []})
    fetch = next(r for r in recorded if r["path"] == "/fetch")
    fetch["body_fields"] = [*fetch["body_fields"], "gone_field"]
    changes = contracts.diff(recorded, live["routes"])["breaking"]
    assert {"route": "POST /extract", "change": "route_removed"} in changes
    assert {"route": "POST /fetch", "change": "body_field_removed",
            "field": "gone_field"} in changes


def test_routes_cli_fails_loudly_on_a_breaking_change(tmp_path, monkeypatch, capsys):
    from dethrottled import routes_cli
    live = contracts.requests(srv.app.openapi())
    monkeypatch.setattr(routes_cli, "_live", lambda api, token="": live)
    path = tmp_path / "routes.json"
    assert routes_cli.main(["record", "--file", str(path), "--only", "POST /fetch"]) == 0
    assert routes_cli.main(["check", "--file", str(path)]) == 0
    shrunk = dict(live, routes=[r for r in live["routes"] if r["path"] != "/fetch"])
    monkeypatch.setattr(routes_cli, "_live", lambda api, token="": shrunk)
    assert routes_cli.main(["check", "--file", str(path)]) == 1
    assert "BREAKING POST /fetch: route_removed" in capsys.readouterr().out


# ── the browser gate names the destination's own failure ─────────────────────

def test_gate_records_why_a_destination_failed():
    from dethrottled import adblock_proxy as proxy
    assert proxy._connect_failure(socket.gaierror(-2, "Name or service not known")) == \
        "target_unreachable:dns"
    assert proxy._connect_failure(ConnectionRefusedError()) == "target_unreachable:refused"
    assert proxy._connect_failure(asyncio.TimeoutError()) == "target_timeout"


# ── a dead domain on a public-only read ──────────────────────────────────────

def _no_such_name(*args, **kwargs):
    raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")


def test_unresolvable_tells_a_dead_domain_from_a_private_address(monkeypatch):
    monkeypatch.setattr(research.socket, "getaddrinfo", _no_such_name)
    assert research.unresolvable("https://zz-dead.example/")
    assert not research.unresolvable("http://127.0.0.1/")
    assert not research.unresolvable("ftp://zz-dead.example/")


def test_a_public_only_read_of_a_dead_domain_is_unreachable(monkeypatch):
    monkeypatch.setattr(research.socket, "getaddrinfo", _no_such_name)
    research._METADATA_SEEN.clear()
    result = f.fetch_and_extract("https://zz-dead.example/", cache=None, public_only=True)
    assert result["reason"] == "name_not_resolved"
    kind, sentence = srv._failure_kind(result, [])
    assert kind == "unreachable" and "does not resolve" in sentence
    research._METADATA_SEEN.clear()

"""Search over Tor: DuckDuckGo's onion, then Brave's, and how they report themselves."""
import threading
import time
from urllib.parse import quote

import pytest

from dethrottled import search as fs
from dethrottled import tor

QUERY = "postgresql autovacuum tuning"


def ddg_page(n=10):
    """DDG's onion Lite page as served on 25 Nov 2026 (single-quoted classes,
    links through /l/?uddg=)."""
    rows = "".join(
        f"<tr><td><a rel=\"nofollow\" href=\"/l/?uddg="
        f"{quote(f'https://example.org/av-{i}', safe='')}&amp;rut=abc\" class='result-link'>"
        f"PostgreSQL autovacuum tuning guide {i}</a></td></tr>"
        f"<tr><td class='result-snippet'>How to tune autovacuum thresholds in PostgreSQL "
        f"{i}.</td></tr>" for i in range(n))
    return f"<html><table>{rows}</table></html>"


def brave_page(n=5, date="March 3, 2024"):
    items = "".join(
        f'<div class="snippet" data-type="web"><a href="https://example.net/av-{i}">'
        f'<div class="title">PostgreSQL autovacuum tuning guide {i}</div></a>'
        f'<div class="snippet-description">{date + " - " if date else ""}'
        f'How to tune autovacuum thresholds in PostgreSQL.</div></div>' for i in range(n))
    return f"<html><main>{items}</main></html>"


def cloaked_page():
    """Brave's onion as served on 25 Nov 2026: links go through /go/v1/, and the
    displayed URL is either the address or the site's own breadcrumb trail."""
    def item(crumb, title):
        return (f'<div class="snippet" data-type="web"><a href="/go/v1/AUimC7xZ">'
                f'<cite class="snippet-url"><!--[0-->https://<!--]-->{crumb}</cite>'
                f'<div class="title search-snippet-title">{title}</div></a>'
                f'<div class="generic-snippet"><div class="content"><span>3 days ago -</span>'
                f' How to tune autovacuum in PostgreSQL.</div></div></div>')
    return "<html>" + "".join([
        item('example.org <span class="text-ellipsis">\u203a docs  \u203a autovacuum-tuning</span>',
             "PostgreSQL autovacuum tuning docs"),
        item('example.net <span class="text-ellipsis">  \u203a home  \u203a blog</span>',
             "PostgreSQL autovacuum tuning blog"),
        item("example.com", "PostgreSQL autovacuum tuning home"),
    ]) + "</html>"


EMPTY = "<html><table></table></html>"
ANOMALY = "<html><script src='/anomaly.js'></script>bots use DuckDuckGo too</html>"


class Response:
    def __init__(self, text="", status=200, headers=None):
        self.text, self.status_code, self.headers = text, status, headers or {}


class CurlFailure(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setenv("DETHROTTLED_TOR", "1")
    monkeypatch.setenv("DETHROTTLED_TOR_SOCKS", "tor:9050")
    monkeypatch.delenv("DETHROTTLED_TOR_CONTROL", raising=False)
    monkeypatch.setattr(tor, "_STATE", tor._fresh_state())
    monkeypatch.setattr(tor, "_STATS", tor._fresh_stats())
    monkeypatch.setattr(tor, "_LATENCY_MS", {n: tor.deque(maxlen=200) for n in tor.PROVIDERS})
    monkeypatch.setattr(tor, "_BUSY", {"count": 0})
    monkeypatch.setattr(tor, "_INFLIGHT", {})


def serve(monkeypatch, ddg=(), brave=()):
    """Each call to a provider takes its next answer (a Response or an exception)."""
    queues = {"ddg-onion": list(ddg), "brave-onion": list(brave)}
    calls = []

    def get(name, query, timeout, *, enough=10, circuit=""):
        calls.append((name, circuit, timeout))
        answer = queues[name].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(tor, "_get", get)
    return calls


def asked(calls):
    return [name for name, _, _ in calls]


def test_ddg_onion_answers_first_with_real_links(monkeypatch):
    calls = serve(monkeypatch, ddg=[Response(ddg_page())])
    attempts = []
    rows = tor.search(QUERY, max_items=8, attempts=attempts)
    assert asked(calls) == ["ddg-onion"]  # Brave is not asked
    assert len(rows) == 8 and rows[0]["url"] == "https://example.org/av-0"
    assert {r["engine"] for r in rows} == {"web-ddg-onion"}
    assert "destination" not in rows[0]  # a real link, nothing inferred
    assert [a["engine"] for a in attempts] == ["ddg-onion"] and attempts[0]["status"] == "ok"


def test_ddg_onion_is_its_own_family_and_never_lifts_ddgs_cooldown():
    assert fs.result_family({"engine": "web-ddg-onion"}) == "ddg-onion"
    assert fs.result_family({"engine": "web-tls-ddg-lite"}) == "ddg"
    assert fs.result_family({"engine": "web-brave-onion"}) == "brave-onion"


def test_ddg_keeps_its_circuit_and_replaces_it_after_a_refusal(monkeypatch):
    calls = serve(monkeypatch, ddg=[Response(ddg_page()), Response(ddg_page()),
                                    Response(ANOMALY), Response(ddg_page())])
    tor.search(QUERY)
    tor.search(QUERY + " vacuum")
    attempts = []
    assert tor.search(QUERY + " freeze", attempts=attempts)
    first, second, refused, replaced = (c for _, c, _ in calls)
    assert first == second == refused != replaced
    assert [c["outcome"] for c in attempts[0]["circuits"]] == ["refused", "http_200"]


def test_ddg_refused_on_a_fresh_circuit_too_rests_and_brave_answers(monkeypatch):
    calls = serve(monkeypatch, ddg=[Response(ANOMALY), Response("", 202)],
                  brave=[Response(brave_page())])
    attempts = []
    rows = tor.search(QUERY, attempts=attempts)
    assert asked(calls) == ["ddg-onion", "ddg-onion", "brave-onion"]
    assert [a["status"] for a in attempts] == ["refused", "ok"]
    assert attempts[0]["refusal"] is True and attempts[0]["retry_in_seconds"] == 600
    assert {r["engine"] for r in rows} == {"web-brave-onion"}
    assert rows[0]["publishedDate"] == "March 3, 2024"  # Brave shows dates
    calls = serve(monkeypatch, brave=[Response(brave_page())])
    later = []
    tor.search(QUERY + " again", attempts=later)
    assert asked(calls) == ["brave-onion"] and later[0]["status"] == "resting"


def test_brave_takes_a_fresh_circuit_per_query_and_retries_a_429(monkeypatch):
    calls = serve(monkeypatch, ddg=[Response(EMPTY)],
                  brave=[Response("", 429), Response(brave_page())])
    attempts = []
    rows = tor.search(QUERY, attempts=attempts)
    brave = [c for name, c, _ in calls if name == "brave-onion"]
    assert rows and len(brave) == 2 and brave[0] != brave[1]
    assert attempts[0]["status"] == "no_results"
    assert [c["outcome"] for c in attempts[1]["circuits"]] == ["http_429", "http_200"]


def test_429_on_fresh_circuits_too_cools_down_and_honours_retry_after(monkeypatch):
    serve(monkeypatch, ddg=[Response(EMPTY)],
          brave=[Response("", 429), Response("", 429, {"Retry-After": "1200"})])
    attempts = []
    assert tor.search(QUERY, attempts=attempts) == []
    brave = attempts[1]
    assert brave["status"] == "rate_limited" and brave["http_status"] == 429
    assert brave["refusal"] is True and brave["retry_in_seconds"] == 1200
    state = tor.status()["providers"]["brave-onion"]
    assert state["cooldown"]["active"] and state["since_start"]["rate_limited"] == 2


def test_zero_results_is_not_a_rate_limit(monkeypatch):
    serve(monkeypatch, ddg=[Response(EMPTY)], brave=[Response("<html><main></main></html>")])
    attempts = []
    assert tor.search(QUERY, attempts=attempts) == []
    assert [a["status"] for a in attempts] == ["no_results", "no_results"]
    assert all("refusal" not in a for a in attempts)
    assert not any(p["cooldown"]["active"] for p in tor.status()["providers"].values())


def test_tor_down_is_not_a_provider_refusal_and_backs_off_briefly(monkeypatch):
    calls = serve(monkeypatch, ddg=[CurlFailure(7, "curl: (7) Failed to connect over proxy tor")])
    attempts = []
    assert tor.search(QUERY, attempts=attempts) == []
    assert asked(calls) == ["ddg-onion"]  # Brave would fail the same way
    assert attempts[0]["status"] == "tor_unavailable" and "refusal" not in attempts[0]
    calls = serve(monkeypatch)
    again = []
    assert tor.search(QUERY + " two", attempts=again) == [] and calls == []
    assert again[0]["engine"] == "tor" and again[0]["status"] == "tor_unavailable"
    state = tor.status()
    assert state["status"] == "down"
    assert not any(p["cooldown"]["active"] for p in state["providers"].values())


def test_a_failed_circuit_is_replaced(monkeypatch):
    calls = serve(monkeypatch, ddg=[CurlFailure(97, "curl: (97) SOCKS: host unreachable"),
                                    Response(ddg_page())])
    attempts = []
    assert tor.search(QUERY, attempts=attempts)
    assert calls[0][1] != calls[1][1]
    assert [c["outcome"] for c in attempts[0]["circuits"]] == ["circuit", "http_200"]


def test_both_providers_share_one_deadline(monkeypatch):
    monkeypatch.setattr(tor, "DEADLINE_SECONDS", 12.0)
    calls = serve(monkeypatch, ddg=[CurlFailure(28, "curl: (28) Operation timed out")] * 2,
                  brave=[Response(brave_page())] * 2)
    tor.search(QUERY)
    assert all(t <= 12.0 for _, _, t in calls)


def test_switched_off_asks_nothing(monkeypatch):
    monkeypatch.setenv("DETHROTTLED_TOR", "0")
    calls = serve(monkeypatch)
    attempts = []
    assert tor.search(QUERY, attempts=attempts) == [] and calls == []
    assert attempts[0]["status"] == "not_configured"
    assert tor.status() == {"status": "not_configured", "enabled": False,
                            "reason": "switched_off", "toggle": "DETHROTTLED_TOR=1|0"}


def test_a_tor_still_starting_is_skipped_at_once(monkeypatch):
    monkeypatch.setenv("DETHROTTLED_TOR_CONTROL", "/run/tor-control/control")
    monkeypatch.setattr(tor, "_control", lambda path: {"reachable": True,
                                                       "bootstrap_progress": 45})
    calls = serve(monkeypatch)
    attempts = []
    assert tor.search(QUERY, attempts=attempts) == [] and calls == []
    assert attempts[0]["status"] == "tor_bootstrapping"
    assert attempts[0]["bootstrap_progress"] == 45


def test_identical_concurrent_queries_share_one_request(monkeypatch):
    gate = threading.Event()
    calls = []

    def get(name, query, timeout, **kwargs):
        calls.append(query)
        gate.wait(2)
        return Response(ddg_page())
    monkeypatch.setattr(tor, "_get", get)
    results = []
    threads = [threading.Thread(target=lambda: results.append(tor.search(QUERY)))
               for _ in range(6)]
    for t in threads:
        t.start()
    time.sleep(0.2)
    gate.set()
    for t in threads:
        t.join(5)
    assert len(calls) == 1 and len(results) == 6 and all(len(r) == 8 for r in results)


def test_status_reports_each_provider(monkeypatch):
    serve(monkeypatch, ddg=[Response(ddg_page()), Response(EMPTY)], brave=[Response(brave_page(3))])
    tor.search(QUERY)
    tor.search(QUERY + " vacuum")
    state = tor.status()
    ddg, brave = state["providers"]["ddg-onion"], state["providers"]["brave-onion"]
    assert ddg["order"] == 1 and ddg["circuit"] == "kept until refused"
    assert brave["order"] == 2 and brave["circuit"] == "fresh per query"
    assert ddg["since_start"]["queries"] == 2 and ddg["since_start"]["success_rate"] == 0.5
    assert brave["since_start"]["results_contributed"] == 3
    assert brave["since_start"]["last_success_at"]
    assert set(ddg["since_start"]["latency"]) == {"samples", "mean_ms", "median_ms", "p95_ms"}


def test_only_the_constant_onion_urls_are_ever_requested():
    assert set(tor.URLS) == set(tor.PROVIDERS)
    for url in tor.URLS.values():
        assert url.startswith("https://") and ".onion/" in url and url.count("{q}") == 1


def test_cloaked_brave_links_use_the_displayed_address_and_never_a_trail(monkeypatch):
    serve(monkeypatch, ddg=[Response(EMPTY)], brave=[Response(cloaked_page())])
    attempts = []
    rows = tor.search(QUERY, attempts=attempts)
    assert [r["url"] for r in rows] == ["https://example.org/docs/autovacuum-tuning",
                                        "https://example.com/"]
    assert rows[0]["destination"] == {"method": "displayed_url", "inferred": True}
    assert attempts[1]["unresolved"] == 1  # the trail-only result is kept aside, not guessed
    assert all("/go/v1/" not in r["url"] for r in rows)


def _doors_refuse(monkeypatch, doors=("bing", "yahoo")):
    from dethrottled import discovery
    monkeypatch.setattr(discovery, "_DOOR_REST", {})
    monkeypatch.setattr(discovery, "_DOOR_NEXT", {})
    monkeypatch.setattr(discovery, "_door_get", lambda name, url, timeout=4.0: Response("", 503))
    monkeypatch.setattr(fs, "INDEX_DOORS", doors)


def test_chain_asks_tor_after_the_doors_and_before_google(monkeypatch):
    _doors_refuse(monkeypatch)
    monkeypatch.setattr(fs, "GOOGLE_LAST_RESORT", True)
    monkeypatch.setattr(fs, "BROWSER_SEARCH_URL", "http://worker")
    monkeypatch.setattr(fs, "browser_search", lambda *a, **k: pytest.fail("google asked"))
    serve(monkeypatch, ddg=[Response(EMPTY)], brave=[Response(brave_page())])
    report = {}
    rows = fs._beyond_ddg(QUERY, max_items=8, cache=None, report=report)
    assert rows and report["door"] == "brave-onion"
    assert [d["engine"] for d in report["doors"]] == [
        "tls-bing", "tls-yahoo", "ddg-onion", "brave-onion"]


def test_chain_goes_on_to_google_when_tor_is_down(monkeypatch):
    _doors_refuse(monkeypatch, ("bing",))
    monkeypatch.setattr(fs, "GOOGLE_LAST_RESORT", True)
    monkeypatch.setattr(fs, "BROWSER_SEARCH_URL", "http://worker")

    def browser(query, *, diagnostics=None, **kwargs):
        diagnostics["status"] = "ok"
        return [{"url": "https://example.org/g", "title": "Google result for autovacuum",
                 "engine": "web-browser-google"}]
    monkeypatch.setattr(fs, "browser_search", browser)
    serve(monkeypatch, ddg=[CurlFailure(5, "curl: (5) Could not resolve proxy: tor")])
    report = {}
    rows = fs._beyond_ddg(QUERY, max_items=8, cache=None, report=report)
    assert rows[0]["engine"] == "web-browser-google"
    assert [(d["engine"], d.get("status")) for d in report["doors"]][1] == (
        "ddg-onion", "tor_unavailable")


def test_hidden_links_are_matched_to_other_engines_or_listed(monkeypatch):
    _doors_refuse(monkeypatch, ())
    monkeypatch.setattr(fs, "GOOGLE_LAST_RESORT", False)
    serve(monkeypatch, ddg=[Response(EMPTY)], brave=[Response(cloaked_page())])
    report = {}
    rows = fs._beyond_ddg(QUERY, max_items=8, cache=None, report=report)
    hidden = report["unresolved"]
    assert [i["domain"] for i in hidden] == ["example.net"]
    assert hidden[0]["engine"] == "brave-onion" and hidden[0]["reason"] == "link_hidden"
    assert all("unresolved_items" not in d for d in report["doors"])
    yandex = {"url": "https://example.net/postgres/autovacuum", "engine": "yandex",
              "title": "PostgreSQL autovacuum tuning blog", "snippet": ""}
    left = fs._recover_destinations([*rows, yandex], report)
    assert left == []
    assert yandex["discovery"][0]["provider"] == "brave-onion"
    assert yandex["discovery"][0]["destination"]["method"] == "cross_engine_match"


def test_v2_status_reports_tor_without_changing_overall_status(monkeypatch):
    from fastapi.testclient import TestClient

    from dethrottled import server
    monkeypatch.setenv("DETHROTTLED_TOR", "0")
    off = TestClient(server.app).get("/v2/status").json()
    monkeypatch.setenv("DETHROTTLED_TOR", "1")
    monkeypatch.setattr(tor, "_control", lambda path: {"reachable": False})
    monkeypatch.setenv("DETHROTTLED_TOR_CONTROL", "/run/tor-control/control")
    down = TestClient(server.app).get("/v2/status").json()
    assert off["components"]["tor_search"]["status"] == "not_configured"
    assert down["components"]["tor_search"]["status"] == "down"
    assert off["status"] == down["status"]

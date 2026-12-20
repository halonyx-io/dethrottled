"""The render tier after Crawl4AI (1.9.0): whole-page text, 401/403 escalation, old names."""
import pytest
from test_fetch_internals import ARTICLE

from dethrottled import extract
from dethrottled import fetch as f
from dethrottled import waymarks as w


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(f, "_throttle", lambda domain: None)
    monkeypatch.setattr(f, "RENDER_URL", "http://renderer.invalid")
    monkeypatch.setattr(f, "TLS_HEDGE_SECONDS", 0)
    f._tier_rest.clear()


def test_rendered_text_keeps_controls_and_the_whole_page():
    html = ("<html><body><nav>Docs Blog</nav><main><p>An article paragraph.</p></main>"
            "<button>GET /pet/findByStatus Finds pets by status</button>"
            "<script>var hidden = 'not text';</script></body></html>")
    text = extract.rendered_text(html)
    assert "Finds pets by status" in text      # Swagger keeps operations in buttons
    assert "An article paragraph." in text and "Docs Blog" in text
    assert "not text" not in text
    assert extract.rendered_text("") == ""
    # Crawl4AI's markdown split these words ("_ser_ ializing"); 1.8 unwrapped
    # the tags first. Whole-page text keeps them whole by itself.
    assert extract.rendered_text("<p>for <em>ser</em>ializing, <b>very</b> clear</p>") == (
        "for serializing, very clear")


def test_a_long_rendered_article_keeps_its_first_and_last_markers():
    page = ('<html><head><base href="https://example.org/papers/"></head><body><article>'
            "<h1>Complete evidence</h1><p>First marker quartz-782</p>"
            + "<p>Substantial evidence about browsers and content.</p>" * 40
            + '<a href="appendix">Appendix</a><p>Final marker jade-382</p></article></body></html>')
    result, reason, _ = f._render_payload({"html": page}, "https://example.org")
    assert not reason and "quartz-782" in result["text"] and "jade-382" in result["text"]


def test_a_blank_render_is_not_content():
    result, reason, _ = f._render_payload(
        {"html": "<html><body><script>1+1</script></body></html>"}, "https://example.org")
    assert result == {} and reason == "render_empty"


def test_rendered_payload_uses_page_text_not_a_supplied_markdown():
    page = "<html><body><h1>Title</h1><p>" + "Rendered evidence. " * 30 + "</p></body></html>"
    result, reason, _ = f._render_payload({"html": page, "markdown": "stale " * 100}, "https://x.example")
    assert not reason and "Rendered evidence." in result["text"] and "stale" not in result["text"]


@pytest.mark.parametrize("status", [401, 403])
def test_a_render_refusal_escalates_to_the_headed_browser(monkeypatch, status):
    monkeypatch.setenv("DETHROTTLED_BROWSER_SEARCH_URL", "http://browser.invalid")
    order = []

    def step(name, out):
        def run(url, *a, **k):
            order.append(name)
            return out(url)
        return run
    monkeypatch.setattr(f, "_tier_direct", step("direct", lambda u: ({}, "http_404", u)))
    monkeypatch.setattr(f, "_tier_tls", step("tls", lambda u: ({}, "tls_http_404", u)))
    monkeypatch.setattr(f, "_tier_render",
                        step("render", lambda u: ({}, "render_target_http_%d" % status, u)))
    monkeypatch.setattr(f, "_tier_headed", step("headed", lambda u: ({"html": ARTICLE}, "", u)))
    result = f.fetch_and_extract("https://markets.example.com/live", max_chars=5000)
    assert order[-2:] == ["render", "headed"] and result["tier"].startswith("headed")


def test_a_render_404_does_not_wake_the_headed_browser(monkeypatch):
    monkeypatch.setenv("DETHROTTLED_BROWSER_SEARCH_URL", "http://browser.invalid")
    monkeypatch.setattr(f, "_tier_direct", lambda u, *a, **k: ({}, "http_404", u))
    monkeypatch.setattr(f, "_tier_tls", lambda u: ({}, "tls_http_404", u))
    monkeypatch.setattr(f, "_tier_render", lambda u: ({}, "render_target_http_404", u))
    monkeypatch.setattr(f, "_tier_headed", lambda u: pytest.fail("a missing page needs no browser"))
    assert not f.fetch_and_extract("https://gone.example.com/x", max_chars=5000)["ok"]


def test_the_renderer_reads_only_its_current_setting_names():
    # Until 1.11.3 the guides said the 1.8 DETHROTTLED_CRAWL4AI_* names were still
    # read. A test of the helper alone passed while every call site passed the new
    # name twice, so test what the module actually reads, in a fresh process.
    import os
    import subprocess
    import sys
    env = {k: v for k, v in os.environ.items() if not k.startswith("DETHROTTLED_RENDER")}
    env.update(DETHROTTLED_CRAWL4AI_TIMEOUT="40", DETHROTTLED_CRAWL4AI_URL="http://old:11235",
               DETHROTTLED_RENDER_PAGE_MS="9000")
    out = subprocess.run([sys.executable, "-c", "from dethrottled import fetch as f; "
                          "print(f.RENDER_TIMEOUT, repr(f.RENDER_URL), f.RENDER_PAGE_MS)"],
                         env=env, capture_output=True, text=True, check=True).stdout.split()
    assert out == ["25", "''", "9000"]


def test_waymarks_saved_before_190_are_read_under_the_new_step_name():
    state = {"k": {"tiers": {"crawl4ai": {"streak": 3}}, "won": {"crawl4ai": 1.0, "tls": 2.0}}}
    w._rename_legacy_steps(state)
    assert state["k"]["tiers"] == {"render": {"streak": 3}}
    assert state["k"]["won"] == {"render": 1.0, "tls": 2.0}
    assert "render" in w.LADDER and "crawl4ai" not in w.LADDER


def test_render_is_the_restable_tier():
    assert "render" in f._RESTABLE_TIERS


def test_render_reports_whether_the_browser_was_reused():
    html = ("<html><body><main>" + "<p>Rendered article text for the reader.</p>" * 20
            + "</main></body></html>")
    payload = {"url": "https://example.org/a", "html": html,
               "dnb": {"browser_reused": True, "browser_age_seconds": 42.0,
                       "context_reused": False, "elapsed_ms": 900}}
    result, reason, _ = f._render_payload(payload, "https://example.org/a")
    assert reason == "" and result["render_browser"] == {
        "browser_reused": True, "browser_age_seconds": 42.0, "context_reused": False}
    plain, _, _ = f._render_payload({"url": "https://example.org/a", "html": html},
                                    "https://example.org/a")
    assert "render_browser" not in plain


def test_render_reports_where_the_browser_time_went():
    html = ("<html><body><main>" + "<p>Rendered article text for the reader.</p>" * 20
            + "</main></body></html>")
    phases = {"navigate_ms": 556, "wait_for_ms": 0, "settle_ms": 501,
              "settle_outcome": "network_idle", "scroll_ms": 611,
              "selector": "#private", "nested": {"x": 1}}
    payload = {"url": "https://example.org/a", "html": html,
               "dnb": {"browser_reused": True, "phases": phases}}
    result, _, _ = f._render_payload(payload, "https://example.org/a")
    assert result["render_browser"]["phases"] == {
        "navigate_ms": 556, "wait_for_ms": 0, "settle_ms": 501,
        "settle_outcome": "network_idle", "scroll_ms": 611}


class _Reply:
    def __init__(self, body, status=200):
        self.status_code, self._body, self.headers = status, body, {}

    def json(self):
        return self._body


def test_a_failed_render_still_reports_its_browser(monkeypatch):
    """Lumina, 1.9.8: render_browser appeared only on success, so three failed
    Walmart reads could not say what the renderer had done."""
    monkeypatch.setattr(f.requests, "post", lambda *a, **k: _Reply({"results": [{
        "url": "https://shop.example.com/ip/1", "success": True, "status_code": 404,
        "html": "<html><body>Not found</body></html>",
        "dnb": {"browser_reused": True, "browser_age_seconds": 12.5, "context_reused": False}}]}))
    payload, reason, _ = f._render_request("https://shop.example.com/ip/1")
    assert reason == "render_target_http_404"
    assert payload == {"_diagnostics": {"render_browser": {
        "browser_reused": True, "browser_age_seconds": 12.5, "context_reused": False}}}


def test_failure_diagnostics_reach_the_attempt_but_never_count_as_content(monkeypatch):
    monkeypatch.setenv("DETHROTTLED_BROWSER_SEARCH_URL", "http://browser.invalid")
    browser = {"browser_reused": False, "browser_age_seconds": 0.4}
    recovery = {"challenge_polls": 14, "loading_polls": 0, "elapsed_ms": 15000}
    monkeypatch.setattr(f, "_tier_direct", lambda u, *a, **k: ({}, "challenge_detected", u))
    monkeypatch.setattr(f, "_tier_tls", lambda u: ({}, "tls_challenge_detected", u))
    monkeypatch.setattr(f, "_tier_render", lambda u: (
        {"_diagnostics": {"render_browser": browser}}, "render_target_http_403", u))
    monkeypatch.setattr(f, "_tier_headed", lambda u: (
        {"_diagnostics": {"browser_recovery": recovery}},
        "headed_challenge_unresolved:cloudflare", u))
    result = f.fetch_and_extract("https://walled.example.com/a", max_chars=5000)
    assert not result["ok"] and result["acquisition"]["rendered"] is True
    by_tier = {a["tier"]: a for a in result["acquisition_attempts"]}
    assert by_tier["render"]["render_browser"] == browser
    assert by_tier["headed"]["browser_recovery"] == recovery
    assert by_tier["headed"]["outcome"] != "response"
    assert all("_diagnostics" not in a for a in result["acquisition_attempts"])


def test_chromes_raw_http_error_becomes_a_one_line_target_reason(monkeypatch):
    """httpbin.org/status/404 came back as Chrome's raw error plus a call log."""
    raw = ("Page.goto: net::ERR_HTTP_RESPONSE_CODE_FAILURE at https://httpbin.org/status/404\n"
           "Call log:\n  - navigating to \"https://httpbin.org/status/404\"\n")
    monkeypatch.setattr(f.requests, "post", lambda *a, **k: _Reply({"results": [{
        "url": "https://httpbin.org/status/404", "success": False, "status_code": 404,
        "error_message": raw}]}))
    assert f._render_request("https://httpbin.org/status/404")[1] == "render_target_http_404"
    monkeypatch.setattr(f.requests, "post", lambda *a, **k: _Reply({"results": [{
        "url": "https://x.example/", "success": False, "error_message": raw}]}))
    assert f._render_request("https://x.example/")[1] == "render_target_http_error"
    monkeypatch.setattr(f.requests, "post", lambda *a, **k: _Reply({"results": [{
        "url": "https://x.example/", "success": False,
        "error_message": "Page.goto: Timeout 30000ms exceeded.\nCall log:\n  - waiting"}]}))
    reason = f._render_request("https://x.example/")[1]
    assert reason == "render_Page.goto: Timeout 30000ms exceeded."


@pytest.mark.parametrize("shell,rule,expected", [
    (False, True, ["direct", "tls"]),            # static "not found": stop
    (True, True, ["direct", "tls", "render"]),   # JS app shell: the browser may fill it
    (False, False, ["direct", "tls", "render"]),  # rule off: old ladder
])
def test_a_404_reaches_the_renderer_only_when_it_looks_like_an_app(monkeypatch, shell, rule,
                                                                   expected):
    monkeypatch.setattr(f, "NOT_FOUND_RULE", rule)
    order = []

    def step(name, out):
        def run(url, *a, **k):
            order.append(name)
            return out(url)
        return run
    monkeypatch.setattr(f, "_tier_direct", step("direct", lambda u: ({}, "http_404", u)))
    monkeypatch.setattr(f, "_tier_tls", step("tls", lambda u: (
        {"_diagnostics": {"error_page_shell": shell}}, "tls_http_404", u)))
    monkeypatch.setattr(f, "_tier_render",
                        step("render", lambda u: ({}, "render_target_http_404", u)))
    result = f.fetch_and_extract("https://gone.example.com/x", max_chars=5000)
    assert order == expected and not result["ok"]
    if expected[-1] == "tls":
        skipped = [a for a in result["acquisition_attempts"] if a["outcome"] == "skipped"]
        assert skipped and skipped[0]["reason"] == "not_found_static_page"


def test_error_page_shell_detection():
    app = '<html><div id="root"></div><script src="/app.js"></script></html>'
    assert f._error_page_is_shell(app)
    page = ("<html><body><h1>Page not found</h1><p>" + "Sorry, we could not find that page. " * 10
            + "</p><script>track()</script></body></html>")
    assert not f._error_page_is_shell(page)
    assert not f._error_page_is_shell("")


@pytest.mark.parametrize("direct_shell,tls_reason,expected", [
    # 1.11: plain HTTP's static 404 stands when TLS gets no answer at all.
    (False, "tls_Timeout", ["direct", "tls"]),
    (False, "tls_ConnectionError", ["direct", "tls"]),
    # A shell-like 404, or TLS answering something else, still asks the browser.
    (True, "tls_Timeout", ["direct", "tls", "render"]),
    (False, "tls_http_403", ["direct", "tls", "render"]),
    (False, "tls_challenge_detected", ["direct", "tls", "render"]),
])
def test_a_static_plain_404_stands_when_tls_cannot_answer(monkeypatch, direct_shell,
                                                         tls_reason, expected):
    """httpbin's TLS read timed out on 27 Nov and the read went on to the browser
    for 12 s to learn the same 404."""
    monkeypatch.setattr(f, "NOT_FOUND_RULE", True)
    order = []

    def step(name, out):
        def run(url, *a, **k):
            order.append(name)
            return out(url)
        return run
    monkeypatch.setattr(f, "_tier_direct", step("direct", lambda u: (
        {"_diagnostics": {"error_page_shell": direct_shell}}, "http_404", u)))
    monkeypatch.setattr(f, "_tier_tls", step("tls", lambda u: ({}, tls_reason, u)))
    monkeypatch.setattr(f, "_tier_render",
                        step("render", lambda u: ({}, "render_target_http_404", u)))
    result = f.fetch_and_extract("https://gone-%s.example.com/x" % len(order), max_chars=5000)
    assert order == expected and not result["ok"]


def test_a_tls_404_does_not_win_the_race_against_silent_plain_http(monkeypatch):
    """A 404's diagnostics-only payload is not an answer: before 1.11 it won,
    marking plain HTTP "silent" and keeping the 404 rule from applying."""
    import threading
    release = threading.Event()

    def direct():
        release.wait(5)
        return {"_diagnostics": {"error_page_shell": False}}, "http_404", "https://x.example/"

    def tls():
        return {"_diagnostics": {"error_page_shell": False}}, "tls_http_404", "https://x.example/"

    monkeypatch.setattr(f, "TLS_HEDGE_SECONDS", 0.05)
    timer = threading.Timer(0.3, release.set)
    timer.start()
    direct_result, tls_future, tls_won, _ = f._race_direct(direct, tls)
    timer.join()
    assert tls_won is None and direct_result[1] == "http_404"
    assert tls_future is not None and tls_future.result()[1] == "tls_http_404"


def test_the_plain_read_reports_whether_its_404_page_is_static():
    class Response:
        status_code, encoding, url = 404, "utf-8", "https://x.example/gone"

        def __init__(self):
            self.headers = {"Content-Type": "text/html"}

        def iter_content(self, size):
            yield b"<title>Page not found</title><script src=/a.js></script>"

        def close(self):
            pass

    payload, reason, _ = f._tier_direct_once("https://x.example/gone", 5,
                                             get=lambda *a, **k: Response())
    assert reason == "http_404" and payload == {"_diagnostics": {"error_page_shell": False}}

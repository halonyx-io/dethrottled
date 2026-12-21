"""Canary classification in /drive: reflection versus signs that script ran with it.

A canary in a title the server sent is the page echoing input (reflection); a title
script changed, a dialog, a console line or a page error is an execution signal.
Before 1.12 any title match counted as execution, so a search page that puts the query
in its <title> was reported as executing an XSS probe.
"""
import asyncio
import threading
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import service

CANARY = "DTH_CANARY_7Q"


class FakePage:
    """Enough of a Playwright page for _install_event_capture and _canary_matches."""

    def __init__(self, url, title, body=""):
        self.url, self._title, self._body = url, title, body
        self.handlers = {}
        self.main_frame = object()

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def emit(self, event, value):
        for handler in self.handlers.get(event, []):
            handler(value)

    async def title(self):
        return self._title

    def locator(self, _selector):
        body = self._body

        class Locator:
            async def inner_text(self, timeout=0):
                return body
        return Locator()


def _document(page, url, html):
    async def text():
        return html
    request = SimpleNamespace(resource_type="document", frame=page.main_frame)
    return SimpleNamespace(url=url, status=200, request=request, text=text)


def _matches(page, events):
    return asyncio.run(_run(page, events))


async def _run(page, events):
    return await service._canary_matches(page, events, [CANARY])


def _page_with(server_html, live_title, url="https://example.org/search?q=" + CANARY,
               body=""):
    async def build():
        page = FakePage(url, live_title, body)
        events = service._new_event_store()
        service._install_event_capture(page, events)
        page.emit("response", _document(page, url, server_html))
        return page, events
    return build


def _classify(server_html, live_title, **kwargs):
    async def run():
        page, events = await _page_with(server_html, live_title, **kwargs)()
        return await service._canary_matches(page, events, [CANARY])
    return asyncio.run(run())


def test_a_server_sent_title_is_reflection():
    match, = _classify(f"<html><title>Results for {CANARY}</title></html>",
                       f"Results for {CANARY}")
    assert match["title_origin"] == "server"
    assert match["execution_signal"] is False
    assert "title" in match["reflection_channels"] and "url" in match["reflection_channels"]
    assert match["execution_channels"] == []


def test_entities_and_spacing_in_the_server_title_do_not_make_it_script():
    match, = _classify(f"<title>\n  Results &amp; {CANARY}\n</title>", f"Results & {CANARY}")
    assert match["title_origin"] == "server" and match["execution_signal"] is False


def test_a_title_script_changed_is_an_execution_signal():
    match, = _classify("<html><title>Search</title></html>", f"pwned {CANARY}")
    assert match["title_origin"] == "script"
    assert match["execution_channels"] == ["title"] and match["execution_signal"] is True


def test_a_title_with_no_readable_server_copy_is_not_called_execution():
    async def run():
        page = FakePage("https://example.org/", f"x {CANARY}")
        events = service._new_event_store()
        return await service._canary_matches(page, events, [CANARY])
    match, = asyncio.run(run())
    assert match["title_origin"] == "unknown" and match["execution_signal"] is False


def test_dialogs_console_and_page_errors_are_execution_signals():
    for channel in ("dialogs", "console", "page_errors"):
        page = FakePage("https://example.org/", "Plain")
        events = service._new_event_store()
        events[channel].append({"message": f"alert {CANARY}"})
        match, = asyncio.run(service._canary_matches(page, events, [CANARY]))
        assert match["execution_channels"] == [channel], channel
        assert match["execution_signal"] is True


def test_visible_text_url_and_failed_requests_are_reflection():
    page = FakePage(f"https://example.org/?q={CANARY}", "Plain", body=f"You searched {CANARY}")
    events = service._new_event_store()
    events["request_failures"].append({"url": f"https://cdn.example.org/{CANARY}"})
    match, = asyncio.run(service._canary_matches(page, events, [CANARY]))
    assert set(match["reflection_channels"]) == {"url", "visible_text", "request_failures"}
    assert match["execution_signal"] is False and "title_origin" not in match


def test_internal_title_records_are_not_returned_as_events():
    events = service._new_event_store()
    events["_server_titles"].append({"url": "https://example.org/", "title": "x"})
    assert set(service._events_since_start(events)) == set(service.EVENT_CHANNELS)


def test_no_canaries_no_work():
    assert asyncio.run(service._canary_matches(FakePage("https://e.org/", "t"),
                                               service._new_event_store(), [])) == []


# A real browser, when the image has one: the same four cases end to end.

PAGES = {
    "/reflect": f"<html><head><title>Results for {CANARY}</title></head>"
                f"<body>You searched {CANARY}</body></html>",
    "/script-title": "<html><head><title>Search</title></head><body>hi"
                     f"<script>document.title = 'set {CANARY}'</script></body></html>",
    "/alert": f"<html><head><title>A</title></head><body><script>alert('{CANARY}')"
              "</script></body></html>",
    "/plain": "<html><head><title>Plain</title></head><body>nothing here</body></html>",
}


class _Pages(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        body = PAGES.get(self.path.split("?")[0], "").encode()
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_real_browser_classification():
    try:
        from patchright.async_api import async_playwright
    except ImportError:
        pytest.skip("no browser library here; runs in the DNB image")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Pages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    async def run():
        async with async_playwright() as playwright:
            try:
                # The worker's own browser: Chrome when installed (AMD64), else
                # Debian's Chromium (ARM64), as browser_target() picks.
                browser = await playwright.chromium.launch(
                    headless=True, **service.browser_target())
            except Exception as exc:  # no browser binary in this environment
                pytest.skip(f"browser unavailable: {exc}")
            results = {}
            for path in ("/reflect", "/script-title", "/alert", "/plain?q=" + CANARY):
                page = await browser.new_page()
                events = service._new_event_store()
                service._install_event_capture(page, events)
                await page.goto(base + path)
                await page.wait_for_timeout(300)
                matches = await service._canary_matches(page, events, [CANARY])
                results[path.split("?")[0]] = matches[0] if matches else None
                await page.close()
            await browser.close()
            return results

    try:
        results = asyncio.run(run())
    finally:
        server.shutdown()
    assert results["/reflect"]["title_origin"] == "server"
    assert results["/reflect"]["execution_signal"] is False
    assert {"title", "visible_text"} <= set(results["/reflect"]["reflection_channels"])
    assert results["/script-title"]["title_origin"] == "script"
    assert results["/script-title"]["execution_channels"] == ["title"]
    assert results["/alert"]["execution_channels"] == ["dialogs"]
    assert results["/plain"]["reflection_channels"] == ["url"]
    assert results["/plain"]["execution_signal"] is False


def test_event_store_keeps_its_bounds():
    events = service._new_event_store()
    assert all(isinstance(items, deque) and items.maxlen for items in events.values())

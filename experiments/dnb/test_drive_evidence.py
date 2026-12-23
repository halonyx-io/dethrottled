"""Drive access and screenshot regressions on a real, local browser fixture."""
import asyncio
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import service
from dnb_service import ORIGINAL_DRIVE_STEPS
from patchright.async_api import async_playwright


class EvidencePage(BaseHTTPRequestHandler):
    def do_GET(self):
        painted = '<main style="background:#462fbc;color:white">Fixture interstitial</main>'
        status, marker, html = {
            "/marked": (403, True, '<title>Fixture</title><main>Marked response</main>'),
            "/plain": (403, False, '<title>Fixture</title><main>Unmarked response</main>'),
            "/clean": (200, False, '<title>Fixture</title><button>Control</button>'),
            "/painted": (403, True, painted),
            "/delayed-paint": (403, True, "<script>setTimeout(() => {"
                               f"document.body.innerHTML = {painted!r};"
                               "}, 800)</script>"),
        }.get(self.path, (404, False, ""))
        if self.path in {"/reload", "/restrict"}:
            marker = self.server.loaded == (self.path == "/restrict")
            status = 403 if marker else 200
            html = ("<main>" + "Current document. " * 20 + "</main>" if self.server.loaded
                    else f'<a href="{self.path}">Reload fixture</a>')
            self.server.loaded = True
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        if marker:
            self.send_header("cf-mitigated", "challenge")
        self.end_headers()
        self.wfile.write(html.encode())

    def log_message(self, *_args):
        pass


@pytest.fixture
def origin(monkeypatch):
    monkeypatch.setenv("DETHROTTLED_ADBLOCK", "0")
    with ThreadingHTTPServer(("127.0.0.1", 0), EvidencePage) as server:
        server.loaded = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=1)


async def drive(origin, path, steps=(), policy_lane=None, **options):
    async with async_playwright() as playwright:
        try:
            browser = await playwright.chromium.launch(headless=True, **service.browser_target())
        except Exception as exc:
            pytest.skip(f"browser unavailable: {exc}")
        try:
            context = await browser.new_context()
            events = service._new_event_store()
            context.on("page", lambda page: service._install_event_capture(page, events))
            page = await context.new_page()
            if policy_lane:
                blocks = deque(maxlen=100)
                if policy_lane == "gate":
                    context._dnb_drive_gate = SimpleNamespace(events=blocks)
                else:
                    context._dethrottled_adblock_events = blocks
                # Exercise reporting from the actual sinks without depending on
                # Chromium's ordering of iframe and load events.
                blocks.append({
                    "domain": "earlier.example", "kind": "navigation_policy",
                    "reason": "network_policy:document_host", "at": time.monotonic() - 60,
                })
                page.on("response", lambda _: blocks.append({
                    "domain": "frame.example", "kind": "navigation_policy",
                    "reason": "network_policy:document_host", "at": time.monotonic(),
                }))
            state = {"context": context, "page": page, "events": events, "allowed_hosts": []}
            return await ORIGINAL_DRIVE_STEPS(state, service.DriveRequest(
                url=origin + path, steps=list(steps), **options))
        finally:
            await browser.close()


@pytest.mark.parametrize("path,http,access,screenshot", [
    ("/marked", 403, "challenge", True),
    ("/plain", 403, "http_error", True),
    ("/clean", 200, "unknown", False),
])
def test_failure_screenshot_keeps_http_and_step_status(origin, path, http, access, screenshot):
    result = asyncio.run(drive(origin, path))
    nav = result["steps"][0]["data"]
    assert result["ok"] and nav["status"] == http
    assert nav["access"]["status"] == result["access"]["status"] == access
    assert ("screenshot_b64" in result) is screenshot


@pytest.mark.parametrize("mode", ["never", "canary"])
def test_explicit_screenshot_modes_stay_explicit(origin, mode):
    result = asyncio.run(drive(origin, "/marked", screenshot=mode))
    assert result["access"]["status"] == "challenge"
    assert "screenshot_b64" not in result


def test_challenge_screenshot_waits_for_content_to_paint(origin):
    painted = asyncio.run(drive(origin, "/painted"))
    delayed = asyncio.run(drive(origin, "/delayed-paint"))
    assert delayed["access"]["status"] == "challenge"
    assert delayed["screenshot_b64"] == painted["screenshot_b64"]


@pytest.mark.parametrize("path,before,after,code,screenshot", [
    ("/reload", "challenge", "content_observed", 200, False),
    ("/restrict", "unknown", "challenge", 403, True),
])
def test_same_url_reload_follows_current_document(origin, path, before, after, code, screenshot):
    result = asyncio.run(drive(origin, path, steps=(
        {"action": "click", "selector": "a"}, {"action": "html"},
    )))
    assert result["ok"]
    assert result["steps"][0]["data"]["access"]["status"] == before
    assert result["steps"][-1]["document_status"] == code
    assert result["access"]["status"] == after
    assert ("screenshot_b64" in result) is screenshot


@pytest.mark.parametrize("lane", ["gate", "native"])
@pytest.mark.parametrize("include_events", [True, False])
def test_policy_event_reporting_is_scoped_to_the_call(origin, lane, include_events):
    result = asyncio.run(drive(origin, "/clean", policy_lane=lane, include_events=include_events))
    if include_events:
        assert result["events"]["network_policy_blocks"] == [
            {"domain": "frame.example", "reason": "network_policy:document_host"},
        ]
    else:
        assert "events" not in result

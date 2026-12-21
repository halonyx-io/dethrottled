"""A click or key press that starts a page load is not a failed step.

Patchright counts the wait for the navigation an action started inside the action's
own timeout (one second by default). Before 1.13.3 a login form whose next page took
longer came back as click_actionability_timeout:detached, and the remaining steps
were skipped, although the click had landed and the user was signed in.

1.13.3 then waited for the load state alone, which the old page already had: when the
next page took over a second, the step after the click ran against a page still on its
way and timed out. The wait now lasts until the navigation commits, follows redirects,
and ends when a navigation finishes without committing (a download) or fails.
"""
import asyncio
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import service


class TimeoutError(Exception):
    pass


class FakeRequest:
    def __init__(self, frame, navigation=True):
        self.frame, self._navigation = frame, navigation
        self.redirected_to = None

    def is_navigation_request(self):
        return self._navigation


class FakePage:
    def __init__(self):
        self.main_frame = object()
        self.handlers = {}
        self.log = []

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def remove_listener(self, event, handler):
        self.handlers[event].remove(handler)

    def emit(self, event, value):
        self.log.append(event)
        for handler in list(self.handlers.get(event, [])):
            handler(value)

    async def wait_for_load_state(self, state, timeout=0):
        self.log.append("load_state")


def _run(page, act, later=None, load_ms=30000):
    async def main():
        task = asyncio.create_task(later()) if later else None
        result = await service._act_allowing_navigation(page, act, load_ms)
        if task:
            await task
        return result
    return asyncio.run(main())


def _timeout(text="Locator.press: Timeout 1000ms exceeded."):
    raise TimeoutError(text)


def test_the_step_waits_until_the_new_page_commits():
    page = FakePage()

    async def submit():
        page.emit("request", FakeRequest(page.main_frame))
        _timeout()

    async def commit_later():
        await asyncio.sleep(0.05)
        page.emit("framenavigated", page.main_frame)
    assert _run(page, submit, commit_later) is True
    # The load-state wait runs only after the commit, never against the old page.
    assert page.log.index("load_state") > page.log.index("framenavigated")
    assert all(not handlers for handlers in page.handlers.values())  # nothing left on a reused page


def test_a_redirect_is_followed_to_the_page_it_leads_to():
    page = FakePage()
    post, final = FakeRequest(page.main_frame), FakeRequest(page.main_frame)

    async def submit():
        page.emit("request", post)
        post.redirected_to = final
        page.emit("requestfinished", post)  # a redirect "finishes" the first request
        page.emit("request", final)
        _timeout()

    async def commit_later():
        await asyncio.sleep(0.05)
        page.emit("framenavigated", page.main_frame)
    assert _run(page, submit, commit_later) is True
    assert page.log.index("load_state") > page.log.index("framenavigated")


def test_a_navigation_that_never_commits_ends_the_wait():
    page = FakePage()
    download = FakeRequest(page.main_frame)

    async def submit():
        page.emit("request", download)
        page.emit("requestfinished", download)  # a download: finished, no commit
        _timeout()
    assert _run(page, submit, load_ms=200) is True
    assert "framenavigated" not in page.log


def test_playwrights_own_click_action_done_counts_as_landed():
    page = FakePage()

    async def click():
        _timeout("Locator.click: Timeout 1000ms exceeded.\n  - click action done\n"
                 "  - waiting for scheduled navigations to finish")

    async def commit_later():
        await asyncio.sleep(0.05)
        page.emit("request", FakeRequest(page.main_frame))
        page.emit("framenavigated", page.main_frame)
    assert _run(page, click, commit_later) is True
    assert page.log.index("load_state") > page.log.index("framenavigated")


def test_a_timeout_with_no_navigation_still_fails():
    page = FakePage()

    async def stuck():
        _timeout("Locator.click: Timeout 1000ms exceeded.\n"
                 "  - waiting for element to be visible, enabled and stable")
    with pytest.raises(TimeoutError):
        _run(page, stuck)
    assert "load_state" not in page.log


def test_a_subframe_navigation_or_other_error_is_not_taken_as_landed():
    page = FakePage()

    async def frame_only():
        page.emit("request", FakeRequest(object()))
        page.emit("request", FakeRequest(page.main_frame, navigation=False))
        _timeout("Locator.click: Timeout 1000ms exceeded.")
    with pytest.raises(TimeoutError):
        _run(page, frame_only)

    async def broken():
        page.emit("request", FakeRequest(page.main_frame))
        raise ValueError("element is not attached")
    with pytest.raises(ValueError):
        _run(page, broken)


# A real browser, when the image has one: a login form whose POST answers slowly with a
# redirect, then a text step with the default one-second timeout, as /drive runs them.

class _Login(BaseHTTPRequestHandler):
    delay = 0.0

    def log_message(self, *_):
        pass

    def _page(self, body):
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/home":
            self._page("<html><body><div class='header'>Logout</div></body></html>")
        else:
            self._page("<html><body><div class='header'>Login</div><form method='post' "
                       "action='/login'><input id='user' name='u'>"
                       "<input type='submit' value='Go'></form></body></html>")

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        time.sleep(self.delay)
        self.send_response(302)
        self.send_header("Location", "/home")
        self.send_header("Content-Length", "0")
        self.end_headers()


def test_real_browser_slow_login_then_text():
    try:
        from patchright.async_api import async_playwright
    except ImportError:
        pytest.skip("no browser library here; runs in the DNB image")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Login)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    async def run():
        async with async_playwright() as playwright:
            try:
                browser = await playwright.chromium.launch(
                    headless=True, **service.browser_target())
            except Exception as exc:  # no browser binary in this environment
                pytest.skip(f"browser unavailable: {exc}")
            page = await browser.new_page()
            seen = {}
            for how in ("click", "press"):
                for delay in (0.0, 2.0):
                    _Login.delay = delay
                    await page.goto(base + "/login")
                    await page.fill("#user", "agent")
                    act = ((lambda: page.locator("input[type=submit]").click(timeout=1000))
                           if how == "click" else
                           (lambda: page.locator("#user").press("Enter", timeout=1000)))
                    await service._act_allowing_navigation(page, act, 30000)
                    seen[how, delay] = await page.locator(".header").inner_text(timeout=1000)
            await browser.close()
            return seen

    try:
        seen = asyncio.run(run())
    finally:
        server.shutdown()
    assert seen == {key: "Logout" for key in seen} and len(seen) == 4

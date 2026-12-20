"""A click or key press that starts a page load is not a failed step.

Patchright counts the wait for the navigation an action started inside the action's
own timeout (one second by default). Before 1.13.3 a login form whose next page took
longer came back as click_actionability_timeout:detached, and the remaining steps
were skipped, although the click had landed and the user was signed in.
"""
import asyncio

import pytest
import service


class TimeoutError(Exception):
    pass


class FakeRequest:
    def __init__(self, frame, navigation=True):
        self.frame, self._navigation = frame, navigation

    def is_navigation_request(self):
        return self._navigation


class FakePage:
    def __init__(self):
        self.main_frame = object()
        self.handlers = {}
        self.loaded = 0

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def remove_listener(self, event, handler):
        self.handlers[event].remove(handler)

    def emit(self, request):
        for handler in list(self.handlers.get("request", [])):
            handler(request)

    async def wait_for_load_state(self, state, timeout=0):
        self.loaded += 1


def _run(page, act):
    return asyncio.run(service._act_allowing_navigation(page, act, 30000))


def test_a_navigation_that_outruns_the_timeout_counts_as_a_landed_action():
    page = FakePage()

    async def submit():
        page.emit(FakeRequest(page.main_frame))
        raise TimeoutError("Locator.press: Timeout 1000ms exceeded.")
    assert _run(page, submit) is True
    assert page.loaded == 1
    assert page.handlers["request"] == []  # no listener left on a reused page


def test_playwrights_own_click_action_done_counts_as_landed():
    page = FakePage()

    async def click():
        raise TimeoutError("Locator.click: Timeout 1000ms exceeded.\n  - click action done\n"
                           "  - waiting for scheduled navigations to finish")
    assert _run(page, click) is True


def test_a_timeout_with_no_navigation_still_fails():
    page = FakePage()

    async def stuck():
        raise TimeoutError("Locator.click: Timeout 1000ms exceeded.\n"
                           "  - waiting for element to be visible, enabled and stable")
    with pytest.raises(TimeoutError):
        _run(page, stuck)
    assert page.loaded == 0


def test_a_subframe_navigation_or_other_error_is_not_taken_as_landed():
    page = FakePage()

    async def frame_only():
        page.emit(FakeRequest(object()))
        page.emit(FakeRequest(page.main_frame, navigation=False))
        raise TimeoutError("Locator.click: Timeout 1000ms exceeded.")
    with pytest.raises(TimeoutError):
        _run(page, frame_only)

    async def broken():
        page.emit(FakeRequest(page.main_frame))
        raise ValueError("element is not attached")
    with pytest.raises(ValueError):
        _run(page, broken)

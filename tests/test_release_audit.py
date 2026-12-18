"""The release audit, on every change, and the status fields it was built after.

scripts/release_audit.py checks what the tree and the docs claim against the
code and against response shapes recorded from a live server. These tests run
its offline checks, so a version that disagrees, an undocumented setting, a
worker field the API drops or a documented field no response has fails CI the
moment it is introduced, not after a release (1.11.2 shipped all four kinds).
"""
import importlib.util
import json
from pathlib import Path

import pytest

from dethrottled import workers

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("release_audit", ROOT / "scripts/release_audit.py")
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


def test_versions_agree_everywhere():
    assert audit.check_versions() == []


def test_every_setting_the_code_reads_is_documented_and_every_documented_one_is_read():
    assert audit.check_settings(audit.tracked()) == []


def test_status_passes_on_every_field_the_workers_report():
    assert audit.check_worker_fields() == []


def test_every_response_field_the_guides_name_was_seen_on_the_wire():
    shapes = json.loads(audit.SHAPES.read_text())
    assert audit.check_documented_fields(audit.tracked(), shapes) == []


def test_the_field_check_catches_a_field_no_response_has(tmp_path):
    """The check that would have stopped 1.11.2's `per_source.web`."""
    shapes = {"responses": {"search": ["attempts", "attempts[].status",
                                       "discovery.providers.web.status"]}}
    known = audit.known_paths(shapes)
    assert "discovery.providers.web.status" in known
    assert "providers.web" in known
    assert "per_source.web" not in known
    assert "browser_search.status" not in known


def test_files_hosts_and_python_names_are_not_response_fields():
    names = ["`model.onnx`", "`intranet.lan`", "`waymarks.key`", "`extract.rendered_text`",
             "`dethrottled.urls`", "`workers.browser.network_lane`"]
    found = audit.FIELD.findall(" ".join(names))
    kept = [p for p in found if p.rsplit(".", 1)[-1] not in audit.NOT_A_FIELD_SUFFIX
            and not audit._python_name(p)]
    assert kept == ["workers.browser.network_lane"]


def _status(monkeypatch, health, metrics=None):
    workers._CACHED.clear()
    monkeypatch.setenv("DETHROTTLED_BROWSER_SEARCH_URL", "http://dnb:19888")
    monkeypatch.delenv("DETHROTTLED_RENDER_URL", raising=False)
    monkeypatch.setattr(workers, "endpoint",
                        lambda name: "http://layout" if name == "layout" else "")

    class Response:
        def __init__(self, body):
            self.status_code, self.body = 200, body

        def json(self):
            return self.body

    def get(url, **kwargs):
        if url.startswith("http://dnb"):
            return Response(health)
        if url.endswith("/metrics"):
            return Response(metrics or {})
        return Response({"ok": True})

    monkeypatch.setattr(workers.requests, "get", get)
    return workers.status()


@pytest.mark.parametrize("lane", ["native", "gate"])
def test_status_names_the_browser_service_and_its_network_lane(monkeypatch, lane):
    """Bert, 1.11.1: dnb, "browser" and "native" in one place. 1.11.2 dropped
    the lane at the API, inside the graphics block it arrives in."""
    result = _status(monkeypatch, {"ok": True, "graphics": {
        "webgl": True, "network_lane": lane, "pixel": [1, 2, 3, 4]}})
    browser = result["browser"]
    assert browser["service"] == "dnb"
    assert browser["network_lane"] == lane
    assert "pixel" not in browser["graphics"]


def test_status_carries_the_layout_workers_warm_window(monkeypatch):
    result = _status(monkeypatch, {"ok": True}, metrics={
        "completed": 2, "warm_starts": 1, "cold_starts": 1, "spares_expired": 0,
        "warm_seconds": 600.0, "spare": "standby", "child_pid": 4242})
    metrics = result["layout"]["metrics"]
    assert metrics["spare"] == "standby"
    assert (metrics["warm_starts"], metrics["cold_starts"]) == (1, 1)
    assert metrics["warm_seconds"] == 600.0
    assert "child_pid" not in metrics

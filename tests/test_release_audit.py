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


def test_corpus_audit_scenario_records_retained_extraction_provenance():
    from fastapi.testclient import TestClient

    from dethrottled.server import app

    paths = audit.record_corpus_scenario(TestClient(app))
    assert "results[].provenance.extraction.completeness.status" in paths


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
                        lambda name: "http://formats" if name == "formats" else "")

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


def test_status_carries_worker_metrics_but_not_the_child_pid(monkeypatch):
    result = _status(monkeypatch, {"ok": True}, metrics={
        "completed": 2, "active": 0, "deadline_seconds": 60, "child_pid": 4242})
    metrics = result["formats"]["metrics"]
    assert (metrics["completed"], metrics["deadline_seconds"]) == (2, 60)
    assert "child_pid" not in metrics


def test_the_published_check_reads_the_images_release_yml_publishes():
    images = audit.published_images()
    assert set(images) == {"api", "dnb", "tor", "formats", "media", "adapters"}
    assert images["dnb"] == {"arm64"}  # AMD64 holds Google Chrome: never published
    assert all(images[name] == {"amd64", "arm64"} for name in set(images) - {"dnb"})


def test_an_unreachable_published_target_is_a_finding_not_a_pass(monkeypatch):
    def offline(*args, **kwargs):
        raise OSError("offline")
    monkeypatch.setattr(audit, "_get", offline)
    monkeypatch.setattr(audit, "_gh", offline)
    problems = audit.check_published("0.0.0", None, ["http://adapter.invalid"], [],
                                     audit.PRODUCT_PAGE)
    labels = {problem.split(":")[0] for problem in problems}
    assert {"GitHub release", "README on main", "GitHub link card", "PyPI", "MCP registry",
            "product page", "adapter http"} <= labels
    assert sum(label.startswith("ghcr.io image") for label in labels) == 6

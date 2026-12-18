"""Invalid URL handling, truthful version identity and bounded tier defaults."""
import pathlib
import re

import pytest

from dethrottled import __version__, server
from dethrottled import fetch as f

# ── a mistyped URL is not a robots decision ──────────────────────────────────

@pytest.mark.parametrize("bad", [
    "not a url", "https://", "htp:/broken", "", "   ", "ftp://files.example/x",
    "javascript:alert(1)", "file:///etc/passwd",
])
def test_unfetchable_urls_are_rejected_as_invalid(bad):
    assert f.valid_url(bad) is False


@pytest.mark.parametrize("good", [
    "https://example.com/", "http://example.com/a?b=c",
    "https://sub.example.co.uk/path#frag",
])
def test_real_urls_pass(good):
    assert f.valid_url(good) is True


def test_a_malformed_url_says_so():
    result = f.fetch_and_extract("not a url")
    assert result["ok"] is False
    assert result["reason"] == "invalid_url"


# ── one version, not three ───────────────────────────────────────────────────

def test_the_api_reports_the_real_version():
    """server.py hardcoded 0.1.0 while the package said 0.1.2, so /health and
    /v2/capabilities advertised a version the software had not been for two
    releases -- and a reviewer duly wrote it up as early-stage."""
    assert server.VERSION == __version__


def test_the_version_is_declared_in_exactly_one_place():
    import re
    src = pathlib.Path(server.__file__).read_text(encoding="utf-8")
    assert not re.search(r'VERSION\s*=\s*[\'"]\d+\.\d+', src), \
        "the version must be imported, never restated"



def test_no_module_hardcodes_a_version_number():
    """The check above only guarded server.py, so the identical mistake sat in
    fetch.py the whole time: the User-Agent said "dethrottled/0.1" while the
    package was 0.2.0. Guard every module, not the one that was caught."""
    import re
    pkg = pathlib.Path(server.__file__).parent
    offenders = []
    for path in sorted(pkg.glob("*.py")):
        if path.name == "__init__.py":
            continue          # the one legitimate home for the number
        if path.name == "changelog.py":
            continue          # past releases by number; tests/test_changelog.py ties
                              # its newest entry to __init__.py
        for number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if "version" not in code.lower() and "dethrottled/" not in code:
                continue
            if re.search(r'["\'][^"\']*\b\d+\.\d+\.?\d*', code):
                offenders.append("%s:%d %s" % (path.name, number, line.strip()))
    assert not offenders, (
        "version restated instead of imported:\n" + "\n".join(offenders))


def test_the_default_user_agent_names_no_organisation():
    """1.11.1: the default named the project's GitHub organisation, so anyone's
    deployment announced the maintainer's business on every request. It names
    the software and version only; a contact is the operator's to add."""
    from dethrottled import sites
    assert __version__ in f.USER_AGENT
    assert "automated" in f.USER_AGENT
    for agent in (f.USER_AGENT, sites.USER_AGENT):
        assert "http" not in agent and "halonyx" not in agent.lower()


def test_one_setting_names_every_request(monkeypatch):
    """Site APIs used a fixed string the operator's setting never replaced."""
    import os
    import subprocess
    import sys
    env = {**os.environ, "DETHROTTLED_USER_AGENT": "example-bot/1 (ops@example.org)"}
    agents = subprocess.run(
        [sys.executable, "-c", "from dethrottled import fetch, sites, search; "
         "print(fetch.USER_AGENT); print(sites.USER_AGENT); print(search.USER_AGENT)"],
        env=env, capture_output=True, text=True, check=True).stdout.split("\n")
    assert agents[:3] == ["example-bot/1 (ops@example.org)"] * 3


def test_an_empty_user_agent_setting_uses_the_default():
    """Compose passes DETHROTTLED_USER_AGENT="" when the operator sets nothing.
    That must mean the versioned default, not an anonymous request; a
    hard-coded Compose default went stale on every release."""
    import os
    import subprocess
    import sys
    env = {**os.environ, "DETHROTTLED_USER_AGENT": ""}
    agent = subprocess.run(
        [sys.executable, "-c", "from dethrottled import fetch; print(fetch.USER_AGENT)"],
        env=env, capture_output=True, text=True, check=True).stdout.strip()
    assert agent == f"dethrottled/{__version__} (automated fetcher)"


def test_every_compose_image_default_is_the_package_version():
    """The compose files restate the version as each image's default tag; a bump
    that missed one would start an old image (Bert and Lumina, 1.11.1 reviews)."""
    import re
    root = pathlib.Path(server.__file__).resolve().parents[2]
    stale = []
    for path in sorted(root.glob("docker-compose*.yml")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for version in re.findall(r"\$\{DETHROTTLED_VERSION:-([^}]+)\}", line):
                if version != __version__:
                    stale.append("%s:%d %s" % (path.name, number, version))
    assert not stale, "compose defaults differ from %s:\n%s" % (__version__, "\n".join(stale))


# ── render tuning asks for a rendered read ──────────────────────────────────

@pytest.mark.parametrize("body, render_first, allow_render", [
    ({"render_delay": 3}, True, True),             # Lumina's repro: auto + tuning
    ({"wait_for": "#app"}, True, True),
    ({"render": "always"}, True, True),
    ({}, False, True),                             # defaults ask for nothing
    ({"render_delay": 0.5}, False, True),          # the default value
    ({"render_delay": 3, "render": "never"}, False, False),
    ({"render_delay": 3, "profile": "fast"}, False, False),
])
def test_render_tuning_puts_the_renderer_first(monkeypatch, body, render_first, allow_render):
    from fastapi.testclient import TestClient
    seen = {}

    def extract(url, max_chars, **kw):
        seen.update(kw)
        return {"url": url, "content": "Text", "quality": "ok", "tier": "render/native",
                "cached": False, "warnings": [], "acquisition": {"rendered": True}}

    monkeypatch.setattr(server, "_queue_corpus", lambda *a, **kw: None)
    monkeypatch.setattr(server, "_extract_row", extract)
    TestClient(server.app).post("/fetch", json={"urls": ["https://fixture.example/"], **body})
    assert (seen["render_first"], seen["allow_render"]) == (render_first, allow_render)


@pytest.mark.parametrize("body, tier, reason", [
    ({"render_delay": 3, "render": "never"}, "direct/trafilatura", 'render is "never"'),
    ({"render_delay": 3, "profile": "fast"}, "direct/trafilatura", 'profile "fast"'),
    ({"render_delay": 3}, "tls/trafilatura", "renderer was asked first but this read came "
                                             "from tls/trafilatura"),
])
def test_tuning_that_still_did_nothing_says_why(monkeypatch, body, tier, reason):
    from fastapi.testclient import TestClient
    row = {"url": "https://fixture.example/", "content": "Text", "quality": "ok",
           "tier": tier, "cached": False, "warnings": [], "acquisition": {"rendered": False}}
    monkeypatch.setattr(server, "_queue_corpus", lambda *a, **kw: None)
    monkeypatch.setattr(server, "_extract_row", lambda *a, **kw: dict(row, warnings=[]))
    result = TestClient(server.app).post(
        "/fetch", json={"urls": ["https://fixture.example/"], **body}).json()[0]
    notes = [w for w in result["warnings"] if w.startswith("render_options_unused")]
    assert len(notes) == 1 and reason in notes[0]


def test_a_rendered_read_carries_no_tuning_warning(monkeypatch):
    from fastapi.testclient import TestClient
    row = {"url": "https://fixture.example/", "content": "Text", "quality": "ok",
           "tier": "render/native", "cached": True, "warnings": [],
           "acquisition": {"rendered": True}}
    monkeypatch.setattr(server, "_queue_corpus", lambda *a, **kw: None)
    monkeypatch.setattr(server, "_extract_row", lambda *a, **kw: dict(row, warnings=[]))
    result = TestClient(server.app).post(
        "/fetch", json={"urls": ["https://fixture.example/"], "render_delay": 3}).json()[0]
    assert not [w for w in result["warnings"] if w.startswith("render_options_unused")]


# ── consent dialogs are not content (Lumina, 1.11.1) ─────────────────────────
_ARTICLE = ("<article><h1>Harbour opens</h1>"
            + "<p>The new harbour wall was finished on Tuesday after four years of work, "
              "and the first ferry docked at noon with two hundred passengers aboard.</p>" * 6
            + "</article>")
_OSANO = ('<div class="osano-cm-window"><div class="osano-cm-dialog"><span>This website '
          'utilises technologies such as cookies to enable essential site functionality.'
          '</span><button>Manage Preferences</button><h2>Storage Preferences</h2></div></div>')
_FIDES = ('<div id="fides-overlay"><div class="fides-modal-content">Privacy Center. Only '
          'residents of some regions can opt out of Tracking Technologies through our '
          'Consent Management Platform.</div></div>')


@pytest.mark.parametrize("dialog", [_OSANO, _FIDES], ids=["osano", "fides"])
def test_a_consent_dialog_does_not_lead_a_rendered_read(dialog):
    from dethrottled import extract as fx
    html = f"<html><body>{dialog}{_ARTICLE}</body></html>"
    text = fx.rendered_text(html)
    assert text.startswith("Harbour opens")
    assert not re.search(r"cookies|Storage Preferences|Privacy Center|Tracking", text)
    assert "two hundred passengers" in fx.extract(html, max_chars=100000)["text"]


def test_consent_stripping_leaves_other_pages_and_long_containers_alone():
    from dethrottled import extract as fx
    plain = f"<html><body><div class='cookie-recipes'>{_ARTICLE}</div></body></html>"
    assert fx.strip_consent_ui(plain) is plain
    # A "dialog" this long is not one: the vendor id is kept with its text.
    huge = f'<html><body><div id="cookie-notice">{_ARTICLE * 12}</div></body></html>'
    assert "two hundred passengers" in fx.rendered_text(huge)


def test_a_page_that_was_only_a_consent_dialog_reads_as_nothing():
    from dethrottled import extract as fx
    html = f"<html><body>{_OSANO}{_FIDES}</body></html>"
    assert fx.rendered_text(html) == ""
    assert fx.extract(html + " " * 300)["ok"] is False

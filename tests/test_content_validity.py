"""Non-destructive pollution checks and evidence-aware recovery selection."""

import pytest

from dethrottled import fetch as f
from dethrottled.cache import Cache
from dethrottled.content import assess_content
from dethrottled.workflow import guidance

ERROR = "Something went wrong. Wait a moment and try again."
FACT = "The regional allocation for 2026 is 7341 tonnes. "
ARTICLE = FACT * 30


@pytest.mark.parametrize("text", [ERROR + " " + ARTICLE, ERROR.upper() + "\n" + ARTICLE,
                                 "Access denied. " + ARTICLE])
def test_leading_banner_is_reported_without_semantic_claims(text):
    result = assess_content(text)
    assert result["pollution"] == "suspected"
    assert result["completeness"] == "unknown"
    assert result["usable_content"] == "unverified"
    for span in result["spans"]:
        assert text[span["start"]:span["end"]] == span["quote"]
        assert span["offset_in"] == "full_extraction"


@pytest.mark.parametrize("text", [
    ARTICLE,
    'The application displayed "' + ERROR + '" during the incident. ' + ARTICLE,
    '"' + ERROR + '" is an example of a bad error message. ' + ARTICLE,
    "Something went wrong with the published allocation, so it was corrected. " + ARTICLE,
    "Access denied is a common error message. " + ARTICLE,
])
def test_ordinary_mentions_and_quoted_examples_are_not_pollution(text):
    assert assess_content(text)["pollution"] == "none_detected"


def test_html_banner_in_middle_has_exact_canonical_offsets():
    text = ARTICLE + ERROR + " " + FACT
    html = f'<article>{ARTICLE}</article><div role="alert">{ERROR}</div><p>{FACT}</p>'
    result = assess_content(text, html)
    assert result["spans"] == [dict(start=len(ARTICLE), end=len(ARTICLE) + len(ERROR),
        quote=ERROR, kind="error_banner", signal="source_ui_container",
        offset_in="full_extraction")]


@pytest.mark.parametrize("wrapper", ["pre", "code", "blockquote"])
def test_html_examples_are_not_ui_signals(wrapper):
    html = f'<{wrapper}><div role="alert">{ERROR}</div></{wrapper}>'
    assert assess_content(ARTICLE + ERROR, html)["pollution"] == "none_detected"
    assert assess_content(ERROR + ARTICLE, html)["pollution"] == "none_detected"


def test_banner_removed_by_extractor_is_not_reported_in_clean_text():
    assert assess_content(ARTICLE, f'<div role="alert">{ERROR}</div>')['spans'] == []


def test_structured_documents_are_not_classified_as_ui():
    assert assess_content(ERROR, structured=True)["pollution"] == "not_assessed"


@pytest.fixture
def tiers(monkeypatch):
    monkeypatch.setattr(f, "ENABLE_TLS", False)
    monkeypatch.setattr(f, "RENDER_URL", "http://renderer")
    monkeypatch.setattr(f, "RENDER_BUDGET", -1)
    monkeypatch.setenv("DETHROTTLED_BROWSER_SEARCH_URL", "http://browser")
    monkeypatch.setattr(f, "_tier_direct", lambda *a: ({"text": ERROR + " " + ARTICLE}, "", a[0]))
    monkeypatch.setattr(f, "_tier_render", lambda u: ({}, "unavailable", u))
    monkeypatch.setattr(f, "_tier_headed", lambda u: ({}, "unavailable", u))
    f._tier_rest.clear()
    return monkeypatch


def test_pollution_automatically_reaches_browser_and_prefers_clean_content(tiers):
    tiers.setattr(f, "_tier_headed", lambda u: ({"text": ARTICLE}, "", u))
    result = f.fetch_and_extract("https://source.example/report")
    assert result["tier"] == "headed" and result["text"] == ARTICLE.strip()
    assert result["content_assessment"]["pollution"] == "none_detected"
    assert result["acquisition_attempts"][0]["outcome"] == "suspected_pollution"
    assert all(a["elapsed_ms"] >= 0 for a in result["acquisition_attempts"])


def test_failed_recovery_retains_original_evidence_and_warns_agents(tiers):
    result = f.fetch_and_extract("https://source.example/report")
    assert result["ok"] and result["quality"] == "suspect"
    assert result["text"] == (ERROR + " " + ARTICLE).strip()
    assert result["warnings"]
    row = dict(result, content=result["text"], document_id="document")
    workflow = guidance(row)
    assert workflow["state"] == "needs_inspection"
    assert workflow["answer_verified"] is False
    assert any(a.get("action") == {"action": "read"} and a["arguments"]["offset"] == 0
               for a in workflow["next_actions"])


def test_thin_clean_fragment_does_not_discard_long_mixed_evidence(tiers):
    tiers.setattr(f, "_tier_render", lambda u: ({"text": FACT * 6}, "", u))
    assert f.fetch_and_extract("https://source.example/report")["quality"] == "suspect"


def test_render_never_preserves_pollution_diagnostics_without_browser(tiers):
    tiers.setattr(f, "_tier_headed", lambda u: pytest.fail("render forbidden"))
    result = f.fetch_and_extract("https://source.example/report", allow_render=False)
    assert result["quality"] == "suspect"
    assert [a["tier"] for a in result["acquisition_attempts"]] == ["direct"]


def test_cache_and_clipping_preserve_full_extraction_spans(tiers, tmp_path):
    cache = Cache(tmp_path / "cache.sqlite")
    original = f.fetch_and_extract("https://source.example/report", cache=cache, max_chars=20)
    result = f.fetch_and_extract("https://source.example/report", cache=cache, max_chars=10)
    assert result["cached"] and result["quality"] == "suspect"
    assert result["content_assessment"] == original["content_assessment"]
    assert result["content_assessment"]["spans"][0]["end"] > len(result["text"])


def test_source_ui_metadata_survives_cache(tiers, tmp_path):
    text = ARTICLE + ERROR
    tiers.setattr(f, "_tier_direct", lambda *a: ({"text": text,
        "html": f'<article>{ARTICLE}</article><div role="alert">{ERROR}</div>'}, "", a[0]))
    cache = Cache(tmp_path / "cache.sqlite")
    first = f.fetch_and_extract("https://source.example/report", cache=cache)
    second = f.fetch_and_extract("https://source.example/report", cache=cache)
    assert first["quality"] == second["quality"] == "suspect"
    assert second["content_assessment"] == first["content_assessment"]


def test_public_row_and_retained_focus_preserve_assessment(tiers, tmp_path):
    from dethrottled import server
    from dethrottled.evidence import Documents

    store = Documents(tmp_path / "evidence.sqlite")
    tiers.setattr(server, "documents", lambda: store)
    tiers.setattr(server, "cache", lambda: Cache(tmp_path / "cache.sqlite"))
    row = server._extract_once("https://source.example/report", 20,
                               allow_render=False, evidence_namespace="test")
    assert row["quality"] == "suspect" and row["content_assessment"]["spans"]
    focused = server.read_document(server.DocumentReadBody(
        document_id=row["document_id"], evidence_namespace="test", focus="7341 tonnes"))
    assert focused["content_assessment"] == row["content_assessment"]
    assert focused["workflow"]["state"] == "needs_inspection"


def test_research_keeps_suspect_evidence_and_continues_to_clean_source(monkeypatch):
    from fastapi.testclient import TestClient

    from dethrottled import research, server

    monkeypatch.setattr(research, "public_url", lambda url: True)
    monkeypatch.setattr(server, "index_fetched", lambda rows: 0)
    monkeypatch.setattr(server, "_ranked", lambda body: (
        [{"url": "https://mixed.example/report", "title": "Mixed"},
         {"url": "https://clean.example/report", "title": "Clean"}],
        {"elapsed_ms": 1, "per_source": {"web": 2}}, 8))

    def read(url, *args, **kwargs):
        return dict(url=url, quality="suspect" if "mixed" in url else "ok",
                    content=ERROR + ARTICLE if "mixed" in url else ARTICLE,
                    warnings=["suspected_error_banner"] if "mixed" in url else [],
                    content_assessment=assess_content(ERROR + ARTICLE) if "mixed" in url else {})

    monkeypatch.setattr(server, "_extract_row", read)
    response = TestClient(server.app).post("/research", json={
        "question": "regional allocation tonnes", "max_sources": 1, "queries": ["allocation"]})
    assert response.status_code == 200
    result = response.json()
    assert result["sources"][0]["url"] == "https://clean.example/report"
    assert result["partial_sources"][0]["quality"] == "suspect"
    assert result["summary"]["partial"] == 1
    assert result["skipped"][0]["reason"] == "suspected_pollution"


@pytest.mark.parametrize("banner", [
    "A temporary problem occurred. Refresh this page.",
    "Une erreur est survenue. Veuillez réessayer.",
])
def test_observed_retry_banners_are_non_destructive_and_quote_aware(banner):
    text = banner + " " + ARTICLE
    result = assess_content(text)
    assert result["pollution"] == "suspected"
    assert result["spans"][0]["quote"] == banner
    assert result["unflagged_chars"] >= len(ARTICLE)
    assert assess_content('"' + banner + '" is an example. ' + ARTICLE)[
        "pollution"] == "none_detected"
    assert assess_content(text, '<pre>' + banner + '</pre>')['pollution'] == 'none_detected'
    assert assess_content(text, structured=True)['pollution'] == 'not_assessed'


def test_gate_pages_are_named_not_left_as_ok():
    from dethrottled.content import annotate_content

    cases = [
        ("Subscribe to continue",
         "Subscribe to continue. This article is available to subscribers."),
        ("Sign in", "Sign in. You must be signed in to continue."),
        ("Access Denied", "Access Denied. You do not have permission to view this page."),
        ("Service temporarily unavailable", "Maintenance in progress."),
    ]
    expected = ["paywall", "login", "access_denied", "maintenance"]
    for (title, text), gate in zip(cases, expected):
        row = {"title": title, "text": ARTICLE + " " + text, "warnings": []}
        annotate_content(row, structured=False)
        assert row["content_assessment"]["gate"] == gate
        assert row["quality"] == "thin"
        assert any(w.startswith("gate_page:" + gate) for w in row["warnings"])


def test_ordinary_article_with_a_sign_in_link_is_not_a_gate():
    from dethrottled.content import gate_kind

    assert gate_kind("How to sign in to your account",
                     ARTICLE + " Follow the sign-in link to continue.") == ""
    assert gate_kind("Region allocation report", ARTICLE + " Subscribe for updates.") == ""


def test_a_read_redirected_to_a_login_form_is_a_login_gate():
    from dethrottled.content import annotate_content, gate_kind

    # LinkedIn's feed, read without a session (benchmark, 20 Dec 2026).
    row = {"title": "LinkedIn Login, Sign in | LinkedIn",
           "url": "https://www.linkedin.com/uas/login?session_redirect=https%3A%2F%2Fwww.linkedin.com%2Ffeed%2F",
           "text": "Sign in New to LinkedIn? Join now Email or phone Password", "warnings": []}
    annotate_content(row)
    assert row["content_assessment"]["gate"] == "login"
    assert row["quality"] == "thin"
    for url in ("https://www.instagram.com/accounts/login/?next=%2Fnasa%2F",
                "https://example.org/login?return_to=/reports/7",
                "https://example.org/users/sign_in?redirect=/x"):
        assert gate_kind("", ARTICLE, url=url) == "login", url


def test_login_pages_asked_for_directly_and_login_articles_are_not_gates():
    from dethrottled.content import gate_kind

    # Asked for the login page itself: no return-to address.
    assert gate_kind("", ARTICLE, url="https://example.org/login") == ""
    # An article whose path merely contains the word.
    assert gate_kind("", ARTICLE, url="https://example.org/blog/why-login-forms-fail?next=2") == ""
    assert gate_kind("", ARTICLE, url="https://example.org/docs/login-flow?from=nav") == ""


def test_subscribe_to_unlock_is_a_paywall():
    from dethrottled.content import gate_kind

    # The FT's barrier (benchmark, 20 Dec 2026): a headline, then the offer.
    text = ("Federal Reserve raises rates and signals further increases in 2027 "
            "Subscribe to unlock this article Try unlimited access Only $1 for 4 weeks")
    assert gate_kind("", "Sign In Subscribe " + text) == "paywall"
    # A newsletter box under a real article is not one.
    assert gate_kind("", ARTICLE + " Subscribe to our newsletter for weekly updates.") == ""


def test_structured_documents_are_not_classified_as_web_gates():
    from dethrottled.content import annotate_content

    row = {"title": "Sign in", "text": ARTICLE + " Sign in. Password policy.", "warnings": []}
    annotate_content(row, structured=True)
    assert "gate" not in row["content_assessment"]
    assert row["warnings"] == []


def test_assessment_says_what_it_covered():
    assert assess_content(ARTICLE)["assessment_scope"] == "html_text"
    document = assess_content(ARTICLE, structured=True)
    assert document["assessment_scope"] == "structured_document_not_assessed"
    assert document["pollution"] == "not_assessed" and document["inspected_chars"] == 0


def _ld(obj):
    import json
    return '<script type="application/ld+json">' + json.dumps(obj) + "</script>"


TEASER = ("NASA has added another change to the Artemis rocket architecture in an effort "
          "to get the Orion spacecraft closer to the moon.")


def test_a_teaser_of_a_page_marked_not_free_is_a_paywall_not_ok():
    from dethrottled.content import annotate_content, gate_kind

    # Orlando Sentinel, 2026-12-16 article read on 2026-12-20: the server sent
    # one sentence of a subscriber article and schema.org isAccessibleForFree
    # false. 1.13.0 labelled it quality ok, content_status complete.
    html = _ld({"@context": "https://schema.org", "@type": "NewsArticle",
                "headline": "NASA taps Northrop Grumman", "isAccessibleForFree": False})
    row = {"title": "NASA taps Northrop Grumman", "text": TEASER, "quality": "ok",
           "warnings": []}
    annotate_content(row, html)
    assert row["content_assessment"]["gate"] == "paywall"
    assert row["quality"] == "thin"
    assert any(w.startswith("gate_page:paywall") for w in row["warnings"])
    # The flag inside @graph, or as a string, counts the same.
    graph = _ld({"@graph": [{"@type": "WebPage"},
                            {"@type": "Article", "isAccessibleForFree": "False"}]})
    assert gate_kind("", TEASER, graph) == "paywall"


def test_a_metered_page_that_served_its_whole_text_is_not_a_paywall():
    from dethrottled.content import gate_kind

    whole = " ".join([ARTICLE] * 20)
    # No word count declared: a long read is the article.
    assert gate_kind("", whole, _ld({"@type": "NewsArticle",
                                     "isAccessibleForFree": False})) == ""
    # A declared word count the read covers.
    words = len(whole.split())
    assert gate_kind("", whole, _ld({"@type": "NewsArticle", "isAccessibleForFree": False,
                                     "wordCount": words})) == ""
    # ...but under half of it is a teaser, however long.
    assert gate_kind("", whole, _ld({"@type": "NewsArticle", "isAccessibleForFree": False,
                                     "wordCount": words * 3})) == "paywall"
    # A free article, or one with no flag, is untouched.
    assert gate_kind("", TEASER, _ld({"@type": "NewsArticle",
                                      "isAccessibleForFree": True})) == ""
    assert gate_kind("", TEASER, "<p>" + TEASER + "</p>") == ""
    assert gate_kind("", TEASER, '<script type="application/ld+json">{broken</script>'
                     ' isAccessibleForFree') == ""


def test_a_rendered_subscriber_wall_is_a_paywall():
    from dethrottled.content import gate_kind

    # The same article rendered: 7,154 characters of menus, then the wall.
    menus = "Home Page News Latest Headlines Politics Education Sports Business Weather " * 40
    wall = ("This article is available only to subscribers. Log in FLASH SALE "
            "$2 for 2 years Continue to Checkout No commitment, cancel anytime")
    assert gate_kind("NASA taps Northrop Grumman", menus + wall) == "paywall"
    assert gate_kind("", ARTICLE + " Content is accessible only for paid subscribers.") == "paywall"
    # Writing about subscriptions is not a wall.
    assert gate_kind("", ARTICLE + " The service now has 3 million paid subscribers.") == ""


def test_a_paywall_stops_recovery_instead_of_rendering_the_same_wall():
    from dethrottled import readplan

    html = _ld({"@type": "NewsArticle", "isAccessibleForFree": False})
    from dethrottled.content import annotate_content
    initial = annotate_content({"url": "https://news.example/a", "title": "A",
                                "text": TEASER, "content": TEASER, "quality": "ok",
                                "content_type": "html", "warnings": []}, html)
    calls = []

    def read(url, options):
        calls.append(("read", url))
        return dict(initial)

    def drive(*args, **kwargs):
        calls.append(("drive",))
        return {}

    out = readplan.run("https://news.example/a", initial, read=read, drive=drive,
                       options={}, browser_available=True)
    assert out["quality"] == "thin"
    assert out["read_plan"]["stop_reason"] == "access_gate"
    assert not [c for c in calls if c[0] == "drive"]


def test_concise_keeps_only_the_caption_cues_of_the_returned_text():
    from dethrottled.content import present_row

    cues = [{"text": f"line {i} of the talk", "start_seconds": i * 2.0,
             "end_seconds": i * 2.0 + 2} for i in range(4000)]
    row = {"content": " ".join(c["text"] for c in cues[:3]) + " …",
           "extraction": {"segments": cues, "method": "youtube_captions"}}
    out = present_row(row, "concise")
    assert [c["text"] for c in out["extraction"]["segments"]] == [
        "line 0 of the talk", "line 1 of the talk", "line 2 of the talk"]
    assert out["extraction"]["total_segments"] == 4000
    assert out["extraction"]["presentation"]["omitted_segments"] == 3997
    assert len(row["extraction"]["segments"]) == 4000  # the caller's row is untouched
    # Detailed keeps every cue, and says the response is large.
    detailed = present_row(row, "detailed")
    assert len(detailed["extraction"]["segments"]) == 4000
    assert any(w.startswith("large_detailed_response") for w in detailed["warnings"])


def test_a_long_line_is_split_into_quotable_blocks_with_exact_offsets():
    from dethrottled import structure

    sentence = "Hi everyone, so recently I gave a talk on large language models. "
    text = "# Talk\n" + sentence * 1000 + "\n| a | b |\n"
    blocks = list(structure.blocks(text))
    assert all(len(b["text"]) <= structure.MAX_BLOCK for b in blocks if b["kind"] != "table_row")
    assert all(text[b["start"]:b["end"]] == b["text"] for b in blocks)
    body = [b for b in blocks if b["kind"] == "paragraph"]
    assert len(body) > 30 and all(b["text"].endswith(". ") for b in body[:-1])
    assert body[0]["start"] == len("# Talk\n")
    assert body[-1]["end"] == len(text) - len("\n| a | b |\n")
    # The same text gives the same blocks.
    assert [b["block_id"] for b in structure.blocks(text)] == [b["block_id"] for b in blocks]
    # No space at all: cut at the limit.
    assert [len(b["text"]) for b in structure.blocks("x" * 4500)] == [2000, 2000, 500]


def test_a_short_cue_recurring_later_is_not_kept():
    from dethrottled.content import present_row

    cues = [{"text": "so recently I gave a talk", "start_seconds": 0, "end_seconds": 2},
            {"text": "on large language models", "start_seconds": 2, "end_seconds": 4}]
    cues += [{"text": f"filler {i}", "start_seconds": 10 + i, "end_seconds": 11 + i}
             for i in range(50)]
    cues.append({"text": "this", "start_seconds": 2974, "end_seconds": 2977})
    content = ("so recently I gave a talk on large language models " + "x " * 400
               + "and this is the end …")
    kept = present_row({"content": content, "extraction": {"segments": cues}},
                       "concise")["extraction"]["segments"]
    assert [c["start_seconds"] for c in kept] == [0, 2]
    assert set(kept[0]) == {"text", "start_seconds"}


def test_concise_drops_page_assets_unless_the_content_is_in_images():
    from dethrottled.content import present_row

    assets = [{"url": f"https://cdn.example/{i}.jpg", "kind": "image"} for i in range(34)]
    out = present_row({"content": "text", "assets": assets}, "concise")
    assert out["assets"] == [] and out["assets_total"] == 34
    images = present_row({"content": "", "content_status": "image_content",
                          "assets": assets}, "concise")
    assert len(images["assets"]) == 5 and images["assets_total"] == 34
    assert present_row({"content": "text", "assets": assets}, "detailed")["assets"] == assets


def test_a_paywall_is_not_read_through_the_publishers_json_alternate():
    from dethrottled import readplan
    from dethrottled.content import annotate_content

    # The Orlando Sentinel declares its WordPress REST post as an alternate; it
    # carries the subscriber text. 1.13.1 found the planner adopting it.
    html = _ld({"@type": "NewsArticle", "isAccessibleForFree": False})
    url = "https://news.example/2026/12/16/a/"
    initial = annotate_content({"url": url, "title": "A", "text": TEASER, "content": TEASER,
                                "quality": "ok", "content_type": "html", "warnings": [],
                                "source_alternatives": [
                                    {"url": "https://news.example/wp-json/wp/v2/posts/1",
                                     "type": "application/json"}]}, html)
    reads = []

    def read(target, options):
        reads.append(target)
        return {"url": target, "content": "{}", "quality": "ok"}

    out = readplan.run(url, initial, read=read, drive=lambda *a, **k: {}, options={},
                       browser_available=True)
    assert reads == []
    assert out["quality"] == "thin" and out["read_plan"]["stop_reason"] == "access_gate"
    assert out["read_plan"]["decisions"] == []


def test_concise_pdf_pages_state_the_layout_once():
    from dethrottled.content import present_row
    pages = [{"page": n, "method": "text", "text_chars": 10, "cid_garbage": n == 2,
              "layout_coordinate_space": "PDF points, origin top-left",
              "layout_may_be_incomplete": n == 3} for n in (1, 2, 3)]
    out = present_row({"content": "text", "extraction": {"pages": pages}}, "concise")
    assert out["extraction"]["layout_may_be_incomplete"] is True
    assert out["extraction"]["layout_coordinate_space"] == "PDF points, origin top-left"
    assert out["extraction"]["pages"][0] == {"page": 1, "method": "text", "text_chars": 10}
    assert out["extraction"]["pages"][1]["cid_garbage"] is True
    detailed = present_row({"content": "text", "extraction": {"pages": pages}}, "detailed")
    assert detailed["extraction"]["pages"] == pages


def test_a_gate_is_not_reported_as_complete_content():
    from dethrottled.content import annotate_content
    teaser = ("<html><head><script type='application/ld+json'>{\"@type\": \"NewsArticle\", "
              "\"isAccessibleForFree\": \"False\", \"wordCount\": 900}</script></head>"
              "<body><article><p>The opening sentence of a subscriber story.</p></article>"
              "</body></html>")
    row = annotate_content({"text": "The opening sentence of a subscriber story.",
                            "quality": "ok", "content_status": "complete"}, teaser)
    assert row["content_assessment"]["gate"] == "paywall"
    assert (row["quality"], row["content_status"]) == ("thin", "gated")
    whole = annotate_content({"text": "word " * 400, "quality": "ok",
                              "content_status": "complete"}, "<html><body></body></html>")
    assert whole["content_status"] == "complete"


def test_a_gated_read_offers_no_rendered_retry_of_the_wall():
    from dethrottled.workflow import guidance
    for gate in ("paywall", "login", "access_denied", "maintenance"):
        row = {"url": "https://news.example/story", "quality": "thin", "truncated": True,
               "content_status": "gated", "content_assessment": {"gate": gate},
               "read_plan": {"stop_reason": "access_gate", "final_gap": "thin"}}
        flow = guidance(row)
        assert flow["state"] == "access_gate" and flow["next_actions"] == []
        assert flow["source_complete"] is False and flow["response_truncated"] is True
        assert flow["instruction"].startswith(("This page is behind", "This site"))
        assert "Report the content as unread" in flow["instruction"]
    # A thin read that is not a wall still gets the rendered retry.
    plain = guidance({"url": "https://news.example/thin", "quality": "thin",
                      "content_assessment": {}})
    assert any(a["arguments"].get("render") == "always" for a in plain["next_actions"])


def test_concise_keeps_the_explanation_of_a_wall():
    from dethrottled.content import present_row
    flow = {"state": "access_gate", "answer_verified": False, "source_complete": False,
            "next_actions": [], "instruction": "This page is behind a paywall: ..."}
    out = present_row({"content": "teaser", "workflow": flow}, "concise")
    assert out["workflow"]["instruction"] == flow["instruction"]
    plain = present_row({"content": "text", "workflow": {
        "state": "evidence_available", "next_actions": [], "instruction": "Use relevant"}},
        "concise")
    assert plain["workflow"] == {"state": "evidence_available"}
